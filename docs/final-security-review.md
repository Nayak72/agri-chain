# AgriChain Final Security Review

> Historical review. The [current session architecture](authentication.md) supersedes the authentication and verification notes below.

**Date:** 2026-12-07  
**Scope:** Authentication, Session Lifecycle, Rate Limiting, Input/Boundary Validation, CORS/CSRF/Headers, and Secret/Log Hygiene

---

## 1. Password & Payload Hardening (`BUG-08`, `BUG-09`)

- **Password Policy:** New registrations and admin/user password updates enforce a minimum of 8 characters and a maximum of **72 UTF-8 bytes** prior to `bcrypt` hashing (preventing silent truncation). Existing legacy accounts remain able to authenticate (`>= 1` character, `<= 72` UTF-8 bytes).
- **Log & Error Sanitization:** Auth failures, conflict responses, and exception handlers avoid leaking internal stack traces, PII, or raw database identifiers.

## 2. Atomic Rate Limiting & CPU Protection (`BUG-11`)

- **MongoDB-Backed Limiter:** `auth_rate_limits` uses atomic `$inc` with explicit application-checked `window_expires_at` timestamps (with a TTL index for cleanup, never relying solely on async TTL deletion).
- **Granularity:** Separate per-IP and per-`ip:email` login limits, plus per-IP registration limits, returning `Retry-After` headers on `429 Too Many Requests`.
- **Bounded Bcrypt Concurrency:** `asyncio.Semaphore` bounds concurrent `asyncio.to_thread` bcrypt verifications to mitigate CPU-exhaustion DoS.
- **Trusted Proxy Configuration:** Client IP extraction respects `TRUST_PROXY_HEADERS` configuration rather than blindly trusting `X-Forwarded-For`.

## 3. Two-Scope Session Revocation & Cookie CSRF (`BUG-12`)

- **Current-Session Revocation:** `DELETE /api/v1/auth/session` extracts the validated session `jti` and `exp` and inserts it into `revoked_sessions` (TTL-indexed on `expires_at`), without bumping `db.users.token_version`.
- **Account-Wide Revocation:** `token_version` on `db.users` increments only on password changes, account suspension/deactivation, incompatible role changes, or explicit logout-everywhere actions. Invalid, expired, or already-revoked tokens never trigger account-wide revocation.
- **Cookie & CSRF Controls:** Cookie-authenticated session mutations (`POST`/`DELETE /api/v1/auth/session`) validate `Origin`/`Referer` headers and set `HttpOnly`, `SameSite=Strict`, explicit `max_age`, `path="/api/v1/auth/session"`, `Cache-Control: no-store`, and production `Secure` flag.

## 4. Client Auth Interceptor & Ordered Logout (`BUG-10`, `BUG-12`)

- **401 vs 403 Separation:** `apiClient` invalidates local session state on `401` or explicit `403` codes (`ACCOUNT_DISABLED`, `ACCOUNT_PENDING_APPROVAL`) scoped to `tokenStore.generation()`, while ordinary `403` permission errors preserve the authenticated session.
- **Ordered Logout:** `AuthContext.logout()` captures the active Bearer token, advances `tokenStore` generation, clears local token/user state and React Query cache, then sends `DELETE /auth/session` with the captured token. Failed remote revocations surface a warning and set `sessionStorage.agrichain_logout_pending` to prevent silent auto-restore on refresh.

## 5. Regex & Query Safety (`BUG-19`)

- Route search in `list_shipments` escapes user-supplied regex metacharacters (`re.escape`) and bounds query complexity to prevent ReDoS.

## 6. Security Verification Summary

- `backend/tests/test_security_hardening.py` and `frontend/src/test/stabilization-ui.test.jsx` verify 8–72 byte password bounds, rate-limit resets, two-scope `jti` vs `token_version` revocation, `Origin`/`Referer` checks, `401` vs `403` handling, and ordered logout.
- Live MongoDB TTL index creation and end-to-end browser cookie round-trips remain **partially verified** (source-implemented and unit/API-mocked) due to container constraints (`mongod` and Chromium unavailable).
