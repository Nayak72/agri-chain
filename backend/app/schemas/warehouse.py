from pydantic import BaseModel, ConfigDict, Field
from typing import Optional
from datetime import datetime
from app.schemas.common import BaseSchema
from app.schemas.validators import WarehouseCapacityWeight, WarehouseColdCapacityWeight


class WarehouseBase(BaseModel):
    name: str = Field(...)
    manager_id: str
    city: str = Field(...)
    state: str = Field(...)
    capacity_kg: WarehouseCapacityWeight
    cold_storage_capacity_kg: WarehouseColdCapacityWeight = 0
    temperature_range_min: Optional[float] = None
    temperature_range_max: Optional[float] = None
    has_refrigeration: bool = False


class WarehouseCreate(WarehouseBase):
    model_config = ConfigDict(extra="forbid")


class WarehouseUpdate(BaseModel):
    name: Optional[str] = Field(None)
    manager_id: Optional[str] = None
    city: Optional[str] = Field(None)
    state: Optional[str] = Field(None)
    capacity_kg: Optional[WarehouseCapacityWeight] = None
    cold_storage_capacity_kg: Optional[WarehouseColdCapacityWeight] = None
    temperature_range_min: Optional[float] = None
    temperature_range_max: Optional[float] = None
    has_refrigeration: Optional[bool] = None
    is_active: Optional[bool] = None
    model_config = ConfigDict(extra="forbid")


class WarehouseResponse(BaseSchema, WarehouseBase):
    is_active: bool
    created_at: datetime
    updated_at: datetime