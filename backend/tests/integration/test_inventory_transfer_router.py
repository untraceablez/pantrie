"""HTTP-layer tests for inventory import/export (epic #3)."""
import csv
import io
import json
from datetime import date
from decimal import Decimal
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import select

from src.core.security import create_access_token
from src.models.category import Category
from src.models.household_membership import HouseholdMembership, MemberRole
from src.models.inventory_item import InventoryItem
from src.models.location import Location
from src.models.user import User

API = "/api/v1/inventory/households"


def _bearer(user_id: int) -> dict[str, str]:
    return {"Authorization": f"Bearer {create_access_token({'sub': str(user_id)})}"}


async def _member(db, household_id: int, role: MemberRole | None, name: str) -> dict[str, str]:
    user = User(email=f"{name}@example.com", username=name, hashed_password="x", is_active=True)
    db.add(user)
    await db.flush()
    if role is not None:
        db.add(HouseholdMembership(user_id=user.id, household_id=household_id, role=role))
    await db.commit()
    return _bearer(user.id)


@pytest.fixture
async def seeded(db_session, admin_household: dict[str, Any]) -> dict[str, Any]:
    """Household with a Fridge location, a Dairy category and two items."""
    hid = admin_household["household"].id
    uid = admin_household["user"].id
    dairy = Category(name="Dairy")
    fridge = Location(household_id=hid, name="Fridge", description="cold", icon="🧊")
    db_session.add_all([dairy, fridge])
    await db_session.flush()
    milk = InventoryItem(
        household_id=hid, added_by_user_id=uid, name="Milk", quantity=Decimal("2"),
        unit="L", category_id=dairy.id, location_id=fridge.id, barcode="0001",
        expiration_date=date(2026, 12, 1), notes="=SUM(A1)",
    )
    rice = InventoryItem(
        household_id=hid, added_by_user_id=uid, name="Rice", quantity=Decimal("1.50"),
        unit="kg", nutritional_info='{"kcal": 130}',
    )
    db_session.add_all([milk, rice])
    await db_session.commit()
    return {**admin_household, "hid": hid, "uid": uid, "milk_id": milk.id, "rice_id": rice.id,
            "dairy_id": dairy.id}


async def _items(db, hid: int) -> list[InventoryItem]:
    db.expire_all()
    result = await db.execute(
        select(InventoryItem).where(InventoryItem.household_id == hid).order_by(InventoryItem.id)
    )
    return list(result.scalars().all())


async def _import(
    client: AsyncClient, hid: int, headers: dict[str, str], content: bytes | str,
    filename: str = "inv.csv", **params: Any,
):
    if isinstance(content, str):
        content = content.encode()
    query = {k: str(v).lower() if isinstance(v, bool) else v for k, v in params.items()}
    return await client.post(
        f"{API}/{hid}/import", params=query, headers=headers,
        files={"file": (filename, content, "application/octet-stream")},
    )


# --------------------------------------------------------------------- export


@pytest.mark.asyncio
async def test_export_json_is_versioned_and_complete(async_client: AsyncClient, seeded):
    resp = await async_client.get(
        f"{API}/{seeded['hid']}/export", params={"format": "json"},
        headers=seeded["auth_headers"],
    )
    assert resp.status_code == 200, resp.text
    assert resp.headers["content-type"].startswith("application/json")
    assert 'filename="pantrie-inventory-test-household-' in resp.headers["content-disposition"]
    doc = resp.json()
    assert doc["format"] == "pantrie-inventory" and doc["version"] == 1
    assert doc["household"]["name"] == "Test Household"
    assert doc["locations"] == [{"name": "Fridge", "description": "cold", "icon": "🧊"}]
    milk, rice = doc["items"]
    assert milk["name"] == "Milk" and milk["category"] == "Dairy"
    assert milk["location"] == "Fridge" and milk["barcode"] == "0001"
    assert milk["expiration_date"] == "2026-12-01" and milk["notes"] == "=SUM(A1)"
    assert rice["quantity"] == "1.50" and rice["nutritional_info"] == '{"kcal": 130}'


@pytest.mark.asyncio
async def test_export_csv(async_client: AsyncClient, seeded):
    resp = await async_client.get(
        f"{API}/{seeded['hid']}/export", params={"format": "csv"},
        headers=seeded["auth_headers"],
    )
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/csv")
    rows = list(csv.DictReader(io.StringIO(resp.text)))
    assert [r["name"] for r in rows] == ["Milk", "Rice"]
    assert rows[0]["notes"] == "'=SUM(A1)"  # formula-escaped
    assert rows[0]["location"] == "Fridge" and rows[1]["quantity"] == "1.50"


@pytest.mark.asyncio
async def test_export_allowed_for_viewer_denied_for_stranger(
    async_client: AsyncClient, db_session, seeded
):
    viewer = await _member(db_session, seeded["hid"], MemberRole.VIEWER, "viewer")
    stranger = await _member(db_session, seeded["hid"], None, "stranger")
    url = f"{API}/{seeded['hid']}/export"
    assert (await async_client.get(url, headers=viewer)).status_code == 200
    assert (await async_client.get(url, headers=stranger)).status_code == 403
    assert (await async_client.get(url)).status_code == 401
    resp = await async_client.get(url, params={"format": "xml"}, headers=viewer)
    assert resp.status_code == 422


# --------------------------------------------------------------------- import


@pytest.mark.asyncio
async def test_import_permissions(async_client: AsyncClient, db_session, seeded, editor_headers):
    viewer = await _member(db_session, seeded["hid"], MemberRole.VIEWER, "viewer")
    stranger = await _member(db_session, seeded["hid"], None, "stranger")
    for headers in (viewer, stranger):
        # Even an unparseable file must be rejected on role first.
        resp = await _import(async_client, seeded["hid"], headers, "garbage")
        assert resp.status_code == 403
    resp = await _import(async_client, seeded["hid"], editor_headers, "name\nTea\n")
    assert resp.status_code == 200, resp.text


@pytest.mark.asyncio
async def test_dry_run_previews_without_writing(async_client: AsyncClient, db_session, seeded):
    content = (
        "name,quantity,unit,category,location,expiration_date,barcode\n"
        "Milk,3,L,dairy,fridge,2026-12-01,0001\n"   # matches by barcode+location+date
        "Cheese,1,,Dairy,Cellar,,\n"                # new item, new location
        "Bread,abc,,Bakery,,,\n"                    # bad quantity
        ",2,,,,,\n"                                  # missing name
        "Jam,1,,Spreads,,2026-13-01,\n"             # bad date
        "Soup,1,,Mystery,,,\n"                      # unknown category -> warning
    )
    resp = await _import(async_client, seeded["hid"], seeded["auth_headers"], content)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["committed"] is False and body["format"] == "csv"
    assert body["summary"] == {"total": 6, "create": 2, "update": 0, "skip": 1, "error": 3}
    rows = body["rows"]
    assert rows[0]["action"] == "skip" and rows[0]["matched_item_id"] == seeded["milk_id"]
    assert rows[1]["action"] == "create"
    assert rows[2]["action"] == "error" and rows[2]["errors"][0].startswith("quantity")
    assert rows[3]["action"] == "error" and rows[3]["errors"][0].startswith("name")
    assert rows[4]["action"] == "error" and "expiration_date" in rows[4]["errors"][0]
    assert rows[5]["action"] == "create" and "Unknown category 'Mystery'" in rows[5]["warnings"][0]
    assert body["locations_to_create"] == ["Cellar"]
    assert body["unknown_categories"] == ["Mystery"]
    assert len(await _items(db_session, seeded["hid"])) == 2  # nothing written


@pytest.mark.asyncio
async def test_commit_creates_items_and_locations(async_client: AsyncClient, db_session, seeded):
    content = (
        "name,quantity,unit,category,location,expiration_date\n"
        "Cheese,1.5,kg,dairy,Cellar,2027-01-02\n"
        "Bad,-1,,,,\n"
        "Wine,6,,,cellar,\n"
    )
    resp = await _import(
        async_client, seeded["hid"], seeded["auth_headers"], content, dry_run=False
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["committed"] is True
    assert body["summary"]["create"] == 2 and body["summary"]["error"] == 1

    items = await _items(db_session, seeded["hid"])
    assert [i.name for i in items] == ["Milk", "Rice", "Cheese", "Wine"]
    cheese, wine = items[2], items[3]
    cellar = (
        await db_session.execute(select(Location).where(Location.name == "Cellar"))
    ).scalar_one()
    assert cheese.location_id == wine.location_id == cellar.id
    assert cheese.category_id == seeded["dairy_id"]
    assert cheese.quantity == Decimal("1.50") and cheese.expiration_date == date(2027, 1, 2)
    assert cheese.added_by_user_id == seeded["uid"]


@pytest.mark.asyncio
async def test_reimporting_own_export_is_a_no_op(async_client: AsyncClient, db_session, seeded):
    for fmt in ("json", "csv"):
        export = await async_client.get(
            f"{API}/{seeded['hid']}/export", params={"format": fmt},
            headers=seeded["auth_headers"],
        )
        resp = await _import(
            async_client, seeded["hid"], seeded["auth_headers"], export.content,
            filename=f"x.{fmt}", dry_run=False,
        )
        assert resp.status_code == 200, resp.text
        assert resp.json()["summary"] == {
            "total": 2, "create": 0, "update": 0, "skip": 2, "error": 0
        }
    assert len(await _items(db_session, seeded["hid"])) == 2


@pytest.mark.asyncio
async def test_json_round_trip_into_another_household(
    async_client: AsyncClient, db_session, seeded
):
    export = await async_client.get(
        f"{API}/{seeded['hid']}/export", params={"format": "json"},
        headers=seeded["auth_headers"],
    )
    created = await async_client.post(
        "/api/v1/households", json={"name": "Cabin"}, headers=seeded["auth_headers"]
    )
    assert created.status_code == 201, created.text
    other = created.json()["id"]

    resp = await _import(
        async_client, other, seeded["auth_headers"], export.content,
        filename="backup.json", dry_run=False,
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["locations_to_create"] == ["Fridge"]

    again = await async_client.get(
        f"{API}/{other}/export", params={"format": "json"}, headers=seeded["auth_headers"]
    )
    def normalized(doc: dict) -> list[dict]:
        # The in-session seed holds Decimal("2"); the DB returns "2.00".
        return [{**i, "quantity": Decimal(i["quantity"])} for i in doc["items"]]

    original, copy = export.json(), again.json()
    assert normalized(copy) == normalized(original)
    assert copy["locations"] == original["locations"]  # description/icon carried over


@pytest.mark.asyncio
async def test_duplicate_strategies(async_client: AsyncClient, db_session, seeded):
    hid, headers = seeded["hid"], seeded["auth_headers"]
    # Name match (no barcode), same (unset) location and date -> Rice.
    content = "name,quantity,notes\nrice,4,restocked\nRICE,1,\n"

    preview = (await _import(async_client, hid, headers, content, on_duplicate="update")).json()
    assert [r["action"] for r in preview["rows"]] == ["update", "create"]
    assert preview["rows"][0]["matched_item_id"] == seeded["rice_id"]

    resp = await _import(
        async_client, hid, headers, content, on_duplicate="update", dry_run=False
    )
    assert resp.status_code == 200, resp.text
    items = await _items(db_session, hid)
    rice = next(i for i in items if i.id == seeded["rice_id"])
    assert rice.quantity == Decimal("4") and rice.notes == "restocked"
    assert rice.name == "Rice"  # a case-only difference is the match, not a rename
    assert rice.unit == "kg"  # blank/absent cells never erase data
    assert rice.nutritional_info == '{"kcal": 130}'
    assert len(items) == 3  # second RICE row had nothing left to match -> created

    # Re-running the same update is reported as up-to-date, not as an update.
    again = (await _import(async_client, hid, headers, content, on_duplicate="update")).json()
    assert [r["action"] for r in again["rows"]] == ["skip", "skip"]

    forced = (await _import(async_client, hid, headers, content, on_duplicate="create")).json()
    assert [r["action"] for r in forced["rows"]] == ["create", "create"]


@pytest.mark.asyncio
async def test_different_location_or_date_is_not_a_duplicate(
    async_client: AsyncClient, seeded
):
    content = (
        "name,barcode,location,expiration_date\n"
        "Milk,0001,Fridge,2026-12-01\n"
        "Milk,0001,Freezer,2026-12-01\n"
        "Milk,0001,Fridge,2026-12-09\n"
    )
    body = (await _import(async_client, seeded["hid"], seeded["auth_headers"], content)).json()
    assert [r["action"] for r in body["rows"]] == ["skip", "create", "create"]


@pytest.mark.asyncio
async def test_file_level_errors(async_client: AsyncClient, seeded, monkeypatch):
    hid, headers = seeded["hid"], seeded["auth_headers"]
    resp = await _import(async_client, hid, headers, "unit\nkg\n")
    assert resp.status_code == 422 and "name" in resp.json()["error"]
    resp = await _import(async_client, hid, headers, "name\n")
    assert resp.status_code == 422 and "no items" in resp.json()["error"]
    resp = await _import(async_client, hid, headers, b"{oops", filename="a.json")
    assert resp.status_code == 422 and "Invalid JSON" in resp.json()["error"]

    from src.config import get_settings

    monkeypatch.setattr(get_settings(), "IMPORT_MAX_UPLOAD_BYTES", 20)
    resp = await _import(async_client, hid, headers, "name\n" + "x\n" * 20)
    assert resp.status_code == 413
    monkeypatch.setattr(get_settings(), "IMPORT_MAX_UPLOAD_BYTES", 10_000)
    monkeypatch.setattr(get_settings(), "IMPORT_MAX_ROWS", 3)
    resp = await _import(async_client, hid, headers, json.dumps([{"name": "x"}] * 4), "a.json")
    assert resp.status_code == 422 and "maximum of 3" in resp.json()["error"]
