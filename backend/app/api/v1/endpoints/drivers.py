from datetime import datetime, timezone
from typing import Optional, List
from bson import ObjectId
from fastapi import APIRouter, Depends, Query
from motor.motor_asyncio import AsyncIOMotorDatabase
from pydantic import BaseModel, Field, ConfigDict, field_validator

from app.core.access import claim_operational_user
from app.core.constants import DriverStatus, UserRole
from app.core.exceptions import ConflictError, ForbiddenError, NotFoundError, ValidationError
from app.core.permissions import get_current_user
from app.db.mongodb import get_database
from app.db.unit_of_work import run_in_txn
from app.schemas.validators import clean_schema_str, normalize_phone, validate_patch_payload
from app.utils.mongo import add_text_search, resolve_doc, to_mongo
from app.utils.serialization import to_response

router = APIRouter()


class DriverCreate(BaseModel):
    transporter_id: Optional[str] = None
    name: str = Field(...)
    phone: str = Field(...)
    city: str = Field(...)
    state: str = Field(...)
    model_config = ConfigDict(extra="forbid")

    @field_validator("name", mode="before")
    @classmethod
    def _clean_name(cls, v):
        return clean_schema_str(v, "name", min_length=2, max_length=120)

    @field_validator("phone", mode="before")
    @classmethod
    def _clean_phone(cls, v):
        return normalize_phone(v, required=True, schema_mode=True)

    @field_validator("city", mode="before")
    @classmethod
    def _clean_city(cls, v):
        return clean_schema_str(v, "city", min_length=2, max_length=120)

    @field_validator("state", mode="before")
    @classmethod
    def _clean_state(cls, v):
        return clean_schema_str(v, "state", min_length=2, max_length=120)


class DriverUpdate(BaseModel):
    name: Optional[str] = Field(None)
    phone: Optional[str] = Field(None)
    city: Optional[str] = Field(None)
    state: Optional[str] = Field(None)
    model_config = ConfigDict(extra="forbid")


class LinkDriverUserRequest(BaseModel):
    user_id: str
    model_config = ConfigDict(extra="forbid")

    @field_validator("user_id", mode="before")
    @classmethod
    def _clean_uid(cls, v):
        return clean_schema_str(v, "user_id", min_length=1, max_length=100)


class DriverResponse(BaseModel):
    assignable: bool = False
    id: str
    driver_id: str
    transporter_id: str
    transporter_name: Optional[str] = None
    user_id: Optional[str] = None
    user_email: Optional[str] = None
    name: str
    phone: str
    city: str
    state: str
    status: DriverStatus
    current_assignment: Optional[str] = None
    current_assignment_public_id: Optional[str] = None
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None


def generate_driver_id() -> str:
    import uuid
    return f"DRV-{uuid.uuid4().hex[:8].upper()}"


def _validate_merged_driver(merged: dict) -> None:
    for field in ("name", "city", "state"):
        val = merged.get(field)
        if not isinstance(val, str) or not (2 <= len(val.strip()) <= 120):
            raise ValidationError(f"{field} must be between 2 and 120 non-whitespace characters")
    normalize_phone(merged.get("phone"), required=True, schema_mode=False)


async def _enrich_drivers(db: AsyncIOMotorDatabase, drivers: list[dict]) -> list[dict]:
    t_oids = [ObjectId(d["transporter_id"]) for d in drivers if ObjectId.is_valid(d.get("transporter_id", ""))]
    u_oids = [ObjectId(d["user_id"]) for d in drivers if ObjectId.is_valid(d.get("user_id", ""))]
    s_oids = [ObjectId(d["current_assignment"]) for d in drivers if ObjectId.is_valid(d.get("current_assignment", ""))]
    t_map = {str(t["_id"]): t.get("company_name") for t in await db.transporters.find({"_id": {"$in": t_oids}}, {"company_name": 1}).to_list(None)} if t_oids else {}
    u_rows = await db.users.find({"_id": {"$in": u_oids}}, {"email": 1, "role": 1, "is_active": 1, "is_approved": 1}).to_list(None) if u_oids else []
    u_map = {str(u["_id"]): u for u in u_rows}
    s_map = {str(s["_id"]): s.get("shipment_id") for s in await db.shipments.find({"_id": {"$in": s_oids}}, {"shipment_id": 1}).to_list(None)} if s_oids else {}
    eligible = {
        uid for uid, u in u_map.items()
        if u.get("role") == UserRole.DRIVER.value and u.get("is_active", True) and u.get("is_approved", True)
    }
    enriched = []
    for d in drivers:
        uid = d.get("user_id")
        u = u_map.get(uid)
        enriched.append({
            **d,
            "transporter_name": t_map.get(d.get("transporter_id")),
            "user_email": u.get("email") if u else None,
            "current_assignment_public_id": s_map.get(d.get("current_assignment")),
            "assignable": d.get("status") == "AVAILABLE" and uid in eligible,
        })
    return enriched


@router.post("", response_model=DriverResponse)
async def create_driver(
    driver_data: DriverCreate,
    current_user: dict = Depends(get_current_user),
    db: AsyncIOMotorDatabase = Depends(get_database),
):
    if current_user["role"] not in [UserRole.TRANSPORTER, UserRole.ADMIN]:
        raise ForbiddenError("Only transporters or admins can create drivers")

    trans_id = driver_data.transporter_id
    if current_user["role"] == UserRole.TRANSPORTER:
        t_doc = await db.transporters.find_one({"user_id": current_user["sub"]})
        if not t_doc:
            raise ValidationError("Register your company in the Transporter Directory first")
        if trans_id and trans_id != str(t_doc["_id"]):
            raise ForbiddenError("Select your own transport company")
        trans_id = str(t_doc["_id"])

    if not trans_id or not ObjectId.is_valid(trans_id):
        raise ValidationError("Invalid transporter ID")

    transporter = await db.transporters.find_one({"_id": ObjectId(trans_id)})
    if not transporter:
        raise NotFoundError("Transporter", trans_id)
    if transporter.get("approval_status") in ("REJECTED", "SUSPENDED") or transporter.get("is_active") is False:
        raise ForbiddenError("Suspended or rejected transporter cannot register drivers")

    if current_user["role"] == UserRole.TRANSPORTER and transporter.get("user_id") != current_user["sub"]:
        raise ForbiddenError("Not authorized to add drivers for this transporter")

    driver_id = generate_driver_id()
    while await db.drivers.find_one({"driver_id": driver_id}):
        driver_id = generate_driver_id()

    now = datetime.now(timezone.utc)
    driver_doc = {
        "driver_id": driver_id,
        "transporter_id": trans_id,
        "user_id": None,
        **driver_data.model_dump(exclude={"transporter_id"}),
        "status": DriverStatus.AVAILABLE.value,
        "current_assignment": None,
        "created_at": now,
        "updated_at": now,
    }

    result = await db.drivers.insert_one(to_mongo(driver_doc))
    driver_doc["_id"] = result.inserted_id
    driver_doc["transporter_name"] = transporter.get("company_name")
    return to_response(DriverResponse, driver_doc)


@router.get("", response_model=List[DriverResponse])
async def list_drivers(
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    transporter_id: Optional[str] = None,
    status: Optional[DriverStatus] = None,
    current_user: dict = Depends(get_current_user),
    db: AsyncIOMotorDatabase = Depends(get_database),
    q: Optional[str] = None,
):
    if current_user["role"] not in [UserRole.ADMIN, UserRole.TRANSPORTER, UserRole.DRIVER]:
        raise ForbiddenError("Not authorized to view drivers")
    query = {}
    if current_user["role"] == UserRole.TRANSPORTER:
        t_doc = await db.transporters.find_one({"user_id": current_user["sub"]})
        if t_doc:
            query["transporter_id"] = str(t_doc["_id"])
        else:
            return []
    elif current_user["role"] == UserRole.DRIVER:
        query["user_id"] = current_user["sub"]
    elif transporter_id:
        if not ObjectId.is_valid(transporter_id):
            raise ValidationError("Invalid transporter ID")
        query["transporter_id"] = transporter_id

    if status:
        query["status"] = status.value if hasattr(status, "value") else str(status)
    if q:
        add_text_search(query, q, "name", "phone", "city", "driver_id")

    drivers = await db.drivers.find(query).sort([("created_at", -1), ("_id", -1)]).skip((page - 1) * page_size).limit(page_size).to_list(page_size)
    return [to_response(DriverResponse, d) for d in await _enrich_drivers(db, drivers)]


@router.get("/{driver_id}", response_model=DriverResponse)
async def get_driver(
    driver_id: str,
    current_user: dict = Depends(get_current_user),
    db: AsyncIOMotorDatabase = Depends(get_database),
):
    if current_user["role"] not in [UserRole.ADMIN, UserRole.TRANSPORTER, UserRole.DRIVER]:
        raise ForbiddenError("Not authorized to view drivers")
    driver = await resolve_doc(db.drivers, driver_id, "Driver", business_key="driver_id")

    if current_user["role"] == UserRole.TRANSPORTER:
        t_doc = await db.transporters.find_one({"user_id": current_user["sub"]})
        if not t_doc or driver["transporter_id"] != str(t_doc["_id"]):
            raise ForbiddenError("Not authorized to view this driver")
    elif current_user["role"] == UserRole.DRIVER:
        if driver.get("user_id") != current_user["sub"]:
            raise ForbiddenError("Not authorized to view this driver")

    enriched = await _enrich_drivers(db, [driver])
    return to_response(DriverResponse, enriched[0])


@router.patch("/{driver_id}", response_model=DriverResponse)
async def update_driver(
    driver_id: str,
    driver_data: DriverUpdate,
    current_user: dict = Depends(get_current_user),
    db: AsyncIOMotorDatabase = Depends(get_database),
):
    if current_user["role"] not in [UserRole.TRANSPORTER, UserRole.ADMIN]:
        raise ForbiddenError("Only transporters or admins can update drivers")

    driver = await resolve_doc(db.drivers, driver_id, "Driver", business_key="driver_id")
    if current_user["role"] == UserRole.TRANSPORTER:
        transporter = await db.transporters.find_one({"user_id": current_user["sub"]})
        if not transporter or driver["transporter_id"] != str(transporter["_id"]):
            raise ForbiddenError("Not authorized to update this driver")
        if transporter.get("approval_status") in ("REJECTED", "SUSPENDED") or transporter.get("is_active") is False:
            raise ForbiddenError("Suspended or rejected transporter cannot modify drivers")

    update_data = validate_patch_payload(
        driver_data.model_dump(exclude_unset=True),
        required_fields={"name", "phone", "city", "state"},
        string_fields={"name": (2, 120), "city": (2, 120), "state": (2, 120)},
    )
    if "phone" in update_data:
        update_data["phone"] = normalize_phone(update_data["phone"], required=True, schema_mode=False)

    async def transaction(session):
        current = await db.drivers.find_one({"_id": driver["_id"]}, session=session)
        if not current:
            raise NotFoundError("Driver", driver_id)
        merged = {**current, **update_data}
        _validate_merged_driver(merged)
        update_data["updated_at"] = datetime.now(timezone.utc)
        await db.drivers.update_one({"_id": current["_id"]}, {"$set": to_mongo(update_data)}, session=session)
        return await db.drivers.find_one({"_id": current["_id"]}, session=session)

    updated = await run_in_txn(transaction)
    return to_response(DriverResponse, (await _enrich_drivers(db, [updated]))[0])


@router.post("/{driver_id}/link-user", response_model=DriverResponse)
async def link_driver_user(
    driver_id: str,
    body: LinkDriverUserRequest,
    current_user: dict = Depends(get_current_user),
    db: AsyncIOMotorDatabase = Depends(get_database),
):
    """Link an existing registered DRIVER account to a transporter's driver record."""
    if current_user["role"] != UserRole.ADMIN:
        raise ForbiddenError("An administrator must approve driver account links")
    driver = await resolve_doc(db.drivers, driver_id, "Driver", business_key="driver_id")

    if driver.get("user_id") and driver["user_id"] != body.user_id:
        raise ConflictError("Driver profile is already linked to another user")

    if not ObjectId.is_valid(body.user_id):
        raise ValidationError("Invalid user ID")

    target_user = await db.users.find_one({"_id": ObjectId(body.user_id)})
    if not target_user:
        raise NotFoundError("User", body.user_id)

    if target_user.get("role") != UserRole.DRIVER or not target_user.get("is_approved", False) or not target_user.get("is_active", False):
        raise ValidationError("The target user account must possess the DRIVER role")

    existing_link = await db.drivers.find_one({"user_id": body.user_id, "_id": {"$ne": driver["_id"]}})
    if existing_link:
        raise ConflictError(f"This user account is already linked to driver {existing_link['driver_id']}")

    now = datetime.now(timezone.utc)

    async def transaction(session):
        await claim_operational_user(db, body.user_id, ["DRIVER"], session)
        claim = await db.drivers.update_one(
            {"_id": driver["_id"], "user_id": {"$in": [None, body.user_id]}},
            {"$set": {"user_id": body.user_id, "updated_at": now}},
            session=session,
        )
        if not claim.matched_count:
            raise ConflictError("Driver account link has changed")

    await run_in_txn(transaction)
    updated = await db.drivers.find_one({"_id": driver["_id"]})
    return to_response(DriverResponse, (await _enrich_drivers(db, [updated]))[0])
