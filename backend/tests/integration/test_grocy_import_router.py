"""HTTP-layer tests for the Grocy import path."""
import json
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import select

from src.api.v1 import inventory_transfer as transfer_router
from src.models.category import Category
from src.models.household_membership import MemberRole
from src.models.inventory_item import InventoryItem
from tests.integration.test_inventory_transfer_router import API, _import, _member
from tests.unit.test_grocy_import import grocy_bundle


@pytest.mark.asyncio
async def test_upload_grocy_bundle_is_auto_detected_and_idempotent(
    async_client: AsyncClient, db_session, admin_household: dict[str, Any]
):
    db_session.add(Category(name="Dairy"))
    await db_session.commit()
    hid, headers = admin_household["household"].id, admin_household["auth_headers"]
    content = json.dumps(grocy_bundle()).encode()

    preview = await _import(async_client, hid, headers, content, filename="grocy.json")
    assert preview.status_code == 200, preview.text
    body = preview.json()
    assert body["format"] == "grocy" and body["committed"] is False
    assert body["summary"]["create"] == 3
    assert sorted(body["locations_to_create"]) == ["Fridge", "Pantry"]
    assert body["unknown_categories"] == []
    assert len(body["warnings"]) == 2

    commit = await _import(
        async_client, hid, headers, content, filename="grocy.json", dry_run=False
    )
    assert commit.status_code == 200 and commit.json()["summary"]["create"] == 3
    again = await _import(async_client, hid, headers, content, filename="grocy.json")
    assert again.json()["summary"]["skip"] == 3

    items = (
        await db_session.execute(select(InventoryItem).where(InventoryItem.household_id == hid))
    ).scalars().all()
    assert sorted(i.name for i in items) == ["Milk", "Milk", "Rice"]


@pytest.mark.asyncio
async def test_live_grocy_fetch_is_admin_only(
    async_client: AsyncClient, db_session, admin_household: dict[str, Any],
    editor_headers: dict[str, str], monkeypatch,
):
    hid = admin_household["household"].id
    calls: list[tuple[str, str]] = []

    async def fake_fetch(base_url: str, api_key: str) -> dict[str, Any]:
        calls.append((base_url, api_key))
        return grocy_bundle()

    monkeypatch.setattr(transfer_router, "fetch_grocy_bundle", fake_fetch)
    url = f"{API}/{hid}/import/grocy"
    payload = {"base_url": "https://grocy.example", "api_key": "k"}

    assert (await async_client.post(url, json=payload, headers=editor_headers)).status_code == 403
    viewer = await _member(db_session, hid, MemberRole.VIEWER, "viewer")
    assert (await async_client.post(url, json=payload, headers=viewer)).status_code == 403
    assert calls == []  # nothing fetched for unauthorised callers

    resp = await async_client.post(url, json=payload, headers=admin_household["auth_headers"])
    assert resp.status_code == 200, resp.text
    assert resp.json()["committed"] is False and resp.json()["summary"]["create"] == 3
    assert calls == [("https://grocy.example/", "k")]

    resp = await async_client.post(
        url, json={**payload, "dry_run": False}, headers=admin_household["auth_headers"]
    )
    assert resp.json()["committed"] is True

    bad = await async_client.post(
        url, json={"base_url": "not a url", "api_key": "k"},
        headers=admin_household["auth_headers"],
    )
    assert bad.status_code == 422
