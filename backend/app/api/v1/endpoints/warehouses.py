from datetime import datetime, timezone
from decimal import Decimal
from typing import Optional, List
from bson import ObjectId
from fastapi import APIRouter, Depends, Query
from motor.motor_asyncio import AsyncIOMotorDatabase
from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.core.constants import ProduceType, UserRole
from app.core.exceptions import ConflictError, ForbiddenError, ValidationError
from app.core.permissions import get_current_user
from app.db.mongodb import get_database
from app.db.unit_of_work import run_in_txn
from app.schemas.validators import (
    MAX_WAREHOUSE_CAPACITY_KG,
    WarehouseCapacityWeight,
    WarehouseColdCapacityWeight,
    clean_schema_str,
    parse_temperature_c,
    parse_whole_gram_kg,
    validate_patch_payload,
    validate_temperature_range,
)
from app.services.inventory_service import kilograms_to_grams
from app.services.warehouse_capacity import (
    evaluate_shared_cold_zone,
    lock_warehouse,
    occupied_inventory_breakdown,
)
from app.utils.mongo import add_text_search, resolve_doc, to_mongo
from app.utils.serialization import to_response

router = APIRouter()


class WarehouseCreate(BaseModel):
    name: str = Field(...)
    manager_id: Optional[str] = None
    city: str = Field(...)
    state: str = Field(...)
    capacity_kg: WarehouseCapacityWeight
    cold_storage_capacity_kg: WarehouseColdCapacityWeight = 0.0
    temperature_range_min: Optional[float] = None
    temperature_range_max: Optional[float] = None
    has_refrigeration: bool = False
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    @field_validator("name", mode="before")
    @classmethod
    def _clean_name(cls, v):
        return clean_schema_str(v, "name", min_length=2, max_length=200)

    @field_validator("city", "state", mode="before")
    @classmethod
    def _clean_geo(cls, v, info):
        return clean_schema_str(v, info.field_name, min_length=2, max_length=120)

    @field_validator("temperature_range_min", "temperature_range_max", mode="before")
    @classmethod
    def _clean_temp(cls, v, info):
        return parse_temperature_c(v, field_name=info.field_name, enforce_tenth_precision=True)


class WarehouseUpdate(BaseModel):
    name: Optional[str] = Field(None)
    manager_id: Optional[str] = None
    city: Optional[str] = Field(None)
    state: Optional[str] = Field(None)
    capacity_kg: Optional[float] = None
    cold_storage_capacity_kg: Optional[float] = None
    temperature_range_min: Optional[float] = None
    temperature_range_max: Optional[float] = None
    has_refrigeration: Optional[bool] = None
    is_active: Optional[bool] = None
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    @field_validator("capacity_kg", mode="before")
    @classmethod
    def _clean_cap(cls, v):
        if v is None:
            return None
        return parse_whole_gram_kg(v, allow_zero=False, max_kg=MAX_WAREHOUSE_CAPACITY_KG, field_name="capacity_kg")

    @field_validator("cold_storage_capacity_kg", mode="before")
    @classmethod
    def _clean_cold_cap(cls, v):
        if v is None:
            return None
        return parse_whole_gram_kg(v, allow_zero=True, max_kg=MAX_WAREHOUSE_CAPACITY_KG, field_name="cold_storage_capacity_kg")

    @field_validator("temperature_range_min", "temperature_range_max", mode="before")
    @classmethod
    def _clean_temp(cls, v, info):
        return parse_temperature_c(v, field_name=info.field_name, enforce_tenth_precision=True)


class WarehouseResponse(BaseModel):
    remaining_kg: Optional[float] = None
    remaining_cold_kg: Optional[float] = None
    occupied_kg: Optional[float] = None
    occupied_cold_kg: Optional[float] = None
    available_present_kg: Optional[float] = None
    reserved_present_kg: Optional[float] = None
    dispatched_kg: Optional[float] = None
    returned_kg: Optional[float] = None
    returned_quarantine_kg: Optional[float] = None
    occupied_cold_produce_types: Optional[List[str]] = None
    compatible: Optional[bool] = None
    compatibility_reason: Optional[str] = None
    shared_temp_min: Optional[float] = None
    shared_temp_max: Optional[float] = None
    id: str
    name: str
    manager_id: Optional[str] = None
    manager_name: Optional[str] = None
    city: str
    state: str
    capacity_kg: float
    cold_storage_capacity_kg: float = 0.0
    temperature_range_min: Optional[float] = None
    temperature_range_max: Optional[float] = None
    has_refrigeration: bool = False
    is_active: bool = True
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None


async def _claim_manager(db, manager_id, session):
    claim = await db.users.update_one(
        {"_id": ObjectId(manager_id), "role": {"$in": ["WAREHOUSE_MANAGER", "ADMIN"]},
         "is_active": True, "is_approved": True},
        {"$inc": {"warehouse_assignment_version": 1}},
        session=session,
    )
    if not claim.matched_count:
        raise ValidationError("Assigned manager must be active and approved")


def _apply_compatibility(
    warehouse: dict,
    breakdown: dict,
    *,
    produce_type: str | None = None,
    required_kg: float | None = None,
    cold_storage: bool | None = None,
) -> dict:
    doc = {
        **warehouse,
        "occupied_kg": breakdown["occupied_kg"],
        "occupied_cold_kg": breakdown["occupied_cold_kg"],
        "remaining_kg": breakdown["remaining_kg"],
        "remaining_cold_kg": breakdown["remaining_cold_kg"],
        "available_present_kg": breakdown["available_present_kg"],
        "reserved_present_kg": breakdown["reserved_present_kg"],
        "dispatched_kg": breakdown["dispatched_kg"],
        "returned_kg": breakdown["returned_kg"],
        "returned_quarantine_kg": breakdown["returned_quarantine_kg"],
        "occupied_cold_produce_types": breakdown["occupied_cold_produce_types"],
    }
    if produce_type is None and required_kg is None and cold_storage is None:
        return doc

    needed = float(required_kg or 0.0)
    if warehouse.get("is_active") is False:
        doc["compatible"] = False
        doc["compatibility_reason"] = "Warehouse is inactive"
        return doc
    if breakdown["remaining_kg"] + 1e-9 < needed:
        doc["compatible"] = False
        doc["compatibility_reason"] = "Insufficient total warehouse capacity"
        return doc
    if cold_storage:
        if not warehouse.get("has_refrigeration"):
            doc["compatible"] = False
            doc["compatibility_reason"] = "Selected warehouse does not support refrigeration"
            return doc
        if breakdown["remaining_cold_kg"] + 1e-9 < needed:
            doc["compatible"] = False
            doc["compatibility_reason"] = "Insufficient cold-storage capacity"
            return doc
        ok, shared_range, reason = evaluate_shared_cold_zone(
            warehouse,
            breakdown["occupied_cold_produce_types"],
            incoming_produce_type=produce_type,
        )
        doc["compatible"] = ok
        doc["compatibility_reason"] = reason
        if shared_range:
            doc["shared_temp_min"], doc["shared_temp_max"] = shared_range
        return doc

    doc["compatible"] = True
    doc["compatibility_reason"] = None
    return doc


@router.post("", response_model=WarehouseResponse)
async def create_warehouse(
    warehouse_data: WarehouseCreate,
    current_user: dict = Depends(get_current_user),
    db: AsyncIOMotorDatabase = Depends(get_database),
):
    if current_user["role"] not in [UserRole.ADMIN, UserRole.WAREHOUSE_MANAGER]:
        raise ForbiddenError("Only warehouse managers or admins can create warehouses")

    validate_temperature_range(
        warehouse_data.temperature_range_min,
        warehouse_data.temperature_range_max,
        required=warehouse_data.has_refrigeration or warehouse_data.temperature_range_min is not None or warehouse_data.temperature_range_max is not None,
        enforce_tenth_precision=True,
    )
    if warehouse_data.cold_storage_capacity_kg > warehouse_data.capacity_kg:
        raise ValidationError("Cold-storage capacity cannot exceed total warehouse capacity")
    if warehouse_data.cold_storage_capacity_kg and not warehouse_data.has_refrigeration:
        raise ValidationError("Cold-storage capacity requires refrigeration")

    if "manager_id" in warehouse_data.model_fields_set and not warehouse_data.manager_id:
        raise ValidationError("Manager ID cannot be empty")
    manager_id = warehouse_data.manager_id or current_user["sub"]
    if current_user["role"] == UserRole.WAREHOUSE_MANAGER and manager_id != current_user["sub"]:
        raise ForbiddenError("Warehouse managers cannot assign another manager")
    if not ObjectId.is_valid(manager_id):
        raise ValidationError("Invalid manager ID")

    manager = await db.users.find_one({"_id": ObjectId(manager_id)})
    if not manager:
        raise ValidationError("Manager not found")
    if manager.get("role") not in [UserRole.WAREHOUSE_MANAGER.value, UserRole.ADMIN.value, UserRole.WAREHOUSE_MANAGER, UserRole.ADMIN]:
        raise ValidationError("Assigned manager must have WAREHOUSE_MANAGER or ADMIN role")
    if not manager.get("is_active", True) or not manager.get("is_approved", True):
        raise ValidationError("Assigned manager must be active and approved")

    clean_name = warehouse_data.name
    existing = await db.warehouses.find_one({"name": clean_name})
    if existing:
        raise ConflictError(f"Warehouse with name '{clean_name}' already exists")

    now = datetime.now(timezone.utc)
    data_dict = warehouse_data.model_dump()
    data_dict["name"] = clean_name
    data_dict["manager_id"] = manager_id
    warehouse_doc = {
        **data_dict,
        "is_active": True,
        "created_at": now,
        "updated_at": now,
    }

    async def transaction(session):
        await _claim_manager(db, manager_id, session)
        return await db.warehouses.insert_one(to_mongo(warehouse_doc), session=session)

    result = await run_in_txn(transaction)
    warehouse_doc["_id"] = result.inserted_id
    warehouse_doc["manager_name"] = manager.get("full_name")
    return to_response(WarehouseResponse, warehouse_doc)


@router.get("", response_model=List[WarehouseResponse])
async def list_warehouses(
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    is_active: Optional[bool] = None,
    manager_id: Optional[str] = None,
    produce_type: Optional[ProduceType] = None,
    required_kg: Optional[float] = Query(None, ge=0),
    cold_storage: Optional[bool] = None,
    current_user: dict = Depends(get_current_user),
    db: AsyncIOMotorDatabase = Depends(get_database),
    include_capacity: bool = False,
    q: Optional[str] = None,
):
    if current_user["role"] not in (UserRole.ADMIN, UserRole.WAREHOUSE_MANAGER):
        raise ForbiddenError("Not authorized to view warehouses")
    query = {}
    if current_user["role"] == UserRole.WAREHOUSE_MANAGER:
        query["manager_id"] = current_user["sub"]
    elif is_active is not None:
        query["is_active"] = is_active

    if manager_id and current_user["role"] == UserRole.ADMIN:
        if not ObjectId.is_valid(manager_id):
            raise ValidationError("Invalid manager ID")
        query["manager_id"] = manager_id
    if q:
        add_text_search(query, q, "name", "city", "state")

    warehouses = await db.warehouses.find(query).sort([("created_at", -1), ("_id", -1)]).skip((page - 1) * page_size).limit(page_size).to_list(page_size)
    mgr_oids = [ObjectId(w["manager_id"]) for w in warehouses if ObjectId.is_valid(w.get("manager_id", ""))]
    mgr_map = {str(u["_id"]): u.get("full_name") for u in await db.users.find({"_id": {"$in": mgr_oids}}, {"full_name": 1}).to_list(None)} if mgr_oids else {}

    need_occupancy = include_capacity or produce_type is not None or required_kg is not None or cold_storage is not None
    p_val = produce_type.value if hasattr(produce_type, "value") else produce_type
    out = []
    for w in warehouses:
        w_doc = {**w, "manager_name": mgr_map.get(w.get("manager_id"))}
        if need_occupancy:
            breakdown = await occupied_inventory_breakdown(db, str(w["_id"]), w)
            w_doc = _apply_compatibility(
                w_doc,
                breakdown,
                produce_type=p_val,
                required_kg=required_kg,
                cold_storage=cold_storage,
            )
        out.append(to_response(WarehouseResponse, w_doc))
    return out


@router.get("/{warehouse_id}", response_model=WarehouseResponse)
async def get_warehouse(
    warehouse_id: str,
    current_user: dict = Depends(get_current_user),
    db: AsyncIOMotorDatabase = Depends(get_database),
):
    if current_user["role"] not in (UserRole.ADMIN, UserRole.WAREHOUSE_MANAGER):
        raise ForbiddenError("Not authorized to view warehouses")
    warehouse = await resolve_doc(db.warehouses, warehouse_id, "Warehouse", business_key="name")
    if current_user["role"] == UserRole.WAREHOUSE_MANAGER and warehouse.get("manager_id") != current_user["sub"]:
        raise ForbiddenError("Not authorized to view this warehouse")

    breakdown = await occupied_inventory_breakdown(db, str(warehouse["_id"]), warehouse)
    manager_name = None
    if ObjectId.is_valid(warehouse.get("manager_id", "")):
        mgr = await db.users.find_one({"_id": ObjectId(warehouse["manager_id"])}, {"full_name": 1})
        manager_name = mgr.get("full_name") if mgr else None
    enriched = _apply_compatibility({**warehouse, "manager_name": manager_name}, breakdown)
    return to_response(WarehouseResponse, enriched)


@router.patch("/{warehouse_id}", response_model=WarehouseResponse)
async def update_warehouse(
    warehouse_id: str,
    warehouse_data: WarehouseUpdate,
    current_user: dict = Depends(get_current_user),
    db: AsyncIOMotorDatabase = Depends(get_database),
):
    if current_user["role"] not in [UserRole.ADMIN, UserRole.WAREHOUSE_MANAGER]:
        raise ForbiddenError("Only warehouse managers or admins can update warehouses")

    warehouse = await resolve_doc(db.warehouses, warehouse_id, "Warehouse", business_key="name")
    if current_user["role"] == UserRole.WAREHOUSE_MANAGER and warehouse.get("manager_id") != current_user["sub"]:
        raise ForbiddenError("Not authorized to update this warehouse")

    update_data = validate_patch_payload(
        warehouse_data.model_dump(exclude_unset=True),
        required_fields={"name", "manager_id", "city", "state", "capacity_kg", "cold_storage_capacity_kg", "has_refrigeration", "is_active"},
        nullable_fields={"temperature_range_min", "temperature_range_max"},
        string_fields={"name": (2, 200), "city": (2, 120), "state": (2, 120)},
    )

    if "name" in update_data:
        existing = await db.warehouses.find_one({"name": update_data["name"], "_id": {"$ne": warehouse["_id"]}})
        if existing:
            raise ConflictError(f"Warehouse with name '{update_data['name']}' already exists")

    if "manager_id" in update_data:
        if current_user["role"] != UserRole.ADMIN:
            raise ForbiddenError("Only admins can reassign warehouse managers")
        if not ObjectId.is_valid(update_data["manager_id"]):
            raise ValidationError("Invalid manager ID")
        mgr = await db.users.find_one({"_id": ObjectId(update_data["manager_id"])})
        if not mgr:
            raise ValidationError("Manager not found")
        if mgr.get("role") not in (UserRole.WAREHOUSE_MANAGER, UserRole.ADMIN) or not mgr.get("is_active", True) or not mgr.get("is_approved", True):
            raise ValidationError("Assigned manager must be an active approved warehouse manager or admin")

    now = datetime.now(timezone.utc)
    update_data["updated_at"] = now

    async def transaction(session):
        current = await lock_warehouse(db, str(warehouse["_id"]), session)
        if current_user["role"] == UserRole.WAREHOUSE_MANAGER and current.get("manager_id") != current_user["sub"]:
            raise ForbiddenError("Warehouse manager assignment changed")
        if "manager_id" in update_data:
            await _claim_manager(db, update_data["manager_id"], session)
        if "name" in update_data:
            dup = await db.warehouses.find_one({"name": update_data["name"], "_id": {"$ne": current["_id"]}}, session=session)
            if dup:
                raise ConflictError(f"Warehouse with name '{update_data['name']}' already exists")

        breakdown = await occupied_inventory_breakdown(db, str(warehouse["_id"]), current, session)
        merged = {**current, **update_data}
        capacity = merged.get("capacity_kg")
        cold_capacity = merged.get("cold_storage_capacity_kg", 0)
        refrigerated = merged.get("has_refrigeration", False)
        if capacity is None or cold_capacity is None or Decimal(str(cold_capacity)) > Decimal(str(capacity)):
            raise ValidationError("Cold-storage capacity cannot exceed total warehouse capacity")
        if not refrigerated and "has_refrigeration" in update_data:
            if "temperature_range_min" not in update_data:
                merged["temperature_range_min"] = None
                update_data["temperature_range_min"] = None
            if "temperature_range_max" not in update_data:
                merged["temperature_range_max"] = None
                update_data["temperature_range_max"] = None

        t_min, t_max = merged.get("temperature_range_min"), merged.get("temperature_range_max")
        validate_temperature_range(
            t_min,
            t_max,
            required=refrigerated or t_min is not None or t_max is not None,
            enforce_tenth_precision=any(k in update_data for k in ("temperature_range_min", "temperature_range_max", "has_refrigeration")),
        )
        if cold_capacity > 0 and not refrigerated:
            raise ValidationError("Cold-storage capacity requires refrigeration")

        if breakdown["occupied_g"] > kilograms_to_grams(capacity):
            raise ConflictError("Capacity cannot be reduced below occupied stock")
        if breakdown["occupied_cold_g"] > kilograms_to_grams(cold_capacity):
            raise ConflictError("Cold-storage capacity cannot be reduced below occupied cold stock")
        if breakdown["occupied_cold_g"] > 0 and not refrigerated:
            raise ConflictError("Cannot disable refrigeration while cold stock is stored")

        if breakdown["occupied_cold_g"] > 0 and any(
            k in update_data for k in ("temperature_range_min", "temperature_range_max", "has_refrigeration")
        ):
            ok, _, reason = evaluate_shared_cold_zone(merged, breakdown["occupied_cold_produce_types"])
            if not ok:
                raise ConflictError(reason or "Updated temperature range conflicts with stored cold stock")

        await db.warehouses.update_one({"_id": current["_id"]}, {"$set": to_mongo(update_data)}, session=session)
        return await db.warehouses.find_one({"_id": current["_id"]}, session=session)

    updated = await run_in_txn(transaction)
    breakdown = await occupied_inventory_breakdown(db, str(updated["_id"]), updated)
    return to_response(WarehouseResponse, _apply_compatibility(updated, breakdown))
