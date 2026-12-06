from fastapi import APIRouter, Depends, Query
from motor.motor_asyncio import AsyncIOMotorDatabase
from pydantic import BaseModel, Field, ConfigDict
from typing import Optional, List
from datetime import datetime, date, timezone
from bson import ObjectId

from app.db.mongodb import get_database
from app.core.permissions import get_current_user
from app.core.exceptions import NotFoundError, ValidationError, ForbiddenError, ConflictError
from app.core.constants import VehicleCategory, VehicleType, VehicleStatus, UserRole
from app.utils.serialization import to_response
from app.utils.mongo import add_text_search, to_mongo, resolve_doc
from app.schemas.validators import validate_temperature_range, normalize_identifier

router = APIRouter()


class VehicleCreate(BaseModel):
    transporter_id: Optional[str] = None
    registration_number: str = Field(...)
    category: VehicleCategory
    vehicle_type: VehicleType
    max_payload_kg: float = Field(..., gt=0)
    refrigeration_available: bool = False
    temperature_min: Optional[float] = Field(None, ge=-50.0)
    temperature_max: Optional[float] = Field(None, ge=-50.0)
    model_config = ConfigDict(extra="forbid")


class VehicleUpdate(BaseModel):
    category: Optional[VehicleCategory] = None
    vehicle_type: Optional[VehicleType] = None
    max_payload_kg: Optional[float] = Field(None, gt=0)
    refrigeration_available: Optional[bool] = None
    temperature_min: Optional[float] = Field(None, ge=-50.0)
    temperature_max: Optional[float] = Field(None, ge=-50.0)
    model_config = ConfigDict(extra="forbid")


class VehicleResponse(BaseModel):
    id: str
    vehicle_id: str
    transporter_id: Optional[str] = None
    registration_number: str
    category: VehicleCategory
    vehicle_type: VehicleType
    max_payload_kg: float
    available_capacity_kg: float
    refrigeration_available: bool
    temperature_min: Optional[float] = None
    temperature_max: Optional[float] = None
    status: VehicleStatus
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None


def generate_vehicle_id() -> str:
    import uuid
    return f"VEH-{uuid.uuid4().hex[:8].upper()}"


@router.post("", response_model=VehicleResponse)
async def create_vehicle(
    vehicle_data: VehicleCreate,
    current_user: dict = Depends(get_current_user),
    db: AsyncIOMotorDatabase = Depends(get_database)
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
    
    if current_user["role"] == UserRole.TRANSPORTER and transporter.get("user_id") != current_user["sub"]:
        raise ForbiddenError("Not authorized to add vehicles for this transporter")
    
    clean_reg = normalize_identifier(vehicle_data.registration_number)
    existing = await db.vehicles.find_one({"registration_number": clean_reg})
    if existing:
        raise ConflictError(f"Vehicle with registration {clean_reg} is already registered")
    
    validate_temperature_range(vehicle_data.temperature_min, vehicle_data.temperature_max, vehicle_data.refrigeration_available)
    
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
    q: Optional[str] = None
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
        add_text_search(query, q, 'registration_number', 'category', 'vehicle_type')

    vehicles = await db.vehicles.find(query).sort([("created_at", -1), ("_id", -1)]).skip((page - 1) * page_size).limit(page_size).to_list(page_size)
    return [to_response(VehicleResponse, v) for v in vehicles]


@router.get("/{vehicle_id}", response_model=VehicleResponse)
async def get_vehicle(
    vehicle_id: str,
    current_user: dict = Depends(get_current_user),
    db: AsyncIOMotorDatabase = Depends(get_database)
):
    if current_user["role"] not in [UserRole.ADMIN, UserRole.TRANSPORTER]:
        raise ForbiddenError("Not authorized to view vehicles")
    vehicle = await resolve_doc(db.vehicles, vehicle_id, "Vehicle", business_key="vehicle_id")
    
    if current_user["role"] == UserRole.TRANSPORTER:
        t_doc = await db.transporters.find_one({"user_id": current_user["sub"]})
        if not t_doc or vehicle["transporter_id"] != str(t_doc["_id"]):
            raise ForbiddenError("Not authorized to view this vehicle")
    
    return to_response(VehicleResponse, vehicle)


@router.patch("/{vehicle_id}", response_model=VehicleResponse)
async def update_vehicle(
    vehicle_id: str,
    vehicle_data: VehicleUpdate,
    current_user: dict = Depends(get_current_user),
    db: AsyncIOMotorDatabase = Depends(get_database)
):
    if current_user["role"] not in [UserRole.TRANSPORTER, UserRole.ADMIN]:
        raise ForbiddenError("Only transporters or admins can update vehicles")

    vehicle = await resolve_doc(db.vehicles, vehicle_id, "Vehicle", business_key="vehicle_id")
    
    if current_user["role"] == UserRole.TRANSPORTER:
        transporter = await db.transporters.find_one({"user_id": current_user["sub"]})
        if not transporter or vehicle["transporter_id"] != str(transporter["_id"]):
            raise ForbiddenError("Not authorized to update this vehicle")
    
    update_data = vehicle_data.model_dump(exclude_unset=True)
    if not update_data:
        raise ValidationError("No valid fields to update")
    
    temp_min = update_data.get("temperature_min", vehicle.get("temperature_min"))
    temp_max = update_data.get("temperature_max", vehicle.get("temperature_max"))
    if any(update_data.get(key) is None for key in update_data if key not in ("temperature_min", "temperature_max")):
        raise ValidationError("Vehicle specifications cannot be null")
    validate_temperature_range(temp_min, temp_max, update_data.get("refrigeration_available", vehicle.get("refrigeration_available")))
    if "max_payload_kg" in update_data:
        update_data["available_capacity_kg"] = update_data["max_payload_kg"]
    
    update_data["updated_at"] = datetime.now(timezone.utc)
    
    # Crucial: to_mongo encodes datetime.date to datetime(UTC midnight)
    claim = await db.vehicles.update_one(
        {"_id": vehicle["_id"], "current_assignment": None, "status": {"$ne": "ASSIGNED"}, **{
            key: vehicle.get(key) for key in ("temperature_min", "temperature_max", "refrigeration_available")
        }},
        {"$set": to_mongo(update_data)}
    )
    
    if not claim.matched_count:
        raise ConflictError("Assigned or concurrently changed vehicle specifications cannot be updated")
    updated = await db.vehicles.find_one({"_id": vehicle["_id"]})
    return to_response(VehicleResponse, updated)
