"""Bounded, lease-coordinated simulated telemetry playback worker.

Each application process runs at most one supervised polling loop. MongoDB leases
and the session sequence are checked inside the reading transaction so multiple
workers cannot commit the same scheduled step. Transient database errors back off
without permanently killing the worker, while permanent authorization or state
errors stop playback safely.
"""
import asyncio
import logging
import re
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from bson import ObjectId
from pymongo import ReturnDocument
from pymongo.errors import (
    AutoReconnect,
    ConnectionFailure,
    DuplicateKeyError,
    ExecutionTimeout,
    NetworkTimeout,
    NotPrimaryError,
    PyMongoError,
    ServerSelectionTimeoutError,
    WTimeoutError,
)

from app.core.exceptions import (
    ConflictError,
    ForbiddenError,
    NotFoundError,
    ValidationError,
)

logger = logging.getLogger(__name__)

_SHIPMENT_LOOKUP_FAILED = object()
_URI_RE = re.compile(r"mongodb(?:\+srv)?://[^\s,;'\"]+", re.IGNORECASE)


def create_worker_status() -> dict[str, Any]:
    return {
        "running": False,
        "started_at": None,
        "last_heartbeat_at": None,
        "last_success_at": None,
        "last_error": None,
        "last_error_at": None,
        "consecutive_failures": 0,
        "restart_count": 0,
        "processed_ticks": 0,
    }


def _sanitize_worker_error(exc: Exception) -> str:
    if isinstance(exc, PyMongoError):
        return f"Database unavailable ({type(exc).__name__})"
    raw = str(exc) or type(exc).__name__
    cleaned = _URI_RE.sub("mongodb://[REDACTED]", raw)
    return cleaned[:200]


def _is_transient_db_error(exc: Exception) -> bool:
    if isinstance(exc, DuplicateKeyError):
        return False
    return isinstance(
        exc,
        (
            ConnectionFailure,
            ServerSelectionTimeoutError,
            NetworkTimeout,
            ExecutionTimeout,
            WTimeoutError,
            AutoReconnect,
            NotPrimaryError,
            PyMongoError,
            TimeoutError,
            ConnectionError,
            OSError,
        ),
    )


def get_worker_health(app: Optional[Any] = None, max_heartbeat_age_seconds: int = 30) -> dict[str, Any]:
    state = getattr(app, "state", None) if app is not None else None
    task = getattr(state, "simulation_worker_task", None) if state is not None else None
    status = getattr(state, "simulation_worker_status", None) if state is not None else None

    now = datetime.now(timezone.utc)
    task_alive = bool(task is not None and not task.done())
    running = bool(task_alive and status and status.get("running"))

    last_hb = status.get("last_heartbeat_at") if status else None
    started_at = status.get("started_at") if status else None
    consecutive_failures = int(status.get("consecutive_failures", 0)) if status else 0

    heartbeat_recent = False
    if last_hb is not None:
        heartbeat_recent = (now - last_hb).total_seconds() <= max_heartbeat_age_seconds
    elif started_at is not None:
        heartbeat_recent = (now - started_at).total_seconds() <= 15

    healthy = bool(running and heartbeat_recent and consecutive_failures < 5)
    return {
        "worker_running": running,
        "worker_healthy": healthy,
        "worker_last_heartbeat_at": last_hb,
        "worker_last_success_at": status.get("last_success_at") if status else None,
        "worker_last_error": status.get("last_error") if status else None,
        "worker_restart_count": int(status.get("restart_count", 0)) if status else 0,
        "worker_consecutive_failures": consecutive_failures,
    }


async def _safe_session_update(db, query: dict, update: dict) -> bool:
    try:
        await db.simulation_sessions.update_one(query, update)
        return True
    except asyncio.CancelledError:
        raise
    except Exception:
        logger.warning("Could not persist simulation session recovery update", exc_info=True)
        return False


async def _safe_lookup_shipment(db, shipment_id: str):
    try:
        if ObjectId.is_valid(shipment_id):
            doc = await db.shipments.find_one({"_id": ObjectId(shipment_id)})
            if doc is not None:
                return doc
        if shipment_id:
            return await db.shipments.find_one({"shipment_id": shipment_id})
        return None
    except asyncio.CancelledError:
        raise
    except Exception:
        logger.warning("Could not inspect shipment %s during worker recovery", shipment_id, exc_info=True)
        return _SHIPMENT_LOOKUP_FAILED


async def reconcile_orphaned_simulation_sessions(db, dry_run: bool = False) -> dict[str, Any]:
    """Non-destructively stop RUNNING/PAUSED sessions whose shipments are no longer IN_TRANSIT."""
    now = datetime.now(timezone.utc)
    active_sessions = await db.simulation_sessions.find(
        {"state": {"$in": ["RUNNING", "PAUSED"]}}
    ).to_list(None)

    orphaned_ids: list[str] = []
    stopped_count = 0
    for sim in active_sessions:
        shipment_ref = sim.get("shipment_id", "")
        shipment = None
        if ObjectId.is_valid(shipment_ref):
            shipment = await db.shipments.find_one({"_id": ObjectId(shipment_ref)}, {"status": 1})
        if shipment is None and shipment_ref:
            shipment = await db.shipments.find_one({"shipment_id": shipment_ref}, {"status": 1})

        if not shipment or shipment.get("status") != "IN_TRANSIT":
            orphaned_ids.append(sim.get("simulation_id") or str(sim["_id"]))
            if not dry_run:
                res = await db.simulation_sessions.update_one(
                    {"_id": sim["_id"], "state": {"$in": ["RUNNING", "PAUSED"]}},
                    {
                        "$set": {
                            "state": "STOPPED",
                            "auto_play": False,
                            "auto_next_at": None,
                            "auto_lease_owner": None,
                            "auto_lease_until": None,
                            "updated_at": now,
                            "stopped_at": now,
                            "stop_reason": "SHIPMENT_NO_LONGER_IN_TRANSIT",
                        }
                    },
                )
                stopped_count += res.modified_count

    return {
        "checked": len(active_sessions),
        "orphaned": len(orphaned_ids),
        "stopped": stopped_count,
        "session_ids": orphaned_ids,
    }


async def process_one_auto_tick(db, owner: str, status: Optional[dict[str, Any]] = None) -> str:
    """Claim and advance at most one due auto-play simulation session."""
    now = datetime.now(timezone.utc)
    if status is not None:
        status["last_heartbeat_at"] = now

    try:
        claimed = await db.simulation_sessions.find_one_and_update(
            {
                "state": "RUNNING",
                "auto_play": True,
                "auto_next_at": {"$lte": now},
                "$or": [{"auto_lease_until": None}, {"auto_lease_until": {"$lte": now}}],
            },
            {"$set": {"auto_lease_owner": owner, "auto_lease_until": now + timedelta(seconds=30)}},
            sort=[("auto_next_at", 1)],
            return_document=ReturnDocument.AFTER,
        )
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        logger.exception("Simulation worker could not claim a session")
        if status is not None:
            status["consecutive_failures"] = int(status.get("consecutive_failures", 0)) + 1
            status["last_error"] = _sanitize_worker_error(exc)
            status["last_error_at"] = now
        return "backoff"

    if not claimed:
        if status is not None:
            status["consecutive_failures"] = 0
        return "idle"

    try:
        actor_id = claimed.get("auto_play_started_by") or claimed.get("created_by", "")
        if not ObjectId.is_valid(actor_id):
            raise ValueError("Automatic playback operator is unavailable")
        actor = await db.users.find_one({"_id": ObjectId(actor_id)})
        if not actor or not actor.get("is_active", True) or not actor.get("is_approved", True):
            raise ValueError("Automatic playback operator is no longer active and approved")

        from app.api.v1.endpoints.sensors import ReadingRequest, _generate_reading

        await _generate_reading(
            claimed["shipment_id"],
            ReadingRequest(session_id=claimed["simulation_id"]),
            {"sub": actor_id, "role": actor.get("role")},
            db,
            auto_owner=owner,
        )
        if status is not None:
            status["consecutive_failures"] = 0
            status["last_error"] = None
            status["last_success_at"] = datetime.now(timezone.utc)
            status["processed_ticks"] = int(status.get("processed_ticks", 0)) + 1
        return "processed"
    except asyncio.CancelledError:
        raise
    except ConflictError:
        # State, lease, or schedule changed while another transaction ran.
        shipment_id = claimed.get("shipment_id", "")
        shipment = await _safe_lookup_shipment(db, shipment_id)
        retry_at = datetime.now(timezone.utc) + timedelta(seconds=2)
        if shipment is not _SHIPMENT_LOOKUP_FAILED and (not shipment or shipment.get("status") != "IN_TRANSIT"):
            stop_now = datetime.now(timezone.utc)
            await _safe_session_update(
                db,
                {"_id": claimed["_id"], "auto_lease_owner": owner},
                {
                    "$set": {
                        "state": "STOPPED",
                        "auto_play": False,
                        "auto_next_at": None,
                        "auto_lease_owner": None,
                        "auto_lease_until": None,
                        "stopped_at": stop_now,
                        "stop_reason": "SHIPMENT_NO_LONGER_IN_TRANSIT",
                        "auto_error": "Playback stopped because the shipment is no longer in transit",
                        "updated_at": stop_now,
                    }
                },
            )
        else:
            await _safe_session_update(
                db,
                {"_id": claimed["_id"], "auto_lease_owner": owner},
                {
                    "$set": {
                        "auto_lease_owner": None,
                        "auto_lease_until": None,
                        "auto_next_at": retry_at,
                    }
                },
            )
        return "conflict"
    except (ValueError, ForbiddenError, NotFoundError, ValidationError) as exc:
        logger.warning(
            "Stopping auto-play for session %s due to authorization or state check: %s",
            claimed.get("simulation_id"),
            _sanitize_worker_error(exc),
        )
        err_now = datetime.now(timezone.utc)
        await _safe_session_update(
            db,
            {"_id": claimed["_id"], "auto_lease_owner": owner},
            {
                "$set": {
                    "auto_play": False,
                    "auto_next_at": None,
                    "auto_error": _sanitize_worker_error(exc),
                    "auto_lease_owner": None,
                    "auto_lease_until": None,
                    "updated_at": err_now,
                }
            },
        )
        return "permanent_error"
    except Exception as exc:
        err_now = datetime.now(timezone.utc)
        sanitized = _sanitize_worker_error(exc)
        if _is_transient_db_error(exc):
            logger.warning(
                "Transient database error during automatic reading for session %s: %s",
                claimed.get("simulation_id"),
                sanitized,
            )
            if status is not None:
                status["consecutive_failures"] = int(status.get("consecutive_failures", 0)) + 1
                status["last_error"] = sanitized
                status["last_error_at"] = err_now
            await _safe_session_update(
                db,
                {"_id": claimed["_id"], "auto_lease_owner": owner},
                {
                    "$set": {
                        "auto_lease_owner": None,
                        "auto_lease_until": None,
                        "auto_next_at": err_now + timedelta(seconds=3),
                    }
                },
            )
            return "backoff"

        logger.exception("Automatic simulated reading failed for session %s", claimed.get("simulation_id"))
        if status is not None:
            status["last_error"] = sanitized
            status["last_error_at"] = err_now
        await _safe_session_update(
            db,
            {"_id": claimed["_id"], "auto_lease_owner": owner},
            {
                "$set": {
                    "auto_play": False,
                    "auto_next_at": None,
                    "auto_error": "Playback stopped; check shipment status and authorization",
                    "auto_lease_owner": None,
                    "auto_lease_until": None,
                    "updated_at": err_now,
                }
            },
        )
        return "error"


async def run_simulation_worker(db, status: Optional[dict[str, Any]] = None):
    owner = uuid.uuid4().hex
    if status is not None:
        status["running"] = True
        if status.get("started_at") is None:
            status["started_at"] = datetime.now(timezone.utc)
    try:
        while True:
            outcome = await process_one_auto_tick(db, owner, status=status)
            if outcome == "idle":
                await asyncio.sleep(2)
            elif outcome == "backoff":
                failures = int(status.get("consecutive_failures", 1)) if status else 1
                delay = min(30.0, 2.0 * (2 ** min(max(failures - 1, 0), 4)))
                await asyncio.sleep(delay)
            else:
                await asyncio.sleep(0.1)
    finally:
        if status is not None:
            status["running"] = False
        try:
            await asyncio.wait_for(
                db.simulation_sessions.update_many(
                    {"auto_lease_owner": owner},
                    {"$set": {"auto_lease_owner": None, "auto_lease_until": None}},
                ),
                timeout=3.0,
            )
        except Exception:
            logger.warning("Could not release simulation worker leases; they will expire")


async def run_supervised_simulation_worker(db, status: Optional[dict[str, Any]] = None):
    """Supervise the single process worker loop and safely restart after unexpected crashes."""
    state = status if status is not None else create_worker_status()
    while True:
        try:
            await run_simulation_worker(db, status=state)
            return
        except asyncio.CancelledError:
            state["running"] = False
            raise
        except Exception as exc:
            state["running"] = False
            state["restart_count"] = int(state.get("restart_count", 0)) + 1
            state["consecutive_failures"] = int(state.get("consecutive_failures", 0)) + 1
            state["last_error"] = _sanitize_worker_error(exc)
            state["last_error_at"] = datetime.now(timezone.utc)
            backoff = min(30.0, 2.0 ** min(state["restart_count"], 4))
            logger.exception("Simulation worker crashed; restarting in %.1fs", backoff)
            await asyncio.sleep(backoff)
