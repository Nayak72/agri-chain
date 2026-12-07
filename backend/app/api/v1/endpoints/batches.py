import re
import uuid
from datetime import datetime, date, timedelta, timezone
from decimal import Decimal
from typing import Optional, List
from fastapi import APIRouter, Depends, Query
from motor.motor_asyncio import AsyncIOMotorDatabase
from pydantic import BaseModel, Field, ConfigDict, field_validator
from bson import ObjectId

from app.db.mongodb import get_database
from app.core.access import claim_operational_user
from app.core.permissions import get_current_user
from app.core.exceptions import NotFoundError, ValidationError, ForbiddenError, ConflictError
from app.core.constants import PRODUCE_HANDLING_PROFILES, ProduceType, QualityGrade, PackagingType, BatchStatus, UserRole, LedgerEventType
from app.services.inventory_service import effective_inventory_status, grams_to_kilograms, kilograms_to_grams
from app.services.ledger_service import append_ledger_block
from app.db.unit_of_work import run_in_txn
from app.utils.serialization import to_response
from app.utils.mongo import add_text_search, to_mongo, resolve_doc
from app.schemas.validators import (
    PositiveBatchWeight,
    clean_schema_str,
    ist_today,
    parse_strict_int,
    validate_patch_payload,
    validate_shelf_life,
)

router = APIRouter()


async def _assert_batch_access(db, user, batch):
    role = user.get("role")
    if role == UserRole.ADMIN:
        return
    if role == UserRole.FARMER and batch.get("farmer_id") == user.get("sub"):
        return
    if role == UserRole.BUYER:
        if batch.get("status") == BatchStatus.AT_WAREHOUSE.value:
            return
        if await db.purchase_orders.find_one({"batch_id": str(batch["_id"]), "buyer_id": user.get("sub")}):
            return
    if role == UserRole.WAREHOUSE_MANAGER:
        if batch.get("status") in ("CREATED", "HARVESTED"):
            return
        warehouses = await db.warehouses.find({"manager_id": user.get("sub")}, {"_id": 1}).to_list(None)
        if await db.inventory_items.find_one({"batch_id": str(batch["_id"]), "warehouse_id": {"$in": [str(w["_id"]) for w in warehouses]}}):
            return
    raise ForbiddenError("Not authorized to view this batch")


async def _with_stock(db, batch):
    result = dict(batch)
    profile = PRODUCE_HANDLING_PROFILES.get(batch.get("produce_type"), {})
    result["requires_cold_storage"] = bool(batch.get("requires_cold_storage") or profile.get("max_temp_c", 25) <= 10)
    rows = await db.inventory_items.find({"batch_id": str(batch["_id"])}).to_list(100)
    avail_total = Decimal("0")
    for row in rows:
        if effective_inventory_status(row) == "AVAILABLE" and effective_inventory_status({
            "estimated_shelf_life_end": batch.get("estimated_shelf_life_end"),
            "available_kg": row.get("available_kg", 0),
        }) == "AVAILABLE":
            if isinstance(row.get("available_g"), int):
                avail_total += Decimal(row["available_g"]) / Decimal("1000")
            else:
                avail_total += Decimal(str(row.get("available_kg", 0)))
    result["available_kg"] = float(avail_total)
    return result


def generate_batch_id(produce_type: ProduceType | str, farm_location: str) -> str:
    raw_type = produce_type.value if hasattr(produce_type, "value") else str(produce_type)
    prefix = re.sub(r"[^A-Za-z0-9]", "", raw_type)[:3].upper() or "PRO"
    cleaned = re.sub(r"[^A-Za-z0-9]", "", farm_location)
    loc_code = cleaned[:3].upper() if len(cleaned) >= 3 else (cleaned.upper() + "XXX")[:3]
    unique = uuid.uuid4().hex[:6].upper()
    return f"{prefix}-{loc_code}-{unique}"


class BatchCreate(BaseModel):
    produce_type: ProduceType
    farm_id: str
    harvest_location: str = Field(...)
    initial_quantity_kg: PositiveBatchWeight
    quality_grade: QualityGrade = QualityGrade.GRADE_A
    packaging_type: PackagingType = PackagingType.CRATE
    estimated_shelf_life_days: int = Field(..., gt=0)
    model_config = ConfigDict(extra="forbid")

    @field_validator("farm_id", mode="before")
    @classmethod
    def _clean_farm_id(cls, v):
        return clean_schema_str(v, "farm_id", min_length=1, max_length=100)

    @field_validator("harvest_location", mode="before")
    @classmethod
    def _clean_location(cls, v):
        return clean_schema_str(v, "harvest_location", min_length=2, max_length=300)

    @field_validator("estimated_shelf_life_days", mode="before")
    @classmethod
    def _strict_days(cls, v):
        return parse_strict_int(v, min_value=1, max_value=3650, field_name="estimated_shelf_life_days")


class BatchUpdate(BaseModel):
    quality_grade: Optional[QualityGrade] = None
    packaging_type: Optional[PackagingType] = None
    model_config = ConfigDict(extra="forbid")


class BatchResponse(BaseModel):
    requires_cold_storage: bool = False
    id: str
    batch_id: str
    produce_type: ProduceType
    farmer_id: str
    farm_id: str
    farm_name: Optional[str] = None
    farmer_name: Optional[str] = None
    harvest_location: str
    initial_quantity_kg: float
    available_kg: Optional[float] = None
    quality_grade: QualityGrade
    packaging_type: PackagingType
    estimated_shelf_life_end: date
    status: BatchStatus
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None


@router.post("", response_model=BatchResponse)
async def create_batch(
    batch_data: BatchCreate,
    current_user: dict = Depends(get_current_user),
    db: AsyncIOMotorDatabase = Depends(get_database)
):
    if current_user["role"] not in [UserRole.FARMER, UserRole.ADMIN]:
        raise ForbiddenError("Only farmers or admins can create batches")

    farm = await resolve_doc(db.farms, batch_data.farm_id, "Farm")
    if not farm.get("is_active", True):
        raise ValidationError("Farm is inactive")

    if current_user["role"] == UserRole.FARMER:
        farmer_id = current_user["sub"]
        if farm["farmer_id"] != farmer_id:
            raise ForbiddenError("Farm does not belong to this farmer")
    else:
        farmer_id = farm["farmer_id"]
        if not ObjectId.is_valid(farmer_id):
            raise ValidationError("Farm owner account is invalid")
        farmer = await db.users.find_one({"_id": ObjectId(farmer_id)})
        if (
            not farmer
            or farmer.get("role") not in (UserRole.FARMER.value, UserRole.ADMIN.value, UserRole.FARMER, UserRole.ADMIN)
            or not farmer.get("is_active", True)
            or not farmer.get("is_approved", True)
        ):
            raise ValidationError("Farm owner account must be an active approved farmer")

    produce_type_val = batch_data.produce_type.value if hasattr(batch_data.produce_type, "value") else str(batch_data.produce_type)
    cat = await db.produce_catalogue.find_one({"produce_type": produce_type_val})
    if cat and cat.get("is_active") is False:
        raise ValidationError(f"Produce type {produce_type_val} is deactivated in the catalogue")

    shelf_life_days = validate_shelf_life(batch_data.estimated_shelf_life_days)
    shelf_life_end = ist_today() + timedelta(days=shelf_life_days)

    batch_id = generate_batch_id(batch_data.produce_type, batch_data.harvest_location)
    while await db.produce_batches.find_one({"batch_id": batch_id}):
        batch_id = generate_batch_id(batch_data.produce_type, batch_data.harvest_location)

    now = datetime.now(timezone.utc)
    initial_g = kilograms_to_grams(batch_data.initial_quantity_kg)
    initial_kg = grams_to_kilograms(initial_g)
    batch_doc = {
        "batch_id": batch_id,
        "produce_type": produce_type_val,
        "farmer_id": farmer_id,
        "farm_id": str(farm["_id"]),
        "harvest_location": batch_data.harvest_location.strip(),
        "initial_quantity_kg": initial_kg,
        "initial_quantity_g": initial_g,
        "quality_grade": batch_data.quality_grade.value if hasattr(batch_data.quality_grade, "value") else batch_data.quality_grade,
        "packaging_type": batch_data.packaging_type.value if hasattr(batch_data.packaging_type, "value") else batch_data.packaging_type,
        "estimated_shelf_life_end": shelf_life_end,
        "status": BatchStatus.CREATED.value,
        "created_by": current_user["sub"],
        "created_at": now,
        "updated_at": now,
    }

    async def create_transaction(session):
        if ObjectId.is_valid(farmer_id):
            await claim_operational_user(db, farmer_id, [UserRole.FARMER.value, UserRole.ADMIN.value], session)
        result = await db.produce_batches.insert_one(to_mongo(batch_doc), session=session)
        batch_doc["_id"] = result.inserted_id
        await append_ledger_block(
            db, event_type=LedgerEventType.PRODUCE_BATCH_CREATED,
            entity_type="PRODUCE_BATCH", entity_id=str(result.inserted_id),
            actor_id=current_user["sub"], actor_role=current_user["role"],
            event_summary=f"Batch {batch_id} created for {produce_type_val}",
            payload={"batch_id": batch_id, "initial_quantity_kg": initial_kg},
            session=session,
        )

    await run_in_txn(create_transaction)

    enriched = await _with_stock(db, batch_doc)
    enriched["farm_name"] = farm.get("name")
    return to_response(BatchResponse, enriched)


@router.get("", response_model=List[BatchResponse])
async def list_batches(
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    produce_type: Optional[ProduceType] = None,
    status: Optional[BatchStatus] = None,
    farm_id: Optional[str] = None,
    current_user: dict = Depends(get_current_user),
    db: AsyncIOMotorDatabase = Depends(get_database),
    q: Optional[str] = None
):
    conditions = []
    if current_user["role"] == UserRole.FARMER:
        conditions.append({"farmer_id": current_user["sub"]})
    elif current_user["role"] == UserRole.BUYER:
        conditions.append({"status": {"$in": [BatchStatus.AT_WAREHOUSE.value]}})
    elif current_user["role"] == UserRole.WAREHOUSE_MANAGER:
        warehouses = await db.warehouses.find({"manager_id": current_user["sub"]}, {"_id": 1}).to_list(None)
        stock = await db.inventory_items.find({"warehouse_id": {"$in": [str(w["_id"]) for w in warehouses]}}, {"batch_id": 1}).to_list(None)
        ids = [ObjectId(item["batch_id"]) for item in stock if ObjectId.is_valid(item.get("batch_id", ""))]
        conditions.append({"$or": [{"status": {"$in": ["CREATED", "HARVESTED"]}}, {"_id": {"$in": ids}}]})
    elif current_user["role"] != UserRole.ADMIN:
        raise ForbiddenError("Not authorized to view batches")

    if produce_type:
        p_val = produce_type.value if hasattr(produce_type, "value") else str(produce_type)
        conditions.append({"produce_type": p_val})
    if status:
        s_val = status.value if hasattr(status, "value") else str(status)
        conditions.append({"status": s_val})
    if farm_id:
        if not ObjectId.is_valid(farm_id):
            raise ValidationError("Invalid farm ID")
        conditions.append({"farm_id": farm_id})

    query = {"$and": conditions} if conditions else {}
    if q:
        add_text_search(query, q, "batch_id", "produce_type", "harvest_location")

    batches = await db.produce_batches.find(query).sort([("created_at", -1), ("_id", -1)]).skip((page - 1) * page_size).limit(page_size).to_list(page_size)
    farm_oids = [ObjectId(b["farm_id"]) for b in batches if ObjectId.is_valid(b.get("farm_id", ""))]
    farmer_oids = [ObjectId(b["farmer_id"]) for b in batches if ObjectId.is_valid(b.get("farmer_id", ""))]
    farms_map = {str(f["_id"]): f.get("name") for f in await db.farms.find({"_id": {"$in": farm_oids}}, {"name": 1}).to_list(None)} if farm_oids else {}
    farmers_map = {str(u["_id"]): u.get("full_name") for u in await db.users.find({"_id": {"$in": farmer_oids}}, {"full_name": 1}).to_list(None)} if farmer_oids else {}

    out = []
    for b in batches:
        enriched = await _with_stock(db, b)
        enriched["farm_name"] = farms_map.get(b.get("farm_id"))
        enriched["farmer_name"] = farmers_map.get(b.get("farmer_id"))
        out.append(to_response(BatchResponse, enriched))
    return out


@router.get("/{batch_id}", response_model=BatchResponse)
async def get_batch(
    batch_id: str,
    current_user: dict = Depends(get_current_user),
    db: AsyncIOMotorDatabase = Depends(get_database)
):
    batch = await resolve_doc(db.produce_batches, batch_id, "Batch", business_key="batch_id")
    await _assert_batch_access(db, current_user, batch)

    enriched = await _with_stock(db, batch)
    if ObjectId.is_valid(batch.get("farm_id", "")):
        farm = await db.farms.find_one({"_id": ObjectId(batch["farm_id"])}, {"name": 1})
        enriched["farm_name"] = farm.get("name") if farm else None
    if ObjectId.is_valid(batch.get("farmer_id", "")):
        farmer = await db.users.find_one({"_id": ObjectId(batch["farmer_id"])}, {"full_name": 1})
        enriched["farmer_name"] = farmer.get("full_name") if farmer else None
    return to_response(BatchResponse, enriched)


@router.patch("/{batch_id}", response_model=BatchResponse)
async def update_batch(
    batch_id: str,
    batch_data: BatchUpdate,
    current_user: dict = Depends(get_current_user),
    db: AsyncIOMotorDatabase = Depends(get_database)
):
    if current_user["role"] not in [UserRole.FARMER, UserRole.ADMIN]:
        raise ForbiddenError("Only farmers or admins can update batches")

    batch = await resolve_doc(db.produce_batches, batch_id, "Batch", business_key="batch_id")

    if current_user["role"] == UserRole.FARMER and batch["farmer_id"] != current_user["sub"]:
        raise ForbiddenError("Not authorized to update this batch")

    update_data = validate_patch_payload(
        batch_data.model_dump(exclude_unset=True),
        required_fields={"quality_grade", "packaging_type"},
    )
    merged_grade = update_data.get("quality_grade", batch.get("quality_grade"))
    merged_pack = update_data.get("packaging_type", batch.get("packaging_type"))
    if merged_grade is None or merged_pack is None:
        raise ValidationError("Batch grade and packaging type are required")

    now = datetime.now(timezone.utc)
    update_data["updated_at"] = now

    async def transaction(session):
        claim = await db.produce_batches.update_one(
            {"_id": batch["_id"], "status": {"$in": ["CREATED", "HARVESTED"]}},
            {"$set": to_mongo(update_data)}, session=session
        )
        if not claim.matched_count:
            raise ConflictError("Inspected batches cannot be modified")
        await append_ledger_block(
            db, event_type=LedgerEventType.PRODUCE_BATCH_UPDATED, entity_type="PRODUCE_BATCH",
            entity_id=str(batch["_id"]), actor_id=current_user["sub"], actor_role=current_user["role"],
            event_summary="Produce Batch updated", payload={"fields": sorted(update_data.keys() - {"updated_at"})}, session=session
        )

    await run_in_txn(transaction)
    updated = await db.produce_batches.find_one({"_id": batch["_id"]})
    return to_response(BatchResponse, await _with_stock(db, updated))


@router.get("/{batch_id}/history")
async def get_batch_history(
    batch_id: str,
    current_user: dict = Depends(get_current_user),
    db: AsyncIOMotorDatabase = Depends(get_database)
):
    batch = await resolve_doc(db.produce_batches, batch_id, "Batch", business_key="batch_id")
    await _assert_batch_access(db, current_user, batch)

    from app.services.ledger_service import get_entity_history
    return await get_entity_history(db, "PRODUCE_BATCH", str(batch["_id"]))
