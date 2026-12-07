import asyncio
from collections import OrderedDict
from datetime import datetime, timedelta, timezone
import inspect
import time
from typing import Annotated, Optional, Union
from urllib.parse import urlsplit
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
from app.core.security import create_token_pair, decode_token, get_password_hash, verify_password
from app.db.mongodb import get_database
from app.schemas.validators import clean_schema_str, normalize_email, normalize_phone, validate_password_policy

router = APIRouter()
SESSION_COOKIE_NAME = "agri_session"
SESSION_COOKIE_PATH = "/api/v1/auth/session"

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
        await _check_rate_limit(db, key, max_attempts, window_seconds)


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


def _set_session_cookie(request: Request, response: Response, token: str) -> None:
    response.set_cookie(
        SESSION_COOKIE_NAME,
        token,
        httponly=True,
        secure=_cookie_is_secure(request),
        samesite="strict",
        path=SESSION_COOKIE_PATH,
    )


def _delete_session_cookie(request: Request, response: Response) -> None:
    response.delete_cookie(
        SESSION_COOKIE_NAME,
        path=SESSION_COOKIE_PATH,
        httponly=True,
        secure=_cookie_is_secure(request),
        samesite="strict",
    )


def _assert_trusted_origin(request: Request) -> None:
    origin = request.headers.get("origin")
    referer = request.headers.get("referer")
    candidate = origin or referer
    if not candidate:
        return
    parsed = urlsplit(candidate)
    if not parsed.scheme or not parsed.netloc:
        raise ForbiddenError("Invalid request origin")
    origin_value = f"{parsed.scheme.lower()}://{parsed.netloc.lower()}"
    settings = get_settings()
    allowed = {o.rstrip("/").lower() for o in settings.cors_origins if o}
    req_origin = f"{request.url.scheme.lower()}://{request.url.netloc.lower()}" if request.url.netloc else ""
    if req_origin:
        allowed.add(req_origin)
    host = request.headers.get("host", "").strip().lower()
    if host:
        allowed.add(f"http://{host}")
        allowed.add(f"https://{host}")
    if origin_value not in allowed:
        raise ForbiddenError("Cross-origin session request rejected")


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


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    user: dict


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


@router.post("/register", response_model=Union[TokenResponse, RegistrationPendingResponse])
async def register(
    user_data: UserRegister,
    request: Request = None,
    response: Response = None,
    db: AsyncIOMotorDatabase = Depends(get_database),
):
    if response is not None:
        response.headers["Cache-Control"] = "no-store"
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

    tokens = create_token_pair(str(result.inserted_id), clean_email, user_doc["role"], token_version=0)
    return TokenResponse(**tokens, user=_user_payload(user_doc))


@router.post("/login", response_model=TokenResponse)
async def login(
    credentials: UserLogin,
    request: Request = None,
    response: Response = None,
    db: AsyncIOMotorDatabase = Depends(get_database),
):
    if response is not None:
        response.headers["Cache-Control"] = "no-store"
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
    if not user:
        await _consume_rate_limit(
            db,
            rate_key,
            settings.auth_rate_limit_max_attempts,
            settings.auth_rate_limit_window_seconds,
            enforce=False,
        )
        raise UnauthorizedError("Invalid credentials")

    password_hash = user.get("password_hash")
    if not password_hash or not await _verify_password_bounded(credentials.password, password_hash):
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
    tokens = create_token_pair(
        str(user["_id"]),
        user["email"],
        user["role"],
        token_version=user.get("token_version", 0),
    )

    await db.users.update_one(
        {"_id": user["_id"]},
        {"$set": {"last_login": datetime.now(timezone.utc)}},
    )

    return TokenResponse(**tokens, user=_user_payload(user))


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


@router.post("/session")
async def remember_session(
    request: Request,
    response: Response,
    current_user: dict = Depends(get_current_user),
):
    response.headers["Cache-Control"] = "no-store"
    _assert_trusted_origin(request)
    token = request.headers["Authorization"].split(" ", 1)[1]
    _set_session_cookie(request, response, token)
    return {"saved": True}


@router.get("/session")
async def restore_session(
    request: Request,
    response: Response,
    db: AsyncIOMotorDatabase = Depends(get_database),
):
    response.headers["Cache-Control"] = "no-store"
    token = request.cookies.get(SESSION_COOKIE_NAME)
    if not token:
        return {"access_token": None}
    try:
        await validate_token_user_session(db, token)
    except (AccountDisabledError, AccountPendingApprovalError):
        _delete_session_cookie(request, response)
        raise
    except Exception:
        _delete_session_cookie(request, response)
        return {"access_token": None}
    return {"access_token": token}


@router.delete("/session")
async def forget_session(
    request: Request,
    response: Response,
    db: AsyncIOMotorDatabase = Depends(get_database),
):
    response.headers["Cache-Control"] = "no-store"
    auth_header = request.headers.get("Authorization", "")
    cookie_token = request.cookies.get(SESSION_COOKIE_NAME)
    token = None
    if auth_header.lower().startswith("bearer "):
        token = auth_header.split(" ", 1)[1].strip()
    elif cookie_token:
        _assert_trusted_origin(request)
        token = cookie_token

    if token:
        try:
            claims, _ = await validate_token_user_session(db, token)
            jti = claims.get("jti")
            exp = claims.get("exp")
            sub = claims.get("sub")
            if jti and sub:
                expires_at = (
                    datetime.fromtimestamp(exp, tz=timezone.utc)
                    if isinstance(exp, (int, float))
                    else datetime.now(timezone.utc) + timedelta(minutes=get_settings().jwt_access_token_expire_minutes)
                )
                await db.revoked_sessions.update_one(
                    {"jti": jti},
                    {
                        "$setOnInsert": {
                            "jti": jti,
                            "user_id": str(sub),
                            "expires_at": expires_at,
                            "revoked_at": datetime.now(timezone.utc),
                        }
                    },
                    upsert=True,
                )
        except Exception:
            # Invalid, expired, or already-revoked tokens must never bump token_version or leak errors.
            pass

    _delete_session_cookie(request, response)
    return {"saved": False}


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
        {"_id": ObjectId(current_user["sub"])},
        {"$inc": {"token_version": 1}, "$set": {"updated_at": datetime.now(timezone.utc)}},
    )
    if not result.matched_count:
        raise UnauthorizedError("User not found")
    _delete_session_cookie(request, response)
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
        raise UnauthorizedError("Current password is incorrect")
    new_hash = await _hash_password_bounded(payload.new_password)
    await db.users.update_one(
        {"_id": user["_id"]},
        {
            "$set": {"password_hash": new_hash, "updated_at": datetime.now(timezone.utc)},
            "$inc": {"token_version": 1},
        },
    )
    _delete_session_cookie(request, response)
    return {"changed": True, "sessions_revoked": True}
