# AgriChain authentication and tab isolation

## What changed

The previous browser cookie held a single JWT at `/api/v1/auth/session`. Each login replaced that cookie. After a reload, even a tab that had shown another account obtained the last login's JWT. Deleting the cookie also affected every tab.

| Behavior | Previously | Now |
| --- | --- | --- |
| Account selection | One shared cookie | One non-secret selector per tab |
| Proof for restoration | Shared access JWT | Opaque secret in a cookie specific to that selector |
| Access expiry | Sign in again | Renew within a bounded server session |
| Sign out | Delete the shared cookie and revoke one JWT | Revoke the selected session and all its access tokens |
| Sign out everywhere | Account token version | Account token version and user-scoped session revocation |
| Cached records | Shared query client inside a tab | Separate query client for each mounted session |

The tab stores `agrichain.active_session_id` in sessionStorage. Only pending logout selectors may also persist, under `agrichain.pending_logouts`. Each tab holds its user and access JWT in memory. An independent tab opening a protected route goes to login. A duplicate can inherit the original session until the user chooses **Account → Switch account**. This detaches the current tab locally. It leaves the inherited session usable in the original tab. Use **Sign out** to revoke that session, including any duplicate still using it.

Browser cookies remain shared across the origin. This design isolates independent logins during normal use. It cannot isolate accounts from malicious same-origin scripts, someone controlling the browser profile, or a user who copies a selector between tabs in the same cookie jar. Use separate browser profiles for distinct trust boundaries. A tab that closes without signing out leaves a bounded session until expiry or revocation.

## API

Paths below are relative to `/api/v1/auth`. Token responses contain `user` (including permissions), `session_id`, `access_token`, `token_type: bearer`, `expires_in`, `session_expires_in`, `renew_before_seconds` and `activity_interval_seconds`. All durations are seconds. The session deadline is a snapshot that can move after activity, up to the absolute limit. Authentication responses use `Cache-Control: no-store`.

| Request | Authorization and result |
| --- | --- |
| `POST /login` | Email and password. Creates a fresh session and returns a token response. |
| `POST /register` | Existing registration fields. Farmer and Buyer receive a session. Warehouse Manager, Transporter and Driver receive `PENDING_APPROVAL` without a session. Public administrator registration is blocked. |
| `GET /me` | Bearer JWT. Returns current account and permissions. |
| `POST /sessions/{sid}/restore` | Selected cookie. Returns a fresh token response after reload. |
| `POST /sessions/{sid}/refresh` | Same validation as restore. Updates renewal time and issues a new JWT. |
| `POST /activity` | Bearer JWT. Throttled idle extension for real input in a visible tab. |
| `DELETE /sessions/{sid}` | Selected cookie or a valid bearer bound to this session. Revokes the session and expires only its cookie. |
| `POST /logout-everywhere` | Bearer JWT. Increments the current account version and revokes its older sessions. |
| `POST /change-password` | Bearer JWT and `current_password`, `new_password`. Verifies the existing password, replaces the bcrypt hash, revokes the user's sessions and requires login. |

Cookie-authenticated requests require an exact allowed `Origin` and `X-AgriChain-Session: 1`. Use the same public site for the UI and API. Browser requests use credentialed Axios clients. The backend reads only `agri_sid_<sid>` at `/api/v1/auth/sessions/<sid>`. The host-only cookie is HttpOnly, SameSite=Strict and Secure outside development/test or over HTTPS. It expires at the absolute deadline. The secret remains stable to support concurrent renewals in duplicate tabs. Requests with missing, mismatched or invalid credentials never search for another account. Login and registration retain the existing bcrypt concurrency bounds and rate limits. Restore and refresh share a 240-request per minute IP limit. Configure trusted proxies carefully when many users share an ingress.

Access claims include `sub`, `sid`, `role`, `tv`, `jti`, `type`, `iat` and `exp`. The API checks the configured signing algorithm, signature, required claims, expiry, session owner and version, account status, current role and legacy JTI revocations. Existing endpoint permissions and ownership rules still apply. Administrative suspension, role change and approval withdrawal invalidate existing sessions. The admin PATCH supports `is_approved: false` with a reason. Grant approval through the existing approve endpoint.

## MongoDB and lifecycle

Each `auth_sessions` record contains a random 256-bit hex `session_id`, immutable string `user_id`, SHA-256 digest `session_secret_hash` of a separate 256-bit random secret, `token_version`, bounded user agent, creation/activity/renewal timestamps, idle and absolute deadlines, `expires_at`, `revoked_at` and `revoked_reason`. Startup creates a unique selector index, a user index, a compound user/revocation/version index and a zero-delay TTL index on `expires_at`. Validation checks deadlines directly even when MongoDB has yet to remove the record. Renewal and activity writes require a live matching record. The version change remains authoritative if a concurrent old login inserts a stale record.

Only trusted pointer, touch, wheel and keyboard input in a visible tab triggers activity reporting. Both client and server throttle it. Polls, health checks, visibility changes and renewal never extend idle time. The client recalculates renewal on requests and browser lifecycle events. Back-forward cache restoration rechecks the current tab selector. Successful renewal maintains the same generation, mounted workspace and query cache.

Only `401 ACCESS_TOKEN_EXPIRED` from the authentication dependency permits one automatic replay. Concurrent callers share one renewal. A timeout or failed network request never causes an automatic mutation replay. Ordinary permission failures and incorrect current passwords preserve the login. A disabled, pending, expired, revoked or invalid session clears the affected tab. Other tabs learn about server revocation on their next authenticated request or session check.

Temporary verification failures block protected content and preserve the selector. Recovery retries at 1, 2, 4, 8, 16 and 30 seconds, respecting longer rate-limit guidance. **Retry now** and reconnecting can retry again. Offline sign-out immediately clears local state. The tab retries DELETE for the original selector on reconnect or reload. Closing the tab before cleanup can discard that marker. Use **Account → Sign out everywhere** from a connected session if remote revocation cannot be confirmed.

## Configuration and migration

```dotenv
JWT_ACCESS_TOKEN_EXPIRE_MINUTES=15
AUTH_SESSION_IDLE_TIMEOUT_MINUTES=120
AUTH_SESSION_ABSOLUTE_TIMEOUT_HOURS=12
AUTH_SESSION_RENEWAL_THRESHOLD_SECONDS=60
AUTH_SESSION_ACTIVITY_UPDATE_INTERVAL_SECONDS=60
```

All values must be positive integers. Access lifetime is capped at 60 minutes. Idle and absolute limits are capped at 30 days. Use a renewal threshold shorter than the JWT lifetime and an activity interval shorter than the idle duration. Environment variables override the backend defaults, including settings in an existing local `.env`.

1. Set `JWT_ACCESS_TOKEN_EXPIRE_MINUTES=15` in the deployment environment. The legacy value `480` produces a startup warning and uses 15 minutes. Other values above 60 still fail validation. Set `APP_ENV=production`, HTTPS, a strong random signing key of at least 32 characters and exact comma-separated UI origins in `CORS_ORIGINS`. Wildcards are rejected. Keep replica-set transactions enabled.
2. Deploy API and frontend together. Drain old API workers. Allow the startup process to create the session indexes. No database reset, password changes, data migration or demo seeding is required.
3. Keep `VITE_API_BASE_URL=/api/v1`. The Vite proxy, Nginx `/api/` location and Vercel `/api/:path*` rewrite all retain the public path. Forward the original Origin, session header, cookies and separate Set-Cookie headers. Never cache auth responses or log authorization headers, request bodies or cookies.
4. Require one new login. JWTs missing the new claims are rejected. The old session route is gone. Successful login or approved registration expires `agri_session` at its original path. Startup removes the old logout flag without consulting the old cookie.
5. On each deployed host inspect a login response in browser developer tools. Verify the cookie path, Secure, HttpOnly, SameSite and absence of Domain. Confirm a reload POSTs to that session's restore path and receives 200. Confirm DELETE expires the same cookie. Never paste requests with credentials into tickets.

## Isolated verification

From the repository root, start a replica set and choose a fresh, empty test database. Use these settings only for the local demonstration. The browser tests create actual business records.

```bash
docker compose up -d mongodb
cd backend
python -m pip install -r requirements-dev.txt
export APP_ENV=test
export MONGODB_URI='mongodb://127.0.0.1:27017/?replicaSet=rs0&directConnection=true'
export DATABASE_NAME="agri_chain_test_tabs_$(date +%s)"
export CORS_ORIGINS='http://127.0.0.1:5189,http://localhost:3000'
export JWT_ACCESS_TOKEN_EXPIRE_MINUTES=1
export AUTH_SESSION_RENEWAL_THRESHOLD_SECONDS=50
export TEST_MONGODB_URI="$MONGODB_URI" TEST_DATABASE_NAME="$DATABASE_NAME"
python -m pytest -q
python scripts/seed_demo.py
python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

In a second terminal from the repository root, start Vite.

```bash
cd frontend
npm ci
npm test
npm run build
VITE_PROXY_TARGET=http://127.0.0.1:8000 npm run dev -- --host 127.0.0.1 --port 5189 --strictPort
```

In a third terminal, run Playwright with Chromium installed. Set `CHROME_PATH` to the installed Chrome executable if needed. Leave `E2E_SHORT_TOKENS` unset for a standard lifetime. The short-token mode waits for automatic renewal in all six tabs and during a running simulation.

```bash
cd frontend
npx playwright install chromium
E2E_SHORT_TOKENS=1 npm run test:e2e -- --trace off
```

Stop the API after the run and use `python scripts/reconcile.py` in that same backend shell. Keep both test variables set so reconciliation reads the exact database used by the UI.

## Manual six-tab check

Use one normal browser profile. Open six independent tabs at `http://127.0.0.1:5189/login`. Use the demo-only credentials in `backend/scripts/seed_demo.py`.

| Tab | Role | Email |
| --- | --- | --- |
| 1 | Administrator | admin@agrichain.com |
| 2 | Farmer | farmer1@agrichain.com |
| 3 | Warehouse Manager | warehouse1@agrichain.com |
| 4 | Buyer | buyer1@agrichain.com |
| 5 | Transporter | transporter1@agrichain.com |
| 6 | Driver | driver1@agrichain.com |

1. Sign in in order. Check six distinct session selectors. Reload 1 through 6, then hard reload 6 through 1. Confirm the header name and role every time. Open a fresh seventh tab at `/dashboard` and confirm it goes to login.
2. Switch tabs and open Shipments and Ledger. With the short settings, watch for refresh after about 10 seconds. The Playwright workflow also checks the UI against `/auth/me` and checks admin-only user access in every tab.
3. Register a farm and harvest batch as Farmer. Receive and inspect it as Warehouse Manager. Place a Buyer order, accept as Farmer, book as Buyer, quote as Transporter, accept as Buyer and create the shipment as Transporter. Reload each tab before its next action.
4. Load as Warehouse Manager. Dispatch, start transit and record a checkpoint as Driver. Simulate a temperature excursion, wait through renewal, acknowledge and resolve the incident, then mark arrival and out for delivery. Confirm the inspection as Buyer. Verify Ledger and Analytics as Administrator.
5. Duplicate Farmer, switch the duplicate to Buyer and refresh the original. Sign out the original Farmer, then Buyer, confirming unrelated tabs remain usable. Sign in to two independent Farmer tabs and sign out everywhere from one. Reload the other and verify revocation. Disconnect during logout, reconnect and confirm the signed-out tab stays at login.

For security background see [OWASP session management](https://cheatsheetseries.owasp.org/cheatsheets/Session_Management_Cheat_Sheet.html) and [OWASP CSRF prevention](https://cheatsheetseries.owasp.org/cheatsheets/Cross-Site_Request_Forgery_Prevention_Cheat_Sheet.html).

## Regression changes

The previous logout tests checked revocation of one JWT. They now check that two tokens issued for a single session both fail after logout, while a second session for the same user survives. The former shared-cookie GET must return 404. The frontend tests check that cleanup retains the original selector and that only explicit access expiry triggers replay.

The replica suite now passes concrete pagination parameters when calling the alerts function directly. Its warehouse fixture has refrigeration and cold capacity so the existing incompatible-temperature assertion reaches the temperature check. The browser tests use the current receipt tab, batch labels, receipt summary and cancellation dialog. No business rule or transaction was changed for those tests.

## Verification results

- The backend suite passed 390 tests with a local MongoDB 7 replica set. The frontend passed 159 Vitest tests across 15 files. Both suites emitted warnings.
- All three Playwright scenarios passed through Vite and through a local Nginx production build. The six-role scenario used one Chrome context, six independent pages and one shared cookie jar. It checked names, roles, `/me`, admin-only access, reloads in both orders and renewal during monitoring. The recovery scenario also exercised an opener-created duplicate and offline logout.
- Vite completed the production build with a warning about the main JavaScript chunk exceeding 500 kB. The Nginx test changed the listener and upstream to loopback test ports, preserving the proxy paths.
- Stock, assignment and ledger reconciliation passed after both runs. Across two six-tab workflows and the simulator regression on the Nginx test database, four orders yielded four bookings, four quotations, four shipments and three delivery reports. The fourth shipment was deliberately cancelled.
- Testing used temporary isolated databases and local Chrome. The Vercel rewrite configuration was checked by tests. Hosted Vercel/Render, other browsers and a real machine sleep cycle were outside this run. Page history and wake behavior have automated lifecycle coverage.

## Changed files

Paths are relative to the repository root. All entries after the new files section are modifications.

### New files

- [`docs/authentication.md`](../docs/authentication.md)
- [`frontend/src/context/authLifecycle.js`](../frontend/src/context/authLifecycle.js)
- [`frontend/tests/e2e/session-recovery.spec.js`](../frontend/tests/e2e/session-recovery.spec.js)

### Backend

- [`backend/app/api/v1/endpoints/auth.py`](../backend/app/api/v1/endpoints/auth.py)
- [`backend/app/api/v1/endpoints/users.py`](../backend/app/api/v1/endpoints/users.py)
- [`backend/app/cli.py`](../backend/app/cli.py)
- [`backend/app/core/config.py`](../backend/app/core/config.py)
- [`backend/app/core/exceptions.py`](../backend/app/core/exceptions.py)
- [`backend/app/core/permissions.py`](../backend/app/core/permissions.py)
- [`backend/app/core/security.py`](../backend/app/core/security.py)
- [`backend/app/db/indexes.py`](../backend/app/db/indexes.py)
- [`backend/app/schemas/auth.py`](../backend/app/schemas/auth.py)
- [`backend/app/services/auth_service.py`](../backend/app/services/auth_service.py)

### Frontend

- [`frontend/src/App.jsx`](../frontend/src/App.jsx)
- [`frontend/src/api/auth.api.js`](../frontend/src/api/auth.api.js)
- [`frontend/src/api/client.js`](../frontend/src/api/client.js)
- [`frontend/src/components/ProtectedRoute.jsx`](../frontend/src/components/ProtectedRoute.jsx)
- [`frontend/src/components/layout/Topbar.jsx`](../frontend/src/components/layout/Topbar.jsx)
- [`frontend/src/context/AuthContext.jsx`](../frontend/src/context/AuthContext.jsx)
- [`frontend/src/pages/LoginPage.jsx`](../frontend/src/pages/LoginPage.jsx)
- [`frontend/src/pages/admin/SettingsPage.jsx`](../frontend/src/pages/admin/SettingsPage.jsx)
- [`frontend/src/pages/batches/BatchCreatePage.jsx`](../frontend/src/pages/batches/BatchCreatePage.jsx)
- [`frontend/src/pages/fleet/VehicleCreatePage.jsx`](../frontend/src/pages/fleet/VehicleCreatePage.jsx)
- [`frontend/src/pages/freight/FreightBookingCreatePage.jsx`](../frontend/src/pages/freight/FreightBookingCreatePage.jsx)
- [`frontend/src/pages/orders/OrderCreatePage.jsx`](../frontend/src/pages/orders/OrderCreatePage.jsx)
- [`frontend/src/pages/produce/ProduceCreatePage.jsx`](../frontend/src/pages/produce/ProduceCreatePage.jsx)
- [`frontend/src/pages/shipments/ShipmentCreatePage.jsx`](../frontend/src/pages/shipments/ShipmentCreatePage.jsx)

### Regression tests

- [`backend/tests/test_rbac_six_roles.py`](../backend/tests/test_rbac_six_roles.py)
- [`backend/tests/test_replica_integration.py`](../backend/tests/test_replica_integration.py)
- [`backend/tests/test_security_hardening.py`](../backend/tests/test_security_hardening.py)
- [`frontend/src/test/auth.test.js`](../frontend/src/test/auth.test.js)
- [`frontend/src/test/client.test.js`](../frontend/src/test/client.test.js)
- [`frontend/src/test/stabilization-ui.test.jsx`](../frontend/src/test/stabilization-ui.test.jsx)
- [`frontend/tests/e2e/cold-chain-simulator.spec.js`](../frontend/tests/e2e/cold-chain-simulator.spec.js)
- [`frontend/tests/e2e/mentor-demo.spec.js`](../frontend/tests/e2e/mentor-demo.spec.js)

### Configuration and documentation

- [`README.md`](../README.md)
- [`backend/.env.example`](../backend/.env.example)
- [`docker-compose.yml`](../docker-compose.yml)
- [`docs/DEPLOYMENT_GUIDE.md`](../docs/DEPLOYMENT_GUIDE.md)
- [`docs/database-design.md`](../docs/database-design.md)
- [`docs/final-security-review.md`](../docs/final-security-review.md)
- [`docs/final-stabilization-audit.md`](../docs/final-stabilization-audit.md)
- [`docs/frontend-migration-analysis.md`](../docs/frontend-migration-analysis.md)
- [`render.yaml`](../render.yaml)
