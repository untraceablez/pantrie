"""Inventory import/export (epic #3).

Formats
-------
* **JSON** – ``InventoryExportDocument``: versioned (``format`` / ``version``),
  full fidelity, round-trips through :meth:`InventoryTransferService.import_rows`.
* **CSV** – one row per item, spreadsheet friendly. Same field names as the JSON
  ``items`` entries; header names are matched case-insensitively and a few
  common aliases (``qty``, ``best_before``, ``upc`` …) are accepted.

Import rules (documented for users in docs/docs/user-guide/import-export.md)
---------------------------------------------------------------------------
* **Preview first.** Every import runs the same planner; ``dry_run=True``
  returns the plan without writing, ``dry_run=False`` applies it in one
  transaction. Rows with errors are never imported.
* **Duplicate rule.** A row matches an existing item of the household when
  both have the same *identity*, *location* (case-insensitive name, or both
  unset) and *expiration date*. Identity is the barcode when the row has one,
  otherwise the case-insensitive name. Each existing item can be matched by at
  most one row, so importing the same file twice never creates duplicates and
  two identical rows in one file still map to two items.
* **On a match** the ``on_duplicate`` strategy decides: ``skip`` (default),
  ``update`` (overwrite with the row's non-empty values; blank cells never
  erase data) or ``create`` (always add a new item).
* **Locations** that don't exist yet are created (household scoped).
* **Categories** are a global, seeded list shared by every household, so the
  importer only *maps* names onto existing categories (case-insensitive) and
  never creates new ones; unknown categories are reported and left unset.
"""
from __future__ import annotations

import csv
import io
import json
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from typing import Any

from pydantic import ValidationError as PydanticValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.config import Settings, get_settings
from src.core.exceptions import NotFoundError, PantrieException, ValidationError
from src.core.logging import setup_logging
from src.models.category import Category
from src.models.household import Household
from src.models.household_membership import MemberRole
from src.models.inventory_item import InventoryItem
from src.models.location import Location
from src.schemas.inventory_transfer import (
    EXPORT_FORMAT_NAME,
    EXPORT_FORMAT_VERSION,
    DuplicateStrategy,
    ExportHousehold,
    ImportFormat,
    ImportResult,
    ImportRowResult,
    ImportSummary,
    InventoryExportDocument,
    RowAction,
    TransferItem,
    TransferLocation,
)
from src.services.grocy_import import grocy_bundle_to_rows, looks_like_grocy_bundle
from src.services.household_service import HouseholdService

logger = setup_logging()

# Column order of the CSV export. Also the canonical field names on import.
CSV_COLUMNS: list[str] = [
    "name",
    "quantity",
    "unit",
    "category",
    "location",
    "expiration_date",
    "purchase_date",
    "barcode",
    "brand",
    "description",
    "notes",
    "image_url",
    "ingredients",
    "nutritional_info",
]

# Header aliases accepted on CSV import (normalized header -> canonical field).
CSV_ALIASES: dict[str, str] = {
    "item": "name",
    "item_name": "name",
    "product": "name",
    "product_name": "name",
    "qty": "quantity",
    "amount": "quantity",
    "uom": "unit",
    "quantity_unit": "unit",
    "group": "category",
    "product_group": "category",
    "storage": "location",
    "storage_location": "location",
    "expiration": "expiration_date",
    "expiry": "expiration_date",
    "expiry_date": "expiration_date",
    "expires": "expiration_date",
    "best_before": "expiration_date",
    "best_before_date": "expiration_date",
    "purchased": "purchase_date",
    "purchased_date": "purchase_date",
    "purchase": "purchase_date",
    "upc": "barcode",
    "ean": "barcode",
    "gtin": "barcode",
    "note": "notes",
}

# Spreadsheet apps evaluate cells starting with these as formulas (CSV
# injection). The export prefixes such cells with an apostrophe and the
# importer strips it again, so values still round-trip.
_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")

# Fields compared / written when updating a matched item.
_SCALAR_FIELDS = (
    "name", "quantity", "unit", "purchase_date", "expiration_date", "barcode",
    "brand", "description", "notes", "image_url", "ingredients", "nutritional_info",
)


class PayloadTooLargeError(PantrieException):
    """Upload exceeds the configured size limit."""

    def __init__(self, message: str, details: dict[str, Any] | None = None):
        super().__init__(message=message, status_code=413, details=details)


# ---------------------------------------------------------------------------
# Parsing helpers (pure functions, no DB)
# ---------------------------------------------------------------------------


def _normalize_header(header: str) -> str:
    key = re.sub(r"[\s\-]+", "_", header.strip().lower())
    return CSV_ALIASES.get(key, key)


def _csv_escape(value: str) -> str:
    return f"'{value}" if value.startswith(_FORMULA_PREFIXES) else value


def _csv_unescape(value: str) -> str:
    if len(value) > 1 and value[0] == "'" and value[1:].startswith(_FORMULA_PREFIXES):
        return value[1:]
    return value


def decode_text(content: bytes) -> str:
    """Decode an uploaded file as UTF-8 (a BOM from Excel is tolerated)."""
    try:
        return content.decode("utf-8-sig")
    except UnicodeDecodeError as e:
        raise ValidationError(message="File is not valid UTF-8 text") from e


def detect_format(filename: str | None, content: bytes) -> ImportFormat:
    """Guess the format from the file name, falling back to sniffing content."""
    name = (filename or "").lower()
    if name.endswith(".csv"):
        return ImportFormat.CSV
    stripped = content.lstrip(b"\xef\xbb\xbf \t\r\n")
    if name.endswith(".json") or stripped[:1] in (b"{", b"["):
        try:
            doc = json.loads(decode_text(content))
        except json.JSONDecodeError:
            return ImportFormat.JSON  # parse_json reports the error
        return ImportFormat.GROCY if looks_like_grocy_bundle(doc) else ImportFormat.JSON
    return ImportFormat.CSV


def parse_csv(content: bytes, max_rows: int) -> tuple[list[dict[str, Any]], list[str]]:
    """Parse CSV bytes into raw row dicts keyed by canonical field name."""
    text = decode_text(content)
    reader = csv.DictReader(io.StringIO(text))
    if not reader.fieldnames:
        raise ValidationError(message="CSV file is empty or has no header row")

    mapping = {h: _normalize_header(h) for h in reader.fieldnames if h is not None}
    if "name" not in mapping.values():
        raise ValidationError(
            message="CSV header must include a 'name' column",
            details={"columns": list(reader.fieldnames)},
        )
    ignored = sorted(h for h, f in mapping.items() if f not in CSV_COLUMNS)
    warnings = [f"Ignored unknown column(s): {', '.join(ignored)}"] if ignored else []

    rows: list[dict[str, Any]] = []
    for record in reader:
        if len(rows) >= max_rows:
            raise ValidationError(
                message=f"File has more than the maximum of {max_rows} rows",
                details={"max_rows": max_rows},
            )
        row: dict[str, Any] = {}
        for header, value in record.items():
            if header is None:  # extra cells beyond the header
                continue
            canonical = mapping.get(header)
            if canonical in CSV_COLUMNS and isinstance(value, str) and value.strip():
                row[canonical] = _csv_unescape(value.strip())
        if any(v.strip() for v in record.values() if isinstance(v, str)):
            rows.append(row)
        else:
            rows.append({"__blank__": True})
    # Trailing blank lines are noise, interior blank rows keep numbering stable.
    while rows and rows[-1].get("__blank__"):
        rows.pop()
    return rows, warnings


def parse_json(
    content: bytes, max_rows: int
) -> tuple[list[dict[str, Any]], list[TransferLocation], list[str]]:
    """Parse a Pantrie JSON export (or a bare list of items)."""
    try:
        doc = json.loads(decode_text(content))
    except json.JSONDecodeError as e:
        raise ValidationError(message=f"Invalid JSON: {e.msg} (line {e.lineno})") from e

    locations: list[TransferLocation] = []
    warnings: list[str] = []
    if isinstance(doc, list):
        items = doc
    elif isinstance(doc, dict):
        fmt = doc.get("format")
        if fmt is not None and fmt != EXPORT_FORMAT_NAME:
            raise ValidationError(message=f"Unsupported JSON format '{fmt}'")
        version = doc.get("version", EXPORT_FORMAT_VERSION)
        if not isinstance(version, int) or version > EXPORT_FORMAT_VERSION or version < 1:
            raise ValidationError(
                message=f"Unsupported export version {version!r}; "
                f"this server reads up to version {EXPORT_FORMAT_VERSION}",
            )
        items = doc.get("items")
        if not isinstance(items, list):
            raise ValidationError(message="JSON document has no 'items' list")
        for raw in doc.get("locations") or []:
            try:
                locations.append(TransferLocation.model_validate(raw))
            except PydanticValidationError:
                warnings.append(f"Ignored invalid location entry: {raw!r}"[:200])
    else:
        raise ValidationError(message="JSON must be an export document or a list of items")

    check_row_limit(items, max_rows)
    rows = [
        {k: v for k, v in item.items() if v is not None and v != ""}
        if isinstance(item, dict)
        else {"__invalid__": item}
        for item in items
    ]
    return rows, locations, warnings


def check_row_limit(rows: list[Any], max_rows: int) -> None:
    """Reject files with more rows than ``IMPORT_MAX_ROWS``."""
    if len(rows) > max_rows:
        raise ValidationError(
            message=f"File has more than the maximum of {max_rows} rows",
            details={"max_rows": max_rows},
        )


def _format_errors(exc: PydanticValidationError) -> list[str]:
    out = []
    for err in exc.errors():
        loc = ".".join(str(p) for p in err["loc"]) or "row"
        out.append(f"{loc}: {err['msg']}")
    return out


def _fold(value: str | None) -> str:
    return (value or "").strip().casefold()


# ---------------------------------------------------------------------------
# Service
# ---------------------------------------------------------------------------


@dataclass
class _PlannedRow:
    result: ImportRowResult
    item: TransferItem | None = None
    provided: set[str] = field(default_factory=set)
    target: InventoryItem | None = None


class InventoryTransferService:
    """Household-scoped inventory export and import."""

    def __init__(self, db: AsyncSession, settings: Settings | None = None):
        self.db = db
        self.settings = settings or get_settings()
        self.household_service = HouseholdService(db)

    # ----------------------------------------------------------------- export

    async def build_export(self, household_id: int, user_id: int) -> InventoryExportDocument:
        """Collect a household's inventory as an export document (viewer+)."""
        await self.household_service._check_user_role(household_id, user_id, MemberRole.VIEWER)

        household = await self.db.get(Household, household_id)
        if household is None:
            raise NotFoundError(
                message="Household not found", details={"household_id": household_id}
            )

        locations = await self._household_locations(household_id)
        categories = await self._categories()
        loc_by_id = {loc.id: loc for loc in locations}
        cat_by_id = {cat.id: cat for cat in categories}

        result = await self.db.execute(
            select(InventoryItem)
            .where(InventoryItem.household_id == household_id)
            .order_by(InventoryItem.id)
        )
        items = []
        for item in result.scalars().all():
            loc = loc_by_id.get(item.location_id) if item.location_id else None
            cat = cat_by_id.get(item.category_id) if item.category_id else None
            items.append(
                TransferItem(
                    name=item.name,
                    quantity=item.quantity,
                    unit=item.unit,
                    category=cat.name if cat else None,
                    location=loc.name if loc else None,
                    purchase_date=item.purchase_date,
                    expiration_date=item.expiration_date,
                    barcode=item.barcode,
                    brand=item.brand,
                    description=item.description,
                    notes=item.notes,
                    image_url=item.image_url,
                    ingredients=item.ingredients,
                    nutritional_info=item.nutritional_info,
                )
            )

        logger.info(
            "Inventory exported", household_id=household_id, user_id=user_id, items=len(items)
        )
        return InventoryExportDocument(
            exported_at=datetime.now(timezone.utc),
            household=ExportHousehold(id=household.id, name=household.name),
            locations=[
                TransferLocation(name=loc.name, description=loc.description, icon=loc.icon)
                for loc in sorted(locations, key=lambda loc: loc.name.casefold())
            ],
            items=items,
        )

    @staticmethod
    def to_json(doc: InventoryExportDocument) -> str:
        return json.dumps(doc.model_dump(mode="json"), indent=2, ensure_ascii=False) + "\n"

    @staticmethod
    def to_csv(doc: InventoryExportDocument) -> str:
        buf = io.StringIO()
        writer = csv.writer(buf, lineterminator="\r\n")
        writer.writerow(CSV_COLUMNS)
        for item in doc.items:
            data = item.model_dump(mode="json")
            writer.writerow(
                [
                    "" if data[col] is None else _csv_escape(str(data[col]))
                    for col in CSV_COLUMNS
                ]
            )
        return buf.getvalue()

    # ----------------------------------------------------------------- import

    def parse_upload(
        self, content: bytes, filename: str | None, fmt: ImportFormat | None
    ) -> tuple[ImportFormat, list[dict[str, Any]], list[TransferLocation], list[str]]:
        """Enforce limits, detect the format and parse into raw rows."""
        max_bytes = self.settings.IMPORT_MAX_UPLOAD_BYTES
        max_rows = self.settings.IMPORT_MAX_ROWS
        if len(content) > max_bytes:
            raise PayloadTooLargeError(
                message=f"File is larger than the {max_bytes // 1024} KiB import limit",
                details={"max_bytes": max_bytes},
            )
        if not content.strip():
            raise ValidationError(message="File is empty")

        fmt = fmt or detect_format(filename, content)
        if fmt is ImportFormat.CSV:
            rows, warnings = parse_csv(content, max_rows)
            return fmt, rows, [], warnings
        if fmt is ImportFormat.JSON:
            rows, locations, warnings = parse_json(content, max_rows)
            return fmt, rows, locations, warnings

        try:
            bundle = json.loads(decode_text(content))
        except json.JSONDecodeError as e:
            raise ValidationError(message=f"Invalid JSON: {e.msg} (line {e.lineno})") from e
        rows, warnings = grocy_bundle_to_rows(bundle)
        check_row_limit(rows, max_rows)
        return fmt, rows, [], warnings

    async def import_rows(
        self,
        household_id: int,
        user_id: int,
        rows: list[dict[str, Any]],
        *,
        fmt: ImportFormat,
        on_duplicate: DuplicateStrategy = DuplicateStrategy.SKIP,
        dry_run: bool = True,
        location_meta: list[TransferLocation] | None = None,
        warnings: list[str] | None = None,
    ) -> ImportResult:
        """Plan (and unless ``dry_run``, apply) an import. Editor+ only."""
        await self.household_service._check_user_role(household_id, user_id, MemberRole.EDITOR)
        if not rows:
            raise ValidationError(message="File contains no items to import")

        locations = await self._household_locations(household_id)
        loc_by_name = {_fold(loc.name): loc for loc in locations}
        loc_name_by_id = {loc.id: loc.name for loc in locations}
        cat_by_name = {_fold(cat.name): cat for cat in await self._categories()}

        existing = (
            await self.db.execute(
                select(InventoryItem)
                .where(InventoryItem.household_id == household_id)
                .order_by(InventoryItem.id)
            )
        ).scalars().all()
        index: dict[tuple[str, str, date | None], list[InventoryItem]] = {}
        for item in existing:
            loc_key = _fold(loc_name_by_id.get(item.location_id)) if item.location_id else ""
            keys = [("name:" + _fold(item.name), loc_key, item.expiration_date)]
            if item.barcode:
                keys.append(("barcode:" + _fold(item.barcode), loc_key, item.expiration_date))
            for key in keys:
                index.setdefault(key, []).append(item)
        consumed: set[int] = set()

        planned: list[_PlannedRow] = []
        new_locations: dict[str, str] = {}  # folded -> display name (first seen)
        unknown_categories: dict[str, str] = {}

        for number, raw in enumerate(rows, start=1):
            if raw.get("__blank__"):
                planned.append(_PlannedRow(ImportRowResult(
                    row=number, action=RowAction.SKIP, warnings=["Blank row"],
                )))
                continue
            if "__invalid__" in raw:
                planned.append(_PlannedRow(ImportRowResult(
                    row=number, action=RowAction.ERROR, errors=["Item must be a JSON object"],
                )))
                continue
            try:
                item = TransferItem.model_validate(raw)
            except PydanticValidationError as e:
                name = raw.get("name")
                planned.append(_PlannedRow(ImportRowResult(
                    row=number,
                    action=RowAction.ERROR,
                    name=str(name)[:255] if name is not None else None,
                    errors=_format_errors(e),
                )))
                continue

            provided = {f for f in item.model_fields_set if getattr(item, f) is not None}
            result = ImportRowResult(
                row=number,
                action=RowAction.CREATE,
                name=item.name,
                location=item.location,
                quantity=item.quantity,
                unit=item.unit,
                expiration_date=item.expiration_date,
            )
            if (
                item.purchase_date and item.expiration_date
                and item.expiration_date < item.purchase_date
            ):
                result.warnings.append("Expiration date is before purchase date")
            if item.category and _fold(item.category) not in cat_by_name:
                unknown_categories.setdefault(_fold(item.category), item.category)
                result.warnings.append(
                    f"Unknown category '{item.category}' (left unset; categories are not created)"
                )
            if item.location and _fold(item.location) not in loc_by_name:
                new_locations.setdefault(_fold(item.location), item.location)

            plan = _PlannedRow(result, item, provided)
            if on_duplicate is not DuplicateStrategy.CREATE:
                identity = (
                    "barcode:" + _fold(item.barcode) if item.barcode else "name:" + _fold(item.name)
                )
                key = (identity, _fold(item.location), item.expiration_date)
                match = next(
                    (c for c in index.get(key, []) if c.id not in consumed), None
                )
                if match is not None:
                    consumed.add(match.id)
                    result.matched_item_id = match.id
                    plan.target = match
                    if on_duplicate is DuplicateStrategy.SKIP:
                        result.action = RowAction.SKIP
                        result.warnings.append(f"Matches existing item #{match.id}")
                    elif self._changes(match, plan, cat_by_name, loc_by_name):
                        result.action = RowAction.UPDATE
                    else:
                        result.action = RowAction.SKIP
                        result.warnings.append(f"Existing item #{match.id} is already up to date")
            planned.append(plan)

        # Only locations that a create/update row actually needs.
        needed = {
            _fold(p.item.location)
            for p in planned
            if p.item and p.item.location
            and p.result.action in (RowAction.CREATE, RowAction.UPDATE)
        }
        locations_to_create = [name for key, name in new_locations.items() if key in needed]

        if not dry_run:
            await self._apply(
                household_id, user_id, planned, locations_to_create,
                location_meta or [], cat_by_name, loc_by_name,
            )

        summary = ImportSummary(total=len(planned))
        for p in planned:
            setattr(summary, p.result.action.value, getattr(summary, p.result.action.value) + 1)

        logger.info(
            "Inventory import " + ("previewed" if dry_run else "committed"),
            household_id=household_id,
            user_id=user_id,
            format=fmt.value,
            on_duplicate=on_duplicate.value,
            **summary.model_dump(),
        )
        return ImportResult(
            committed=not dry_run,
            format=fmt,
            on_duplicate=on_duplicate,
            summary=summary,
            locations_to_create=locations_to_create,
            unknown_categories=sorted(unknown_categories.values(), key=str.casefold),
            warnings=warnings or [],
            rows=[p.result for p in planned],
        )

    # ---------------------------------------------------------------- helpers

    def _resolved_values(
        self,
        plan: _PlannedRow,
        cat_by_name: dict[str, Category],
        loc_by_name: dict[str, Location],
    ) -> dict[str, Any]:
        """The column values a row would write (only non-empty, mappable ones)."""
        assert plan.item is not None
        values: dict[str, Any] = {
            f: getattr(plan.item, f) for f in _SCALAR_FIELDS if f in plan.provided
        }
        if "category" in plan.provided:
            cat = cat_by_name.get(_fold(plan.item.category))
            if cat is not None:
                values["category_id"] = cat.id
        if "location" in plan.provided:
            loc = loc_by_name.get(_fold(plan.item.location))
            if loc is not None:
                values["location_id"] = loc.id
            else:
                values["location_id"] = None  # placeholder, resolved after creation
                values["__new_location__"] = plan.item.location
        return values

    def _update_values(
        self,
        target: InventoryItem,
        plan: _PlannedRow,
        cat_by_name: dict[str, Category],
        loc_by_name: dict[str, Location],
    ) -> dict[str, Any]:
        """Values an ``update`` writes onto a matched item.

        A name differing only in case is how the row *matched*, not a rename,
        so it is left alone.
        """
        values = self._resolved_values(plan, cat_by_name, loc_by_name)
        values.pop("__new_location__", None)  # matched rows share the location
        if _fold(values.get("name")) == _fold(target.name):
            values.pop("name", None)
        return values

    def _changes(
        self,
        target: InventoryItem,
        plan: _PlannedRow,
        cat_by_name: dict[str, Category],
        loc_by_name: dict[str, Location],
    ) -> bool:
        values = self._update_values(target, plan, cat_by_name, loc_by_name)
        return any(getattr(target, k) != v for k, v in values.items())

    async def _apply(
        self,
        household_id: int,
        user_id: int,
        planned: list[_PlannedRow],
        locations_to_create: list[str],
        location_meta: list[TransferLocation],
        cat_by_name: dict[str, Category],
        loc_by_name: dict[str, Location],
    ) -> None:
        meta = {_fold(m.name): m for m in location_meta}
        try:
            for name in locations_to_create:
                m = meta.get(_fold(name))
                location = Location(
                    household_id=household_id,
                    name=name,
                    description=m.description if m else None,
                    icon=m.icon if m else None,
                )
                self.db.add(location)
                loc_by_name[_fold(name)] = location
            await self.db.flush()  # assign location ids

            for plan in planned:
                if plan.item is None or plan.result.action not in (
                    RowAction.CREATE, RowAction.UPDATE
                ):
                    continue
                if plan.result.action is RowAction.UPDATE:
                    assert plan.target is not None
                    updates = self._update_values(plan.target, plan, cat_by_name, loc_by_name)
                    for key, value in updates.items():
                        setattr(plan.target, key, value)
                else:
                    values = self._resolved_values(plan, cat_by_name, loc_by_name)
                    values.pop("__new_location__", None)
                    new_item = InventoryItem(
                        household_id=household_id,
                        added_by_user_id=user_id,
                        **{"quantity": plan.item.quantity, **values},
                    )
                    self.db.add(new_item)
            await self.db.commit()
        except Exception:
            await self.db.rollback()
            raise

    async def _household_locations(self, household_id: int) -> list[Location]:
        result = await self.db.execute(
            select(Location).where(Location.household_id == household_id)
        )
        return list(result.scalars().all())

    async def _categories(self) -> list[Category]:
        result = await self.db.execute(select(Category))
        return list(result.scalars().all())
