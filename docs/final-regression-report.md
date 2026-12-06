# AgriChain regression results

| Check | Result |
| --- | --- |
| Backend pytest suite with a disposable MongoDB 7 replica set | 339 passed, including transactional integration tests |
| Frontend Vitest suite | 144 passed |
| Playwright workflows in desktop Chrome | 2 passed, covering simulator playback, delivery inspection, the six-role trade lifecycle and ledger verification |
| Vite production build | Passed |
| Clean dependency installation | npm ci installed 299 packages from the lockfile |
| Simulator boundary suite | 168 passed, included in backend total |
| Inventory and ledger reconciliation | Passed on the disposable browser-workflow database |
| Git whitespace check | Passed |

Regression cases exercise booking replacement with preserved reservations, total loss, recovery of previously missing cargo, suspended-carrier authorization, shelf-life eligibility and booking-specific telemetry thresholds. Backend tests emitted dependency deprecation warnings.

The configured remote MongoDB cluster answered a read-only ping and reported replica-set and logical-session support. Index inspection confirmed a partial unique index on the booking purchase-order field. Automatic approval review blocked remote mutation tests because isolation from application data and cleanup could not be established. The transaction results above come from the disposable replica set. These checks did not deploy the checkout or modify remote business records.


## Verification details

All 339 backend tests ran with the transaction integration fixture enabled. The concurrent manual-reading test submitted the same operation ID twice and checked one stored reading. A second operator enabled playback, a new manual step was rejected, and manual generation resumed at the next sequence after auto-stop. The frontend suite covers the late-401 case using different authentication generations. The two browser workflows cover simulator scenarios, playback controls, role switching, ledger verification and delivery inspection.

The first clean-install frontend run exposed an asynchronous analytics refresh completing after unmount. AnalyticsPage now aborts superseded or unmounted requests and ignores their results. A browser regression also exposed a sign-out redirect race, corrected by navigating to login as soon as sign-out begins.

Changed areas include the sensor API and worker, shipment and freight transactions, account and permission checks, paginated API clients, authentication state, shipment forms, analytics and cold-chain pages. Deployment requires matching frontend and backend versions. New audit events apply prospectively. Historical alert and reading fields are optional, and retry-safe operations reuse the established unique reading ID index. No destructive migration is required.

Final headed Chrome run passed both workflows in 1.7 minutes. The responsive-layout check accounts for the browser scrollbar and verifies that page content fits the usable width. It exposed a desktop sidebar padding transition that briefly pushed controls outside the mobile viewport. The mobile shell now changes padding immediately. The final backend, frontend and browser runs reported zero failures or skips. Dependency deprecation warnings remain.
