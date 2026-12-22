"""Security hardening regression suite covering BUG-08 through BUG-12 and HTTP endpoints."""

from datetime import timedelta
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
    logout_everywhere,
)
from app.api.v1.endpoints.users import UserUpdate, update_user
from app.core.config import get_settings
from app.core.constants import UserRole
from app.core.exceptions import (
    ForbiddenError,
    UnauthorizedError,
    ValidationError,
)
from app.core.permissions import validate_token_user_session
from app.core.security import create_access_token, decode_token
from app.services.auth_service import create_session
from app.api.v1.endpoints.auth import _issue_access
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
    """Session-level revocation vs account-wide token_version."""

    @pytest.mark.asyncio
    async def test_ordinary_logout_revokes_only_selected_session_without_bumping_token_version(self):
        user = {"_id": ObjectId(), "role": "BUYER", "email": "buyer@example.com"}
        db = MagicMock()
        db.users.find_one = AsyncMock(return_value=user)
        db.revoked_sessions.find_one = AsyncMock(return_value=None)
        db.auth_sessions.insert_one = AsyncMock()
        records = {}
        for _ in range(2):
            record, _ = await create_session(db, user)
            records[record["session_id"]] = record
        db.auth_sessions.find_one = AsyncMock(side_effect=lambda q: records.get(q["session_id"]))
        first, second = records.values()
        token = _issue_access(first, user).access_token
        another = _issue_access(first, user).access_token
        other = _issue_access(second, user).access_token

        async def revoke(query, update):
            records[query["session_id"]].update(update["$set"])

        db.auth_sessions.update_one = AsyncMock(side_effect=revoke)
        req = SimpleNamespace(headers={"Authorization": f"Bearer {token}"}, cookies={}, url=SimpleNamespace(scheme="http"))
        resp = SimpleNamespace(headers={}, delete_cookie=MagicMock())
        with pytest.raises(UnauthorizedError):
            await forget_session(second["session_id"], req, resp, db)
        await forget_session(first["session_id"], req, resp, db)
        db.users.update_one.assert_not_called()
        for rejected in (token, another):
            with pytest.raises(UnauthorizedError, match="revoked"):
                await validate_token_user_session(db, rejected)
        assert (await validate_token_user_session(db, other))[0]["sid"] == second["session_id"]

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
        with pytest.raises(UnauthorizedError) as exc:
            await forget_session("a" * 64, req, resp, mock_db)
        assert exc.value.code == "ACCESS_TOKEN_EXPIRED"
        mock_db.auth_sessions.update_one.assert_not_called()
        assert mock_db.users.update_one.call_count == 0
        assert mock_db.revoked_sessions.update_one.call_count == 0

    @pytest.mark.asyncio
    async def test_logout_everywhere_and_change_password_increment_token_version(self, monkeypatch):
        user_oid = ObjectId()
        user_id = str(user_oid)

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
        mock_db.auth_sessions.insert_one = AsyncMock()
        mock_db.auth_sessions.update_many = AsyncMock()
        record, _ = await create_session(mock_db, user_state)
        token_v0 = _issue_access(record, user_state).access_token
        mock_db.auth_sessions.find_one = AsyncMock(return_value=record)
        mock_db.users.find_one = AsyncMock(side_effect=lambda *_, **__: user_state)
        mock_db.users.update_one = AsyncMock(side_effect=_inc_tv)
        mock_db.revoked_sessions.find_one = AsyncMock(return_value=None)

        req = SimpleNamespace(headers={"origin": "http://localhost:3000"}, url=SimpleNamespace(scheme="http", netloc="test"))
        resp = SimpleNamespace(headers={}, delete_cookie=MagicMock())
        out = await logout_everywhere(request=req, response=resp, current_user=decode_token(token_v0), db=mock_db)
        assert out == {"revoked_all": True}
        assert user_state["token_version"] == 1
        with pytest.raises(UnauthorizedError, match="Session revoked"):
            await validate_token_user_session(mock_db, token_v0)

        monkeypatch.setattr("app.api.v1.endpoints.auth._verify_password_bounded", AsyncMock(return_value=True))
        monkeypatch.setattr("app.api.v1.endpoints.auth._hash_password_bounded", AsyncMock(return_value="hash-new"))
        record, _ = await create_session(mock_db, user_state)
        mock_db.auth_sessions.find_one.return_value = record
        token_v1 = _issue_access(record, user_state).access_token
        res = await change_password(
            payload=PasswordChangeRequest(current_password="oldpass12", new_password="newpassword12"),
            request=req,
            response=resp,
            current_user=decode_token(token_v1),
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
        mock_db.auth_sessions.update_many = AsyncMock()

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

    @pytest.mark.parametrize("user,reason", [
        (None, "account_not_found"),
        ({"role": "ADMIN"}, "missing_password_hash"),
        ({"password_hash": "private-hash"}, "password_verification_failed"),
    ])
    async def test_login_diagnostics_stay_in_server_logs(self, user, reason, caplog, monkeypatch):
        db = MagicMock()
        db.users.find_one = AsyncMock(return_value=user)
        monkeypatch.setattr("app.api.v1.endpoints.auth._can_use_mongo_rate_limiter", lambda db: False)
        monkeypatch.setattr(get_settings(), "database_name", "agri_chain_test")
        app.dependency_overrides[get_database] = lambda: db
        try:
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
                response = await client.post("/api/v1/auth/login", json={
                    "email": "operator@example.com", "password": "private-password",
                })
            assert response.status_code == 401
            assert response.json()["error"]["message"] == "Invalid credentials"
            assert "set-cookie" not in response.headers
            assert f"database=agri_chain_test reason={reason}" in caplog.text
            assert reason not in response.text and "agri_chain_test" not in response.text
            for secret in ("operator@example.com", "private-password", "private-hash"):
                assert secret not in caplog.text
            db.auth_sessions.insert_one.assert_not_called()
        finally:
            app.dependency_overrides.clear()
            _memory_rate_limits.clear()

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
                assert session_get.status_code == 404
                assert session_get.headers.get("cache-control") == "no-store"

                # Invalid login validation envelope preserves error_code & clean field_errors
                bad_payload = await client.post("/api/v1/auth/login", json={"email": "not-an-email", "password": ""})
                assert bad_payload.status_code == 422
                body = bad_payload.json()
                assert "error" in body and "field_errors" in body["error"]
                assert "traceback" not in str(body).lower()
        finally:
            app.dependency_overrides.clear()


@pytest.mark.parametrize("values", [
    {"jwt_access_token_expire_minutes": 0},
    {"auth_session_idle_timeout_minutes": 0},
    {"auth_session_absolute_timeout_hours": -1},
    {"auth_session_renewal_threshold_seconds": 900, "jwt_access_token_expire_minutes": 15},
    {"auth_session_activity_update_interval_seconds": 60, "auth_session_idle_timeout_minutes": 1},
    {"cors_origins": "*"},
])
def test_invalid_session_configuration(values):
    from app.core.config import Settings
    with pytest.raises(ValueError):
        Settings(_env_file=None, **values)


async def test_logout_does_not_mask_database_failure():
    db = MagicMock()
    db.auth_sessions.insert_one = AsyncMock()
    record, secret = await create_session(db, {"_id": ObjectId()})
    sid = record["session_id"]
    req = SimpleNamespace(
        headers={"origin": get_settings().cors_origins[0], "x-agrichain-session": "1"},
        cookies={f"agri_sid_{sid}": secret}, url=SimpleNamespace(scheme="https"),
    )
    resp = SimpleNamespace(delete_cookie=MagicMock())
    db.auth_sessions.find_one = AsyncMock(return_value=record)
    db.auth_sessions.update_one = AsyncMock(side_effect=RuntimeError("DB unavailable"))
    with pytest.raises(RuntimeError, match="DB unavailable"):
        await forget_session(sid, req, resp, db)
    resp.delete_cookie.assert_not_called()


def test_every_business_route_depends_on_session_validation():
    from fastapi.routing import APIRoute
    from app.core.permissions import get_current_user

    def guarded(dependency):
        return dependency.call is get_current_user or any(guarded(child) for child in dependency.dependencies)

    public_or_cookie = {
        "/api/v1/auth/login", "/api/v1/auth/register", "/api/v1/auth/sessions/{session_id}",
        "/api/v1/auth/sessions/{session_id}/restore", "/api/v1/auth/sessions/{session_id}/refresh",
    }
    routes = [route for route in app.routes if isinstance(route, APIRoute) and route.path.startswith("/api/v1/")]
    assert routes
    assert {route.path for route in routes if not guarded(route.dependant)} == public_or_cookie


async def test_valid_access_claims_require_database_and_honor_legacy_jti_revocation():
    from fastapi import HTTPException
    db = MagicMock()
    user = {"_id": ObjectId(), "role": "BUYER"}
    db.auth_sessions.insert_one = AsyncMock()
    record, _ = await create_session(db, user)
    token = _issue_access(record, user).access_token
    with pytest.raises(HTTPException) as failed:
        await validate_token_user_session(None, token)
    assert failed.value.status_code == 503
    db.users.find_one = AsyncMock(return_value=user)
    db.auth_sessions.find_one = AsyncMock(return_value=record)
    db.revoked_sessions.find_one = AsyncMock(return_value={"_id": ObjectId()})
    with pytest.raises(UnauthorizedError, match="revoked"):
        await validate_token_user_session(db, token)
    db.revoked_sessions.find_one.assert_awaited_once_with({"jti": decode_token(token)["jti"]}, {"_id": 1})
