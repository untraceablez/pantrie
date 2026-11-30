"""Inventory import/export endpoints (epic #3).

* ``GET  /inventory/households/{id}/export?format=csv|json`` – viewer+
* ``POST /inventory/households/{id}/import`` (multipart ``file``) – editor+;
  ``dry_run=true`` (default) returns a preview, ``dry_run=false`` commits.
* ``POST /inventory/households/{id}/import/grocy`` (JSON body) – admin; same
  preview/commit flow, but the data is fetched live from a Grocy instance.
"""
import re
from datetime import date
from typing import Annotated, Literal

from fastapi import APIRouter, File, Query, UploadFile
from fastapi.responses import Response

from src.core.deps import CurrentUserId, DbSession
from src.models.household_membership import MemberRole
from src.schemas.inventory_transfer import (
    DuplicateStrategy,
    GrocyFetchRequest,
    ImportFormat,
    ImportResult,
)
from src.services.grocy_import import fetch_grocy_bundle, grocy_bundle_to_rows
from src.services.inventory_transfer_service import InventoryTransferService, check_row_limit

router = APIRouter(prefix="/inventory", tags=["Inventory import/export"])


def _filename(household_name: str, extension: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", household_name.lower()).strip("-") or "household"
    return f"pantrie-inventory-{slug}-{date.today().isoformat()}.{extension}"


@router.get("/households/{household_id}/export")
async def export_inventory(
    household_id: int,
    user_id: CurrentUserId,
    db: DbSession,
    format: Annotated[
        Literal["csv", "json"], Query(description="csv (spreadsheet) or json (full fidelity)")
    ] = "json",
) -> Response:
    """Download the household's whole inventory as CSV or versioned JSON."""
    service = InventoryTransferService(db)
    doc = await service.build_export(household_id, user_id)
    if format == "csv":
        body, media_type = service.to_csv(doc), "text/csv; charset=utf-8"
    else:
        body, media_type = service.to_json(doc), "application/json"
    return Response(
        content=body,
        media_type=media_type,
        headers={
            "Content-Disposition": f'attachment; filename="{_filename(doc.household.name, format)}"'
        },
    )


@router.post("/households/{household_id}/import", response_model=ImportResult)
async def import_inventory(
    household_id: int,
    user_id: CurrentUserId,
    db: DbSession,
    file: Annotated[UploadFile, File(description="CSV or Pantrie JSON export")],
    format: Annotated[
        ImportFormat | None, Query(description="Override format detection")
    ] = None,
    dry_run: Annotated[
        bool, Query(description="Preview only (default). Set false to commit.")
    ] = True,
    on_duplicate: Annotated[
        DuplicateStrategy, Query(description="What to do with rows matching an existing item")
    ] = DuplicateStrategy.SKIP,
) -> ImportResult:
    """Validate and preview, or commit, an inventory import."""
    service = InventoryTransferService(db)
    # Authorize before touching the upload so viewers get 403, not parse errors.
    await service.household_service._check_user_role(household_id, user_id, MemberRole.EDITOR)
    # Read one byte past the limit so oversize files are rejected without
    # buffering more than necessary.
    content = await file.read(service.settings.IMPORT_MAX_UPLOAD_BYTES + 1)
    fmt, rows, locations, warnings = service.parse_upload(content, file.filename, format)
    return await service.import_rows(
        household_id,
        user_id,
        rows,
        fmt=fmt,
        on_duplicate=on_duplicate,
        dry_run=dry_run,
        location_meta=locations,
        warnings=warnings,
    )


@router.post("/households/{household_id}/import/grocy", response_model=ImportResult)
async def import_from_grocy(
    household_id: int,
    request: GrocyFetchRequest,
    user_id: CurrentUserId,
    db: DbSession,
) -> ImportResult:
    """Preview or commit an import fetched live from a Grocy instance.

    Household admin only: the server makes outbound requests to a
    caller-supplied URL (same trust level as configuring the Mealie
    connection). The API key is used for this request only and never stored.
    """
    service = InventoryTransferService(db)
    await service.household_service._check_user_role(household_id, user_id, MemberRole.ADMIN)
    bundle = await fetch_grocy_bundle(str(request.base_url), request.api_key)
    rows, warnings = grocy_bundle_to_rows(bundle)
    check_row_limit(rows, service.settings.IMPORT_MAX_ROWS)
    return await service.import_rows(
        household_id,
        user_id,
        rows,
        fmt=ImportFormat.GROCY,
        on_duplicate=request.on_duplicate,
        dry_run=request.dry_run,
        warnings=warnings,
    )
