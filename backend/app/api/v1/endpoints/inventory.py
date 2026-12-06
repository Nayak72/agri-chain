import uuid
from typing import Optional, List
from datetime import datetime, timezone
from fastapi import APIRouter, Depends, Query
from motor.motor_asyncio import AsyncIOMotorDatabase
from pydantic import BaseModel, Field, ConfigDict

from app.db.mongodb import get_database
from app.core.permissions import get_current_user, enforce_permission
from app.core.exceptions import NotFoundError, ValidationError, ForbiddenError, ConflictError
from app.core.constants import (
    InventoryStatus, WarehouseReceiptStatus, InspectionResult,
    UserRole, ProduceType, LedgerEventType, PRODUCE_HANDLING_PROFILES
)
from app.services.ledger_service import append_ledger_block
from app.services.warehouse_capacity import check_capacity
from app.services.inventory_service import kilograms_to_grams, effective_inventory_status
from app.db.unit_of_work import run_in_txn
from app.utils.serialization import to_response
from app.utils.mongo import to_mongo, resolve_doc

router = APIRouter()


class WarehouseReceiptCreate(BaseModel):
    warehouse_id: str
    batch_id: str
    received_weight_kg: float = Field(..., gt=0, allow_inf_nan=False, multiple_of=0.001)
    accepted_weight_kg: float = Field(..., ge=0, allow_inf_nan=False, multiple_of=0.001)
    damaged_weight_kg: float = Field(0.0, ge=0, allow_inf_nan=False, multiple_of=0.001)
    rejected_weight_kg: float = Field(0.0, ge=0, allow_inf_nan=False, multiple_of=0.001)
    inspection_result: InspectionResult = InspectionResult.PASSED
    packaging_condition: str = "GOOD"
    storage_location: str = Field(...)
    cold_storage: bool = False
    model_config = ConfigDict(extra="forbid")


class WarehouseReceiptResponse(BaseModel):
    id: str
    receipt_id: str
    warehouse_id: str
    batch_id: str
    farmer_id: str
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


@router.post("/warehouses/{warehouse_id}/receipts", response_model=WarehouseReceiptResponse)
async def create_warehouse_receipt(
    warehouse_id: str,
    receipt_data: WarehouseReceiptCreate,
    current_user: dict = Depends(get_current_user),
    db: AsyncIOMotorDatabase = Depends(get_database)
):
    enforce_permission(current_user, "inventory:receive")
    
    warehouse = await resolve_doc(db.warehouses, warehouse_id, "Warehouse")
    if receipt_data.warehouse_id != warehouse_id:
        raise ValidationError("Receipt warehouse does not match URL")
    if current_user["role"] == UserRole.WAREHOUSE_MANAGER and warehouse.get("manager_id") != current_user["sub"]:
        raise ForbiddenError("Not authorized for this warehouse")
    
    batch = await resolve_doc(db.produce_batches, receipt_data.batch_id, "Batch")
    if batch.get("status") not in ("CREATED", "HARVESTED"):
        raise ConflictError("Batch has already been received or cannot be received")
    if receipt_data.received_weight_kg != batch["initial_quantity_kg"]:
        raise ValidationError("Account for the entire harvest batch in this receipt")
    
    from decimal import Decimal
    total_parts = sum(Decimal(str(value)) for value in (receipt_data.accepted_weight_kg, receipt_data.damaged_weight_kg, receipt_data.rejected_weight_kg))
    if Decimal(str(receipt_data.received_weight_kg)) != total_parts:
        raise ValidationError("Received weight must exactly equal sum of accepted, damaged, and rejected weights")
    if receipt_data.inspection_result == InspectionResult.FAILED and receipt_data.accepted_weight_kg > 0:
        raise ValidationError("Failed inspections cannot create accepted inventory")
    batch_requires_cold = bool(batch.get("requires_cold_storage"))
    if not batch_requires_cold:
        profile = PRODUCE_HANDLING_PROFILES.get(batch.get("produce_type"))
        if profile and profile.get("max_temp_c", 25) <= 10:
            batch_requires_cold = True
    if batch_requires_cold and not receipt_data.cold_storage:
        raise ValidationError("This batch requires cold storage and cannot be stored at ambient temperatures")
    
    receipt_id = f"WR-{warehouse_id[:8]}-{uuid.uuid4().hex[:8].upper()}"
    now = datetime.now(timezone.utc)
    
    receipt_doc = {
        "receipt_id": receipt_id,
        "warehouse_id": warehouse_id,
        "batch_id": str(batch["_id"]),
        "farmer_id": batch["farmer_id"],
        "received_weight_kg": receipt_data.received_weight_kg,
        "accepted_weight_kg": receipt_data.accepted_weight_kg,
        "damaged_weight_kg": receipt_data.damaged_weight_kg,
        "rejected_weight_kg": receipt_data.rejected_weight_kg,
        "inspection_result": receipt_data.inspection_result.value if hasattr(receipt_data.inspection_result, "value") else receipt_data.inspection_result,
        "packaging_condition": receipt_data.packaging_condition,
        "storage_location": receipt_data.storage_location,
        "cold_storage": receipt_data.cold_storage,
        "status": WarehouseReceiptStatus.RECEIVED.value if hasattr(WarehouseReceiptStatus.RECEIVED, "value") else WarehouseReceiptStatus.RECEIVED,
        "receiving_date": now,
        "created_at": now,
        "updated_at": now,
    }
    
    async def _transaction(session):
        if receipt_data.accepted_weight_kg:
            await check_capacity(db, warehouse_id, receipt_data.accepted_weight_kg, receipt_data.cold_storage, session)
        result = await db.warehouse_receipts.insert_one(to_mongo(receipt_doc), session=session)
        receipt_doc["_id"] = result.inserted_id
        
        batch_status = "AT_WAREHOUSE"
        if receipt_data.inspection_result == InspectionResult.FAILED or receipt_data.accepted_weight_kg == 0:
            batch_status = "REJECTED"

        claimed = await db.produce_batches.update_one(
            {"_id": batch["_id"], "status": {"$in": ["CREATED", "HARVESTED"]}},
            {
                "$set": {
                    "status": batch_status,
                    "updated_at": now
                }
            },
            session=session
        )
        if claimed.matched_count == 0:
            raise ConflictError("Batch has already been received or cannot be received")
        
        inventory_id = f"INV-{warehouse_id[:6]}-{uuid.uuid4().hex[:6].upper()}"
        inventory_doc = {
            "inventory_id": inventory_id,
            "warehouse_id": warehouse_id,
            "batch_id": str(batch["_id"]),
            "produce_type": batch["produce_type"],
            "accepted_kg": receipt_data.accepted_weight_kg,
            "available_kg": receipt_data.accepted_weight_kg,
            "damaged_kg": receipt_data.damaged_weight_kg,
            "rejected_kg": receipt_data.rejected_weight_kg,
            "accepted_g": kilograms_to_grams(receipt_data.accepted_weight_kg),
            "available_g": kilograms_to_grams(receipt_data.accepted_weight_kg),
            "damaged_g": kilograms_to_grams(receipt_data.damaged_weight_kg),
            "rejected_g": kilograms_to_grams(receipt_data.rejected_weight_kg),
            "balance_unit": "g",
            "status": InventoryStatus.REJECTED.value if batch_status == "REJECTED" else InventoryStatus.AVAILABLE.value,
            "storage_location": receipt_data.storage_location,
            "cold_storage": receipt_data.cold_storage,
                "estimated_shelf_life_end": batch.get("estimated_shelf_life_end"),
            "created_at": now,
            "updated_at": now,
        }
        
        inserted_inventory = await db.inventory_items.insert_one(to_mongo(inventory_doc), session=session)
        await db.inventory_movements.insert_one({
            "type": "RECEIPT", "inventory_id": str(inserted_inventory.inserted_id),
            "batch_id": str(batch["_id"]), "warehouse_id": warehouse_id,
            "quantity_kg": receipt_data.accepted_weight_kg,
            "previous_available_kg": 0.0, "new_available_kg": receipt_data.accepted_weight_kg,
            "actor_id": current_user["sub"], "actor_role": current_user["role"],
            "reference_type": "WAREHOUSE_RECEIPT", "reference_id": str(result.inserted_id), "created_at": now,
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
                "accepted_weight_kg": receipt_data.accepted_weight_kg,
                "warehouse_id": warehouse_id,
            },
            session=session
        )
    await run_in_txn(_transaction)
    
    return to_response(WarehouseReceiptResponse, receipt_doc)


@router.get("/receipts", response_model=List[WarehouseReceiptResponse])
async def list_warehouse_receipts(
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    warehouse_id: Optional[str] = None,
    batch_id: Optional[str] = None,
    status: Optional[WarehouseReceiptStatus] = None,
    current_user: dict = Depends(get_current_user),
    db: AsyncIOMotorDatabase = Depends(get_database)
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
    return [to_response(WarehouseReceiptResponse, r) for r in receipts]


class InventoryItemResponse(BaseModel):
    id: str
    inventory_id: str
    warehouse_id: str
    batch_id: str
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
    db: AsyncIOMotorDatabase = Depends(get_database)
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
    return [to_response(InventoryItemResponse, {**item, "status": effective_inventory_status(item)}) for item in items]
