# AgriChain workflow audit

Scope covers BUG-01 through BUG-30 in the supplied checklist.

| Bug | Change in this checkout |
| --- | --- |
| 01 | Batch edits accept grading and packaging fields and condition the update on a pre-receipt lifecycle state. |
| 02–03 | Confirmed booking cancellation checks order eligibility, shipment state and outstanding cargo reconciliation. It invalidates quotations and preserves the usable reservation for rebooking. The order screen directs users with zero usable cargo toward closure. |
| 04 | Graded reconciliation supports total loss and requires every eligible kilogram to be accounted for. A zero physical receipt restores no inventory. |
| 05 | Recovery recorded at graded reconciliation requires a quantity and explanation. The original delivery report remains available. Quality analytics distinguishes original missing cargo and recovered cargo. |
| 06 | Mixed return movement records carry forward the available balance after sellable stock is restored. |
| 07–08 | Shelf-life checks apply to ordering, acceptance, reservation and loading. Inventory reads derive availability from restrictions, quantity and shelf life. Expired rows remain available for inspection. |
| 09 | Driver assignment checks the linked account inside the shipment transaction. The selector uses backend eligibility. |
| 10 | Administrative role changes check owned and active resources. New farm, carrier, manager, driver and order associations participate in account-write serialization. Resolve active orders and shipments before changing a role. An administrator can reassign warehouse management. Existing farm or company ownership continues to block incompatible role changes. |
| 11–12 | Warehouse creation and reassignment validate manager eligibility. Updates check current ownership, capacity, occupancy, refrigeration and temperature limits inside the transaction. |
| 13 | A suspended carrier retains scoped shipment history. Its shipment and simulation actions are disabled. An administrator can complete the shipment. An eligible assigned driver may continue existing obligations. |
| 14 | Refrigerated bookings validate commodity limits. New simulation sessions check vehicle capability and store the agreed operating range. Legacy sessions retain their previous profile-based behavior. |
| 15 | Selected-shipment status and actions refresh every 12 seconds during an open workflow. Session polling covers manual, automatic, paused and idle in-transit states. Terminal histories avoid recurring shipment polling. |

## Remaining checklist items

| Bug and priority | How to reproduce the previous behavior | Implementation and database effect |
| --- | --- | --- |
| 16 · P1 | Pause a simulation in one browser and watch another. The second browser polled only during automatic playback. | ColdChainPage polls shipment and session state while transit remains open. Historical telemetry remains accessible. |
| 17 · P1 | Switch shipments before an alert mutation finishes. Shared callbacks could overwrite the current modal or banner. | ColdChainPage checks the authentication generation, selected shipment and submitted operation before applying completion feedback. |
| 18 · P1 | Repeat a manual step after losing its response. The sequence used to advance twice. | Sensor reading transactions resolve an optional operation ID to a stable reading ID scoped to operator, shipment and session. The existing unique reading index covers replay. |
| 19 · P1 | Request a manual step during automatic playback. Previously both paths could generate a reading. | The sensor endpoint requires a running manual session and the worker uses its lease. The UI offers stepping only in manual mode. |
| 20 · P1 | Have another operator enable playback after the creator loses authorization. The worker used the creator's identity. | Session control persists the playback operator and the worker revalidates that account. Sessions without a controller field fall back to their recorded creator. |
| 21 · P1 | Start a second scenario and inspect the chart. Historical readings used to share one continuous line. | The readings endpoint accepts a session filter. The UI pages readings, selects sessions and displays mixed-session results as rows. |
| 22 · P1 | Populate resolved history after an older active alert. Mixed-status pagination hid the active alert. | Alerts use a status filter, page navigation and a scoped active-count response header. |
| 23 · P1 | Sustain an excursion past its first warning. Earlier updates changed only severity. | Alert updates retain the trigger and record latest value, reading, peak excursion and escalation time. Escalation appends a transactional ledger event. |
| 24 · P2 | Exercise every supported commodity and scenario. The former sample covered only a subset. | Generator regression tests run all seven scenarios across the catalogue and check finite values, reproducibility and configured thresholds. |
| 25 · P2 | Compare an unlinked driver with an eligible operator. The previous manual capability was constant. | Capabilities check permissions, driver linkage and transaction availability. Automatic playback also requires a healthy worker. Shipment actions apply the resource-specific check. |
| 26 · P2 | Request oversized pages or aggregated results. Page sizes and accumulated records lacked consistent ceilings. | API page-size parameters cap requests at 100. The frontend bounds aggregation to 50 pages and rejects oversized responses. |
| 27 · P1 | Open shipment creation after a booking already has a shipment. The booking previously remained selectable. | Booking responses expose assignment eligibility, blocking reason and the existing shipment ID. Shipment creation rechecks the order, booking and assets transactionally. |
| 28 · P2 | Refetch bookings after selecting a vehicle. Navigation prefill previously cleared the selection. | ShipmentCreatePage applies prefill once, derives current booking details and prompts for reselection when assets become unavailable. |
| 29 · P1 | Return a 401 from an earlier login after switching users. The interceptor previously cleared the current token. | The client checks authentication generations. AuthContext orders cookie updates and cancels queries on sign-out. Tokens remain in memory. |
| 30 · P1 | Trace a quotation, dispatch, out-for-delivery transition or escalated alert through the ledger. Previously those transitions lacked events. | The endpoint and shipment-workflow transactions now append ledger records together with farm edits, material batch and booking updates. |

## Ledger coverage

| Workflow | Source of the audit record |
| --- | --- |
| Account approval, administrative edits, carrier approval | User and transporter administration transactions |
| Farm creation and updates, harvest creation and edits | Farm and batch endpoint transactions |
| Warehouse receipts, reservations, releases and order decisions | Receipt and purchase-order events plus inventory movements for quantity changes |
| Booking creation, edits and cancellation, quote submission and acceptance | Freight endpoint transactions |
| Shipment creation, loading, dispatch, transit, arrival, out for delivery and cancellation | Shipment endpoint and transition transactions |
| Route checkpoints, delivery confirmation and rejection | Checkpoint and delivery transactions |
| Physical returns and missing cargo | Shipment return ledger payload and graded inventory movements |
| Alert creation, escalation, acknowledgment and resolution | Sensor endpoint transactions |

## Deployment and manual verification

Deploy backend and frontend together. Manual stepping now requires a running manual session. Existing callers can omit the operation ID, although replay protection requires supplying it. Existing readings and ledger hashes require no rewrite. Verify that the pre-existing unique index on sensor reading ID is present before enabling retry-capable clients.

For a manual check, start a manual session in one browser and open the same shipment in a second authorized browser. Enable automatic playback from the second browser. Check that manual stepping disappears in the first. Stop playback, take a manual step and inspect the current-session chart. Resolve an excursion and switch the alert filter to Resolved. Confirm a shipment's booking leads to its existing shipment. Sign out, switch users and check that an old request cannot expire the new login.

The regression suite covers the principal workflows. It does not independently exercise every possible ordering of simultaneous authentication, shipment selection and alert updates.

## Earlier workflow reproduction and evidence

| ID | Priority | Reproduction and original cause | Affected implementation and regression evidence |
| --- | --- | --- | --- |
| 01 | P0 | Patch an inspected batch or include a lifecycle status in a metadata update. Status was accepted from the client. | BatchUpdate and update_batch restrict the payload and the database update predicate. Batch contract tests exercise the schema. |
| 02 | P0 | Short-load an accepted order, cancel the shipment and try its original booking. The agreed weight exceeds the remaining reservation. | load_shipment and cancel_freight_booking reconcile the reservation and allow replacement. Short-load and booking-replacement tests cover the two transitions. |
| 03 | P1 | Cancel a confirmed booking before assignment. Its status alone used to block cancellation. | cancel_freight_booking checks order eligibility and reconciled cargo. The replacement test verifies rejection with an active shipment and cancellation after its closure. |
| 04 | P0 | Report the entire load missing. A positive physical return was formerly required. | receive_partial_shipment_return records loss and updates the order. The replica-set zero-usable, zero-damaged case verifies closure and balances. |
| 05 | P1 | Grade goods beyond the physical remainder of a partial delivery. The previous maximum included unrecovered missing goods. | The graded-return endpoint checks recovered weight and explanation. Replica tests exercise both rejection and recorded recovery. |
| 06 | P0 | Mix usable and damaged returns on a closed order. Later movements previously used the pre-release balance. | Graded-return movements use the refreshed inventory. Return and movement suites cover disposition and stock accounting. |
| 07 | P1 | Attempt an order after the estimated expiry, or accept a previously placed order after expiry. Date eligibility was missing. | Inventory service, purchase order and loading paths check shelf life. Replica integration verifies stock and order state after rejection. |
| 08 | P1 | Inspect an inventory row after reservation or expiry. The stored receipt status remained available. | effective_inventory_status derives the response and sellable batch quantities. Inventory and expiry regressions cover reading and ordering. |
| 09 | P1 | Select a driver with a dangling or ineligible account. A populated user ID previously sufficed. | Driver listing and shipment creation check account state. Fleet and concurrent shipment-claim tests cover assignment. |
| 10 | P1 | Change the role of a resource owner while operations still depend on that role. | update_user checks references. Farm, warehouse, driver and order writes serialize eligibility against the account. Administrative and role-based suites cover the surrounding workflows. |
| 11 | P1 | Reassign a warehouse to a blank or ineligible account. Previous update validation allowed inconsistent ownership. | Warehouse create and update validate the manager, with an account claim inside the transaction. Warehouse and authorization suites cover the workflow. |
| 12 | P1 | Disable refrigeration while retaining cold capacity or occupied cold stock. Patch validation previously saw only the submitted fields. | update_warehouse validates merged state under the warehouse lock. Capacity regressions cover occupancy guards. |
| 13 | P1 | Attempt simulation or arrival as a suspended carrier that can read the shipment. Read authorization previously permitted the mutation. | Carrier operation guards and shipment actions distinguish history and execution. Replica tests verify carrier denial and administrator recovery. |
| 14 | P1 | Specify a narrower temperature range and generate an excursion. Classification previously used commodity defaults. | Session creation and generate_stateless_reading apply compatible booking thresholds. Generator tests cover the narrower range and historical determinism. |
| 15 | P1 | Mark arrival while another operator has the simulator open. The cached shipment retained transit controls. | ColdChainPage refreshes the selected shipment and actions. Browser coverage checks stopped playback and preserved telemetry after arrival. |
