from pydantic import BaseModel, Field
from typing import Optional
from datetime import datetime
from app.schemas.common import BaseSchema


class SensorReadingBase(BaseModel):
    shipment_id: str
    simulation_id: Optional[str] = None
    scenario: Optional[str] = None
    sequence: Optional[int] = None
    simulated_device_id: Optional[str] = None
    produce_type: Optional[str] = None
    temperature: Optional[float] = None
    humidity: Optional[float] = None
    timestamp: Optional[datetime] = None
    source: str = "SIMULATOR"
    is_simulated: bool = True
    simulated_delay: Optional[bool] = None
    configured_temp_min: Optional[float] = None
    configured_temp_max: Optional[float] = None
    configured_humidity_min: Optional[float] = None
    configured_humidity_max: Optional[float] = None
    temperature_status: Optional[str] = None
    humidity_status: Optional[str] = None
    threshold_source: Optional[str] = None
    sim_algo_version: Optional[int] = None
    status: str = "NORMAL"


class SensorReadingResponse(BaseSchema, SensorReadingBase):
    reading_id: Optional[str] = None
    created_at: Optional[datetime] = None


class SensorAlertBase(BaseModel):
    shipment_id: str
    simulation_id: Optional[str] = None
    last_simulation_id: Optional[str] = None
    session_count: int = 1
    reading_id: Optional[str] = None
    alert_type: str
    severity: str
    observed_value: Optional[float] = None
    configured_min: Optional[float] = None
    configured_max: Optional[float] = None
    status: str = "ACTIVE"
    acknowledged_by: Optional[str] = None
    acknowledged_at: Optional[datetime] = None
    corrective_action: Optional[str] = None


class SensorAlertResponse(BaseSchema, SensorAlertBase):
    alert_id: Optional[str] = None
    resolved_by: Optional[str] = None
    resolved_at: Optional[datetime] = None
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None
