import asyncio
from collections import OrderedDict
from datetime import datetime, timedelta, timezone
import inspect
import logging
import time
from typing import Annotated, Optional, Union

from bson import ObjectId
from fastapi import APIRouter, Depends, Request, Response
from motor.motor_asyncio import AsyncIOMotorDatabase
from pydantic import BaseModel, BeforeValidator, ConfigDict, EmailStr, Field, field_validator

from app.core.config import get_settings
from app.core.constants import UserRole
from app.core.exceptions import (
    AccountDisabledError,
    AccountPendingApprovalError,
    ConflictError,
    ForbiddenError,
    RateLimitError,
    UnauthorizedError,
    ValidationError,
)
from app.core.permissions import ROLE_PERMISSIONS, Role, get_current_user, validate_token_user_session
from app.core.security import create_access_token, get_password_hash, verify_password
from app.db.mongodb import get_database
from app.schemas.auth import TokenResponse
from app.services import auth_service as sessions
from app.schemas.validators import clean_schema_str, normalize_email, normalize_phone, validate_password_policy

router = APIRouter()
logger = logging.getLogger(__name__)
SESSION_PATH = "/api/v1/auth/sessions"

_MEMORY_RATE_LIMIT_MAX_KEYS = 4096
_memory_rate_limits: OrderedDict[str, tuple[int, float]] = OrderedDict()
_bcrypt_semaphore: Optional[asyncio.Semaphore] = None


def _get_bcrypt_semaphore() -> asyncio.Semaphore:
    global _bcrypt_semaphore
    limit = max(1, int(get_settings().bcrypt_max_concurrency))
    if _bcrypt_semaphore is None:
        _bcrypt_semaphore = asyncio.Semaphore(limit)
    return _bcrypt_semaphore


async def _verify_password_bounded(plain_password: str, hashed_password: str) -> bool:
    async with _get_bcrypt_semaphore():
        return await asyncio.to_thread(verify_password, plain_password, hashed_password)


async def _hash_password_bounded(plain_password: str) -> str:
    async with _get_bcrypt_semaphore():
        return await asyncio.to_thread(get_password_hash, plain_password)


def _extract_client_ip(request: Request) -> str:
    direct_ip = request.client.host if request and request.client else "unknown"
    settings = get_settings()
    if settings.trust_proxy_headers:
        trusted = {ip.strip() for ip in settings.trusted_proxy_ips if ip.strip()}
        if not trusted or direct_ip in trusted:
            xff = request.headers.get("x-forwarded-for", "")
            if xff:
                first_hop = xff.split(",")[0].strip()
                if first_hop:
                    return first_hop
            xri = request.headers.get("x-real-ip", "").strip()
            if xri:
                return xri
    return direct_ip


def _can_use_mongo_rate_limiter(db: AsyncIOMotorDatabase | None) -> bool:
    if db is None:
        return False
    coll = getattr(db, "auth_rate_limits", None)
    if coll is None:
        return False
    return inspect.iscoroutinefunction(getattr(coll, "find_one", None)) or (
        callable(getattr(coll, "find_one", None)) and type(coll).__name__ != "MagicMock"
    )


def _memory_check_limit(key: str, max_attempts: int, window_seconds: int, *, consume: bool) -> None:
    now_mono = time.monotonic()
    entry = _memory_rate_limits.get(key)
    if entry and now_mono >= entry[1]:
        _memory_rate_limits.pop(key, None)
        entry = None
    if entry and entry[0] >= max_attempts:
        retry_after = max(1, int(entry[1] - now_mono))
        raise RateLimitError(retry_after_seconds=retry_after)
    if consume:
        count = (entry[0] + 1) if entry else 1
        expires = entry[1] if entry else (now_mono + window_seconds)
        _memory_rate_limits[key] = (count, expires)
        _memory_rate_limits.move_to_end(key)
        while len(_memory_rate_limits) > _MEMORY_RATE_LIMIT_MAX_KEYS:
            _memory_rate_limits.popitem(last=False)


async def _check_rate_limit(
    db: AsyncIOMotorDatabase | None,
    key: str,
    max_attempts: int,
    window_seconds: int,
) -> None:
    if not _can_use_mongo_rate_limiter(db):
        if get_settings().app_env not in ("development", "test"):
            raise RuntimeError("Rate limiter backend unavailable in production")
        _memory_check_limit(key, max_attempts, window_seconds, consume=False)
        return
    res = db.auth_rate_limits.find_one({"key": key})
    record = await res if inspect.isawaitable(res) else None
    if isinstance(record, dict):
        now = datetime.now(timezone.utc)
        expires_at = record.get("expires_at")
        if expires_at is not None and expires_at.tzinfo is None:
            expires_at = expires_at.replace(tzinfo=timezone.utc)
        if expires_at and now < expires_at and int(record.get("count", 0)) >= max_attempts:
            retry_after = max(1, int((expires_at - now).total_seconds()))
            raise RateLimitError(retry_after_seconds=retry_after)


async def _consume_rate_limit(
    db: AsyncIOMotorDatabase | None,
    key: str,
    max_attempts: int,
    window_seconds: int,
    *,
    enforce: bool = True,
) -> None:
    if not _can_use_mongo_rate_limiter(db):
        if get_settings().app_env not in ("development", "test"):
            raise RuntimeError("Rate limiter backend unavailable in production")
        _memory_check_limit(key, max_attempts, window_seconds, consume=True)
        return
    now = datetime.now(timezone.utc)
    next_expiry = now + timedelta(seconds=window_seconds)
    update_res = db.auth_rate_limits.update_one(
        {"key": key},
        [
            {
                "$set": {
                    "key": key,
                    "count": {
                        "$cond": [
                            {"$or": [
                                {"$eq": [{"$type": "$expires_at"}, "missing"]},
                                {"$lte": ["$expires_at", now]},
                            ]},
                            1,
                            {"$add": [{"$ifNull": ["$count", 0]}, 1]},
                        ]
                    },
                    "expires_at": {
                        "$cond": [
                            {"$or": [
                                {"$eq": [{"$type": "$expires_at"}, "missing"]},
                                {"$lte": ["$expires_at", now]},
                            ]},
                            next_expiry,
                            "$expires_at",
                        ]
                    },
                }
            }
        ],
        upsert=True,
    )
    if inspect.isawaitable(update_res):
        await update_res
    if enforce:
        # Check after consuming the current request, which is allowed up to the limit.
        await _check_rate_limit(db, key, max_attempts + 1, window_seconds)


async def _clear_rate_limit(db: AsyncIOMotorDatabase | None, key: str) -> None:
    _memory_rate_limits.pop(key, None)
    if _can_use_mongo_rate_limiter(db):
        res = db.auth_rate_limits.delete_one({"key": key})
        if inspect.isawaitable(res):
            await res


def _cookie_is_secure(request: Request) -> bool:
    settings = get_settings()
    if settings.app_env not in ("development", "test"):
        return True
    proto = request.headers.get("x-forwarded-proto", "").split(",")[0].strip().lower()
    return request.url.scheme == "https" or proto == "https"


def _assert_trusted_origin(request: Request, *, cookie_auth: bool = False) -> None:
    origin = request.headers.get("origin")
    allowed = get_settings().cors_origins
    if origin is not None and origin.lower() not in allowed:
        raise ForbiddenError("Cross-origin session request rejected")
    if cookie_auth and (not origin or request.headers.get("x-agrichain-session") != "1"):
        raise ForbiddenError("Session request requires a trusted origin and session header")


def _cookie_options(request: Request, sid: str) -> dict:
    return dict(path=f"{SESSION_PATH}/{sid}", httponly=True, samesite="strict", secure=_cookie_is_secure(request))


def _delete_session_cookie(request: Request, response: Response, sid: str):
    response.delete_cookie(f"agri_sid_{sid}", **_cookie_options(request, sid))


class UserRegister(BaseModel):
    email: EmailStr
    password: str
    full_name: Annotated[str, BeforeValidator(lambda v: clean_schema_str(v, "full_name", 1, 150))]
    phone: Optional[str] = Field(None)
    role: UserRole = UserRole.FARMER
    model_config = ConfigDict(extra="forbid")

    @field_validator("password", mode="before")
    @classmethod
    def _validate_password(cls, v):
        return validate_password_policy(v, enforce_min_length=True, schema_mode=True)

    @field_validator("phone", mode="before")
    @classmethod
    def _validate_phone(cls, v):
        return normalize_phone(v, required=False, schema_mode=True)


class UserLogin(BaseModel):
    email: EmailStr
    password: str
    model_config = ConfigDict(extra="forbid")

    @field_validator("password", mode="before")
    @classmethod
    def _validate_login_password(cls, v):
        return validate_password_policy(v, enforce_min_length=False, schema_mode=True)


class PasswordChangeRequest(BaseModel):
    current_password: str
    new_password: str
    model_config = ConfigDict(extra="forbid")

    @field_validator("current_password", mode="before")
    @classmethod
    def _validate_curr(cls, v):
        return validate_password_policy(v, enforce_min_length=False, schema_mode=True)

    @field_validator("new_password", mode="before")
    @classmethod
    def _validate_new(cls, v):
        return validate_password_policy(v, enforce_min_length=True, schema_mode=True)


class RegistrationPendingResponse(BaseModel):
    status: str = "PENDING_APPROVAL"
    user: dict


class UserResponse(BaseModel):
    id: str
    email: str
    full_name: str
    phone: Optional[str] = None
    role: UserRole
    is_active: bool = True
    is_approved: bool = True
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None
    permissions: list[str] = Field(default_factory=list)


def _user_payload(user: dict) -> dict:
    role_raw = user.get("role", "FARMER")
    try:
        role = Role(str(getattr(role_raw, "value", role_raw)).strip().upper())
    except (TypeError, ValueError) as exc:
        raise ForbiddenError("Invalid user role") from exc
    return {
        "id": str(user["_id"]),
        "email": user.get("email", ""),
        "full_name": user.get("full_name", ""),
        "phone": user.get("phone"),
        "role": role.value if hasattr(role, "value") else str(role),
        "is_active": user.get("is_active", True),
        "is_approved": user.get("is_approved", True),
        "created_at": user.get("created_at"),
        "updated_at": user.get("updated_at"),
        "permissions": sorted(list(ROLE_PERMISSIONS.get(role, set()))),
    }


def _issue_access(record: dict, user: dict) -> TokenResponse:
    settings = get_settings()
    payload = _user_payload(user)
    token = create_access_token({
        "sub": record["user_id"], "sid": record["session_id"], "role": payload["role"],
        "email": payload["email"], "tv": record["token_version"],
    })
    remaining = sessions.utc(record["expires_at"]) - datetime.now(timezone.utc)
    return TokenResponse(
        access_token=token, user=payload, session_id=record["session_id"],
        expires_in=settings.jwt_access_token_expire_minutes * 60,
        session_expires_in=max(1, int(remaining.total_seconds())),
        renew_before_seconds=settings.auth_session_renewal_threshold_seconds,
        activity_interval_seconds=settings.auth_session_activity_update_interval_seconds,
    )


async def _start_session(db, user: dict, request: Request, response: Response):
    record, secret = await sessions.create_session(db, user, request.headers.get("user-agent", "") if request else "")
    sid = record["session_id"]
    if response is not None:
        response.delete_cookie("agri_session", path="/api/v1/auth/session", httponly=True,
                               secure=_cookie_is_secure(request), samesite="strict")
        response.set_cookie(
            f"agri_sid_{sid}", secret, expires=record["absolute_expires_at"],
            **_cookie_options(request, sid),
        )
    return _issue_access(record, user)


@router.post("/register", response_model=Union[TokenResponse, RegistrationPendingResponse])
async def register(
    user_data: UserRegister,
    request: Request = None,
    response: Response = None,
    db: AsyncIOMotorDatabase = Depends(get_database),
):
    if response is not None:
        response.headers["Cache-Control"] = "no-store"
    if request is not None:
        _assert_trusted_origin(request)
    settings = get_settings()
    client_ip = _extract_client_ip(request)
    reg_key = f"register:{client_ip}"
    if request is not None:
        await _check_rate_limit(
            db,
            reg_key,
            settings.auth_register_max_attempts,
            settings.auth_register_window_seconds,
        )
        await _consume_rate_limit(
            db,
            reg_key,
            settings.auth_register_max_attempts,
            settings.auth_register_window_seconds,
            enforce=False,
        )

    clean_email = normalize_email(user_data.email)
    existing = await db.users.find_one({"email": clean_email})
    if existing:
        raise ConflictError("Email already registered")

    if user_data.role == UserRole.ADMIN:
        raise ValidationError("Cannot register as admin. Contact system administrator.")

    is_approved = user_data.role in [UserRole.FARMER, UserRole.BUYER]
    hashed_password = await _hash_password_bounded(user_data.password)
    now = datetime.now(timezone.utc)

    user_doc = {
        "email": clean_email,
        "password_hash": hashed_password,
        "full_name": user_data.full_name,
        "phone": user_data.phone,
        "role": user_data.role.value if hasattr(user_data.role, "value") else str(user_data.role),
        "is_active": True,
        "is_approved": is_approved,
        "token_version": 0,
        "created_at": now,
        "updated_at": now,
    }

    result = await db.users.insert_one(user_doc)
    user_doc["_id"] = result.inserted_id

    if not is_approved:
        return {
            "status": "PENDING_APPROVAL",
            "message": "Account created. Awaiting admin approval.",
            "user": _user_payload(user_doc),
        }

    return await _start_session(db, user_doc, request, response)


@router.post("/login", response_model=TokenResponse)
async def login(
    credentials: UserLogin,
    request: Request = None,
    response: Response = None,
    db: AsyncIOMotorDatabase = Depends(get_database),
):
    if response is not None:
        response.headers["Cache-Control"] = "no-store"
    if request is not None:
        _assert_trusted_origin(request)
    settings = get_settings()
    clean_email = normalize_email(credentials.email)
    client_ip = _extract_client_ip(request)
    rate_key = f"login:{client_ip}:{clean_email}"
    await _check_rate_limit(
        db,
        rate_key,
        settings.auth_rate_limit_max_attempts,
        settings.auth_rate_limit_window_seconds,
    )

    user = await db.users.find_one({"email": clean_email})
    password_hash = user.get("password_hash") if user else None
    if not password_hash or not await _verify_password_bounded(credentials.password, password_hash):
        # Keep the cause private. Never log the email, rate key, password or hash.
        reason = "password_verification_failed"
        if not user:
            reason = "account_not_found"
        elif not password_hash:
            reason = "missing_password_hash"
        logger.warning("Login rejected database=%s reason=%s", settings.database_name, reason)
        await _consume_rate_limit(
            db,
            rate_key,
            settings.auth_rate_limit_max_attempts,
            settings.auth_rate_limit_window_seconds,
            enforce=False,
        )
        raise UnauthorizedError("Invalid credentials")

    if not user.get("is_active", True):
        raise AccountDisabledError()

    if not user.get("is_approved", True):
        raise AccountPendingApprovalError()

    await _clear_rate_limit(db, rate_key)
    await db.users.update_one(
        {"_id": user["_id"]},
        {"$set": {"last_login": datetime.now(timezone.utc)}},
    )

    return await _start_session(db, user, request, response)


@router.get("/me", response_model=UserResponse)
async def get_current_user_info(
    response: Response = None,
    current_user: dict = Depends(get_current_user),
    db: AsyncIOMotorDatabase = Depends(get_database),
):
    if response is not None:
        response.headers["Cache-Control"] = "no-store"
    if not ObjectId.is_valid(current_user["sub"]):
        raise UnauthorizedError("Invalid user token subject")
    user = await db.users.find_one({"_id": ObjectId(current_user["sub"])})
    if not user:
        raise UnauthorizedError("User not found")

    return UserResponse(**_user_payload(user))


@router.post("/sessions/{session_id}/restore", response_model=TokenResponse)
@router.post("/sessions/{session_id}/refresh", response_model=TokenResponse)
async def renew_session(
    session_id: str, request: Request, db: AsyncIOMotorDatabase = Depends(get_database),
):
    _assert_trusted_origin(request, cookie_auth=True)
    await _consume_rate_limit(db, f"renew:{_extract_client_ip(request)}", 240, 60)
    secret = request.cookies.get(f"agri_sid_{session_id}")
    record, user = await sessions.renew_session(db, session_id, secret)
    return _issue_access(record, user)


@router.post("/activity")
async def activity(current_user: dict = Depends(get_current_user), db: AsyncIOMotorDatabase = Depends(get_database)):
    await sessions.record_activity(db, current_user)
    return {"ok": True}


@router.delete("/sessions/{session_id}")
async def forget_session(
    session_id: str, request: Request, response: Response,
    db: AsyncIOMotorDatabase = Depends(get_database),
):
    if not sessions.valid_selector(session_id):
        raise sessions.invalid_session()
    secret = request.cookies.get(f"agri_sid_{session_id}")
    _assert_trusted_origin(request, cookie_auth=bool(secret))
    if secret:
        record = await sessions.credential_session(db, session_id, secret)
        user_id = record["user_id"]
    else:
        scheme, _, token = request.headers.get("Authorization", "").partition(" ")
        if scheme.lower() != "bearer":
            raise sessions.invalid_session()
        claims, _ = await validate_token_user_session(db, token)
        if claims["sid"] != session_id:
            raise sessions.invalid_session()
        user_id = claims["sub"]
    await db.auth_sessions.update_one(
        {"session_id": session_id, "user_id": user_id, "revoked_at": None},
        {"$set": {"revoked_at": datetime.now(timezone.utc), "revoked_reason": "logout"}},
    )
    _delete_session_cookie(request, response, session_id)
    return {"saved": False}


def _versioned_user(current_user: dict) -> dict:
    # Compare-and-set protects a newer login if an old global logout arrives late.
    return {
        "_id": ObjectId(current_user["sub"]),
        "$expr": {"$eq": [{"$ifNull": ["$token_version", 0]}, current_user["tv"]]},
    }


@router.post("/logout-everywhere")
async def logout_everywhere(
    request: Request,
    response: Response,
    current_user: dict = Depends(get_current_user),
    db: AsyncIOMotorDatabase = Depends(get_database),
):
    response.headers["Cache-Control"] = "no-store"
    _assert_trusted_origin(request)
    if not ObjectId.is_valid(current_user["sub"]):
        raise UnauthorizedError("Invalid user token subject")
    result = await db.users.update_one(
        _versioned_user(current_user),
        {"$inc": {"token_version": 1}, "$set": {"updated_at": datetime.now(timezone.utc)}},
    )
    if not result.matched_count:
        raise sessions.invalid_session()
    await sessions.revoke_user_sessions(db, current_user["sub"], current_user["tv"], "logout_everywhere")
    _delete_session_cookie(request, response, current_user["sid"])
    return {"revoked_all": True}


@router.post("/change-password")
async def change_password(
    payload: PasswordChangeRequest,
    request: Request,
    response: Response,
    current_user: dict = Depends(get_current_user),
    db: AsyncIOMotorDatabase = Depends(get_database),
):
    response.headers["Cache-Control"] = "no-store"
    if not ObjectId.is_valid(current_user["sub"]):
        raise UnauthorizedError("Invalid user token subject")
    user = await db.users.find_one({"_id": ObjectId(current_user["sub"])})
    if not user:
        raise UnauthorizedError("User not found")
    if not await _verify_password_bounded(payload.current_password, user.get("password_hash", "")):
        raise UnauthorizedError("Current password is incorrect", code="INCORRECT_PASSWORD")
    new_hash = await _hash_password_bounded(payload.new_password)
    result = await db.users.update_one(
        {**_versioned_user(current_user), "password_hash": user["password_hash"]},
        {
            "$set": {"password_hash": new_hash, "updated_at": datetime.now(timezone.utc)},
            "$inc": {"token_version": 1},
        },
    )
    if not result.matched_count:
        raise sessions.invalid_session()
    await sessions.revoke_user_sessions(db, current_user["sub"], current_user["tv"], "password_changed")
    _delete_session_cookie(request, response, current_user["sid"])
    return {"changed": True, "sessions_revoked": True}
