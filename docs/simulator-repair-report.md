# Cold-Chain Simulator — Full-Stack Root-Cause Repair & Verification Report

## 1. Executive Summary

This report documents the end-to-end audit, live reproduction, root-cause repair, test expansion, and runtime verification of the AgriChain Cold-Chain Monitoring & Telemetry Simulator across frontend, backend, database transactions, background playback worker, and deployment configuration.

All work was executed strictly against isolated local test databases (`agri_chain_test_repro` and ephemeral `agri_chain_it_*` databases on a local MongoDB 7.0 replica set `rs0`) without reading, modifying, or seeding the production/Atlas cluster configured in `backend/.env`.

### Verification Highlights
- **Frontend unit & component tests**: `14 test files passed (14)`, `143 passed (143)` via `cd frontend && npm test` (`vitest run`).
- **Frontend production bundle**: `vite build` succeeded (`dist/assets/index-BbGa-MZ2.js 486.68 kB` built in `6.17s`).
- **Backend unit & API tests**: `165 passed, 20 skipped in 4.40s` via `cd backend && venv/bin/python -m pytest -q tests/` (the 20 skipped tests are the replica-set integration suite when `TEST_MONGODB_URI` is unset).
- **Backend MongoDB replica-set integration tests**: `20 passed in 50.52s` via `TEST_MONGODB_URI="mongodb://127.0.0.1:27137/agri_chain_test?replicaSet=rs0&directConnection=true" venv/bin/python -m pytest -q tests/test_replica_integration.py` (0 skipped, 0 failed).
- **Playwright full browser E2E verification** (headless Google Chrome `156.0.8078.47`): `2 passed (2.8m)` covering [cold-chain-simulator.spec.js](file:///home/koushiknayakau/freight/agri-chain/frontend/tests/e2e/cold-chain-simulator.spec.js) (`Tests A–G` + 4-viewport zero-overlap/zero-overflow geometry checks at `1440×1000`, `1280×800`, `1024×768`, `390×844`, `1.8m`) and [mentor-demo.spec.js](file:///home/koushiknayakau/freight/agri-chain/frontend/tests/e2e/mentor-demo.spec.js) (`54.4s`), followed by zero consistency or orphan violations from [reconcile.py](file:///home/koushiknayakau/freight/agri-chain/backend/scripts/reconcile.py) and [reconcile_simulation_sessions.py](file:///home/koushiknayakau/freight/agri-chain/backend/scripts/reconcile_simulation_sessions.py).

---

## 2. Classification: Reproduced Defects vs. Source-Identified Risks

During baseline reproduction (`Phase 0`) against the isolated replica set, every core audit symptom was directly observed or triggered before edits:

| ID | Category | Classification | Root Cause Summary & Resolution Status |
| :--- | :--- | :--- | :--- |
| **BUG-SIM-01** | Route remounting | **Reproduced (`Phase 0`) & Fixed** | [RouteTransition.jsx](file:///home/koushiknayakau/freight/agri-chain/frontend/src/components/layout/RouteTransition.jsx) previously keyed on `location.key` with snapshot state and asynchronous View Transitions, replacing the `.route-enter` DOM node on `?shipmentId=...` updates. Replaced with a stable `key={pathname}` wrapper around `useOutlet()`. |
| **BUG-SIM-02** | Unbounded list pagination | **Source-Identified & Fixed** | [pagination.js](file:///home/koushiknayakau/freight/agri-chain/frontend/src/api/pagination.js) `listRecords` looped without page bounds, cancellation `signal`, or malformed/repeat-page guards when `page` was omitted. Added `maxPages = 50`, `AbortSignal` propagation, `extractListShape` validation, `pageSignature` repeat detection, and explicit bounded queries in [ColdChainPage.jsx](file:///home/koushiknayakau/freight/agri-chain/frontend/src/pages/monitoring/ColdChainPage.jsx) (`status: 'IN_TRANSIT'`, `page: 1, page_size: 50` + explicitly paginated historical list). |
| **BUG-SIM-03** | Completed shipment selection | **Reproduced (`Phase 0`) & Fixed** | Selector auto-picked newer `CANCELLED`/non-transit shipments, disabling simulation controls without explanation. Updated [ColdChainPage.jsx](file:///home/koushiknayakau/freight/agri-chain/frontend/src/pages/monitoring/ColdChainPage.jsx) to prioritize eligible `IN_TRANSIT` shipments, group `<optgroup>` active vs. monitoring-only options, and support deep-link `shipmentsApi.get` fallback when off page 1. |
| **BUG-SIM-04** | Ambiguous Start flow | **Reproduced (`Phase 0`) & Fixed** | Single `Start simulation` button created a manual session (`0 readings`, `auto_play: false`). Added explicit **Start manual simulation** (`auto_play: false`) and **Start automatic simulation** (`auto_play: true`) actions, backed by `SimulationStart.auto_play` in [sensors.py](file:///home/koushiknayakau/freight/agri-chain/backend/app/api/v1/endpoints/sensors.py). |
| **BUG-SIM-05** | Discarded session start response & 409 trap | **Reproduced (`Phase 0`) & Fixed** | Frontend ignored `POST /simulation/sessions` payload until secondary fetches settled, causing duplicate start attempts to hit `409 Conflict`. Updated `startSessionMutation` & `controlSessionMutation` to immediately update the React Query `['cold-chain', 'sessions', shipmentId]` cache, added a synchronous `inFlightMutationRef` guard against double-clicks, and invalidated on `409`. |
| **BUG-SIM-06** | Coupled independent telemetry queries | **Reproduced (`Phase 0`) & Fixed** | Failure on `sensor-alerts` broke session/readings visibility. Decoupled `activeShipmentsQuery`, `historicalShipmentsQuery`, `capabilitiesQuery`, `sessionsQuery`, `readingsQuery`, `alertsQuery`, and authorized-only `bookingQuery`/`batchQuery` in [ColdChainPage.jsx](file:///home/koushiknayakau/freight/agri-chain/frontend/src/pages/monitoring/ColdChainPage.jsx) with section-level error banners and retry buttons that preserve previously loaded healthy data. |
| **BUG-SIM-07** | Missing route & chart error boundaries | **Source-Identified & Fixed** | Created [PageErrorBoundary.jsx](file:///home/koushiknayakau/freight/agri-chain/frontend/src/components/common/PageErrorBoundary.jsx) wrapping `<RouteTransition />` inside [AppShell.jsx](file:///home/koushiknayakau/freight/agri-chain/frontend/src/components/layout/AppShell.jsx) (`resetKey={pathname}`), plus [ChartErrorBoundary.jsx](file:///home/koushiknayakau/freight/agri-chain/frontend/src/components/common/ChartErrorBoundary.jsx) isolating Recharts failures from controls and alerts. |
| **BUG-SIM-08** | Crash on malformed/`null` telemetry | **Reproduced (`Phase 0`) & Fixed** | `temperature: null` crashed `.toFixed()` and unmounted the whole app shell. Added [telemetry.js](file:///home/koushiknayakau/freight/agri-chain/frontend/src/utils/telemetry.js) (`validNumber`, `formatMetricNumber`, `formatThresholdRange`, `parseValidDate`, `extractArrayPayload`, `normalizeReadings`, `buildChartData`, `normalizeAlerts`, `normalizeSessions`) preserving valid `0.0°C`/`0.0%` values while rendering `—` and chart gaps (`connectNulls={false}`) for invalid values. |
| **BUG-SIM-09** | Authoritative session state reset on revisit | **Reproduced (`Phase 0`) & Fixed** | Reopening `PAUSED` `TEMP_EXCURSION` `60×` reset dropdowns to `NORMAL` / `1×`. Derived `displayedScenario` and `displayedPlaybackSpeed` directly from `activeSession`, locking selectors while active. |
| **BUG-SIM-10** | Orphaned active sessions post-transit | **Reproduced (`Phase 0`) & Fixed** | Marking a shipment arrived left `RUNNING` sessions active while `Stop` returned `409 Conflict`. Added `stop_shipment_simulations` inside [shipment_workflow.py](file:///home/koushiknayakau/freight/agri-chain/backend/app/services/shipment_workflow.py) (`transition_shipment` leaving `IN_TRANSIT` & `cancel_shipment`), idempotent `stop` in [sensors.py](file:///home/koushiknayakau/freight/agri-chain/backend/app/api/v1/endpoints/sensors.py), startup orphan reconciliation in [main.py](file:///home/koushiknayakau/freight/agri-chain/backend/app/main.py), and [reconcile_simulation_sessions.py](file:///home/koushiknayakau/freight/agri-chain/backend/scripts/reconcile_simulation_sessions.py). |
| **BUG-SIM-11 & 12** | Escalation UI update & incomplete control payloads | **Reproduced (`Phase 0`) & Fixed** | Backend escalated 4th `WARNING` reading to 5th `CRITICAL`, while polling race/table rendering stayed stale and `control_simulation` omitted full session state. Replaced raw polling timers with React Query `refetchInterval` + `AbortSignal`, preserved `alert._id`/`alert_id`, and returned full updated session documents via `find_one_and_update(..., return_document=ReturnDocument.AFTER)` in [sensors.py](file:///home/koushiknayakau/freight/agri-chain/backend/app/api/v1/endpoints/sensors.py). |
| **Worker & Capabilities** | Silent worker crash / fake availability | **Source-Identified & Fixed** | Added supervised restart loop, transient DB error backoff (`_is_transient_db_error` preserving `auto_play`), permanent auth/state shutdown, MongoDB URI credential redaction (`_sanitize_worker_error`), bounded lease recovery in [simulation_worker.py](file:///home/koushiknayakau/freight/agri-chain/backend/app/services/simulation_worker.py), and `GET /api/v1/sensors/capabilities` + `/health/ready` `worker_running`/`worker_healthy` reporting. |
| **Client Timeouts** | Unbounded Axios requests | **Source-Identified & Fixed** | Added finite request timeouts in [client.js](file:///home/koushiknayakau/freight/agri-chain/frontend/src/api/client.js) (`authClient: 60_000`, `apiClient: 45_000`, `healthClient: 5000`) and [monitoring.api.js](file:///home/koushiknayakau/freight/agri-chain/frontend/src/api/monitoring.api.js) (`20_000` reads, `25_000` mutations) plus `AbortSignal` forwarding across [commerce.api.js](file:///home/koushiknayakau/freight/agri-chain/frontend/src/api/commerce.api.js) and [agriculture.api.js](file:///home/koushiknayakau/freight/agri-chain/frontend/src/api/agriculture.api.js). |
| **TRANSIT_DELAY Schema** | Missing `simulated_delay` flag | **Source-Identified & Fixed** | Exposed `simulated_delay: Optional[bool] = None` and `produce_type: Optional[str] = None` on `SensorReadingBase` in [sensor.py](file:///home/koushiknayakau/freight/agri-chain/backend/app/schemas/sensor.py) and `SensorReadingResponse` in [sensors.py](file:///home/koushiknayakau/freight/agri-chain/backend/app/api/v1/endpoints/sensors.py), surfaced as the `SIMULATED DELAY` badge on [ColdChainPage.jsx](file:///home/koushiknayakau/freight/agri-chain/frontend/src/pages/monitoring/ColdChainPage.jsx). |

---

## 3. Preserved Boundaries & Runtime Environment Findings

- **Simulation Physics & Severity Engine**: `generate_stateless_reading` and `classify_reading` in [sensor_simulator.py](file:///home/koushiknayakau/freight/agri-chain/backend/app/services/sensor_simulator.py) were preserved verbatim. All 7 scenarios (`NORMAL`, `TRANSIT_DELAY`, `TEMP_EXCURSION`, `HUMIDITY_EXCURSION`, `DOOR_OPEN_EVENT`, `REFRIGERATION_FAILURE`, `RECOVERY_AFTER_EXCURSION`), produce handling bounds, and hysteresis rules remain deterministic.
- **Core Workflows & Ledger**: Multi-document MongoDB replica-set transactions, 6-role RBAC/ownership checks, `allowed_actions`, gram-accurate inventory balances, freight booking completion, delivery inspection equations, return reconciliation, and SHA-256 ledger hashing remain intact and verified by [reconcile.py](file:///home/koushiknayakau/freight/agri-chain/backend/scripts/reconcile.py).
- **MongoDB Container File-Descriptor Finding**: During full replica integration testing (`20` sequential test databases), the temporary local `mongo:7.0` container crashed once with `Too many open files` (`WT_PANIC`, exit code `14`) under Docker's default file descriptor limit; setting `--ulimit nofile=65536:65536` resolved container stability completely.
- **Test Update in Existing Suites**:
  - Updated [test_scale_down_guards.py](file:///home/koushiknayakau/freight/agri-chain/backend/tests/test_scale_down_guards.py) to mock `database.simulation_sessions.update_many` when asserting arrival stops active simulations.
  - Updated [ui-motion.test.jsx](file:///home/koushiknayakau/freight/agri-chain/frontend/src/test/ui-motion.test.jsx) from removed `startViewTransition` API assertions to `RouteTransition` pathname-key non-remounting, rapid navigation, history pop, and reduced-motion assertions.
  - Updated [mentor-demo.spec.js](file:///home/koushiknayakau/freight/agri-chain/frontend/tests/e2e/mentor-demo.spec.js) to click **Start manual simulation**, generate 5 `TEMP_EXCURSION` readings with `WARNING` -> `CRITICAL` checks, await ack/resolve/control responses, and match `StatusBadge` text case-insensitively (`/^partially delivered$/i`).

---

## 4. Test & Verification Inventory

### 4.1 Frontend Tests (`vitest`) & Build (`vite`)
- **Command**: `cd frontend && npm test && npm run build`
- **Result**: `14 passed (14)` test files, `143 passed (143)` tests in `7.40s`; Vite production bundle built in `6.17s`.
- **New / Updated Coverage**:
  - [cold-chain-simulator.test.jsx](file:///home/koushiknayakau/freight/agri-chain/frontend/src/test/cold-chain-simulator.test.jsx): `18` test suites covering query-param non-remounting, rapid navigation, deep-link off-page lookup, empty/historical/active prioritization, malformed/null/`0` telemetry handling, independent query error isolation, immediate start response & duplicate-click protection, manual reading chart update, auto-play & pause/resume restoration across navigation, cross-shipment stale-data isolation, unmount polling stop & non-overlap, `WARNING` -> `CRITICAL` escalation, distinct acknowledge vs. resolve, worker-unavailable fallback, Buyer read-only RBAC, `PageErrorBoundary`, `StrictMode` request stability, and `pagination.js` boundary/repeat checks.

### 4.2 Backend Unit & API Tests (`pytest`)
- **Command**: `cd backend && venv/bin/python -m pytest -q tests/`
- **Result**: `165 passed, 20 skipped in 4.40s`.
- **New / Updated Coverage**:
  - [test_simulation_scenarios.py](file:///home/koushiknayakau/freight/agri-chain/backend/tests/test_simulation_scenarios.py): `20` unit tests covering all 7 deterministic scenarios, `TRANSIT_DELAY` bounds + `simulated_delay` schema field, 4th `WARNING` & 5th `CRITICAL` temperature excursion steps, humidity excursion + hysteresis recovery, `_sanitize_worker_error` URI credential redaction, `process_one_auto_tick` transient DB backoff (`ConnectionFailure` preserving `auto_play`) vs. permanent error shutdown, `get_worker_health`, and `get_simulation_capabilities`.

### 4.3 Backend MongoDB Replica-Set Integration Tests (`pytest`)
- **Command**: `cd backend && TEST_MONGODB_URI="mongodb://127.0.0.1:27137/agri_chain_test?replicaSet=rs0&directConnection=true" venv/bin/python -m pytest -q tests/test_replica_integration.py`
- **Result**: `20 passed in 50.52s` (0 skipped, 0 failed).
- **New Coverage Added**:
  - `test_simulation_session_lifecycle_manual_pause_resume_and_rbac`: RBAC denial for `BUYER` and unassigned `DRIVER`, unique active session `409 Conflict` guard, manual reading persistence & `sequence` progression with `simulated_delay`, `pause` rejecting stepping, `resume` continuing preserved sequence, `stop` rejecting stepping, and full `reconcile(db) == []`.
  - `test_simulation_auto_play_concurrency_and_expired_lease_recovery`: `auto_play=True` rejected when worker is offline, parallel `asyncio.gather` auto-ticks advancing `sequence=0` without duplicates, crashed expired lease recovery (`auto_lease_until <= now`) and cleanup.
  - `test_shipment_arrival_and_cancellation_stop_simulations_and_reconcile`: `arrive_at_destination` & `cancel_shipment_endpoint` transactionally stopping `RUNNING`/`PAUSED` sessions (`stop_reason="SHIPMENT_NO_LONGER_IN_TRANSIT"`), rejecting post-transit readings while allowing idempotent `stop` & read-only telemetry access, alert ack vs. resolve persistence, `reconcile_orphaned_simulation_sessions`, `verify_ledger_integrity`, and `reconcile(db) == []`.

### 4.4 Live HTTP Readiness & Browser E2E Verification
- **Runtime Checks** (`curl --noproxy '*'` against `http://127.0.0.1:8010` and Vite proxy `http://127.0.0.1:5189`):
  - `GET /health/live` -> `200 OK`, `X-Request-ID` header present, `{"status":"ok"}`.
  - `GET /health/ready` -> `200 OK`, `{"status":"ready","database":"connected","transactions":true,"worker_running":true,"worker_healthy":true}`.
  - `GET /api/v1/sensors/capabilities` (both direct and via Vite `/api` proxy with Bearer token) -> `200 OK`, `driver_profile_linked: true`, `worker_running: true`, `worker_healthy: true`.
- **Browser E2E (`playwright`)**: `2 passed (2.8m)` (`cold-chain-simulator.spec.js` `Tests A–G` + responsive `1440×1000` / `1280×800` / `1024×768` / `390×844` zero-overlap/zero-overflow checks in `1.8m` + `mentor-demo.spec.js` in `54.4s`), with `pageErrors = []`, `consoleErrors = []`, `apiServerErrors = []`.
- **Post-E2E Reconciliation**:
  - `scripts.reconcile` -> `Reconciliation passed: stock, assignments, and ledger are consistent`
  - `scripts.reconcile_simulation_sessions` -> `[DRY-RUN] Checked 0 active/paused sessions; orphaned=0, stopped=0`

---

## 5. Operator Runbook & Deployment Config Notes

### Orphaned Simulation Session Reconciliation CLI
Use [reconcile_simulation_sessions.py](file:///home/koushiknayakau/freight/agri-chain/backend/scripts/reconcile_simulation_sessions.py) before/after maintenance windows or database restores:
- Dry-run inspection (default):
  ```bash
  cd backend && TEST_MONGODB_URI="<URI>" TEST_DATABASE_NAME="<DB>" venv/bin/python -m scripts.reconcile_simulation_sessions
  ```
- Apply non-destructive stop transitions (`state="STOPPED"`, `stop_reason="SHIPMENT_NO_LONGER_IN_TRANSIT"`, telemetry retained):
  ```bash
  cd backend && TEST_MONGODB_URI="<URI>" TEST_DATABASE_NAME="<DB>" venv/bin/python -m scripts.reconcile_simulation_sessions --apply
  ```

### Deployment Configuration Inspected
- [render.yaml](file:///home/koushiknayakau/freight/agri-chain/render.yaml): `PYTHON_VERSION=3.12.11`, `healthCheckPath: /health/live`, `ALLOW_STANDALONE_DEV="false"`, `uvicorn app.main:app --host 0.0.0.0 --port $PORT` (single-process uvicorn hosting one supervised async simulation worker).
- [vercel.json](file:///home/koushiknayakau/freight/agri-chain/frontend/vercel.json): `/api/:path*`, `/health/:path*`, `/uploads/:path*` rewrite to Render backend + SPA fallback `/(.*) -> /index.html`.
- Keep backend worker count at **1 process** per instance when using in-process background playback alongside MongoDB lease fields (`auto_lease_owner`, `auto_lease_until`).

---

## 6. Unexecuted / Environment-Limited Checks

- **Headed Browser Flag (`--headed`)**: Not executed because the Linux container had no X11/Wayland display server (`DISPLAY=unset`); full real-browser verification ran in Google Chrome `156.0.8078.47` headless mode.
- **External Hosted Environment Verification**: Live internet calls to the deployed Vercel and Render URLs (`https://agrichain-backend-aqfv.onrender.com`) and the production/Atlas cluster in `backend/.env` were intentionally skipped/not exercised.
