"""Pydantic schemas for inventory import/export (epic #3).

The JSON export is a versioned, full-fidelity document (``format`` +
``version``) that round-trips through the importer. Categories and locations
are referenced by *name*, never by database id, so a file exported from one
Pantrie instance imports cleanly into another.
"""
from datetime import date, datetime
from decimal import Decimal
from enum import Enum
from typing import Any, Literal

from pydantic import BaseModel, Field, HttpUrl, field_validator

EXPORT_FORMAT_NAME = "pantrie-inventory"
EXPORT_FORMAT_VERSION = 1


class TransferItem(BaseModel):
    """One inventory item as it appears in an export / import file."""

    name: str = Field(min_length=1, max_length=255)
    quantity: Decimal = Field(default=Decimal("1"), gt=0, max_digits=10, decimal_places=2)
    unit: str | None = Field(None, max_length=50)
    category: str | None = Field(None, max_length=100)
    location: str | None = Field(None, max_length=100)
    purchase_date: date | None = None
    expiration_date: date | None = None
    barcode: str | None = Field(None, max_length=100)
    brand: str | None = Field(None, max_length=200)
    description: str | None = None
    notes: str | None = None
    image_url: str | None = None
    ingredients: str | None = None
    nutritional_info: str | None = None  # JSON string, kept verbatim

    @field_validator(
        "name", "unit", "category", "location", "barcode", "brand",
        "description", "notes", "image_url", "ingredients", "nutritional_info",
        mode="before",
    )
    @classmethod
    def _blank_to_none(cls, v: Any) -> Any:
        """Trim strings; treat empty cells as missing (CSV has no null)."""
        if isinstance(v, str):
            v = v.strip()
            return v or None
        return v

    @field_validator("quantity", mode="before")
    @classmethod
    def _default_blank_quantity(cls, v: Any) -> Any:
        if v is None or (isinstance(v, str) and not v.strip()):
            return Decimal("1")
        return v


class TransferLocation(BaseModel):
    """A storage location carried in the JSON export."""

    name: str = Field(min_length=1, max_length=100)
    description: str | None = Field(None, max_length=500)
    icon: str | None = Field(None, max_length=50)


class ExportHousehold(BaseModel):
    id: int
    name: str


class InventoryExportDocument(BaseModel):
    """Top-level JSON export document (format version 1)."""

    format: Literal["pantrie-inventory"] = EXPORT_FORMAT_NAME
    version: int = EXPORT_FORMAT_VERSION
    exported_at: datetime
    household: ExportHousehold
    locations: list[TransferLocation]
    items: list[TransferItem]


class ImportFormat(str, Enum):
    CSV = "csv"
    JSON = "json"
    GROCY = "grocy"  # bundle of raw Grocy API responses (services/grocy_import.py)


class DuplicateStrategy(str, Enum):
    """What to do when an import row matches an existing item."""

    SKIP = "skip"  # leave the existing item alone (default; re-import is a no-op)
    UPDATE = "update"  # overwrite the existing item with the row's values
    CREATE = "create"  # ignore matches and always add a new item


class RowAction(str, Enum):
    CREATE = "create"
    UPDATE = "update"
    SKIP = "skip"
    ERROR = "error"


class ImportRowResult(BaseModel):
    """Outcome for a single input row."""

    row: int  # 1-based data row number (CSV header excluded)
    action: RowAction
    name: str | None = None
    location: str | None = None
    quantity: Decimal | None = None
    unit: str | None = None
    expiration_date: date | None = None
    matched_item_id: int | None = None
    errors: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class ImportSummary(BaseModel):
    total: int = 0
    create: int = 0
    update: int = 0
    skip: int = 0
    error: int = 0


class ImportResult(BaseModel):
    """Preview (``committed=False``) or result (``committed=True``) of an import."""

    committed: bool
    format: ImportFormat
    on_duplicate: DuplicateStrategy
    summary: ImportSummary
    locations_to_create: list[str]
    unknown_categories: list[str]
    warnings: list[str] = Field(default_factory=list)  # file-level notes
    rows: list[ImportRowResult]



class GrocyFetchRequest(BaseModel):
    """Pull stock straight from a Grocy instance's REST API."""

    base_url: HttpUrl
    api_key: str = Field(min_length=1, max_length=200)
    dry_run: bool = True
    on_duplicate: DuplicateStrategy = DuplicateStrategy.SKIP
