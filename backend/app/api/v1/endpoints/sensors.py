import hashlib
import inspect
import json
import uuid
from typing import Annotated, Optional, List
from datetime import datetime, timezone, timedelta
from fastapi import APIRouter, Depends, Query, Request, Response
from motor.motor_asyncio import AsyncIOMotorDatabase
from pydantic import BaseModel, BeforeValidator, Field, ConfigDict
from bson import ObjectId
from pymongo import ReturnDocument

from app.db.mongodb import get_database, supports_transactions
from app.core.permissions import get_current_user, enforce_permission, has_permission
from app.core.exceptions import NotFoundError, ValidationError, ForbiddenError, ConflictError
from app.core.constants import (
    UserRole, AlertSeverity, AlertStatus,
    SensorScenario, PRODUCE_HANDLING_PROFILES, ShipmentStatus
)
from app.schemas.validators import clean_schema_str
from app.services.ledger_service import append_ledger_block
from app.core.constants import LedgerEventType
from app.db.unit_of_work import run_in_txn
from app.services.sensor_simulator import generate_stateless_reading, classify_reading_detailed
from app.services.simulation_worker import get_worker_health
from app.utils.serialization import to_response
from app.utils.mongo import to_mongo, resolve_doc
from app.core.access import assert_carrier_operational, assert_can_view_shipment

router = APIRouter()


class SensorReadingResponse(BaseModel):
    id: str
    reading_id: Optional[str] = None
    shipment_id: str
    simulation_id: Optional[str] = None
    scenario: Optional[str] = None
    sequence: Optional[int] = None
    execution_mode: Optional[str] = None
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


class SensorAlertResponse(BaseModel):
    id: str
    alert_id: Optional[str] = None
    shipment_id: str
    shipment_public_id: Optional[str] = None
    simulation_id: Optional[str] = None
    last_simulation_id: Optional[str] = None
    session_count: int = 1
    session_ids: List[str] = Field(default_factory=list)
    reading_id: Optional[str] = None
    alert_type: str = "EXCURSION"
    severity: str = "WARNING"
    latest_reading_id: Optional[str] = None
    latest_observed_value: Optional[float] = None
    peak_excursion: Optional[float] = None
    last_observed_at: Optional[datetime] = None
    escalated_at: Optional[datetime] = None
    observed_value: Optional[float] = None
    configured_min: Optional[float] = None
    configured_max: Optional[float] = None
    status: str = "ACTIVE"
    acknowledged_by: Optional[str] = None
    acknowledged_by_name: Optional[str] = None
    acknowledged_at: Optional[datetime] = None
    resolved_by: Optional[str] = None
    resolved_by_name: Optional[str] = None
    resolved_at: Optional[datetime] = None
    corrective_action: Optional[str] = None
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None


class AlertResolve(BaseModel):
    corrective_action: Annotated[str, BeforeValidator(lambda v: clean_schema_str(v, "corrective_action", 1, 500))]
    model_config = ConfigDict(extra="forbid")


class ReadingRequest(BaseModel):
    operation_id: Optional[str] = Field(None, min_length=1, max_length=100)
    scenario: SensorScenario = SensorScenario.NORMAL
    session_id: Optional[str] = None
    model_config = ConfigDict(extra="forbid")


class SimulationStart(BaseModel):
    scenario: SensorScenario = SensorScenario.NORMAL
    seed: str = Field(default="agrichain", min_length=1, max_length=100)
    interval_seconds: int = Field(default=60, ge=1, le=3600)
    playback_speed: float = Field(default=1.0, ge=0.1, le=60, allow_inf_nan=False)
    auto_play: bool = False
    model_config = ConfigDict(extra="forbid")


async def _simulation_shipment(db, shipment_id, user):
    shipment = await resolve_doc(db.shipments, shipment_id, "Shipment", business_key="shipment_id")
    await assert_can_view_shipment(db, user, shipment)
    await assert_carrier_operational(db, user)
    enforce_permission(user, "sensors:simulate")
    return shipment


def _serialize_session_doc(doc: dict) -> dict:
    return {key: value for key, value in doc.items() if key != "_id"}


@router.get("/capabilities")
async def get_simulation_capabilities(
    request: Request = None,
    current_user: dict = Depends(get_current_user),
    db: AsyncIOMotorDatabase = Depends(get_database),
):
    app = getattr(request, "app", None) if request is not None else None
    app_state = getattr(app, "state", None) if app is not None else None
    tx_supported = (
        bool(getattr(app_state, "supports_transactions", False))
        if app_state is not None and hasattr(app_state, "supports_transactions")
        else supports_transactions()
    )
    worker = get_worker_health(app)
    driver_profile_linked = None
    if current_user.get("role") == UserRole.DRIVER:
        driver_profile_linked = bool(
            await db.drivers.find_one({"user_id": current_user["sub"]}, {"_id": 1})
        )

    permitted = has_permission(current_user.get("role"), "sensors:simulate") and driver_profile_linked is not False
    return {
        "user_can_simulate": permitted,
        "manual_simulation_available": bool(tx_supported and permitted),
        "automatic_simulation_available": bool(
            tx_supported and permitted and worker["worker_running"] and worker["worker_healthy"]
        ),
        "worker_running": worker["worker_running"],
        "worker_healthy": worker["worker_healthy"],
        "transactions_supported": tx_supported,
        "worker_last_heartbeat_at": worker["worker_last_heartbeat_at"],
        "worker_last_success_at": worker["worker_last_success_at"],
        "worker_last_error": "Worker temporarily unavailable" if worker["worker_last_error"] else None,
        "worker_restart_count": worker["worker_restart_count"],
        "driver_profile_linked": driver_profile_linked,
    }


async def _booking_temperature_range(db, shipment, session=None):
    configured_range = None
    if shipment.get("booking_id"):
        booking = await resolve_doc(db.freight_bookings, shipment["booking_id"], "Freight Booking", business_key="booking_id", session=session)
        if booking.get("refrigeration_required"):
            low, high = booking.get("temperature_min"), booking.get("temperature_max")
            if low is None or high is None or low >= high:
                raise ConflictError("Refrigerated booking has invalid temperature requirements")
            batch_ids = shipment.get("batch_ids", [])
            if batch_ids:
                batch = await resolve_doc(db.produce_batches, batch_ids[0], "Batch", business_key="batch_id", session=session)
                profile = PRODUCE_HANDLING_PROFILES.get(batch.get("produce_type"))
                if profile and (low < profile["min_temp_c"] or high > profile["max_temp_c"]):
                    raise ConflictError("Booking temperatures conflict with the produce handling profile")
            if shipment.get("vehicle_id"):
                vehicle = await resolve_doc(db.vehicles, shipment["vehicle_id"], "Vehicle", business_key="vehicle_id", session=session)
                if (not vehicle.get("refrigeration_available") or vehicle.get("temperature_min") is None
                        or vehicle.get("temperature_max") is None or vehicle["temperature_min"] > low
                        or vehicle["temperature_max"] < high):
                    raise ConflictError("Vehicle cannot maintain the booking temperature range")
            configured_range = [low, high]
    return configured_range


@router.post("/shipments/{shipment_id}/simulation/sessions")
async def start_simulation(
    shipment_id: str,
    data: SimulationStart,
    current_user: dict = Depends(get_current_user),
    db: AsyncIOMotorDatabase = Depends(get_database),
    request: Request = None,
):
    shipment = await _simulation_shipment(db, shipment_id, current_user)
    if data.auto_play and request is not None:
        app_state = getattr(request.app, "state", None)
        tx_ok = bool(getattr(app_state, "supports_transactions", False))
        worker = get_worker_health(request.app)
        if not tx_ok or not worker["worker_running"] or not worker["worker_healthy"]:
            raise ConflictError("Automatic playback is unavailable because the background worker is not running")

    now = datetime.now(timezone.utc)

    async def transaction(session):
        # A shared shipment write serializes creation with other sessions and state changes.
        claimed = await db.shipments.update_one(
            {"_id": shipment["_id"], "status": "IN_TRANSIT"},
            {"$set": {"updated_at": now}},
            session=session,
        )
        if not claimed.matched_count:
            raise ConflictError("Simulations can only run in transit")
        active = await db.simulation_sessions.find_one(
            {"shipment_id": str(shipment["_id"]), "state": {"$in": ["RUNNING", "PAUSED"]}},
            session=session,
        )
        if active:
            raise ConflictError("Stop the existing simulation before starting another")
        configured_range = await _booking_temperature_range(db, shipment, session)
        doc = {
            "monitoring_mode": "REFRIGERATED" if configured_range else "ENVIRONMENTAL",
            "sim_algo_version": 2,
            "simulation_id": f"SIM-{uuid.uuid4().hex.upper()}",
            "shipment_id": str(shipment["_id"]),
            "scenario": data.scenario.value,
            "temperature_range": configured_range,
            "threshold_source": "BOOKING_OVERRIDE" if configured_range else "PRODUCE_PROFILE",
            "seed": data.seed,
            "sequence": 0,
            "state": "RUNNING",
            "interval_seconds": data.interval_seconds,
            "simulated_elapsed_seconds": 0,
            "playback_speed": data.playback_speed,
            "auto_play": bool(data.auto_play),
            "auto_play_started_by": current_user["sub"] if data.auto_play else None,
            "auto_next_at": now if data.auto_play else None,
            "auto_lease_owner": None,
            "auto_lease_until": None,
            "auto_error": None,
            "created_by": current_user["sub"],
            "started_at": now,
            "created_at": now,
            "updated_at": now,
        }
        await db.simulation_sessions.insert_one(doc, session=session)
        return _serialize_session_doc(doc)

    return await run_in_txn(transaction)


@router.get("/shipments/{shipment_id}/simulation/sessions")
async def list_simulation_sessions(
    shipment_id: str,
    current_user: dict = Depends(get_current_user),
    db: AsyncIOMotorDatabase = Depends(get_database),
):
    shipment = await resolve_doc(db.shipments, shipment_id, "Shipment", business_key="shipment_id")
    await assert_can_view_shipment(db, current_user, shipment)
    identifiers = [str(shipment["_id"])]
    if shipment.get("shipment_id"):
        identifiers.append(shipment["shipment_id"])
    sessions = (
        await db.simulation_sessions.find({"shipment_id": {"$in": identifiers}})
        .sort("created_at", -1)
        .limit(50)
        .to_list(50)
    )
    return [_serialize_session_doc(item) for item in sessions]


@router.post("/shipments/{shipment_id}/simulation/sessions/{simulation_id}/{action}")
async def control_simulation(
    shipment_id: str,
    simulation_id: str,
    action: str,
    current_user: dict = Depends(get_current_user),
    db: AsyncIOMotorDatabase = Depends(get_database),
    request: Request = None,
):
    shipment = await _simulation_shipment(db, shipment_id, current_user)
    transitions = {
        "pause": ("RUNNING", "PAUSED"),
        "resume": ("PAUSED", "RUNNING"),
        "stop": (("RUNNING", "PAUSED"), "STOPPED"),
        "auto-start": ("RUNNING", "RUNNING"),
        "auto-stop": (("RUNNING", "PAUSED"), None),
    }
    if action not in transitions:
        raise ValidationError("Unknown simulation control")
    if action == "auto-start" and request is not None:
        app_state = getattr(request.app, "state", None)
        tx_ok = bool(getattr(app_state, "supports_transactions", False))
        worker = get_worker_health(request.app)
        if not tx_ok or not worker["worker_running"] or not worker["worker_healthy"]:
            raise ConflictError("Automatic playback is unavailable because the background worker is not running")

    expected, target = transitions[action]
    expected_states = list(expected) if isinstance(expected, tuple) else [expected]
    now = datetime.now(timezone.utc)
    identifiers = [str(shipment["_id"])]
    if shipment.get("shipment_id"):
        identifiers.append(shipment["shipment_id"])

    async def transaction(session):
        if action == "stop":
            existing = await db.simulation_sessions.find_one(
                {"shipment_id": {"$in": identifiers}, "simulation_id": simulation_id},
                session=session,
            )
            if not existing:
                raise ConflictError("Simulation not found or state has changed")
            if existing.get("state") == "STOPPED":
                return _serialize_session_doc(existing)
            fresh_shipment = await db.shipments.find_one({"_id": shipment["_id"]}, session=session)
            in_transit = bool(fresh_shipment and fresh_shipment.get("status") == "IN_TRANSIT")
            stop_fields = {
                "state": "STOPPED",
                "auto_play": False,
                "auto_next_at": None,
                "auto_lease_owner": None,
                "auto_lease_until": None,
                "updated_at": now,
                "stopped_at": now,
                "stop_reason": "USER_STOPPED" if in_transit else "SHIPMENT_NO_LONGER_IN_TRANSIT",
            }
            updated = await db.simulation_sessions.find_one_and_update(
                {"_id": existing["_id"], "state": {"$in": expected_states}},
                {"$set": stop_fields},
                session=session,
                return_document=ReturnDocument.AFTER,
            )
            if not updated:
                latest = await db.simulation_sessions.find_one({"_id": existing["_id"]}, session=session)
                if latest and latest.get("state") == "STOPPED":
                    return _serialize_session_doc(latest)
                raise ConflictError("Simulation not found or state has changed")
            return _serialize_session_doc(updated)

        claimed = await db.shipments.update_one(
            {"_id": shipment["_id"], "status": "IN_TRANSIT"},
            {"$set": {"updated_at": now}},
            session=session,
        )
        if not claimed.matched_count:
            raise ConflictError("Simulation controls require an in-transit shipment")
        fields = {"updated_at": now}
        if target is not None:
            fields["state"] = target
        if action == "auto-start":
            fields.update(
                auto_play=True,
                auto_play_started_by=current_user["sub"],
                auto_next_at=now,
                auto_lease_owner=None,
                auto_lease_until=None,
                auto_error=None,
            )
        elif action == "auto-stop":
            fields.update(auto_play=False, auto_next_at=None, auto_lease_owner=None, auto_lease_until=None)
        elif action == "resume":
            fields.update(auto_next_at=now, auto_lease_owner=None, auto_lease_until=None)
        elif action == "pause":
            fields.update(auto_lease_owner=None, auto_lease_until=None)
        updated = await db.simulation_sessions.find_one_and_update(
            {"shipment_id": {"$in": identifiers}, "simulation_id": simulation_id, "state": {"$in": expected_states}},
            {"$set": fields},
            session=session,
            return_document=ReturnDocument.AFTER,
        )
        if not updated:
            raise ConflictError("Simulation not found or state has changed")
        return _serialize_session_doc(updated)

    return await run_in_txn(transaction)


@router.post("/shipments/{shipment_id}/simulation/next-reading")
async def next_reading_endpoint(
    shipment_id: str,
    data: ReadingRequest,
    current_user: dict = Depends(get_current_user),
    db: AsyncIOMotorDatabase = Depends(get_database),
):
    return await _generate_reading(shipment_id, data, current_user, db)


async def _generate_reading(shipment_id, data, current_user, db, auto_owner=None):
    shipment = await resolve_doc(db.shipments, shipment_id, "Shipment", business_key="shipment_id")
    await assert_can_view_shipment(db, current_user, shipment)
    await assert_carrier_operational(db, current_user)

    enforce_permission(current_user, "sensors:simulate")
    canonical_id = str(shipment["_id"])
    batch_ids = shipment.get("batch_ids", [])
    batch = await resolve_doc(db.produce_batches, batch_ids[0], "Batch", business_key="batch_id") if batch_ids else None
    produce = batch.get("produce_type", "TOMATO") if batch else "TOMATO"

    async def record(session):
        if not data.session_id:
            raise ConflictError("Start a manual simulation session before generating a reading")
        reading_id = f"SR-{uuid.uuid4().hex[:12].upper()}"
        if data.operation_id:
            identity = json.dumps([canonical_id, data.session_id, current_user["sub"], data.operation_id])
            reading_id = "SR-OP-" + hashlib.sha256(identity.encode()).hexdigest()
            existing = await db.sensor_readings.find_one({"reading_id": reading_id}, session=session)
            if existing:
                return _serialize_session_doc(existing)
        now = datetime.now(timezone.utc)
        claimed = await db.shipments.update_one(
            {"_id": shipment["_id"], "status": "IN_TRANSIT"},
            {"$set": {"updated_at": now}},
            session=session,
        )
        if not claimed.matched_count:
            raise ConflictError("Readings can only be simulated in transit")
        run = await db.simulation_sessions.find_one(
            {"simulation_id": data.session_id, "shipment_id": canonical_id},
            session=session,
        )
        if not run or run.get("state") != "RUNNING":
            raise ConflictError("Simulation session is not running")
        if auto_owner is None and run.get("auto_play"):
            raise ConflictError("Stop automatic playback before generating manual readings")
        step, scenario = run["sequence"], run["scenario"]
        run_query = {"_id": run["_id"], "state": "RUNNING", "sequence": step}
        changes = {"updated_at": now}
        if auto_owner is not None:
            run_query.update(
                auto_play=True,
                auto_lease_owner=auto_owner,
                auto_lease_until={"$gt": now},
                auto_next_at={"$lte": now},
            )
            delay = max(1.0, run["interval_seconds"] / run.get("playback_speed", 1.0))
            changes.update(
                auto_next_at=now + timedelta(seconds=delay),
                auto_lease_owner=None,
                auto_lease_until=None,
            )
        updated = await db.simulation_sessions.update_one(
            run_query,
            {
                "$inc": {"sequence": 1, "simulated_elapsed_seconds": run["interval_seconds"]},
                "$set": changes,
            },
            session=session,
        )
        if not updated.matched_count:
            raise ConflictError("Simulation changed; retry")
        seed = run["seed"]
        temperature_range = run.get("temperature_range")
        sim_algo_version = int(run.get("sim_algo_version") or 1)
        reading = generate_stateless_reading(
            seed,
            produce,
            scenario,
            step,
            temperature_range,
            sim_algo_version=sim_algo_version,
        )
        if data.session_id:
            previous_query = {"shipment_id": canonical_id, "simulation_id": data.session_id}
            previous_sort = [("sequence", -1), ("timestamp", -1)]
        else:
            previous_query = {"shipment_id": canonical_id, "simulation_id": {"$in": [None, ""]}}
            previous_sort = [("timestamp", -1), ("_id", -1)]
        previous_cursor = (
            db.sensor_readings.find(previous_query, session=session)
            .sort(previous_sort)
            .limit(1)
        )
        previous_readings = await previous_cursor.to_list(1)
        classification = classify_reading_detailed(reading, previous_readings[0] if previous_readings else None)
        reading.update(classification)
        threshold_source = run.get("threshold_source") or ("BOOKING_OVERRIDE" if temperature_range else "PRODUCE_PROFILE")
        document = {
            **reading,
            "threshold_source": threshold_source,
            "sim_algo_version": sim_algo_version,
            "operator_id": current_user["sub"],
            "execution_mode": "AUTOMATIC" if auto_owner else "MANUAL",
            **({"operation_id": data.operation_id} if data.operation_id else {}),
            "reading_id": reading_id,
            "shipment_id": canonical_id,
            "produce_type": produce,
            "timestamp": now,
            "created_at": now,
            "simulation_id": data.session_id,
            "scenario": scenario,
            "sequence": step,
            "source": "SIMULATOR",
            "is_simulated": True,
        }
        await db.sensor_readings.insert_one(document, session=session)
        ranges = (
            ("TEMPERATURE", reading["temperature"], reading["configured_temp_min"], reading["configured_temp_max"], reading["temperature_status"]),
            ("HUMIDITY", reading["humidity"], reading["configured_humidity_min"], reading["configured_humidity_max"], reading["humidity_status"]),
        )
        for kind, value, low, high, metric_status in ranges:
            if low <= value <= high:
                continue
            metric_severity = "CRITICAL" if metric_status == "CRITICAL" else "WARNING"
            existing = await db.sensor_alerts.find_one(
                {"shipment_id": canonical_id, "alert_type": kind, "status": "ACTIVE"},
                session=session,
            )
            observation = {
                "latest_reading_id": document["reading_id"],
                "latest_observed_value": value,
                "last_observed_at": now,
                "last_simulation_id": data.session_id,
                "updated_at": now,
            }
            excursion = max(low - value, value - high)
            if existing:
                alert_public_id = existing.get("alert_id") or str(existing["_id"])
                alert_oid_str = str(existing["_id"])
                link_res = await db.sensor_alert_sessions.update_one(
                    {"alert_id": alert_public_id, "simulation_id": data.session_id},
                    {
                        "$setOnInsert": {
                            "alert_id": alert_public_id,
                            "alert_object_id": alert_oid_str,
                            "shipment_id": canonical_id,
                            "simulation_id": data.session_id,
                            "alert_type": kind,
                            "first_reading_id": document["reading_id"],
                            "created_at": now,
                        },
                        "$set": {
                            "last_reading_id": document["reading_id"],
                            "last_observed_value": value,
                            "updated_at": now,
                        },
                        "$max": {"peak_excursion": excursion},
                    },
                    upsert=True,
                    session=session,
                )
                escalated = metric_severity == "CRITICAL" and existing.get("severity") != "CRITICAL"
                if escalated:
                    observation.update(severity="CRITICAL", escalated_at=now)
                update_ops: dict = {"$set": observation, "$max": {"peak_excursion": excursion}}
                if getattr(link_res, "upserted_id", None) is not None:
                    update_ops["$inc"] = {"session_count": 1}
                await db.sensor_alerts.update_one({"_id": existing["_id"]}, update_ops, session=session)
                if escalated:
                    await append_ledger_block(db, event_type=LedgerEventType.SENSOR_ALERT_ESCALATED,
                        entity_type="SENSOR_ALERT", entity_id=str(existing["_id"]), actor_id=current_user["sub"],
                        actor_role=current_user["role"], event_summary="Sensor alert escalated to critical",
                        payload={"reading_id": document["reading_id"], "observed_value": value, "alert_type": kind}, session=session)
                continue

            alert_public_id = f"ALERT-{uuid.uuid4().hex[:12].upper()}"
            alert = {
                **observation,
                "peak_excursion": excursion,
                "alert_id": alert_public_id,
                "shipment_id": canonical_id,
                "simulation_id": data.session_id,
                "last_simulation_id": data.session_id,
                "session_count": 1,
                "reading_id": document["reading_id"],
                "alert_type": kind,
                "severity": metric_severity,
                "observed_value": value,
                "configured_min": low,
                "configured_max": high,
                "threshold_source": threshold_source,
                "status": "ACTIVE",
                "created_at": now,
                "updated_at": now,
            }
            result = await db.sensor_alerts.insert_one(alert, session=session)
            await db.sensor_alert_sessions.update_one(
                {"alert_id": alert_public_id, "simulation_id": data.session_id},
                {
                    "$setOnInsert": {
                        "alert_id": alert_public_id,
                        "alert_object_id": str(result.inserted_id),
                        "shipment_id": canonical_id,
                        "simulation_id": data.session_id,
                        "alert_type": kind,
                        "first_reading_id": document["reading_id"],
                        "created_at": now,
                    },
                    "$set": {
                        "last_reading_id": document["reading_id"],
                        "last_observed_value": value,
                        "updated_at": now,
                    },
                    "$max": {"peak_excursion": excursion},
                },
                upsert=True,
                session=session,
            )
            await append_ledger_block(
                db,
                event_type=LedgerEventType.SENSOR_ALERT_RAISED,
                entity_type="SENSOR_ALERT",
                entity_id=str(result.inserted_id),
                actor_id=current_user["sub"],
                actor_role=current_user["role"],
                event_summary="Simulated sensor alert raised",
                payload={"shipment_id": canonical_id, "alert_type": kind, "severity": metric_severity},
                session=session,
            )
        return _serialize_session_doc(document)

    return await run_in_txn(record)


@router.get("/shipments/{shipment_id}/sensor-readings", response_model=List[SensorReadingResponse])
async def get_sensor_readings(
    shipment_id: str,
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=100),
    current_user: dict = Depends(get_current_user),
    db: AsyncIOMotorDatabase = Depends(get_database),
    simulation_id: Optional[str] = None,
):
    shipment = await resolve_doc(db.shipments, shipment_id, "Shipment", business_key="shipment_id")
    await assert_can_view_shipment(db, current_user, shipment)

    canonical_id = str(shipment["_id"])
    readings = (
        await db.sensor_readings.find(
            {"shipment_id": {"$in": [canonical_id, shipment.get("shipment_id")]}, **({"simulation_id": simulation_id} if simulation_id else {})}
        )
        .sort("timestamp", -1)
        .skip((page - 1) * page_size)
        .limit(page_size)
        .to_list(page_size)
    )

    return [to_response(SensorReadingResponse, r) for r in readings]


@router.get("/shipments/{shipment_id}/sensor-alerts", response_model=List[SensorAlertResponse])
async def get_sensor_alerts(
    shipment_id: str,
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    status: Optional[AlertStatus] = None,
    severity: Optional[AlertSeverity] = None,
    simulation_id: Optional[str] = None,
    current_user: dict = Depends(get_current_user),
    db: AsyncIOMotorDatabase = Depends(get_database),
    response: Response = None,
):
    shipment = await resolve_doc(db.shipments, shipment_id, "Shipment", business_key="shipment_id")
    await assert_can_view_shipment(db, current_user, shipment)

    canonical_id = str(shipment["_id"])
    clauses: list[dict] = [{"$or": [{"shipment_id": canonical_id}, {"shipment_id": shipment.get("shipment_id")}]}]
    if status:
        clauses.append({"status": status.value if hasattr(status, "value") else str(status)})
    if severity:
        clauses.append({"severity": severity.value if hasattr(severity, "value") else str(severity)})
    if simulation_id:
        linked_alert_ids: list[str] = []
        linked_oid_list: list[ObjectId] = []
        sess_coll = getattr(db, "sensor_alert_sessions", None)
        if sess_coll is not None and callable(getattr(sess_coll, "find", None)):
            cur = sess_coll.find(
                {"shipment_id": {"$in": [canonical_id, shipment.get("shipment_id")]}, "simulation_id": simulation_id},
                {"alert_id": 1, "alert_object_id": 1},
            )
            if callable(getattr(cur, "to_list", None)):
                res = cur.to_list(200)
                if inspect.isawaitable(res):
                    for link in await res:
                        if isinstance(link, dict):
                            if link.get("alert_id"):
                                linked_alert_ids.append(link["alert_id"])
                            if ObjectId.is_valid(str(link.get("alert_object_id", ""))):
                                linked_oid_list.append(ObjectId(str(link["alert_object_id"])))
        sim_or = [{"simulation_id": simulation_id}, {"last_simulation_id": simulation_id}]
        if linked_alert_ids:
            sim_or.append({"alert_id": {"$in": linked_alert_ids}})
        if linked_oid_list:
            sim_or.append({"_id": {"$in": linked_oid_list}})
        clauses.append({"$or": sim_or})

    query = clauses[0] if len(clauses) == 1 else {"$and": clauses}

    if response is not None:
        response.headers["X-Active-Count"] = str(await db.sensor_alerts.count_documents({
            "shipment_id": {"$in": [canonical_id, shipment.get("shipment_id")]}, "status": "ACTIVE"}))
        response.headers["Access-Control-Expose-Headers"] = "X-Active-Count"
    alerts = (
        await db.sensor_alerts.find(query)
        .sort("created_at", -1)
        .skip((page - 1) * page_size)
        .limit(page_size)
        .to_list(page_size)
    )
    session_map: dict[str, list[str]] = {}
    user_names: dict[str, str] = {}
    if alerts:
        alert_pub_ids = [a.get("alert_id") or str(a["_id"]) for a in alerts]
        sess_coll = getattr(db, "sensor_alert_sessions", None)
        if sess_coll is not None and callable(getattr(sess_coll, "find", None)):
            scur = sess_coll.find({"alert_id": {"$in": alert_pub_ids}}, {"alert_id": 1, "simulation_id": 1}).sort("created_at", -1)
            if callable(getattr(scur, "to_list", None)):
                sres = scur.to_list(500)
                if inspect.isawaitable(sres):
                    for row in await sres:
                        if isinstance(row, dict) and row.get("alert_id") and row.get("simulation_id"):
                            session_map.setdefault(row["alert_id"], []).append(row["simulation_id"])
        actor_oids = [
            ObjectId(uid)
            for a in alerts
            for uid in (a.get("acknowledged_by"), a.get("resolved_by"))
            if uid and ObjectId.is_valid(str(uid))
        ]
        if actor_oids:
            ucur = db.users.find({"_id": {"$in": list(set(actor_oids))}}, {"full_name": 1})
            if callable(getattr(ucur, "to_list", None)):
                ures = ucur.to_list(None)
                if inspect.isawaitable(ures):
                    user_names = {str(u["_id"]): u.get("full_name") for u in await ures if isinstance(u, dict) and u.get("_id")}

    enriched = []
    for a in alerts:
        doc = dict(a)
        apub = doc.get("alert_id") or str(doc["_id"])
        linked = session_map.get(apub, [])
        if not linked:
            fallback = [s for s in (doc.get("simulation_id"), doc.get("last_simulation_id")) if s]
            linked = list(dict.fromkeys(fallback))
        doc["shipment_public_id"] = shipment.get("shipment_id")
        doc["session_ids"] = linked[:20]
        doc["session_count"] = max(int(doc.get("session_count") or 1), len(linked) or 1)
        doc["last_simulation_id"] = doc.get("last_simulation_id") or doc.get("simulation_id")
        doc["acknowledged_by_name"] = user_names.get(str(doc.get("acknowledged_by")))
        doc["resolved_by_name"] = user_names.get(str(doc.get("resolved_by")))
        enriched.append(doc)
    return [to_response(SensorAlertResponse, a) for a in enriched]


@router.post("/sensor-alerts/{alert_id}/acknowledge")
async def acknowledge_alert(
    alert_id: str,
    current_user: dict = Depends(get_current_user),
    db: AsyncIOMotorDatabase = Depends(get_database),
):
    alert = await resolve_doc(db.sensor_alerts, alert_id, "Alert", business_key="alert_id")
    enforce_permission(current_user, "alerts:acknowledge")
    shipment = await resolve_doc(db.shipments, alert["shipment_id"], "Shipment", business_key="shipment_id")
    await assert_can_view_shipment(db, current_user, shipment)
    await assert_carrier_operational(db, current_user)
    now = datetime.now(timezone.utc)

    async def transaction(session):
        result = await db.sensor_alerts.update_one(
            {"_id": alert["_id"], "status": "ACTIVE", "acknowledged_at": None},
            {"$set": {"acknowledged_by": current_user["sub"], "acknowledged_at": now, "updated_at": now}},
            session=session,
        )
        if not result.matched_count:
            raise ConflictError("Alert is resolved or already acknowledged")
        await append_ledger_block(
            db,
            event_type=LedgerEventType.SENSOR_ALERT_ACKNOWLEDGED,
            entity_type="SENSOR_ALERT",
            entity_id=str(alert["_id"]),
            actor_id=current_user["sub"],
            actor_role=current_user["role"],
            event_summary="Sensor alert acknowledged",
            payload={"shipment_id": str(shipment["_id"])},
            session=session,
        )
        return {"message": "Alert acknowledged"}

    return await run_in_txn(transaction)


@router.post("/sensor-alerts/{alert_id}/resolve")
async def resolve_alert(
    alert_id: str,
    alert_data: AlertResolve,
    current_user: dict = Depends(get_current_user),
    db: AsyncIOMotorDatabase = Depends(get_database),
):
    alert = await resolve_doc(db.sensor_alerts, alert_id, "Alert", business_key="alert_id")
    enforce_permission(current_user, "alerts:resolve")
    shipment = await resolve_doc(db.shipments, alert["shipment_id"], "Shipment", business_key="shipment_id")
    await assert_can_view_shipment(db, current_user, shipment)
    await assert_carrier_operational(db, current_user)
    action = alert_data.corrective_action.strip()
    if not action:
        raise ValidationError("Corrective action is required")

    if alert.get("status") == AlertStatus.RESOLVED.value or alert.get("status") == "RESOLVED":
        raise ValidationError("Alert is already resolved")

    now = datetime.now(timezone.utc)

    async def _transaction(session):
        result = await db.sensor_alerts.update_one(
            {"_id": alert["_id"], "status": {"$ne": AlertStatus.RESOLVED.value}},
            {
                "$set": {
                    "status": AlertStatus.RESOLVED.value,
                    "resolved_by": current_user["sub"],
                    "resolved_at": now,
                    "corrective_action": action,
                    "updated_at": now,
                }
            },
            session=session,
        )
        if result.matched_count == 0:
            raise ConflictError("Alert is already resolved")
        await append_ledger_block(
            db,
            event_type=LedgerEventType.SENSOR_ALERT_RESOLVED,
            entity_type="SENSOR_ALERT",
            entity_id=str(alert["_id"]),
            actor_id=current_user["sub"],
            actor_role=current_user["role"],
            event_summary="Sensor alert resolved",
            payload={"shipment_id": str(shipment["_id"]), "corrective_action": action},
            session=session,
        )

    await run_in_txn(_transaction)

    return {"message": "Alert resolved"}
