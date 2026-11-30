"""Pure parsing/serialization tests for inventory import/export (no DB)."""
import json
from datetime import date, datetime, timezone
from decimal import Decimal

import pytest
from pydantic import ValidationError as PydanticValidationError

from src.config import get_settings
from src.core.exceptions import ValidationError
from src.schemas.inventory_transfer import (
    ExportHousehold,
    ImportFormat,
    InventoryExportDocument,
    TransferItem,
)
from src.services.inventory_transfer_service import (
    CSV_COLUMNS,
    InventoryTransferService,
    PayloadTooLargeError,
    detect_format,
    parse_csv,
    parse_json,
)


def _doc(*items: TransferItem) -> InventoryExportDocument:
    return InventoryExportDocument(
        exported_at=datetime(2026, 1, 2, tzinfo=timezone.utc),
        household=ExportHousehold(id=1, name="Home"),
        locations=[],
        items=list(items),
    )


def test_csv_export_has_header_and_escapes_formulas():
    doc = _doc(
        TransferItem(name="=HYPERLINK(\"x\")", quantity=Decimal("2.50"), notes="@cmd"),
        TransferItem(name="Rice", unit="kg", expiration_date=date(2026, 3, 1)),
    )
    text = InventoryTransferService.to_csv(doc)
    lines = text.splitlines()
    assert lines[0] == ",".join(CSV_COLUMNS)
    assert lines[1].startswith("\"'=HYPERLINK(\"\"x\"\")\",2.50,")
    assert "'@cmd" in lines[1]
    assert lines[2].startswith("Rice,1,kg,,,2026-03-01,")


def test_csv_round_trip_restores_escaped_values():
    doc = _doc(TransferItem(name="-minus", notes="+plus", quantity=Decimal("3")))
    rows, warnings = parse_csv(InventoryTransferService.to_csv(doc).encode(), 10)
    assert warnings == []
    assert rows == [{"name": "-minus", "quantity": "3", "notes": "+plus"}]


def test_csv_aliases_bom_blank_cells_and_unknown_columns():
    content = (
        "﻿Product,Qty,Best Before,UPC,Storage,Colour\n"
        "Milk,2,2026-05-01,0123,Fridge,white\n"
        ",,,,,\n"
        "Eggs,,,,,\n"
        "\n"
    ).encode()
    rows, warnings = parse_csv(content, 10)
    assert rows == [
        {
            "name": "Milk",
            "quantity": "2",
            "expiration_date": "2026-05-01",
            "barcode": "0123",
            "location": "Fridge",
        },
        {"__blank__": True},
        {"name": "Eggs"},
    ]
    assert warnings == ["Ignored unknown column(s): Colour"]


def test_csv_requires_name_column():
    with pytest.raises(ValidationError, match="name"):
        parse_csv(b"qty,unit\n1,kg\n", 10)


def test_csv_row_limit():
    content = ("name\n" + "x\n" * 4).encode()
    with pytest.raises(ValidationError, match="maximum of 3 rows"):
        parse_csv(content, 3)


def test_non_utf8_is_rejected():
    with pytest.raises(ValidationError, match="UTF-8"):
        parse_csv("name\ncafé\n".encode("latin-1"), 10)


def test_json_round_trip_document():
    doc = _doc(
        TransferItem(name="Beans", quantity=Decimal("1.25"), nutritional_info='{"kcal": 1}')
    )
    rows, locations, warnings = parse_json(InventoryTransferService.to_json(doc).encode(), 10)
    assert locations == [] and warnings == []
    assert rows == [{"name": "Beans", "quantity": "1.25", "nutritional_info": '{"kcal": 1}'}]
    payload = json.loads(InventoryTransferService.to_json(doc))
    assert payload["format"] == "pantrie-inventory" and payload["version"] == 1


def test_json_accepts_bare_list_and_flags_non_objects():
    rows, _, _ = parse_json(b'[{"name": "a", "unit": null}, 5]', 10)
    assert rows == [{"name": "a"}, {"__invalid__": 5}]


@pytest.mark.parametrize(
    "payload, message",
    [
        (b"{not json", "Invalid JSON"),
        (b'{"format": "grocy-thing", "items": []}', "Unsupported JSON format"),
        (b'{"format": "pantrie-inventory", "version": 99, "items": []}', "version 99"),
        (b'{"format": "pantrie-inventory", "version": 1}', "no 'items'"),
        (b'"hello"', "export document"),
    ],
)
def test_json_file_level_errors(payload: bytes, message: str):
    with pytest.raises(ValidationError, match=message):
        parse_json(payload, 10)


def test_json_row_limit():
    with pytest.raises(ValidationError, match="maximum"):
        parse_json(json.dumps([{"name": "x"}] * 3).encode(), 2)


def test_detect_format():
    assert detect_format("inv.csv", b"{") is ImportFormat.CSV
    assert detect_format("inv.json", b"name") is ImportFormat.JSON
    assert detect_format(None, b"\xef\xbb\xbf  {\"items\": []}") is ImportFormat.JSON
    assert detect_format("upload", b"name,qty\n") is ImportFormat.CSV


def test_parse_upload_enforces_size_and_emptiness():
    settings = get_settings().model_copy(update={"IMPORT_MAX_UPLOAD_BYTES": 10})
    service = InventoryTransferService(db=None, settings=settings)  # type: ignore[arg-type]
    with pytest.raises(PayloadTooLargeError) as exc:
        service.parse_upload(b"x" * 11, "a.csv", None)
    assert exc.value.status_code == 413
    with pytest.raises(ValidationError, match="empty"):
        service.parse_upload(b"  \n", "a.csv", None)


def test_transfer_item_validation():
    item = TransferItem.model_validate({"name": "  Rice ", "quantity": "", "unit": " "})
    assert item.name == "Rice" and item.quantity == Decimal("1") and item.unit is None
    with pytest.raises(PydanticValidationError):
        TransferItem.model_validate({"name": "x", "quantity": "1.234"})
    with pytest.raises(PydanticValidationError):
        TransferItem.model_validate({"name": "x", "quantity": "0"})
