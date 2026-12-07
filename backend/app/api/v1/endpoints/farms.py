from datetime import datetime, timezone
from typing import Optional, List
from bson import ObjectId
from fastapi import APIRouter, Depends, Query
from motor.motor_asyncio import AsyncIOMotorDatabase
from pydantic import BaseModel, Field, ConfigDict, field_validator

from app.core.access import claim_operational_user
from app.core.constants import LedgerEventType, UserRole
from app.core.exceptions import ConflictError, ForbiddenError, ValidationError
from app.core.permissions import get_current_user
from app.db.mongodb import get_database
from app.db.unit_of_work import run_in_txn
from app.schemas.validators import (
    clean_optional_schema_str,
    clean_schema_str,
    normalize_pincode,
    validate_patch_payload,
)
from app.services.ledger_service import append_ledger_block
from app.utils.mongo import add_text_search, resolve_doc, to_mongo
from app.utils.serialization import to_response

router = APIRouter()


class FarmCreate(BaseModel):
    name: str = Field(...)
    city: str = Field(...)
    state: str = Field(...)
    pincode: str = Field(...)
    description: Optional[str] = Field(None)
    farmer_id: Optional[str] = None
    model_config = ConfigDict(extra="forbid")

    @field_validator("name", mode="before")
    @classmethod
    def _clean_name(cls, v):
        return clean_schema_str(v, "name", min_length=2, max_length=200)

    @field_validator("city", mode="before")
    @classmethod
    def _clean_city(cls, v):
        return clean_schema_str(v, "city", min_length=2, max_length=120)

    @field_validator("state", mode="before")
    @classmethod
    def _clean_state(cls, v):
        return clean_schema_str(v, "state", min_length=2, max_length=120)

    @field_validator("pincode", mode="before")
    @classmethod
    def _clean_pincode(cls, v):
        return normalize_pincode(v, schema_mode=True)

    @field_validator("description", mode="before")
    @classmethod
    def _clean_desc(cls, v):
        return clean_optional_schema_str(v, "description", max_length=1000)


class FarmUpdate(BaseModel):
    name: Optional[str] = Field(None)
    city: Optional[str] = Field(None)
    state: Optional[str] = Field(None)
    pincode: Optional[str] = Field(None)
    description: Optional[str] = Field(None)
    is_active: Optional[bool] = None
    model_config = ConfigDict(extra="forbid")


class FarmResponse(BaseModel):
    id: str
    farmer_id: str
    farmer_name: Optional[str] = None
    name: str
    city: str
    state: str
    pincode: str
    description: Optional[str] = None
    is_active: bool = True
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None


def _validate_merged_farm(merged: dict) -> None:
    for field, (mn, mx) in (("name", (2, 200)), ("city", (2, 120)), ("state", (2, 120))):
        val = merged.get(field)
        if not isinstance(val, str) or len(val.strip()) < mn or len(val.strip()) > mx:
            raise ValidationError(f"{field} must contain between {mn} and {mx} non-whitespace characters")
    normalize_pincode(merged.get("pincode"), schema_mode=False)
    if not isinstance(merged.get("is_active"), bool):
        raise ValidationError("is_active must be a boolean")


@router.post("", response_model=FarmResponse)
async def create_farm(
    farm_data: FarmCreate,
    current_user: dict = Depends(get_current_user),
    db: AsyncIOMotorDatabase = Depends(get_database),
):
    if current_user["role"] not in [UserRole.FARMER, UserRole.ADMIN]:
        raise ForbiddenError("Only farmers or admins can create farms")

    if current_user["role"] == UserRole.FARMER:
        farmer_id = current_user["sub"]
    else:
        farmer_id = farm_data.farmer_id
        if not farmer_id:
            raise ValidationError("farmer_id is required when admin creates a farm")
        if not ObjectId.is_valid(farmer_id):
            raise ValidationError("Invalid farmer ID")
        farmer = await db.users.find_one({"_id": ObjectId(farmer_id), "role": UserRole.FARMER})
        if not farmer or not farmer.get("is_active", True) or not farmer.get("is_approved", True):
            raise ValidationError("Specified user is not a valid active farmer")

    existing = await db.farms.find_one({"farmer_id": farmer_id, "name": farm_data.name})
    if existing:
        raise ConflictError(f"A farm named '{farm_data.name}' already exists for this farmer")

    dump = farm_data.model_dump(exclude_unset=True)
    dump.pop("farmer_id", None)

    farm_doc = {
        "farmer_id": farmer_id,
        **dump,
        "name": farm_data.name,
        "city": farm_data.city,
        "state": farm_data.state,
        "pincode": farm_data.pincode,
        "is_active": True,
        "created_at": datetime.now(timezone.utc),
        "updated_at": datetime.now(timezone.utc),
    }

    async def transaction(session):
        if farmer_id:
            await claim_operational_user(db, farmer_id, ["FARMER"], session)
        dup = await db.farms.find_one({"farmer_id": farmer_id, "name": farm_data.name}, session=session)
        if dup:
            raise ConflictError(f"A farm named '{farm_data.name}' already exists for this farmer")
        result = await db.farms.insert_one(to_mongo(farm_doc), session=session)
        await append_ledger_block(
            db, event_type=LedgerEventType.FARM_CREATED, entity_type="FARM",
            entity_id=str(result.inserted_id), actor_id=current_user["sub"], actor_role=current_user["role"],
            event_summary="Farm registered", payload={"farmer_id": farmer_id}, session=session,
        )
        return result

    result = await run_in_txn(transaction)
    farm_doc["_id"] = result.inserted_id
    return to_response(FarmResponse, farm_doc)


@router.get("", response_model=List[FarmResponse])
async def list_farms(
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    is_active: Optional[bool] = None,
    current_user: dict = Depends(get_current_user),
    db: AsyncIOMotorDatabase = Depends(get_database),
    q: Optional[str] = None,
):
    query = {}
    if current_user["role"] == UserRole.FARMER:
        query["farmer_id"] = current_user["sub"]
    elif current_user["role"] != UserRole.ADMIN:
        raise ForbiddenError("Not authorized to list farms")

    if is_active is not None:
        query["is_active"] = is_active
    if q:
        add_text_search(query, q, "name", "city", "state")

    farms = await db.farms.find(query).sort([("created_at", -1), ("_id", -1)]).skip((page - 1) * page_size).limit(page_size).to_list(page_size)
    farmer_oids = [ObjectId(f["farmer_id"]) for f in farms if ObjectId.is_valid(f.get("farmer_id", ""))]
    farmers_map = {str(u["_id"]): u.get("full_name") for u in await db.users.find({"_id": {"$in": farmer_oids}}, {"full_name": 1}).to_list(None)} if farmer_oids else {}
    return [to_response(FarmResponse, {**f, "farmer_name": farmers_map.get(f.get("farmer_id"))}) for f in farms]


@router.get("/{farm_id}", response_model=FarmResponse)
async def get_farm(
    farm_id: str,
    current_user: dict = Depends(get_current_user),
    db: AsyncIOMotorDatabase = Depends(get_database),
):
    farm = await resolve_doc(db.farms, farm_id, "Farm")

    role = current_user["role"]
    if role == UserRole.FARMER and farm["farmer_id"] != current_user["sub"]:
        raise ForbiddenError("Not authorized to view this farm")
    if role == UserRole.BUYER:
        orders = await db.purchase_orders.find({"buyer_id": current_user["sub"]}, {"batch_id": 1}).to_list(None)
        order_batch_ids = [ObjectId(o["batch_id"]) for o in orders if ObjectId.is_valid(o.get("batch_id", ""))]
        relevant = await db.produce_batches.find_one({"farm_id": str(farm["_id"]), "$or": [
            {"status": "AT_WAREHOUSE"}, {"_id": {"$in": order_batch_ids}},
        ]})
        if not relevant:
            raise ForbiddenError("Not authorized to view this farm")
    elif role not in (UserRole.ADMIN, UserRole.FARMER):
        raise ForbiddenError("Not authorized to view this farm")

    farmer_name = None
    if ObjectId.is_valid(farm.get("farmer_id", "")):
        farmer = await db.users.find_one({"_id": ObjectId(farm["farmer_id"])}, {"full_name": 1})
        farmer_name = farmer.get("full_name") if farmer else None
    return to_response(FarmResponse, {**farm, "farmer_name": farmer_name})


@router.patch("/{farm_id}", response_model=FarmResponse)
async def update_farm(
    farm_id: str,
    farm_data: FarmUpdate,
    current_user: dict = Depends(get_current_user),
    db: AsyncIOMotorDatabase = Depends(get_database),
):
    if current_user["role"] not in [UserRole.FARMER, UserRole.ADMIN]:
        raise ForbiddenError("Only farmers or admins can update farms")

    farm = await resolve_doc(db.farms, farm_id, "Farm")
    if current_user["role"] == UserRole.FARMER and farm["farmer_id"] != current_user["sub"]:
        raise ForbiddenError("Not authorized to update this farm")

    update_data = validate_patch_payload(
        farm_data.model_dump(exclude_unset=True),
        required_fields={"name", "city", "state", "pincode", "is_active"},
        nullable_fields={"description"},
        string_fields={"name": (2, 200), "city": (2, 120), "state": (2, 120), "pincode": (6, 6), "description": (0, 1000)},
    )
    if "pincode" in update_data:
        update_data["pincode"] = normalize_pincode(update_data["pincode"], schema_mode=False)

    async def transaction(session):
        current = await db.farms.find_one({"_id": farm["_id"]}, session=session)
        if not current:
            raise ConflictError("Farm no longer exists")
        merged = {**current, **update_data}
        _validate_merged_farm(merged)
        if "name" in update_data:
            existing = await db.farms.find_one(
                {"farmer_id": current["farmer_id"], "name": update_data["name"], "_id": {"$ne": current["_id"]}},
                session=session,
            )
            if existing:
                raise ConflictError(f"A farm named '{update_data['name']}' already exists for this farmer")
        update_data["updated_at"] = datetime.now(timezone.utc)
        await db.farms.update_one({"_id": current["_id"]}, {"$set": to_mongo(update_data)}, session=session)
        await append_ledger_block(
            db, event_type=LedgerEventType.FARM_UPDATED, entity_type="FARM",
            entity_id=str(current["_id"]), actor_id=current_user["sub"], actor_role=current_user["role"],
            event_summary="Farm updated", payload={"fields": sorted(update_data.keys() - {"updated_at"})}, session=session,
        )

    await run_in_txn(transaction)
    updated = await db.farms.find_one({"_id": farm["_id"]})
    return to_response(FarmResponse, updated)
