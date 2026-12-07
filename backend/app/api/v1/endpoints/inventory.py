import uuid
from datetime import datetime, timezone
from decimal import Decimal
from typing import Optional, List
from bson import ObjectId
from fastapi import APIRouter, Depends, Query
from motor.motor_asyncio import AsyncIOMotorDatabase
from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.core.constants import (
    InspectionResult,
    InventoryStatus,
    LedgerEventType,
    PRODUCE_HANDLING_PROFILES,
    ProduceType,
    UserRole,
    WarehouseReceiptStatus,
)
from app.core.exceptions import ConflictError, ForbiddenError, ValidationError
from app.core.permissions import enforce_permission, get_current_user
from app.db.mongodb import get_database
from app.db.unit_of_work import run_in_txn
from app.schemas.validators import (
    NonNegativeTradeWeight,
    PositiveTradeWeight,
    clean_schema_str,
)
from app.services.inventory_service import (
    effective_inventory_status,
    grams_to_kilograms,
    is_date_expired,
    kilograms_to_grams,
)
from app.services.ledger_service import append_ledger_block
from app.services.warehouse_capacity import check_capacity
from app.utils.mongo import resolve_doc, to_mongo
from app.utils.serialization import to_response

router = APIRouter()


class WarehouseReceiptCreate(BaseModel):
    warehouse_id: str
    batch_id: str
    received_weight_kg: PositiveTradeWeight
    accepted_weight_kg: NonNegativeTradeWeight
    damaged_weight_kg: NonNegativeTradeWeight = 0.0
    rejected_weight_kg: NonNegativeTradeWeight = 0.0
    inspection_result: InspectionResult = InspectionResult.PASSED
    packaging_condition: str = "GOOD"
    storage_location: str = Field(...)
    cold_storage: bool = False
    model_config = ConfigDict(extra="forbid")

    @field_validator("warehouse_id", "batch_id", mode="before")
    @classmethod
    def _clean_ids(cls, v, info):
        return clean_schema_str(v, info.field_name, min_length=1, max_length=100)

    @field_validator("packaging_condition", mode="before")
    @classmethod
    def _clean_pkg(cls, v):
        return clean_schema_str(v, "packaging_condition", min_length=1, max_length=80)

    @field_validator("storage_location", mode="before")
    @classmethod
    def _clean_loc(cls, v):
        return clean_schema_str(v, "storage_location", min_length=1, max_length=120)


class WarehouseReceiptResponse(BaseModel):
    id: str
    receipt_id: str
    warehouse_id: str
    warehouse_name: Optional[str] = None
    batch_id: str
    batch_public_id: Optional[str] = None
    produce_type: Optional[ProduceType] = None
    farmer_id: str
    farmer_name: Optional[str] = None
    received_weight_kg: float
    accepted_weight_kg: float
    damaged_weight_kg: float = 0.0
    rejected_weight_kg: float = 0.0
    inspection_result: InspectionResult
    packaging_condition: Optional[str] = "GOOD"
    storage_location: Optional[str] = None
    cold_storage: bool = False
    status: WarehouseReceiptStatus
    receiving_date: Optional[datetime] = None
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None


async def _enrich_inventory_rows(db: AsyncIOMotorDatabase, rows: list[dict]) -> list[dict]:
    if not rows:
        return []
    wh_oids = [ObjectId(r["warehouse_id"]) for r in rows if ObjectId.is_valid(r.get("warehouse_id", ""))]
    b_oids = [ObjectId(r["batch_id"]) for r in rows if ObjectId.is_valid(r.get("batch_id", ""))]
    f_oids = [ObjectId(r["farmer_id"]) for r in rows if ObjectId.is_valid(r.get("farmer_id", ""))]
    wh_map = {str(w["_id"]): w for w in await db.warehouses.find({"_id": {"$in": wh_oids}}, {"name": 1, "city": 1}).to_list(None)} if wh_oids else {}
    b_map = {str(b["_id"]): b for b in await db.produce_batches.find({"_id": {"$in": b_oids}}, {"batch_id": 1, "produce_type": 1}).to_list(None)} if b_oids else {}
    f_map = {str(u["_id"]): u.get("full_name") for u in await db.users.find({"_id": {"$in": f_oids}}, {"full_name": 1}).to_list(None)} if f_oids else {}

    out = []
    for r in rows:
        wh = wh_map.get(r.get("warehouse_id"))
        batch = b_map.get(r.get("batch_id"))
        item = {
            **r,
            "warehouse_name": wh.get("name") if wh else None,
            "warehouse_city": wh.get("city") if wh else None,
            "batch_public_id": batch.get("batch_id") if batch else None,
        }
        if "produce_type" not in item or not item.get("produce_type"):
            item["produce_type"] = batch.get("produce_type") if batch else None
        if "farmer_id" in item:
            item["farmer_name"] = f_map.get(item.get("farmer_id"))
        out.append(item)
    return out


@router.post("/warehouses/{warehouse_id}/receipts", response_model=WarehouseReceiptResponse)
async def create_warehouse_receipt(
    warehouse_id: str,
    receipt_data: WarehouseReceiptCreate,
    current_user: dict = Depends(get_current_user),
    db: AsyncIOMotorDatabase = Depends(get_database),
):
    enforce_permission(current_user, "inventory:receive")

    warehouse = await resolve_doc(db.warehouses, warehouse_id, "Warehouse", business_key="name")
    canonical_wh_id = str(warehouse["_id"])
    if receipt_data.warehouse_id not in (warehouse_id, canonical_wh_id):
        raise ValidationError("Receipt warehouse does not match URL")
    if current_user["role"] == UserRole.WAREHOUSE_MANAGER and warehouse.get("manager_id") != current_user["sub"]:
        raise ForbiddenError("Not authorized for this warehouse")

    batch = await resolve_doc(db.produce_batches, receipt_data.batch_id, "Batch", business_key="batch_id")
    if batch.get("status") not in ("CREATED", "HARVESTED"):
        raise ConflictError("Batch has already been received or cannot be received")

    received_g = kilograms_to_grams(receipt_data.received_weight_kg)
    accepted_g = kilograms_to_grams(receipt_data.accepted_weight_kg)
    damaged_g = kilograms_to_grams(receipt_data.damaged_weight_kg)
    rejected_g = kilograms_to_grams(receipt_data.rejected_weight_kg)
    try:
        batch_initial_g = kilograms_to_grams(batch["initial_quantity_kg"])
    except (KeyError, ValueError) as exc:
        raise ConflictError("Batch initial weight is not representable in whole grams; reconcile before intake") from exc

    if received_g != batch_initial_g:
        raise ValidationError("Account for the entire harvest batch in this receipt")
    if received_g != accepted_g + damaged_g + rejected_g:
        raise ValidationError("Received weight must exactly equal sum of accepted, damaged, and rejected weights")
    if receipt_data.inspection_result == InspectionResult.FAILED and accepted_g > 0:
        raise ValidationError("Failed inspections cannot create accepted inventory")

    # Section 7: Expired batches cannot create positive sellable stock, but may record rejected/damaged custody.
    if is_date_expired(batch.get("estimated_shelf_life_end")) and accepted_g > 0:
        raise ValidationError("Expired produce cannot be accepted into sellable stock; record a rejected or damaged receipt instead")

    batch_requires_cold = bool(batch.get("requires_cold_storage"))
    if not batch_requires_cold:
        profile = PRODUCE_HANDLING_PROFILES.get(batch.get("produce_type"))
        if profile and profile.get("max_temp_c", 25) <= 10:
            batch_requires_cold = True
    if batch_requires_cold and not receipt_data.cold_storage and accepted_g > 0:
        raise ValidationError("This batch requires cold storage and cannot be stored at ambient temperatures")

    receipt_id = f"WR-{canonical_wh_id[:8]}-{uuid.uuid4().hex[:8].upper()}"
    now = datetime.now(timezone.utc)
    receipt_status = (
        WarehouseReceiptStatus.REJECTED.value
        if (receipt_data.inspection_result == InspectionResult.FAILED or accepted_g == 0)
        else WarehouseReceiptStatus.RECEIVED.value
    )

    receipt_doc = {
        "receipt_id": receipt_id,
        "warehouse_id": canonical_wh_id,
        "batch_id": str(batch["_id"]),
        "farmer_id": batch["farmer_id"],
        "received_weight_kg": grams_to_kilograms(received_g),
        "accepted_weight_kg": grams_to_kilograms(accepted_g),
        "damaged_weight_kg": grams_to_kilograms(damaged_g),
        "rejected_weight_kg": grams_to_kilograms(rejected_g),
        "inspection_result": receipt_data.inspection_result.value if hasattr(receipt_data.inspection_result, "value") else receipt_data.inspection_result,
        "packaging_condition": receipt_data.packaging_condition,
        "storage_location": receipt_data.storage_location,
        "cold_storage": receipt_data.cold_storage,
        "status": receipt_status,
        "receiving_date": now,
        "created_at": now,
        "updated_at": now,
    }

    async def _transaction(session):
        # BUG-02, BUG-03, BUG-04: Always lock and validate warehouse ownership, active state,
        # capacity, and cold-zone compatibility inside the transaction, even when accepted_g == 0.
        await check_capacity(
            db,
            canonical_wh_id,
            receipt_data.accepted_weight_kg,
            receipt_data.cold_storage,
            session,
            current_user=current_user,
            produce_type=batch.get("produce_type"),
            enforce_temperature_compatibility=bool(receipt_data.cold_storage and accepted_g > 0),
        )

        result = await db.warehouse_receipts.insert_one(to_mongo(receipt_doc), session=session)
        receipt_doc["_id"] = result.inserted_id

        batch_status = "AT_WAREHOUSE"
        if receipt_data.inspection_result == InspectionResult.FAILED or accepted_g == 0:
            batch_status = "REJECTED"

        claimed = await db.produce_batches.update_one(
            {"_id": batch["_id"], "status": {"$in": ["CREATED", "HARVESTED"]}},
            {"$set": {"status": batch_status, "updated_at": now}},
            session=session,
        )
        if claimed.matched_count == 0:
            raise ConflictError("Batch has already been received or cannot be received")

        inventory_id = f"INV-{canonical_wh_id[:6]}-{uuid.uuid4().hex[:6].upper()}"
        inv_status = InventoryStatus.REJECTED.value if batch_status == "REJECTED" else InventoryStatus.AVAILABLE.value
        if inv_status == InventoryStatus.AVAILABLE.value and is_date_expired(batch.get("estimated_shelf_life_end")):
            inv_status = InventoryStatus.EXPIRED.value

        inventory_doc = {
            "inventory_id": inventory_id,
            "warehouse_id": canonical_wh_id,
            "batch_id": str(batch["_id"]),
            "produce_type": batch["produce_type"],
            "accepted_kg": grams_to_kilograms(accepted_g),
            "available_kg": grams_to_kilograms(accepted_g),
            "damaged_kg": grams_to_kilograms(damaged_g),
            "rejected_kg": grams_to_kilograms(rejected_g),
            "accepted_g": accepted_g,
            "available_g": accepted_g,
            "damaged_g": damaged_g,
            "rejected_g": rejected_g,
            "balance_unit": "g",
            "status": inv_status,
            "storage_location": receipt_data.storage_location,
            "cold_storage": receipt_data.cold_storage,
            "estimated_shelf_life_end": batch.get("estimated_shelf_life_end"),
            "created_at": now,
            "updated_at": now,
        }

        inserted_inventory = await db.inventory_items.insert_one(to_mongo(inventory_doc), session=session)
        await db.inventory_movements.insert_one({
            "type": "RECEIPT",
            "inventory_id": str(inserted_inventory.inserted_id),
            "batch_id": str(batch["_id"]),
            "warehouse_id": canonical_wh_id,
            "quantity_kg": grams_to_kilograms(accepted_g),
            "quantity_g": accepted_g,
            "previous_available_kg": 0.0,
            "new_available_kg": grams_to_kilograms(accepted_g),
            "actor_id": current_user["sub"],
            "actor_role": current_user["role"],
            "reference_type": "WAREHOUSE_RECEIPT",
            "reference_id": str(result.inserted_id),
            "created_at": now,
        }, session=session)

        await append_ledger_block(
            db,
            event_type=LedgerEventType.WAREHOUSE_RECEIVED,
            entity_type="WAREHOUSE_RECEIPT",
            entity_id=str(result.inserted_id),
            actor_id=current_user["sub"],
            actor_role=current_user["role"],
            event_summary=f"Warehouse receipt {receipt_id} for batch {batch.get('batch_id', str(batch['_id']))}",
            payload={
                "receipt_id": receipt_id,
                "batch_id": batch.get("batch_id", str(batch["_id"])),
                "accepted_weight_kg": grams_to_kilograms(accepted_g),
                "warehouse_id": canonical_wh_id,
            },
            session=session,
        )

    await run_in_txn(_transaction)
    enriched = (await _enrich_inventory_rows(db, [receipt_doc]))[0]
    return to_response(WarehouseReceiptResponse, enriched)


@router.get("/receipts", response_model=List[WarehouseReceiptResponse])
async def list_warehouse_receipts(
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    warehouse_id: Optional[str] = None,
    batch_id: Optional[str] = None,
    status: Optional[WarehouseReceiptStatus] = None,
    current_user: dict = Depends(get_current_user),
    db: AsyncIOMotorDatabase = Depends(get_database),
):
    if current_user["role"] not in (UserRole.ADMIN, UserRole.WAREHOUSE_MANAGER):
        raise ForbiddenError("Not authorized to view warehouse records")
    query = {}
    if current_user["role"] == UserRole.WAREHOUSE_MANAGER:
        warehouses = await db.warehouses.find({"manager_id": current_user["sub"]}).to_list(None)
        wh_ids = [str(w["_id"]) for w in warehouses]
        query["warehouse_id"] = {"$in": [warehouse_id] if warehouse_id in wh_ids else []} if warehouse_id else {"$in": wh_ids}
    elif warehouse_id:
        query["warehouse_id"] = warehouse_id

    if batch_id:
        query["batch_id"] = batch_id
    if status:
        query["status"] = status.value if hasattr(status, "value") else status

    receipts = await db.warehouse_receipts.find(query).sort([("created_at", -1), ("_id", -1)]).skip((page - 1) * page_size).limit(page_size).to_list(page_size)
    enriched = await _enrich_inventory_rows(db, receipts)
    return [to_response(WarehouseReceiptResponse, r) for r in enriched]


class InventoryItemResponse(BaseModel):
    id: str
    inventory_id: str
    warehouse_id: str
    warehouse_name: Optional[str] = None
    warehouse_city: Optional[str] = None
    batch_id: str
    batch_public_id: Optional[str] = None
    produce_type: ProduceType
    accepted_kg: float
    available_kg: float
    damaged_kg: float = 0.0
    rejected_kg: float = 0.0
    status: InventoryStatus
    storage_location: Optional[str] = None
    cold_storage: Optional[bool] = None
    estimated_shelf_life_end: Optional[datetime] = None
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None


@router.get("", response_model=List[InventoryItemResponse])
async def list_inventory(
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    warehouse_id: Optional[str] = None,
    batch_id: Optional[str] = None,
    produce_type: Optional[ProduceType] = None,
    status: Optional[InventoryStatus] = None,
    current_user: dict = Depends(get_current_user),
    db: AsyncIOMotorDatabase = Depends(get_database),
):
    if current_user["role"] not in (UserRole.ADMIN, UserRole.WAREHOUSE_MANAGER):
        raise ForbiddenError("Not authorized to view warehouse records")
    query = {}
    if current_user["role"] == UserRole.WAREHOUSE_MANAGER:
        warehouses = await db.warehouses.find({"manager_id": current_user["sub"]}).to_list(None)
        wh_ids = [str(w["_id"]) for w in warehouses]
        query["warehouse_id"] = {"$in": [warehouse_id] if warehouse_id in wh_ids else []} if warehouse_id else {"$in": wh_ids}
    elif warehouse_id:
        query["warehouse_id"] = warehouse_id
    if batch_id:
        query["batch_id"] = batch_id
    if produce_type:
        query["produce_type"] = produce_type.value if hasattr(produce_type, "value") else str(produce_type)
    cursor = db.inventory_items.find(query).sort([("estimated_shelf_life_end", 1), ("_id", 1)])
    offset = (page - 1) * page_size
    if status:
        items = []
        async for item in cursor:
            if effective_inventory_status(item) != status:
                continue
            if offset:
                offset -= 1
                continue
            items.append(item)
            if len(items) == page_size:
                break
    else:
        items = await cursor.skip(offset).limit(page_size).to_list(page_size)

    enriched = await _enrich_inventory_rows(db, items)
    return [to_response(InventoryItemResponse, {**item, "status": effective_inventory_status(item)}) for item in enriched]
