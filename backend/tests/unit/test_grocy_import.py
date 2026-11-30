"""Tests for the Grocy -> Pantrie import mapping and live fetch."""
import json
from typing import Any

import httpx
import pytest

from src.core.exceptions import ExternalServiceError, ValidationError
from src.schemas.inventory_transfer import ImportFormat
from src.services.grocy_import import (
    fetch_grocy_bundle,
    grocy_bundle_to_rows,
    looks_like_grocy_bundle,
    normalize_base_url,
)
from src.services.inventory_transfer_service import detect_format


def grocy_bundle() -> dict[str, Any]:
    """A small bundle shaped like real Grocy 4.x API responses."""
    return {
        "products": [
            {"id": 1, "name": "Milk", "description": "<p>Whole &amp; fresh</p>",
             "location_id": 2, "qu_id_stock": 10, "product_group_id": 5},
            {"id": 2, "name": "Rice", "description": None, "location_id": 1,
             "qu_id_stock": 11, "product_group_id": None, "barcode": "111,222"},
            {"id": 3, "name": "Salt", "location_id": 1, "qu_id_stock": 10},
        ],
        "stock": [
            # Two Milk entries, same location/date -> merged into one row.
            {"id": 1, "product_id": 1, "amount": "1", "best_before_date": "2026-12-05",
             "purchased_date": "2026-11-20", "location_id": 2, "note": "opened"},
            {"id": 2, "product_id": 1, "amount": 2.333, "best_before_date": "2026-12-05",
             "purchased_date": "2026-11-18", "location_id": 2, "note": None},
            # Same product in another location -> separate row.
            {"id": 3, "product_id": 1, "amount": 1, "best_before_date": "2026-12-05",
             "purchased_date": None, "location_id": 1},
            {"id": 4, "product_id": 2, "amount": 0.5, "best_before_date": "2999-12-31",
             "purchased_date": "2026-01-01", "location_id": 1},
            {"id": 5, "product_id": 3, "amount": 0, "best_before_date": None},
            {"id": 6, "product_id": 99, "amount": 1},
        ],
        "locations": [{"id": 1, "name": "Pantry"}, {"id": 2, "name": "Fridge"}],
        "quantity_units": [
            {"id": 10, "name": "Piece", "name_plural": "Pieces"},
            {"id": 11, "name": "kg"},
        ],
        "product_groups": [{"id": 5, "name": "Dairy"}],
        "product_barcodes": [{"id": 1, "product_id": 1, "barcode": "4001"}],
    }


def test_maps_and_aggregates_stock_entries():
    rows, warnings = grocy_bundle_to_rows(grocy_bundle())
    assert rows == [
        {
            "name": "Milk", "quantity": "3.33", "unit": "Piece", "location": "Fridge",
            "category": "Dairy", "expiration_date": "2026-12-05",
            "purchase_date": "2026-11-18", "barcode": "4001",
            "description": "Whole & fresh", "notes": "opened",
        },
        {
            "name": "Milk", "quantity": "1.00", "unit": "Piece", "location": "Pantry",
            "category": "Dairy", "expiration_date": "2026-12-05", "barcode": "4001",
            "description": "Whole & fresh",
        },
        {
            "name": "Rice", "quantity": "0.50", "unit": "kg", "location": "Pantry",
            "purchase_date": "2026-01-01", "barcode": "111",
        },
    ]
    assert warnings == [
        "Skipped 1 stock entry with an unknown product",
        "Skipped 1 stock entry with no amount in stock",
    ]


def test_entry_without_location_falls_back_to_product_default():
    bundle = grocy_bundle()
    bundle["stock"] = [bundle["stock"][0], {**bundle["stock"][2], "location_id": None}]
    rows, _ = grocy_bundle_to_rows(bundle)
    # No location_id -> product default (Fridge) -> merges with the Fridge entry.
    assert len(rows) == 1 and rows[0]["quantity"] == "2.00"


def test_accepts_api_stock_summary_shape():
    bundle = {
        "products": [],
        "stock_entries": [
            {"product_id": "7", "amount": "4", "best_before_date": "2027-02-01",
             "product": {"id": "7", "name": "Beans", "location_id": "1", "qu_id_stock": "1"}},
        ],
        "locations": [{"id": "1", "name": "Pantry"}],
        "quantity_units": [{"id": "1", "name": "Can"}],
    }
    rows, warnings = grocy_bundle_to_rows(bundle)
    assert rows == [{
        "name": "Beans", "quantity": "4.00", "unit": "Can", "location": "Pantry",
        "expiration_date": "2027-02-01",
    }]
    assert warnings == []


def test_rejects_non_grocy_payloads():
    assert not looks_like_grocy_bundle({"items": []})
    with pytest.raises(ValidationError):
        grocy_bundle_to_rows({"items": []})
    with pytest.raises(ValidationError, match="must be a list"):
        grocy_bundle_to_rows({"products": [], "stock": {}})


def test_format_detection_recognises_grocy_bundle():
    content = json.dumps(grocy_bundle()).encode()
    assert detect_format("grocy.json", content) is ImportFormat.GROCY
    assert detect_format(None, content) is ImportFormat.GROCY
    assert detect_format("x.json", b"{broken") is ImportFormat.JSON


@pytest.mark.parametrize(
    "raw",
    ["https://g.example", "https://g.example/", "https://g.example/api", " https://g.example/api/ "],
)
def test_normalize_base_url(raw: str):
    assert normalize_base_url(raw) == "https://g.example"


def _transport(responses: dict[str, httpx.Response], seen: list[httpx.Request]):
    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return responses.get(request.url.path, httpx.Response(404))
    return httpx.MockTransport(handler)


@pytest.mark.asyncio
async def test_fetch_bundle_sends_api_key_and_tolerates_optional_endpoints():
    data = grocy_bundle()
    responses = {
        f"/grocy/api/objects/{key}": httpx.Response(200, json=data[key])
        for key in ("products", "stock", "locations", "quantity_units", "product_groups")
    }  # product_barcodes missing (older Grocy) -> 404 -> []
    seen: list[httpx.Request] = []
    async with httpx.AsyncClient(transport=_transport(responses, seen)) as client:
        bundle = await fetch_grocy_bundle("https://g.example/grocy/api", "secret", client)
    assert bundle["products"] == data["products"] and bundle["product_barcodes"] == []
    assert {r.headers["GROCY-API-KEY"] for r in seen} == {"secret"}
    assert len(seen) == 6


@pytest.mark.asyncio
async def test_fetch_bundle_errors():
    seen: list[httpx.Request] = []
    async with httpx.AsyncClient(
        transport=_transport({"/api/objects/products": httpx.Response(401)}, seen)
    ) as client:
        with pytest.raises(ValidationError, match="API key"):
            await fetch_grocy_bundle("https://g.example", "bad", client)

    async with httpx.AsyncClient(transport=_transport({}, seen)) as client:
        with pytest.raises(ExternalServiceError, match="HTTP 404"):
            await fetch_grocy_bundle("https://g.example", "k", client)

    def boom(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    async with httpx.AsyncClient(transport=httpx.MockTransport(boom)) as client:
        with pytest.raises(ExternalServiceError, match="Could not reach Grocy"):
            await fetch_grocy_bundle("https://g.example", "k", client)

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda r: httpx.Response(200, content=b"<html>"))
    ) as client:
        with pytest.raises(ExternalServiceError, match="invalid JSON"):
            await fetch_grocy_bundle("https://g.example", "k", client)
