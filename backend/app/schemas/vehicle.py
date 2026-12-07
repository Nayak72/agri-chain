from pydantic import BaseModel, ConfigDict, Field
from typing import Optional
from datetime import datetime
from app.schemas.common import BaseSchema
from app.schemas.validators import NonNegativeTradeWeight, VehiclePayloadWeight


class VehicleBase(BaseModel):
    transporter_id: str
    registration_number: str
    category: str
    vehicle_type: str
    max_payload_kg: VehiclePayloadWeight
    refrigeration_available: bool = False
    temperature_min: Optional[float] = None
    temperature_max: Optional[float] = None


class VehicleCreate(VehicleBase):
    model_config = ConfigDict(extra="forbid")


class VehicleUpdate(BaseModel):
    category: Optional[str] = None
    vehicle_type: Optional[str] = None
    max_payload_kg: Optional[VehiclePayloadWeight] = None
    available_capacity_kg: Optional[NonNegativeTradeWeight] = None
    refrigeration_available: Optional[bool] = None
    temperature_min: Optional[float] = None
    temperature_max: Optional[float] = None
    status: Optional[str] = None
    model_config = ConfigDict(extra="forbid")


class VehicleResponse(BaseSchema, VehicleBase):
    vehicle_id: str
    available_capacity_kg: float
    status: str
    created_at: datetime
    updated_at: datetime