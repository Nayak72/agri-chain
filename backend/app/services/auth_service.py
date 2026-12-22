"""One immutable principal per session. TTL deletion is only housekeeping."""
from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import re
import secrets

from bson import ObjectId

from app.core.config import get_settings
from app.core.exceptions import AccountDisabledError, AccountPendingApprovalError, UnauthorizedError


def utc(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def valid_selector(sid: str) -> bool:
    return isinstance(sid, str) and re.fullmatch(r"[0-9a-f]{64}", sid) is not None


def invalid_session():
    return UnauthorizedError("Session unavailable or expired. Please sign in again.", code="SESSION_INVALID")


def secret_digest(secret: str) -> str:
    return hashlib.sha256(secret.encode()).hexdigest()


async def create_session(db, user: dict, user_agent: str = "") -> tuple[dict, str]:
    now = datetime.now(timezone.utc)
    settings = get_settings()
    absolute = now + timedelta(hours=settings.auth_session_absolute_timeout_hours)
    idle = min(absolute, now + timedelta(minutes=settings.auth_session_idle_timeout_minutes))
    secret = secrets.token_urlsafe(32)
    record = {
        "session_id": secrets.token_hex(32),
        "user_id": str(user["_id"]),
        "session_secret_hash": secret_digest(secret),
        "token_version": user.get("token_version", 0),
        "created_at": now,
        "last_activity_at": now,
        "last_renewed_at": now,
        "idle_expires_at": idle,
        "absolute_expires_at": absolute,
        "expires_at": idle,
        "revoked_at": None,
        "revoked_reason": None,
        "user_agent": user_agent[:256],
    }
    await db.auth_sessions.insert_one(record)
    return record, secret


async def credential_session(db, sid: str, secret: str | None) -> dict:
    if not valid_selector(sid) or not secret:
        raise invalid_session()
    record = await db.auth_sessions.find_one({"session_id": sid})
    if not record or not hmac.compare_digest(record["session_secret_hash"], secret_digest(secret)):
        raise invalid_session()
    return record


async def validate_session(db, record: dict) -> dict:
    if not record or not ObjectId.is_valid(record["user_id"]):
        raise invalid_session()
    user = await db.users.find_one({"_id": ObjectId(record["user_id"])}, {"password_hash": 0})
    if not user or str(user["_id"]) != record["user_id"]:
        raise invalid_session()
    if not user.get("is_active", True):
        raise AccountDisabledError()
    if not user.get("is_approved", True):
        raise AccountPendingApprovalError()
    if record["revoked_at"] is not None or user.get("token_version", 0) != record["token_version"]:
        raise UnauthorizedError("Session revoked. Please sign in again.", code="SESSION_REVOKED")
    now = datetime.now(timezone.utc)
    if any(utc(record[key]) <= now for key in ("idle_expires_at", "absolute_expires_at", "expires_at")):
        raise UnauthorizedError("Session expired. Please sign in again.", code="SESSION_EXPIRED")
    return user


def active_filter(record: dict, now: datetime) -> dict:
    return {
        "session_id": record["session_id"], "user_id": record["user_id"],
        "token_version": record["token_version"], "revoked_at": None,
        "absolute_expires_at": {"$gt": now}, "idle_expires_at": {"$gt": now}, "expires_at": {"$gt": now},
    }


async def renew_session(db, sid: str, secret: str | None) -> tuple[dict, dict]:
    record = await credential_session(db, sid, secret)
    user = await validate_session(db, record)
    now = datetime.now(timezone.utc)
    result = await db.auth_sessions.update_one(active_filter(record, now), {"$max": {"last_renewed_at": now}})
    if not result.matched_count:
        raise invalid_session()
    return record, user


async def record_activity(db, claims: dict):
    settings = get_settings()
    now = datetime.now(timezone.utc)
    record = {"session_id": claims["sid"], "user_id": claims["sub"], "token_version": claims["tv"]}
    query = active_filter(record, now)
    query["last_activity_at"] = {"$lte": now - timedelta(seconds=settings.auth_session_activity_update_interval_seconds)}
    deadline = now + timedelta(minutes=settings.auth_session_idle_timeout_minutes)
    bounded = {"$min": ["$absolute_expires_at", deadline]}
    await db.auth_sessions.update_one(query, [{"$set": {
        "last_activity_at": now, "idle_expires_at": bounded, "expires_at": bounded,
    }}])


async def revoke_user_sessions(db, user_id: str, through_version: int, reason: str, *, session=None):
    # The version increment is authoritative even if a concurrent login inserts an old record later.
    await db.auth_sessions.update_many(
        {"user_id": user_id, "revoked_at": None, "token_version": {"$lte": through_version}},
        {"$set": {"revoked_at": datetime.now(timezone.utc), "revoked_reason": reason}},
        session=session,
    )
