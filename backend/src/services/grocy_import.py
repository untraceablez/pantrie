"""Grocy -> Pantrie import mapping (epic #3, optional add-on).

Self-contained: the core importer only calls :func:`grocy_bundle_to_rows`
(and :func:`looks_like_grocy_bundle` for format sniffing), so this module can
be split off or dropped without touching the CSV/JSON path.

A *Grocy bundle* is a JSON object holding the raw responses of Grocy's REST
API (https://grocy.info, ``GROCY-API-KEY`` header)::

    {
      "products":         GET /api/objects/products,
      "stock":            GET /api/objects/stock   (per-entry, preferred)
                          or GET /api/stock        (per-product summary),
      "locations":        GET /api/objects/locations,
      "quantity_units":   GET /api/objects/quantity_units,
      "product_groups":   GET /api/objects/product_groups      (optional),
      "product_barcodes": GET /api/objects/product_barcodes    (optional)
    }

``stock_entries`` is accepted as an alias of ``stock``. The bundle can be
uploaded as a file or fetched live by :func:`fetch_grocy_bundle`.

Mapping: one Pantrie item per (product, location, best-before date, unit);
stock entries sharing those are summed. Grocy's "never expires" sentinel
(2999-12-31) becomes no expiration date. Product group -> category,
stock quantity unit -> unit, first barcode -> barcode, entry note -> notes.
"""
from __future__ import annotations

import html
import json
import re
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any

import httpx

from src.core.exceptions import ExternalServiceError, ValidationError
from src.core.logging import setup_logging

logger = setup_logging()

NEVER_EXPIRES = "2999-12-31"
FETCH_TIMEOUT = httpx.Timeout(20.0, connect=5.0)
MAX_RESPONSE_BYTES = 20 * 1024 * 1024  # per endpoint

# bundle key -> Grocy endpoint; (required?)
GROCY_ENDPOINTS: dict[str, tuple[str, bool]] = {
    "products": ("/api/objects/products", True),
    "stock": ("/api/objects/stock", True),
    "locations": ("/api/objects/locations", True),
    "quantity_units": ("/api/objects/quantity_units", True),
    "product_groups": ("/api/objects/product_groups", False),
    "product_barcodes": ("/api/objects/product_barcodes", False),
}


def looks_like_grocy_bundle(doc: Any) -> bool:
    return isinstance(doc, dict) and "products" in doc and (
        "stock" in doc or "stock_entries" in doc
    )


def _by_id(objects: Any) -> dict[str, dict[str, Any]]:
    """Index Grocy objects by stringified id (Grocy returns ids as int or str)."""
    if not isinstance(objects, list):
        return {}
    return {str(o["id"]): o for o in objects if isinstance(o, dict) and "id" in o}


def _strip_html(text: str | None) -> str | None:
    """Grocy descriptions are WYSIWYG HTML; keep plain text only."""
    if not text:
        return None
    plain = html.unescape(re.sub(r"<[^>]+>", " ", text))
    plain = re.sub(r"\s+", " ", plain).strip()
    return plain or None


def _amount(value: Any) -> Decimal | None:
    try:
        amount = Decimal(str(value)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    except (InvalidOperation, ValueError):
        return None
    return amount if amount > 0 else None


def _date(value: Any) -> str | None:
    if not value or not isinstance(value, str):
        return None
    value = value[:10]
    return None if value == NEVER_EXPIRES else value


def _entries(n: int) -> str:
    return f"{n} stock entry" if n == 1 else f"{n} stock entries"


def grocy_bundle_to_rows(bundle: Any) -> tuple[list[dict[str, Any]], list[str]]:
    """Map a Grocy bundle onto raw Pantrie import rows (+ file-level warnings)."""
    if not looks_like_grocy_bundle(bundle):
        raise ValidationError(
            message="Not a Grocy export: expected 'products' and 'stock' lists",
        )
    products = _by_id(bundle.get("products"))
    locations = _by_id(bundle.get("locations"))
    units = _by_id(bundle.get("quantity_units"))
    groups = _by_id(bundle.get("product_groups"))
    stock = bundle.get("stock", bundle.get("stock_entries"))
    if not isinstance(stock, list):
        raise ValidationError(message="Grocy 'stock' must be a list")

    barcodes: dict[str, str] = {}
    for entry in bundle.get("product_barcodes") or []:
        if isinstance(entry, dict) and entry.get("barcode"):
            barcodes.setdefault(str(entry.get("product_id")), str(entry["barcode"]))

    warnings: list[str] = []
    missing_products = 0
    empty_entries = 0
    grouped: dict[tuple[str, str | None, str | None, str | None], dict[str, Any]] = {}

    for entry in stock:
        if not isinstance(entry, dict):
            continue
        product_id = str(entry.get("product_id", ""))
        product = products.get(product_id) or entry.get("product")
        if not isinstance(product, dict) or not product.get("name"):
            missing_products += 1
            continue
        amount = _amount(entry.get("amount"))
        if amount is None:
            empty_entries += 1
            continue

        location_id = entry.get("location_id") or product.get("location_id")
        location = locations.get(str(location_id), {}).get("name") if location_id else None
        unit_obj = units.get(str(product.get("qu_id_stock")))
        unit = unit_obj.get("name") if unit_obj else None
        expiration = _date(entry.get("best_before_date"))
        key = (product_id, location, expiration, unit)

        row = grouped.get(key)
        if row is None:
            group = groups.get(str(product.get("product_group_id")))
            # Grocy < 3 kept barcodes comma-separated on the product itself.
            legacy_barcode = str(product.get("barcode") or "").split(",")[0].strip()
            row = {
                "name": str(product["name"]).strip(),
                "quantity": Decimal("0"),
                "unit": unit,
                "location": location,
                "category": group.get("name") if group else None,
                "expiration_date": expiration,
                "purchase_date": _date(entry.get("purchased_date")),
                "barcode": barcodes.get(product_id) or legacy_barcode or None,
                "description": _strip_html(product.get("description")),
                "notes": None,
            }
            grouped[key] = row
        row["quantity"] += amount
        purchased = _date(entry.get("purchased_date"))
        if purchased and (row["purchase_date"] is None or purchased < row["purchase_date"]):
            row["purchase_date"] = purchased
        note = str(entry.get("note") or "").strip()
        if note:
            row["notes"] = f"{row['notes']}; {note}" if row["notes"] else note

    if missing_products:
        warnings.append(f"Skipped {_entries(missing_products)} with an unknown product")
    if empty_entries:
        warnings.append(f"Skipped {_entries(empty_entries)} with no amount in stock")

    rows = [
        {k: (str(v) if isinstance(v, Decimal) else v) for k, v in r.items() if v is not None}
        for r in grouped.values()
    ]
    return rows, warnings


def normalize_base_url(base_url: str) -> str:
    """Accept ``https://grocy.example``, ``…/`` or ``…/api`` alike."""
    url = base_url.strip().rstrip("/")
    return url.removesuffix("/api")


async def fetch_grocy_bundle(
    base_url: str, api_key: str, client: httpx.AsyncClient | None = None
) -> dict[str, Any]:
    """Fetch a Grocy bundle live from a Grocy instance's REST API."""
    root = normalize_base_url(base_url)
    owns_client = client is None
    http = client or httpx.AsyncClient(timeout=FETCH_TIMEOUT, follow_redirects=False)
    bundle: dict[str, Any] = {}
    try:
        for key, (path, required) in GROCY_ENDPOINTS.items():
            try:
                bundle[key] = await _get_json(http, root + path, api_key)
            except ExternalServiceError:
                if required:
                    raise
                bundle[key] = []  # older Grocy without this entity
    finally:
        if owns_client:
            await http.aclose()
    logger.info(
        "Fetched Grocy bundle",
        base_url=root,
        products=len(bundle.get("products") or []),
        stock=len(bundle.get("stock") or []),
    )
    return bundle


async def _get_json(http: httpx.AsyncClient, url: str, api_key: str) -> Any:
    headers = {"GROCY-API-KEY": api_key, "Accept": "application/json"}
    try:
        async with http.stream("GET", url, headers=headers) as resp:
            if resp.status_code in (401, 403):
                raise ValidationError(message="Grocy rejected the API key")
            if resp.status_code != 200:
                raise ExternalServiceError(
                    message=f"Grocy returned HTTP {resp.status_code} for {url}"
                )
            chunks: list[bytes] = []
            size = 0
            async for chunk in resp.aiter_bytes():
                size += len(chunk)
                if size > MAX_RESPONSE_BYTES:
                    raise ExternalServiceError(message=f"Grocy response too large: {url}")
                chunks.append(chunk)
    except httpx.HTTPError as e:
        raise ExternalServiceError(message=f"Could not reach Grocy at {url}: {e}") from e
    try:
        return json.loads(b"".join(chunks))
    except ValueError as e:
        raise ExternalServiceError(message=f"Grocy returned invalid JSON for {url}") from e
