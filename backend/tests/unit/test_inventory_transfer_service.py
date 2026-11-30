"""Service-level tests for InventoryTransferService (direct calls, no HTTP)."""
from datetime import date
from decimal import Decimal
from typing import Any

import pytest
from sqlalchemy import select

from src.core.exceptions import AuthorizationError, ValidationError
from src.models.category import Category
from src.models.household_membership import HouseholdMembership, MemberRole
from src.models.inventory_item import InventoryItem
from src.models.location import Location
from src.models.user import User
from src.schemas.inventory_transfer import (
    DuplicateStrategy,
    ImportFormat,
    RowAction,
    TransferLocation,
)
from src.services.inventory_transfer_service import InventoryTransferService


async def _seed(db: Any, admin_household: dict[str, Any]) -> tuple[int, int]:
    hid, uid = admin_household["household"].id, admin_household["user"].id
    pantry = Location(household_id=hid, name="Pantry")
    db.add_all([pantry, Category(name="Grains")])
    await db.flush()
    db.add(InventoryItem(
        household_id=hid, added_by_user_id=uid, name="Rice", quantity=Decimal("1"),
        unit="kg", location_id=pantry.id, barcode="999", expiration_date=date(2027, 1, 1),
    ))
    await db.commit()
    return hid, uid


@pytest.mark.asyncio
async def test_build_export_and_serialisers(db_session: Any, admin_household: dict[str, Any]):
    hid, uid = await _seed(db_session, admin_household)
    svc = InventoryTransferService(db_session)
    doc = await svc.build_export(hid, uid)
    assert doc.household.name == "Test Household"
    assert [loc.name for loc in doc.locations] == ["Pantry"]
    assert doc.items[0].location == "Pantry" and doc.items[0].category is None
    assert '"format": "pantrie-inventory"' in svc.to_json(doc)
    assert svc.to_csv(doc).splitlines()[1].startswith("Rice,1")


@pytest.mark.asyncio
async def test_build_export_requires_membership(db_session: Any, admin_household: dict[str, Any]):
    stranger = User(email="s@example.com", username="s", hashed_password="x", is_active=True)
    db_session.add(stranger)
    await db_session.commit()
    with pytest.raises(AuthorizationError):
        await InventoryTransferService(db_session).build_export(
            admin_household["household"].id, stranger.id
        )


@pytest.mark.asyncio
async def test_import_plan_and_commit(db_session: Any, admin_household: dict[str, Any]):
    hid, uid = await _seed(db_session, admin_household)
    svc = InventoryTransferService(db_session)
    rows = [
        {"name": "Basmati", "barcode": "999", "location": "pantry",
         "expiration_date": "2027-01-01", "quantity": "3", "category": "grains"},
        {"name": "Oats", "location": "Shelf", "category": "Cereal",
         "purchase_date": "2026-02-01", "expiration_date": "2026-01-01"},
        {"__blank__": True},
        {"__invalid__": 3},
        {"name": "x" * 300},
    ]
    meta = [TransferLocation(name="shelf", description="top", icon="📚")]

    plan = await svc.import_rows(
        hid, uid, rows, fmt=ImportFormat.JSON, on_duplicate=DuplicateStrategy.UPDATE,
        location_meta=meta,
    )
    assert [r.action for r in plan.rows] == [
        RowAction.UPDATE, RowAction.CREATE, RowAction.SKIP, RowAction.ERROR, RowAction.ERROR,
    ]
    assert plan.rows[1].warnings == [
        "Expiration date is before purchase date",
        "Unknown category 'Cereal' (left unset; categories are not created)",
    ]
    assert plan.rows[3].errors == ["Item must be a JSON object"]
    assert plan.rows[4].name == "x" * 255
    assert plan.locations_to_create == ["Shelf"] and plan.unknown_categories == ["Cereal"]
    assert plan.summary.model_dump() == {
        "total": 5, "create": 1, "update": 1, "skip": 1, "error": 2
    }

    done = await svc.import_rows(
        hid, uid, rows, fmt=ImportFormat.JSON, on_duplicate=DuplicateStrategy.UPDATE,
        dry_run=False, location_meta=meta,
    )
    assert done.committed is True
    items = (
        await db_session.execute(select(InventoryItem).order_by(InventoryItem.id))
    ).scalars().all()
    rice, oats = items
    assert rice.name == "Basmati" and rice.quantity == Decimal("3")  # barcode match renames
    grains = (await db_session.execute(select(Category))).scalar_one()
    assert rice.category_id == grains.id
    shelf = (
        await db_session.execute(select(Location).where(Location.name == "Shelf"))
    ).scalar_one()
    assert (shelf.description, shelf.icon) == ("top", "📚")
    assert oats.location_id == shelf.id and oats.category_id is None


@pytest.mark.asyncio
async def test_import_requires_editor_and_rows(db_session: Any, admin_household: dict[str, Any]):
    hid = admin_household["household"].id
    viewer = User(email="v@example.com", username="v", hashed_password="x", is_active=True)
    db_session.add(viewer)
    await db_session.flush()
    db_session.add(HouseholdMembership(user_id=viewer.id, household_id=hid, role=MemberRole.VIEWER))
    await db_session.commit()
    svc = InventoryTransferService(db_session)
    with pytest.raises(AuthorizationError):
        await svc.import_rows(hid, viewer.id, [{"name": "a"}], fmt=ImportFormat.CSV)
    with pytest.raises(ValidationError, match="no items"):
        await svc.import_rows(hid, admin_household["user"].id, [], fmt=ImportFormat.CSV)


@pytest.mark.asyncio
async def test_failed_commit_rolls_back(
    db_session: Any, admin_household: dict[str, Any], monkeypatch
):
    hid, uid = admin_household["household"].id, admin_household["user"].id
    svc = InventoryTransferService(db_session)

    async def broken_commit() -> None:
        raise RuntimeError("db down")

    monkeypatch.setattr(db_session, "commit", broken_commit)
    with pytest.raises(RuntimeError):
        await svc.import_rows(
            hid, uid, [{"name": "Tea", "location": "Cupboard"}],
            fmt=ImportFormat.CSV, dry_run=False,
        )
    monkeypatch.undo()
    assert (await db_session.execute(select(InventoryItem))).scalars().all() == []
    assert (await db_session.execute(select(Location))).scalars().all() == []
