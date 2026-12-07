from datetime import datetime, timezone
from typing import Optional, List
from bson import ObjectId
from fastapi import APIRouter, Depends, Query
from motor.motor_asyncio import AsyncIOMotorDatabase
from pydantic import BaseModel, Field, ConfigDict, field_validator

from app.core.constants import UserRole, VehicleCategory, VehicleStatus, VehicleType
from app.core.exceptions import ConflictError, ForbiddenError, NotFoundError, ValidationError
from app.core.permissions import get_current_user
from app.db.mongodb import get_database
from app.schemas.validators import (
    MAX_VEHICLE_PAYLOAD_KG,
    VehiclePayloadWeight,
    clean_schema_str,
    normalize_identifier,
    parse_temperature_c,
    parse_whole_gram_kg,
    validate_patch_payload,
    validate_temperature_range,
)
from app.utils.mongo import add_text_search, resolve_doc, to_mongo
from app.utils.serialization import to_response

router = APIRouter()


class VehicleCreate(BaseModel):
    transporter_id: Optional[str] = None
    registration_number: str = Field(...)
    category: VehicleCategory
    vehicle_type: VehicleType
    max_payload_kg: VehiclePayloadWeight
    refrigeration_available: bool = False
    temperature_min: Optional[float] = None
    temperature_max: Optional[float] = None
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    @field_validator("registration_number", mode="before")
    @classmethod
    def _clean_reg(cls, v):
        return clean_schema_str(v, "registration_number", min_length=4, max_length=32)

    @field_validator("temperature_min", "temperature_max", mode="before")
    @classmethod
    def _clean_temp(cls, v, info):
        return parse_temperature_c(v, field_name=info.field_name, enforce_tenth_precision=True)


class VehicleUpdate(BaseModel):
    category: Optional[VehicleCategory] = None
    vehicle_type: Optional[VehicleType] = None
    max_payload_kg: Optional[float] = None
    refrigeration_available: Optional[bool] = None
    temperature_min: Optional[float] = None
    temperature_max: Optional[float] = None
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    @field_validator("max_payload_kg", mode="before")
    @classmethod
    def _clean_payload(cls, v):
        if v is None:
            return None
        return parse_whole_gram_kg(v, allow_zero=False, max_kg=MAX_VEHICLE_PAYLOAD_KG, field_name="max_payload_kg")

    @field_validator("temperature_min", "temperature_max", mode="before")
    @classmethod
    def _clean_temp(cls, v, info):
        return parse_temperature_c(v, field_name=info.field_name, enforce_tenth_precision=True)


class VehicleResponse(BaseModel):
    id: str
    vehicle_id: str
    transporter_id: Optional[str] = None
    transporter_name: Optional[str] = None
    registration_number: str
    category: VehicleCategory
    vehicle_type: VehicleType
    max_payload_kg: float
    available_capacity_kg: float
    refrigeration_available: bool
    temperature_min: Optional[float] = None
    temperature_max: Optional[float] = None
    status: VehicleStatus
    current_assignment: Optional[str] = None
    current_assignment_public_id: Optional[str] = None
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None


def generate_vehicle_id() -> str:
    import uuid
    return f"VEH-{uuid.uuid4().hex[:8].upper()}"


async def _enrich_vehicles(db: AsyncIOMotorDatabase, vehicles: list[dict]) -> list[dict]:
    t_oids = [ObjectId(v["transporter_id"]) for v in vehicles if ObjectId.is_valid(v.get("transporter_id", ""))]
    s_oids = [ObjectId(v["current_assignment"]) for v in vehicles if ObjectId.is_valid(v.get("current_assignment", ""))]
    t_map = {str(t["_id"]): t.get("company_name") for t in await db.transporters.find({"_id": {"$in": t_oids}}, {"company_name": 1}).to_list(None)} if t_oids else {}
    s_map = {str(s["_id"]): s.get("shipment_id") for s in await db.shipments.find({"_id": {"$in": s_oids}}, {"shipment_id": 1}).to_list(None)} if s_oids else {}
    return [
        {
            **v,
            "transporter_name": t_map.get(v.get("transporter_id")),
            "current_assignment_public_id": s_map.get(v.get("current_assignment")),
        }
        for v in vehicles
    ]


@router.post("", response_model=VehicleResponse)
async def create_vehicle(
    vehicle_data: VehicleCreate,
    current_user: dict = Depends(get_current_user),
    db: AsyncIOMotorDatabase = Depends(get_database),
):
    if current_user["role"] not in [UserRole.TRANSPORTER, UserRole.ADMIN]:
        raise ForbiddenError("Only transporters or admins can register vehicles")

    trans_id = vehicle_data.transporter_id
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
        raise ForbiddenError("Suspended or rejected transporter cannot register vehicles")

    if current_user["role"] == UserRole.TRANSPORTER and transporter.get("user_id") != current_user["sub"]:
        raise ForbiddenError("Not authorized to add vehicles for this transporter")

    clean_reg = normalize_identifier(vehicle_data.registration_number)
    existing = await db.vehicles.find_one({"registration_number": clean_reg})
    if existing:
        raise ConflictError(f"Vehicle with registration {clean_reg} is already registered")

    validate_temperature_range(
        vehicle_data.temperature_min,
        vehicle_data.temperature_max,
        vehicle_data.refrigeration_available,
        enforce_tenth_precision=True,
    )

    vehicle_id = generate_vehicle_id()
    while await db.vehicles.find_one({"vehicle_id": vehicle_id}):
        vehicle_id = generate_vehicle_id()

    now = datetime.now(timezone.utc)
    vehicle_doc = {
        **vehicle_data.model_dump(),
        "vehicle_id": vehicle_id,
        "transporter_id": trans_id,
        "registration_number": clean_reg,
        "available_capacity_kg": vehicle_data.max_payload_kg,
        "status": VehicleStatus.AVAILABLE.value,
        "created_at": now,
        "updated_at": now,
    }

    result = await db.vehicles.insert_one(to_mongo(vehicle_doc))
    vehicle_doc["_id"] = result.inserted_id
    vehicle_doc["transporter_name"] = transporter.get("company_name")
    return to_response(VehicleResponse, vehicle_doc)


@router.get("", response_model=List[VehicleResponse])
async def list_vehicles(
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    transporter_id: Optional[str] = None,
    category: Optional[VehicleCategory] = None,
    status: Optional[VehicleStatus] = None,
    current_user: dict = Depends(get_current_user),
    db: AsyncIOMotorDatabase = Depends(get_database),
    q: Optional[str] = None,
):
    if current_user["role"] not in [UserRole.ADMIN, UserRole.TRANSPORTER]:
        raise ForbiddenError("Not authorized to view vehicles")
    query = {}
    if current_user["role"] == UserRole.TRANSPORTER:
        t_doc = await db.transporters.find_one({"user_id": current_user["sub"]})
        if t_doc:
            query["transporter_id"] = str(t_doc["_id"])
        else:
            return []
    elif transporter_id:
        if not ObjectId.is_valid(transporter_id):
            raise ValidationError("Invalid transporter ID")
        query["transporter_id"] = transporter_id

    if category:
        query["category"] = category.value if hasattr(category, "value") else str(category)
    if status:
        query["status"] = status.value if hasattr(status, "value") else str(status)
    if q:
        add_text_search(query, q, "registration_number", "category", "vehicle_type", "vehicle_id")

    vehicles = await db.vehicles.find(query).sort([("created_at", -1), ("_id", -1)]).skip((page - 1) * page_size).limit(page_size).to_list(page_size)
    return [to_response(VehicleResponse, v) for v in await _enrich_vehicles(db, vehicles)]


@router.get("/{vehicle_id}", response_model=VehicleResponse)
async def get_vehicle(
    vehicle_id: str,
    current_user: dict = Depends(get_current_user),
    db: AsyncIOMotorDatabase = Depends(get_database),
):
    if current_user["role"] not in [UserRole.ADMIN, UserRole.TRANSPORTER]:
        raise ForbiddenError("Not authorized to view vehicles")
    vehicle = await resolve_doc(db.vehicles, vehicle_id, "Vehicle", business_key="vehicle_id")

    if current_user["role"] == UserRole.TRANSPORTER:
        t_doc = await db.transporters.find_one({"user_id": current_user["sub"]})
        if not t_doc or vehicle["transporter_id"] != str(t_doc["_id"]):
            raise ForbiddenError("Not authorized to view this vehicle")

    return to_response(VehicleResponse, (await _enrich_vehicles(db, [vehicle]))[0])


@router.patch("/{vehicle_id}", response_model=VehicleResponse)
async def update_vehicle(
    vehicle_id: str,
    vehicle_data: VehicleUpdate,
    current_user: dict = Depends(get_current_user),
    db: AsyncIOMotorDatabase = Depends(get_database),
):
    if current_user["role"] not in [UserRole.TRANSPORTER, UserRole.ADMIN]:
        raise ForbiddenError("Only transporters or admins can update vehicles")

    vehicle = await resolve_doc(db.vehicles, vehicle_id, "Vehicle", business_key="vehicle_id")

    if current_user["role"] == UserRole.TRANSPORTER:
        transporter = await db.transporters.find_one({"user_id": current_user["sub"]})
        if not transporter or vehicle["transporter_id"] != str(transporter["_id"]):
            raise ForbiddenError("Not authorized to update this vehicle")
        if transporter.get("approval_status") in ("REJECTED", "SUSPENDED") or transporter.get("is_active") is False:
            raise ForbiddenError("Suspended or rejected transporter cannot modify vehicles")

    update_data = validate_patch_payload(
        vehicle_data.model_dump(exclude_unset=True),
        required_fields={"category", "vehicle_type", "max_payload_kg", "refrigeration_available"},
        nullable_fields={"temperature_min", "temperature_max"},
    )
    refrigerated = update_data.get("refrigeration_available", vehicle.get("refrigeration_available", False))
    temp_min = update_data.get("temperature_min", vehicle.get("temperature_min"))
    temp_max = update_data.get("temperature_max", vehicle.get("temperature_max"))
    if not refrigerated:
        if "temperature_min" not in update_data and "refrigeration_available" in update_data:
            temp_min = None
            update_data["temperature_min"] = None
        if "temperature_max" not in update_data and "refrigeration_available" in update_data:
            temp_max = None
            update_data["temperature_max"] = None
    validate_temperature_range(temp_min, temp_max, refrigerated, enforce_tenth_precision=True)

    if "max_payload_kg" in update_data:
        update_data["available_capacity_kg"] = update_data["max_payload_kg"]

    update_data["updated_at"] = datetime.now(timezone.utc)

    claim = await db.vehicles.update_one(
        {"_id": vehicle["_id"], "current_assignment": None, "status": {"$ne": "ASSIGNED"}, **{
            key: vehicle.get(key) for key in ("temperature_min", "temperature_max", "refrigeration_available")
        }},
        {"$set": to_mongo(update_data)},
    )

    if not claim.matched_count:
        raise ConflictError("Assigned or concurrently changed vehicle specifications cannot be updated")
    updated = await db.vehicles.find_one({"_id": vehicle["_id"]})
    return to_response(VehicleResponse, (await _enrich_vehicles(db, [updated]))[0])
