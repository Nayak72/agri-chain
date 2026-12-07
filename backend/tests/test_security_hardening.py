"""Security hardening regression suite covering BUG-08 through BUG-12 and HTTP endpoints."""

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from bson import ObjectId
from pydantic import ValidationError as PydanticValidationError

from app.api.v1.endpoints.auth import (
    PasswordChangeRequest,
    UserLogin,
    UserRegister,
    _assert_trusted_origin,
    _extract_client_ip,
    _memory_rate_limits,
    change_password,
    forget_session,
    login,
    logout_everywhere,
)
from app.api.v1.endpoints.users import UserUpdate, update_user
from app.core.config import get_settings
from app.core.constants import UserRole
from app.core.exceptions import (
    ConflictError,
    ForbiddenError,
    RateLimitError,
    UnauthorizedError,
    ValidationError,
)
from app.core.permissions import validate_token_user_session
from app.core.security import create_access_token, create_token_pair
from app.db.mongodb import get_database
from app.main import app
from app.schemas.validators import validate_password_policy


class TestPasswordPolicy:
    """BUG-08: 8-char registration minimum, 72 UTF-8 byte ceiling, legacy login compatibility."""

    def test_registration_enforces_8_chars_and_72_utf8_bytes_no_composition_rules(self):
        assert validate_password_policy("lowercaseonly") == "lowercaseonly"
        with pytest.raises(ValidationError, match="at least 8"):
            validate_password_policy("short77")
        # 25 euro signs = 75 UTF-8 bytes (> 72 bcrypt limit) even though len == 25 characters
        over_72_bytes = "€" * 25
        with pytest.raises(ValidationError, match="72 UTF-8 bytes"):
            validate_password_policy(over_72_bytes)
        with pytest.raises(PydanticValidationError):
            UserRegister(
                email="newfarmer@example.com",
                password=over_72_bytes,
                full_name="New Farmer",
                role=UserRole.FARMER,
            )

    def test_login_accepts_legacy_short_password_but_blocks_blank_or_over_72_bytes(self):
        legacy = UserLogin(email="legacy@agrichain.com", password="demo")
        assert legacy.password == "demo"
        with pytest.raises(PydanticValidationError):
            UserLogin(email="legacy@agrichain.com", password="   ")
        with pytest.raises(PydanticValidationError):
            UserLogin(email="legacy@agrichain.com", password="a" * 73)


class TestTwoScopeSessionRevocation:
    """BUG-09, BUG-10, BUG-12: Current-session jti revocation vs account-wide token_version."""

    @pytest.mark.asyncio
    async def test_ordinary_logout_revokes_only_jti_without_bumping_token_version(self):
        user_id = str(ObjectId())
        t1 = create_token_pair(user_id, "buyer@example.com", "BUYER", token_version=0)["access_token"]
        t2 = create_token_pair(user_id, "buyer@example.com", "BUYER", token_version=0)["access_token"]

        revoked_jtis: set[str] = set()
        user_doc = {
            "_id": ObjectId(user_id),
            "email": "buyer@example.com",
            "role": "BUYER",
            "is_active": True,
            "is_approved": True,
            "token_version": 0,
        }

        async def _find_revoked(query, *_args, **_kwargs):
            return {"_id": ObjectId()} if query.get("jti") in revoked_jtis else None

        async def _upsert_revoked(filt, *_args, **_kwargs):
            if filt.get("jti"):
                revoked_jtis.add(filt["jti"])
            return SimpleNamespace(upserted_id=ObjectId())

        mock_db = MagicMock()
        mock_db.users.find_one = AsyncMock(return_value=user_doc)
        mock_db.users.update_one = AsyncMock()
        mock_db.revoked_sessions.find_one = AsyncMock(side_effect=_find_revoked)
        mock_db.revoked_sessions.update_one = AsyncMock(side_effect=_upsert_revoked)

        req = SimpleNamespace(
            headers={"Authorization": f"Bearer {t1}", "origin": "http://localhost:3000"},
            cookies={},
            url=SimpleNamespace(scheme="http"),
        )
        resp = SimpleNamespace(headers={}, delete_cookie=MagicMock())
        await forget_session(request=req, response=resp, db=mock_db)

        assert mock_db.users.update_one.call_count == 0
        assert len(revoked_jtis) == 1
        with pytest.raises(UnauthorizedError, match="revoked"):
            await validate_token_user_session(mock_db, t1)
        claims2, _ = await validate_token_user_session(mock_db, t2)
        assert claims2["sub"] == user_id

    @pytest.mark.asyncio
    async def test_invalid_or_expired_token_on_logout_never_bumps_token_version(self):
        expired = create_access_token({"sub": str(ObjectId()), "email": "x@y.com", "role": "BUYER"}, expires_delta=timedelta(minutes=-5))
        mock_db = MagicMock()
        mock_db.users.update_one = AsyncMock()
        mock_db.revoked_sessions.update_one = AsyncMock()

        req = SimpleNamespace(
            headers={"Authorization": f"Bearer {expired}"},
            cookies={},
            url=SimpleNamespace(scheme="http"),
        )
        resp = SimpleNamespace(headers={}, delete_cookie=MagicMock())
        out = await forget_session(request=req, response=resp, db=mock_db)
        assert out == {"saved": False}
        assert mock_db.users.update_one.call_count == 0
        assert mock_db.revoked_sessions.update_one.call_count == 0

    @pytest.mark.asyncio
    async def test_logout_everywhere_and_change_password_increment_token_version(self, monkeypatch):
        user_oid = ObjectId()
        user_id = str(user_oid)
        token_v0 = create_token_pair(user_id, "farmer@example.com", "FARMER", token_version=0)["access_token"]
        user_state = {
            "_id": user_oid,
            "email": "farmer@example.com",
            "role": "FARMER",
            "is_active": True,
            "is_approved": True,
            "token_version": 0,
            "password_hash": "hash-old",
        }

        async def _inc_tv(filt, update):
            if "$inc" in update:
                user_state["token_version"] += update["$inc"].get("token_version", 0)
            return SimpleNamespace(matched_count=1)

        mock_db = MagicMock()
        mock_db.users.find_one = AsyncMock(side_effect=lambda *_, **__: user_state)
        mock_db.users.update_one = AsyncMock(side_effect=_inc_tv)
        mock_db.revoked_sessions.find_one = AsyncMock(return_value=None)

        req = SimpleNamespace(headers={"origin": "http://localhost:3000"}, url=SimpleNamespace(scheme="http", netloc="test"))
        resp = SimpleNamespace(headers={}, delete_cookie=MagicMock())
        out = await logout_everywhere(request=req, response=resp, current_user={"sub": user_id}, db=mock_db)
        assert out == {"revoked_all": True}
        assert user_state["token_version"] == 1
        with pytest.raises(UnauthorizedError, match="Session invalidated"):
            await validate_token_user_session(mock_db, token_v0)

        monkeypatch.setattr("app.api.v1.endpoints.auth._verify_password_bounded", AsyncMock(return_value=True))
        monkeypatch.setattr("app.api.v1.endpoints.auth._hash_password_bounded", AsyncMock(return_value="hash-new"))
        token_v1 = create_token_pair(user_id, "farmer@example.com", "FARMER", token_version=1)["access_token"]
        res = await change_password(
            payload=PasswordChangeRequest(current_password="oldpass12", new_password="newpassword12"),
            request=req,
            response=resp,
            current_user={"sub": user_id},
            db=mock_db,
        )
        assert res["sessions_revoked"] is True
        assert user_state["token_version"] == 2
        with pytest.raises(UnauthorizedError):
            await validate_token_user_session(mock_db, token_v1)

    @pytest.mark.asyncio
    async def test_suspension_and_admin_self_modification_guards(self, monkeypatch):
        admin_id = str(ObjectId())
        farmer_oid = ObjectId()
        farmer_id = str(farmer_oid)
        target_doc = {
            "_id": farmer_oid,
            "full_name": "Target Farmer",
            "role": "FARMER",
            "is_active": True,
            "token_version": 0,
        }

        async def _fake_txn(cb):
            return await cb(None)

        monkeypatch.setattr("app.api.v1.endpoints.users.run_in_txn", _fake_txn)
        monkeypatch.setattr("app.api.v1.endpoints.users.append_ledger_block", AsyncMock())

        mock_db = MagicMock()
        mock_db.users.find_one = AsyncMock(return_value=target_doc)
        captured_updates = []

        async def _update_one(filt, upd, **_kwargs):
            captured_updates.append(upd)
            return SimpleNamespace(matched_count=1)

        mock_db.users.update_one = AsyncMock(side_effect=_update_one)
        mock_db.admin_audit_events.insert_one = AsyncMock()

        await update_user(
            user_id=farmer_id,
            user_data=UserUpdate(is_active=False, reason="Compliance suspension"),
            current_user={"sub": admin_id, "role": UserRole.ADMIN},
            db=mock_db,
        )
        assert captured_updates[-1]["$inc"]["token_version"] == 1

        # Admin cannot demote or deactivate self
        mock_db.users.find_one = AsyncMock(return_value={
            "_id": ObjectId(admin_id),
            "full_name": "Self Admin",
            "role": "ADMIN",
            "is_active": True,
        })
        with pytest.raises(ForbiddenError):
            await update_user(
                user_id=admin_id,
                user_data=UserUpdate(is_active=False, reason="Accidental self-lockout"),
                current_user={"sub": admin_id, "role": UserRole.ADMIN},
                db=mock_db,
            )


class TestRateLimitOriginAndHttpSecurity:
    """BUG-11 + Origin checks + ASGI HTTP transport verification."""

    @pytest.mark.asyncio
    async def test_rate_limiter_runs_before_bcrypt_and_returns_429_retry_after(self, monkeypatch):
        _memory_rate_limits.clear()
        bcrypt_calls = 0

        async def _spy_verify(plain, hashed):
            nonlocal bcrypt_calls
            bcrypt_calls += 1
            return False

        monkeypatch.setattr("app.api.v1.endpoints.auth._verify_password_bounded", _spy_verify)
        monkeypatch.setattr(get_settings(), "auth_rate_limit_max_attempts", 2)
        monkeypatch.setattr(get_settings(), "auth_rate_limit_window_seconds", 60)

        mock_db = MagicMock()
        mock_db.users.find_one = AsyncMock(return_value={
            "_id": ObjectId(),
            "email": "victim@example.com",
            "role": "BUYER",
            "password_hash": "hash",
            "is_active": True,
            "is_approved": True,
        })
        # Force in-memory limiter with deterministic mock coll
        monkeypatch.setattr("app.api.v1.endpoints.auth._can_use_mongo_rate_limiter", lambda _db: False)

        app.dependency_overrides[get_database] = lambda: mock_db
        try:
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
                for _ in range(2):
                    r = await client.post("/api/v1/auth/login", json={"email": "victim@example.com", "password": "wrong"})
                    assert r.status_code == 401
                assert bcrypt_calls == 2

                blocked = await client.post("/api/v1/auth/login", json={"email": "victim@example.com", "password": "wrong"})
                assert blocked.status_code == 429
                assert "Retry-After" in blocked.headers
                # Bcrypt MUST NOT run once rate-limited
                assert bcrypt_calls == 2
        finally:
            app.dependency_overrides.clear()
            _memory_rate_limits.clear()

    def test_proxy_ip_header_ignored_unless_trusted(self, monkeypatch):
        settings = get_settings()
        req = SimpleNamespace(
            headers={"x-forwarded-for": "1.2.3.4, 10.0.0.1"},
            client=SimpleNamespace(host="198.51.100.5"),
        )
        monkeypatch.setattr(settings, "trust_proxy_headers", False)
        assert _extract_client_ip(req) == "198.51.100.5"

        monkeypatch.setattr(settings, "trust_proxy_headers", True)
        monkeypatch.setattr(settings, "trusted_proxy_ips", ["10.0.0.2"])
        assert _extract_client_ip(req) == "198.51.100.5"

        monkeypatch.setattr(settings, "trusted_proxy_ips", ["198.51.100.5"])
        assert _extract_client_ip(req) == "1.2.3.4"

    def test_origin_enforcement_on_cookie_requests(self):
        good_req = SimpleNamespace(headers={"origin": "http://localhost:3000"}, url=SimpleNamespace(scheme="http", netloc="test"))
        _assert_trusted_origin(good_req)

        bad_req = SimpleNamespace(headers={"origin": "https://evil.attacker.example"}, url=SimpleNamespace(scheme="http", netloc="test"))
        with pytest.raises(ForbiddenError):
            _assert_trusted_origin(bad_req)

    @pytest.mark.asyncio
    async def test_http_unhandled_error_and_cache_headers(self):
        mock_db = MagicMock()
        mock_db.revoked_sessions.find_one = AsyncMock(return_value=None)
        app.dependency_overrides[get_database] = lambda: mock_db
        try:
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
                session_get = await client.get("/api/v1/auth/session")
                assert session_get.status_code == 200
                assert session_get.headers.get("cache-control") == "no-store"

                # Invalid login validation envelope preserves error_code & clean field_errors
                bad_payload = await client.post("/api/v1/auth/login", json={"email": "not-an-email", "password": ""})
                assert bad_payload.status_code == 422
                body = bad_payload.json()
                assert "error" in body and "field_errors" in body["error"]
                assert "traceback" not in str(body).lower()
        finally:
            app.dependency_overrides.clear()
