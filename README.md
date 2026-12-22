# AgriChain

AgriChain is a scaled-down agricultural freight workflow for six roles: admin, farmer, warehouse manager, buyer, transporter, and driver. It tracks one produce batch from warehouse receipt through order reservation, freight booking, shipment, and buyer delivery decision. It includes on-demand simulated sensor readings and a **simulated hash-chained audit ledger (no Web3)**.

## Run locally

MongoDB must run as a replica set because business writes and ledger records commit in the same transaction. The supplied `docker-compose.yml` starts MongoDB with replica-set initialization.

```bash
docker compose up -d mongodb
cd backend
python -m pip install -r requirements-dev.txt
export APP_ENV=development
export MONGODB_URI='mongodb://localhost:27017/?replicaSet=rs0&directConnection=true'
export DATABASE_NAME=agri_chain_demo_local
export CORS_ORIGINS=http://localhost:5173,http://localhost:3000
export JWT_ACCESS_TOKEN_EXPIRE_MINUTES=15
python scripts/seed_demo.py
python -m uvicorn app.main:app --reload
```

In another shell:

```bash
cd frontend
npm ci
npm run dev
```

The API is at `http://localhost:8000/api/v1`, Swagger at `http://localhost:8000/docs`, and the Vite UI at `http://localhost:5173`.

Use the seed step only with an isolated demo database. The seed creates one account per role, a 2,000 kg Nashik tomato batch, a Nashik warehouse, and two refrigerated vehicles and drivers. Only newly created demo accounts use the initial passwords shown on the development login page (`Admin123!`, `Farmer123!`, `Warehouse123!`, `Transporter123!`, `Driver123!`, and `Buyer123!`). Their email addresses are `<role>@agrichain.com` (the named farmer, warehouse, transporter, driver, and buyer accounts use the `1` suffix). The second driver is a fleet record without a separate login.

## Workflow

1. The farmer creates a batch. A warehouse manager records one receipt with `received = accepted + damaged + rejected`. The batch's inventory item holds `accepted_kg` and `available_kg`.
2. The buyer creates an order. The farmer accepts it, atomically reducing `available_kg`. Rejecting or cancelling an accepted order releases the reservation. Delivery does not change the reserved balance.
3. The buyer creates a freight booking. A transporter quotes; the buyer or farmer accepts. The transporter creates a shipment and claims an available vehicle and driver in one transaction.
4. Loading, dispatch, transit, arrival, and out-for-delivery follow the reduced state machine. The assigned driver can append checkpoints only in transit. Delay is computed from actual and expected arrival timestamps.
5. The buyer makes one confirm or reject decision. Confirmation records delivered, damaged, and missing quantities whose sum equals loaded weight. Either decision writes the report, finalizes the shipment and order, releases vehicle and driver, and appends a ledger block in one transaction.

## Authentication

Each independent tab can use its own account. A non-secret selector in sessionStorage identifies a server session backed by a session-specific HttpOnly credential. Access JWTs stay in memory and renew automatically. Defaults are 15 minutes per JWT, 2 hours idle and 12 hours absolute. Existing installations require one fresh login. The old 480-minute setting now maps to 15 minutes with a startup warning. Set `JWT_ACCESS_TOKEN_EXPIRE_MINUTES=15` explicitly to remove the warning.

See the [session API and migration guide](docs/authentication.md) for deployment settings, browser recovery, the isolated test commands and the six-tab demonstration.

## Verification

```bash
cd backend
pytest -q
TEST_MONGODB_URI='mongodb://localhost:27017/?replicaSet=rs0&directConnection=true' pytest -q tests/test_replica_integration.py
TEST_MONGODB_URI='mongodb://localhost:27017/?replicaSet=rs0&directConnection=true' TEST_DATABASE_NAME=agri_chain_demo_local python scripts/reconcile.py
cd ../frontend
npm test -- --run
npm run build
```

The integration suite skips clearly when `TEST_MONGODB_URI` is unset. `reconcile.py` exits nonzero if inventory balances, active vehicle and driver assignments, or the ledger chain are inconsistent.

## Design notes

- [Architecture](docs/architecture.md)
- [Database model](docs/database-design.md)
- [Shipment workflow](docs/shipment-workflow.md)
- [Hash-chain ledger](docs/hash-chain-design.md)
- [Sensor simulation](docs/sensor-simulation.md)
