"""Real MongoDB checks. Set TEST_MONGODB_URI to a replica set URI."""
import asyncio
import os
from datetime import date, timedelta
from uuid import uuid4

import pytest
from bson import ObjectId
from motor.motor_asyncio import AsyncIOMotorClient

from app.api.v1.endpoints import inventory, purchase_orders, sensors, batches
from app.core.exceptions import ConflictError, ForbiddenError, InsufficientStockError, ValidationError
from app.db import unit_of_work
from app.services.ledger_service import verify_ledger_integrity
from scripts.reconcile import reconcile

URI = os.getenv("TEST_MONGODB_URI")
pytestmark = pytest.mark.skipif(not URI, reason="Set TEST_MONGODB_URI to a MongoDB replica set URI")


@pytest.fixture
async def db(monkeypatch):
    client = AsyncIOMotorClient(URI, serverSelectionTimeoutMS=5000, directConnection=True)
    assert (await client.admin.command("hello")).get("setName"), "Replica set required"
    database = client[f"agri_chain_it_{uuid4().hex}"]
    monkeypatch.setattr(unit_of_work, "get_client", lambda: client)
    monkeypatch.setattr(unit_of_work, "supports_transactions", lambda: True)
    await database.ledger_blocks.create_index([("chain_id", 1), ("index", 1)], unique=True)
    try:
        yield database
    finally:
        await client.drop_database(database.name)
        client.close()


async def test_admin_recovery_restores_login_and_revokes_prior_sessions(db):
    from app.api.v1.endpoints.auth import UserLogin, login
    from app.cli import reset_admin_password
    from app.core.exceptions import UnauthorizedError
    from app.core.security import get_password_hash
    from scripts.seed_demo import PASSWORD_BY_ROLE

    email = "admin@agrichain.com"
    admin = {"email": email, "role": "ADMIN", "is_active": True, "is_approved": True,
             "password_hash": get_password_hash("previous-password"), "token_version": 4}
    await db.users.insert_one(admin)
    before = await login(UserLogin(email=email, password="previous-password"), db=db)
    with pytest.raises(UnauthorizedError, match="Invalid credentials"):
        await login(UserLogin(email=email, password=PASSWORD_BY_ROLE["ADMIN"]), db=db)

    await reset_admin_password(db, email.upper(), "replacement-password")
    with pytest.raises(UnauthorizedError, match="Invalid credentials"):
        await login(UserLogin(email=email, password="previous-password"), db=db)
    after = await login(UserLogin(email=email, password="replacement-password"), db=db)
    assert after.user["id"] == before.user["id"]
    assert after.user["role"] == "ADMIN"
    old = await db.auth_sessions.find_one({"session_id": before.session_id})
    new = await db.auth_sessions.find_one({"session_id": after.session_id})
    assert old["revoked_reason"] == "password_changed"
    assert new["token_version"] == 5 and new["revoked_at"] is None


async def test_admin_recovery_cannot_create_promote_or_reactivate_users(db):
    from app.cli import reset_admin_password

    for role, active, approved in [("BUYER", True, True), ("ADMIN", False, True), ("ADMIN", True, False)]:
        email = f"{role}-{active}-{approved}@example.com".lower()
        user = {"email": email, "role": role, "is_active": active, "is_approved": approved}
        await db.users.insert_one(user)
        with pytest.raises(SystemExit, match="No active, approved admin"):
            await reset_admin_password(db, email, "replacement-password")
        assert await db.users.find_one({"email": email}) == user
    with pytest.raises(SystemExit, match="No active, approved admin"):
        await reset_admin_password(db, "missing@example.com", "replacement-password")
    assert await db.users.count_documents({}) == 3


async def stock_fixture(db, accepted=100):
    from app.schemas.validators import ist_today
    farmer, manager, buyer = (str(ObjectId()) for _ in range(3))
    await db.users.insert_many([
        {"_id": ObjectId(farmer), "role": "FARMER", "is_active": True, "is_approved": True},
        {"_id": ObjectId(manager), "role": "WAREHOUSE_MANAGER", "is_active": True, "is_approved": True},
        {"_id": ObjectId(buyer), "role": "BUYER", "is_active": True, "is_approved": True},
    ])
    farm_id = (await db.farms.insert_one({"farmer_id": farmer, "is_active": True})).inserted_id
    warehouse_id = (await db.warehouses.insert_one({"manager_id": manager, "capacity_kg": 10000})).inserted_id
    batch_id = (await db.produce_batches.insert_one({
        "batch_id": f"TOM-{uuid4().hex[:8]}", "farmer_id": farmer, "farm_id": str(farm_id),
        "produce_type": "TOMATO", "initial_quantity_kg": accepted,
        "status": "CREATED", "quality_grade": "GRADE_A", "packaging_type": "CRATE",
        "harvest_location": "Nashik", "estimated_shelf_life_end": (ist_today() + timedelta(days=14)).isoformat(),
    })).inserted_id
    return farmer, manager, buyer, warehouse_id, batch_id


async def receive(db, manager, warehouse_id, batch_id, accepted=100):
    request = inventory.WarehouseReceiptCreate(
        warehouse_id=str(warehouse_id), batch_id=str(batch_id),
        received_weight_kg=accepted, accepted_weight_kg=accepted, storage_location="A1")
    return await inventory.create_warehouse_receipt(str(warehouse_id), request,
        {"role": "WAREHOUSE_MANAGER", "sub": manager}, db)


async def test_duplicate_receipt_and_reconciliation(db):
    farmer, manager, buyer, wh, batch = await stock_fixture(db)
    await receive(db, manager, wh, batch)
    with pytest.raises(ConflictError):
        await receive(db, manager, wh, batch)
    assert await db.warehouse_receipts.count_documents({}) == 1
    assert await db.inventory_items.count_documents({}) == 1
    assert (await verify_ledger_integrity(db))["valid"]
    assert await reconcile(db) == []
    with pytest.raises(ForbiddenError):
        await receive(db, buyer, wh, batch)


async def test_concurrent_order_accepts_cannot_oversell(db):
    farmer, manager, buyer, wh, batch = await stock_fixture(db)
    await receive(db, manager, wh, batch)
    orders = []
    for _ in range(2):
        order = await purchase_orders.create_purchase_order(
            purchase_orders.PurchaseOrderCreate(produce_type="TOMATO", batch_id=str(batch),
                requested_quantity_kg=70, unit_price_paise=100,
                preferred_delivery_date=date.today() + timedelta(days=1)),
            {"role": "BUYER", "sub": buyer}, db)
        orders.append(order)
    results = await asyncio.gather(*(purchase_orders.accept_purchase_order(
        order.id, {"role": "FARMER", "sub": farmer}, db) for order in orders),
        return_exceptions=True)
    assert sum(not isinstance(result, Exception) for result in results) == 1
    assert sum(isinstance(result, (ConflictError, InsufficientStockError)) for result in results) == 1
    assert (await db.inventory_items.find_one({"batch_id": str(batch)}))["available_kg"] == 30
    assert await reconcile(db) == []


async def test_ledger_failure_rolls_back_batch(db, monkeypatch):
    farmer, manager, buyer, wh, batch = await stock_fixture(db)
    async def fail(*args, **kwargs):
        raise RuntimeError("ledger unavailable")
    monkeypatch.setattr(batches, "append_ledger_block", fail)
    with pytest.raises(RuntimeError, match="ledger unavailable"):
        await batches.create_batch(batches.BatchCreate(
            produce_type="TOMATO", farm_id=str((await db.farms.find_one({}))['_id']),
            harvest_location="Nashik", initial_quantity_kg=20,
            estimated_shelf_life_days=14), {"role": "FARMER", "sub": farmer}, db)
    assert await db.produce_batches.count_documents({}) == 1


async def test_tamper_detection_and_sensor_alert(db):
    farmer, manager, buyer, wh, batch = await stock_fixture(db)
    await receive(db, manager, wh, batch)
    shipment_id = (await db.shipments.insert_one({
        "shipment_id": "SHIP-SENSOR", "batch_ids": [str(batch)],
        "status": "IN_TRANSIT", "buyer_id": buyer})).inserted_id
    run = await sensors.start_simulation(str(shipment_id), sensors.SimulationStart(scenario="TEMP_EXCURSION"), {"role": "ADMIN", "sub": "admin"}, db)
    for step in range(4):
        await sensors.next_reading_endpoint(str(shipment_id), sensors.ReadingRequest(session_id=run["simulation_id"], operation_id=str(step)),
                                            {"role": "ADMIN", "sub": "admin"}, db)
    repeat = await sensors.next_reading_endpoint(str(shipment_id), sensors.ReadingRequest(session_id=run["simulation_id"], operation_id="3"), {"role": "ADMIN", "sub": "admin"}, db)
    assert repeat["sequence"] == 3 and await db.sensor_readings.count_documents({}) == 4
    alert = await db.sensor_alerts.find_one({"shipment_id": str(shipment_id), "status": "ACTIVE"})
    assert alert and alert["alert_type"] == "TEMPERATURE"
    assert alert["configured_min"] == 7 and alert["configured_max"] == 13
    await sensors.resolve_alert(str(alert["_id"]), sensors.AlertResolve(corrective_action="Adjusted reefer setpoint"),
                                {"role": "ADMIN", "sub": "admin"}, db)
    assert (await db.sensor_alerts.find_one({"_id": alert["_id"]}))["status"] == "RESOLVED"
    assert (await verify_ledger_integrity(db))["valid"]
    await db.ledger_blocks.update_one({"index": 1}, {"$set": {"event_summary": "tampered"}})
    assert not (await verify_ledger_integrity(db))["valid"]
    assert any(issue.startswith("ledger:") for issue in await reconcile(db))


async def test_concurrent_shipment_vehicle_claim(db):
    from app.api.v1.endpoints import shipments
    farmer, manager, buyer, wh, batch = await stock_fixture(db)
    transporter_user = str(ObjectId())
    transporter_id = (await db.transporters.insert_one({
        "user_id": transporter_user, "approval_status": "APPROVED", "is_active": True,
    })).inserted_id
    vehicle_id = (await db.vehicles.insert_one({
        "transporter_id": str(transporter_id), "vehicle_id": "VEH-1", "category": "REFRIGERATED_TRUCK",
        "max_payload_kg": 1000, "refrigeration_available": True,
        "status": "AVAILABLE",
    })).inserted_id
    driver_ids = []
    for number in (1, 2):
        driver_user = ObjectId()
        await db.users.insert_one({"_id": driver_user, "role": "DRIVER", "is_active": True, "is_approved": True})
        driver_ids.append((await db.drivers.insert_one({
            "transporter_id": str(transporter_id), "driver_id": f"DRV-{number}", "user_id": str(driver_user),
            "status": "AVAILABLE",
        })).inserted_id)
    requests = []
    for number in (1, 2):
        order_id = (await db.purchase_orders.insert_one({
            "order_id": f"PO-{number}", "status": "ACCEPTED", "accepted_quantity_kg": 20,
            "seller_id": farmer, "buyer_id": buyer,
        })).inserted_id
        booking_id = (await db.freight_bookings.insert_one({
            "booking_id": f"FB-{number}", "status": "CONFIRMED",
            "purchase_order_id": str(order_id), "cargo_quantity_kg": 20,
            "batch_ids": [str(batch)], "package_count": 1,
        })).inserted_id
        quote_id = (await db.freight_quotations.insert_one({
            "proposed_vehicle_category": "REFRIGERATED_TRUCK", "quotation_id": f"FQ-{number}", "booking_id": str(booking_id),
            "transporter_id": str(transporter_id), "status": "ACCEPTED",
        })).inserted_id
        await db.freight_bookings.update_one({"_id": booking_id},
            {"$set": {"accepted_quotation_id": str(quote_id)}})
        requests.append(shipments.ShipmentCreate(
            booking_id=str(booking_id), accepted_quotation_id=str(quote_id),
            vehicle_id=str(vehicle_id), driver_id=str(driver_ids[number - 1])))
    results = await asyncio.gather(*(shipments.create_shipment(
        request, {"role": "TRANSPORTER", "sub": transporter_user}, db)
        for request in requests), return_exceptions=True)
    assert sum(not isinstance(result, Exception) for result in results) == 1
    assert sum(isinstance(result, ConflictError) for result in results) == 1
    assert await db.shipments.count_documents({}) == 1
    vehicle = await db.vehicles.find_one({"_id": vehicle_id})
    shipment = await db.shipments.find_one({})
    assert vehicle["current_assignment"] == str(shipment["_id"])
    assert (await verify_ledger_integrity(db))["valid"]


async def test_partial_delivery_equation_and_asset_release(db):
    from app.api.v1.endpoints import delivery
    from app.core.exceptions import ValidationError
    farmer, manager, buyer, wh, batch = await stock_fixture(db)
    await receive(db, manager, wh, batch)
    order_id = (await db.purchase_orders.insert_one({
        "status": "ACCEPTED", "batch_id": str(batch),
        "requested_quantity_kg": 100, "accepted_quantity_kg": 100,
    })).inserted_id
    await db.inventory_items.update_one({"batch_id": str(batch)}, {"$set": {"available_kg": 0, "available_g": 0}})
    vehicle_id = (await db.vehicles.insert_one({"status": "ASSIGNED"})).inserted_id
    driver_id = (await db.drivers.insert_one({"status": "ASSIGNED"})).inserted_id
    shipment_id = ObjectId()
    await db.shipments.insert_one({
        "_id": shipment_id, "shipment_id": "SHIP-DELIVERY", "status": "OUT_FOR_DELIVERY",
        "buyer_id": buyer, "loaded_weight_kg": 100,
        "purchase_order_id": str(order_id), "vehicle_id": str(vehicle_id),
        "driver_id": str(driver_id),
    })
    for collection, asset_id in ((db.vehicles, vehicle_id), (db.drivers, driver_id)):
        await collection.update_one({"_id": asset_id}, {"$set": {"current_assignment": str(shipment_id)}})
    with pytest.raises(ValidationError):
        await delivery.confirm_delivery(str(shipment_id), delivery.ConfirmDeliveryRequest(
            delivered_quantity_kg=90, damaged_quantity_kg=5, missing_quantity_kg=0,
            received_by="Buyer"), {"role": "BUYER", "sub": buyer}, db)
    report = await delivery.confirm_delivery(str(shipment_id), delivery.ConfirmDeliveryRequest(
        delivered_quantity_kg=90, damaged_quantity_kg=5, missing_quantity_kg=5,
        received_by="Buyer"), {"role": "BUYER", "sub": buyer}, db)
    assert report.status == "PARTIAL"
    assert (await db.shipments.find_one({"_id": shipment_id}))["status"] == "PARTIALLY_DELIVERED"
    assert (await db.purchase_orders.find_one({"_id": order_id}))["status"] == "PARTIALLY_FULFILLED"
    assert (await db.vehicles.find_one({"_id": vehicle_id}))["status"] == "AVAILABLE"
    assert (await db.drivers.find_one({"_id": driver_id}))["status"] == "AVAILABLE"
    assert await reconcile(db) == []


async def test_six_role_lifecycle_and_ledger(db):
    from app.api.v1.endpoints import freight_bookings, freight_quotes, shipments, checkpoints, delivery, users
    farmer, manager, buyer, wh, unused_batch = await stock_fixture(db, accepted=2000)
    admin = str(ObjectId())
    transporter_user = str(ObjectId())
    driver_user = str(ObjectId())
    await db.users.insert_many([
        {"_id": ObjectId(admin), "role": "ADMIN", "is_approved": True},
        {"_id": ObjectId(transporter_user), "role": "TRANSPORTER", "is_approved": False},
        {"_id": ObjectId(driver_user), "role": "DRIVER", "is_active": True, "is_approved": True},
    ])
    await users.approve_user(transporter_user, {"role": "ADMIN", "sub": admin}, db)
    assert (await db.users.find_one({"_id": ObjectId(transporter_user)}))["is_approved"]
    farm = await db.farms.find_one({})
    batch = await batches.create_batch(batches.BatchCreate(
        produce_type="TOMATO", farm_id=str(farm["_id"]), harvest_location="Nashik",
        initial_quantity_kg=2000, estimated_shelf_life_days=14),
        {"role": "FARMER", "sub": farmer}, db)
    await receive(db, manager, wh, batch.id, accepted=2000)
    order = await purchase_orders.create_purchase_order(
        purchase_orders.PurchaseOrderCreate(produce_type="TOMATO", batch_id=batch.id,
            requested_quantity_kg=100, unit_price_paise=100,
            preferred_delivery_date=date.today() + timedelta(days=3)),
        {"role": "BUYER", "sub": buyer}, db)
    await purchase_orders.accept_purchase_order(order.id, {"role": "FARMER", "sub": farmer}, db)
    booking = await freight_bookings.create_freight_booking(
        freight_bookings.FreightBookingCreate(
            purchase_order_id=order.id, batch_ids=[batch.id], cargo_quantity_kg=100,
            package_count=10, pickup_city="Nashik", pickup_state="Maharashtra",
            destination_city="Bengaluru", destination_state="Karnataka",
            requested_pickup_date=date.today() + timedelta(days=1),
            required_delivery_date=date.today() + timedelta(days=3),
            preferred_vehicle_category="REFRIGERATED_TRUCK", refrigeration_required=True,
            temperature_min=7, temperature_max=13),
        {"role": "BUYER", "sub": buyer}, db)
    transporter_id = (await db.transporters.insert_one({
        "user_id": transporter_user, "approval_status": "APPROVED", "is_active": True,
    })).inserted_id
    quote = await freight_quotes.create_freight_quotation(
        freight_quotes.FreightQuotationCreate(
            booking_id=booking.id, proposed_vehicle_category="REFRIGERATED_TRUCK",
            freight_base_charge_paise=10000, planned_distance_km=1000,
            estimated_transit_hours=20),
        {"role": "TRANSPORTER", "sub": transporter_user}, db)
    await freight_quotes.accept_freight_quotation(quote.id, {"role": "BUYER", "sub": buyer}, db)
    vehicle_id = (await db.vehicles.insert_one({
        "category": "REFRIGERATED_TRUCK", "vehicle_id": "VEH-LIFECYCLE", "transporter_id": str(transporter_id),
        "max_payload_kg": 1000, "refrigeration_available": True,
        "temperature_min": 5, "temperature_max": 15, "status": "AVAILABLE",
    })).inserted_id
    driver_id = (await db.drivers.insert_one({
        "driver_id": "DRV-LIFECYCLE", "user_id": driver_user,
        "transporter_id": str(transporter_id), "status": "AVAILABLE",
    })).inserted_id
    shipment = await shipments.create_shipment(shipments.ShipmentCreate(
        booking_id=booking.id, accepted_quotation_id=quote.id,
        vehicle_id=str(vehicle_id), driver_id=str(driver_id)),
        {"role": "TRANSPORTER", "sub": transporter_user}, db)
    driver = {"role": "DRIVER", "sub": driver_user}
    await shipments.load_shipment(shipment.id, shipments.ShipmentLoad(
        actual_weight_kg=100, actual_package_count=10), driver, db)
    await shipments.dispatch_shipment(shipment.id, driver, db)
    await shipments.start_transit(shipment.id, driver, db)
    await checkpoints.create_checkpoint(checkpoints.CheckpointCreate(
        shipment_id=shipment.id, name="Pune checkpoint", city="Pune"), driver, db)
    await shipments.arrive_at_destination(shipment.id, driver, db)
    await shipments.set_out_for_delivery(shipment.id, driver, db)
    await delivery.confirm_delivery(shipment.id, delivery.ConfirmDeliveryRequest(
        delivered_quantity_kg=100, received_by="Bengaluru Buyer"),
        {"role": "BUYER", "sub": buyer}, db)
    assert (await db.freight_bookings.find_one({"_id": ObjectId(booking.id)}))["status"] == "COMPLETED"
    assert (await db.shipments.find_one({"_id": ObjectId(shipment.id)}))["status"] == "DELIVERED"
    assert (await verify_ledger_integrity(db))["valid"]
    assert await reconcile(db) == []


async def test_simulation_sessions_have_independent_sequences_and_controls(db):
    shipment_id = (await db.shipments.insert_one({
        'shipment_id': 'SESSION-SHIPMENT', 'status': 'IN_TRANSIT', 'batch_ids': [],
        'farmer_id': 'farmer', 'buyer_id': 'buyer',
    })).inserted_id
    admin = {'role': 'ADMIN', 'sub': 'admin'}
    normal = await sensors.start_simulation(str(shipment_id), sensors.SimulationStart(scenario='NORMAL', seed='same'), admin, db)
    with pytest.raises(ConflictError):
        await sensors.start_simulation(str(shipment_id), sensors.SimulationStart(scenario='NORMAL'), admin, db)
    for _ in range(9):
        await sensors.next_reading_endpoint(str(shipment_id), sensors.ReadingRequest(session_id=normal['simulation_id']), admin, db)
    await sensors.control_simulation(str(shipment_id), normal['simulation_id'], 'pause', admin, db)
    with pytest.raises(ConflictError):
        await sensors.next_reading_endpoint(str(shipment_id), sensors.ReadingRequest(session_id=normal['simulation_id']), admin, db)
    await sensors.control_simulation(str(shipment_id), normal['simulation_id'], 'resume', admin, db)
    await sensors.control_simulation(str(shipment_id), normal['simulation_id'], 'stop', admin, db)
    excursion = await sensors.start_simulation(str(shipment_id), sensors.SimulationStart(scenario='TEMP_EXCURSION', seed='same'), admin, db)
    readings = [await sensors.next_reading_endpoint(str(shipment_id), sensors.ReadingRequest(session_id=excursion['simulation_id']), admin, db) for _ in range(4)]
    assert [item['sequence'] for item in readings] == [0, 1, 2, 3]
    assert readings[-1]['temperature'] > readings[-1]['configured_temp_max']
    session = await db.simulation_sessions.find_one({'simulation_id': excursion['simulation_id']})
    assert session['sequence'] == 4 and session['simulated_elapsed_seconds'] == 240


async def test_alert_acknowledgement_is_authorized_audited_and_idempotent(db):
    shipment_id = (await db.shipments.insert_one({'shipment_id': 'ACK-SHIP', 'status': 'IN_TRANSIT',
                                                   'farmer_id': 'farmer', 'buyer_id': 'buyer'})).inserted_id
    alert_id = (await db.sensor_alerts.insert_one({'alert_id': 'ACK-ALERT', 'shipment_id': str(shipment_id),
                                                    'status': 'ACTIVE', 'alert_type': 'TEMPERATURE'})).inserted_id
    with pytest.raises(ForbiddenError):
        await sensors.acknowledge_alert(str(alert_id), {'role': 'BUYER', 'sub': 'buyer'}, db)
    await sensors.acknowledge_alert(str(alert_id), {'role': 'ADMIN', 'sub': 'admin'}, db)
    alert = await db.sensor_alerts.find_one({'_id': alert_id})
    assert alert['acknowledged_by'] == 'admin' and alert['status'] == 'ACTIVE'
    assert await db.ledger_blocks.count_documents({'event_type': 'SENSOR_ALERT_ACKNOWLEDGED'}) == 1
    with pytest.raises(ConflictError):
        await sensors.acknowledge_alert(str(alert_id), {'role': 'ADMIN', 'sub': 'admin'}, db)


async def test_quality_analytics_separates_missing_rejected_and_alert_duration(db):
    from datetime import datetime, timezone, timedelta
    from app.api.v1.endpoints.analytics import get_quality_analytics
    sid = str((await db.shipments.insert_one({'shipment_id': 'QUALITY-SHIP', 'status': 'DELIVERY_REJECTED',
        'buyer_id': 'buyer', 'loaded_weight_kg': 8})).inserted_id)
    await db.delivery_reports.insert_one({'shipment_id': sid, 'status': 'REJECTED',
        'delivered_quantity_kg': 0, 'damaged_quantity_kg': 0, 'missing_quantity_kg': 8})
    now = datetime.now(timezone.utc)
    await db.sensor_alerts.insert_one({'shipment_id': sid, 'alert_type': 'TEMPERATURE', 'status': 'RESOLVED',
        'created_at': now - timedelta(hours=2), 'resolved_at': now})
    metrics = await get_quality_analytics({'role': 'BUYER', 'sub': 'buyer'}, db)
    assert metrics['rejected_quantity_kg'] == 8
    assert metrics['missing_quantity_kg'] == 0
    assert metrics['total_excursion_duration_hours'] == 2


async def test_receipt_and_order_movements_are_transactional(db):
    farmer, manager, buyer, wh, batch = await stock_fixture(db)
    await receive(db, manager, wh, batch)
    order = await purchase_orders.create_purchase_order(
        purchase_orders.PurchaseOrderCreate(produce_type='TOMATO', batch_id=str(batch),
            requested_quantity_kg=20, unit_price_paise=100,
            preferred_delivery_date=date.today() + timedelta(days=1)), {'role': 'BUYER', 'sub': buyer}, db)
    await purchase_orders.accept_purchase_order(order.id, {'role': 'FARMER', 'sub': farmer}, db)
    movements = await db.inventory_movements.find({'batch_id': str(batch)}).sort('created_at', 1).to_list(None)
    assert [movement['type'] for movement in movements] == ['RECEIPT', 'RESERVATION']
    assert movements[1]['previous_available_kg'] == 100
    assert movements[1]['new_available_kg'] == 80
    assert movements[1]['reference_id'] == order.id


async def test_legacy_movement_backfill_is_idempotent_and_does_not_invent_history(db):
    from scripts.backfill_inventory_movements import backfill
    inv = (await db.inventory_items.insert_one({'batch_id': 'legacy', 'warehouse_id': 'wh',
                                                'accepted_kg': 50, 'available_kg': 30})).inserted_id
    assert (await backfill(db))['eligible'] == 1
    assert await db.inventory_movements.count_documents({}) == 0
    assert (await backfill(db, apply=True))['created'] == 1
    assert (await backfill(db, apply=True))['existing'] == 1
    movement = await db.inventory_movements.find_one({'inventory_id': str(inv)})
    assert movement['type'] == 'OPENING_BALANCE' and movement['new_available_kg'] == 30
    assert await db.inventory_movements.count_documents({}) == 1


async def test_demo_seed_idempotent_and_preserves_existing_data(db, monkeypatch):
    from app.core.security import get_password_hash, verify_password
    from scripts import seed_demo
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    monkeypatch.setattr(seed_demo, 'get_settings', lambda: SimpleNamespace(app_env='test', database_name=db.name))
    monkeypatch.setattr(seed_demo, 'connect_to_mongo', AsyncMock())
    monkeypatch.setattr(seed_demo, 'close_mongo_connection', AsyncMock())
    monkeypatch.setattr(seed_demo, 'get_database', lambda: db)
    await seed_demo.seed()
    admin = await db.users.find_one({"email": "admin@agrichain.com"})
    assert verify_password(seed_demo.PASSWORD_BY_ROLE["ADMIN"], admin["password_hash"])
    custom_hash = get_password_hash("existing-password")
    await db.users.update_one({"_id": admin["_id"]}, {"$set": {"password_hash": custom_hash}})
    collections = ['users', 'farms', 'warehouses', 'produce_catalogue', 'produce_batches', 'transporters', 'vehicles', 'drivers', 'ledger_blocks']
    before = {name: await db[name].count_documents({}) for name in collections}
    await db.vehicles.update_one({'vehicle_id': 'VEH-DEMO-1'}, {'$set': {'status': 'ASSIGNED', 'current_assignment': 'preserve-me'}})
    await seed_demo.seed()
    assert (await db.users.find_one({"_id": admin["_id"]}))["password_hash"] == custom_hash
    assert {name: await db[name].count_documents({}) for name in collections} == before
    assert (await db.vehicles.find_one({'vehicle_id': 'VEH-DEMO-1'}))['current_assignment'] == 'preserve-me'
    assert (await db.produce_catalogue.find_one({'produce_type': 'TOMATO'}))['category'] == 'VEGETABLE'
    warehouse = await db.warehouses.find_one({})
    assert warehouse['cold_storage_capacity_kg'] >= 2000
    assert (await verify_ledger_integrity(db))['valid']


@pytest.mark.parametrize("status,usable,damaged,expected", [
    ("CANCELLED", 60, 20, 60),
    ("CANCELLED", 0, 100, 0),
    ("CANCELLED", 0, 0, 0),
    ("PARTIALLY_DELIVERED", 10, 0, 10),
])
async def test_only_inspected_usable_returns_become_sellable(db, status, usable, damaged, expected):
    from app.api.v1.endpoints import shipments
    from datetime import datetime, timezone

    farmer, manager, buyer, wh, batch = await stock_fixture(db)
    await receive(db, manager, wh, batch)
    buyer_user = {"role": "BUYER", "sub": buyer}
    order = await purchase_orders.create_purchase_order(
        purchase_orders.PurchaseOrderCreate(produce_type="TOMATO", batch_id=str(batch),
            requested_quantity_kg=100, unit_price_paise=100, preferred_delivery_date=date.today() + timedelta(days=1)),
        buyer_user, db)
    await purchase_orders.accept_purchase_order(order.id, {"role": "FARMER", "sub": farmer}, db)
    shipment_id = ObjectId()
    await db.shipments.insert_one({
        "_id": shipment_id, "shipment_id": "SHIP-RETURN", "status": status,
        "buyer_id": buyer, "farmer_id": farmer, "purchase_order_id": order.id,
        "booking_id": "booking", "accepted_quotation_id": "quote", "transporter_id": "transporter",
        "vehicle_id": "vehicle", "driver_id": "driver", "cargo_quantity_kg": 100, "package_count": 1,
        "actual_dispatch_time": datetime.now(timezone.utc), "loaded_weight_kg": 100,
    })
    if status == "PARTIALLY_DELIVERED":
        await db.delivery_reports.insert_one({"shipment_id": str(shipment_id), "delivered_quantity_kg": 90, "missing_quantity_kg": 6})
        await db.purchase_orders.update_one({"_id": ObjectId(order.id)}, {"$set": {"status": "FULFILLED"}})
    if status == "PARTIALLY_DELIVERED":
        from app.core.exceptions import ValidationError
        with pytest.raises(ValidationError, match="document any recovery"):
            await shipments.receive_partial_shipment_return(str(shipment_id),
                shipments.ShipmentPartialReturn(inspected_usable=True, usable_quantity_kg=usable, condition="Graded", received_by="Inspector"),
                {"role": "WAREHOUSE_MANAGER", "sub": manager}, db)
    receipt = await shipments.receive_partial_shipment_return(str(shipment_id),
        shipments.ShipmentPartialReturn(inspected_usable=True, usable_quantity_kg=usable, damaged_quantity_kg=damaged,
            recovered_quantity_kg=6 if status == "PARTIALLY_DELIVERED" else 0,
            recovery_reason="Recovered sealed crate from vehicle" if status == "PARTIALLY_DELIVERED" else None,
            missing_quantity_kg=100-usable-damaged if status == "CANCELLED" else 0,
            received_by="Warehouse inspector", condition="Graded on arrival"),
        {"role": "WAREHOUSE_MANAGER", "sub": manager}, db)
    if status == "CANCELLED":
        assert receipt.unreturned_quantity_kg == 100 - usable - damaged
        assert (await db.inventory_items.find_one({}))["available_g"] == 0
        await purchase_orders.cancel_purchase_order(order.id, buyer_user, db)
        assert await db.ledger_blocks.find_one({"event_type": "PURCHASE_ORDER_CANCELLED"})
    assert (await db.inventory_items.find_one({}))["available_g"] == expected * 1000
    assert (await verify_ledger_integrity(db))["valid"]
    assert await reconcile(db) == []


async def test_booking_index_upgrade_retains_cancelled_history(db):
    from pymongo.errors import DuplicateKeyError
    from app.db.indexes import create_indexes

    await db.freight_bookings.create_index("purchase_order_id", unique=True, name="one_booking_per_order")
    await db.freight_bookings.insert_one({"booking_id": "FB-OLD", "purchase_order_id": "order", "status": "CANCELLED"})
    await create_indexes(db)
    await create_indexes(db)
    await db.freight_bookings.insert_one({"booking_id": "FB-NEW", "purchase_order_id": "order", "status": "REQUESTED"})
    with pytest.raises(DuplicateKeyError):
        await db.freight_bookings.insert_one({"booking_id": "FB-DUP", "purchase_order_id": "order", "status": "QUOTED"})
    assert await db.freight_bookings.count_documents({}) == 2


async def _simulator_shipment_fixture(db, *, status="IN_TRANSIT"):
    from app.db.indexes import create_indexes
    from app.schemas.validators import ist_today

    farmer, manager, buyer = (str(ObjectId()) for _ in range(3))
    transporter_user = str(ObjectId())
    driver_user = str(ObjectId())
    other_driver_user = str(ObjectId())
    await db.users.insert_many([
        {"_id": ObjectId(farmer), "email": f"farmer-{farmer}@test.local", "role": "FARMER", "is_active": True, "is_approved": True},
        {"_id": ObjectId(manager), "email": f"mgr-{manager}@test.local", "role": "WAREHOUSE_MANAGER", "is_active": True, "is_approved": True},
        {"_id": ObjectId(buyer), "email": f"buyer-{buyer}@test.local", "role": "BUYER", "is_active": True, "is_approved": True},
        {"_id": ObjectId(transporter_user), "email": f"trn-{transporter_user}@test.local", "role": "TRANSPORTER", "is_active": True, "is_approved": True},
        {"_id": ObjectId(driver_user), "email": f"drv-{driver_user}@test.local", "role": "DRIVER", "is_active": True, "is_approved": True},
        {"_id": ObjectId(other_driver_user), "email": f"drv2-{other_driver_user}@test.local", "role": "DRIVER", "is_active": True, "is_approved": True},
    ])
    farm_id = (await db.farms.insert_one({"farmer_id": farmer, "name": f"Farm-{uuid4().hex[:6]}", "is_active": True})).inserted_id
    wh = (await db.warehouses.insert_one({"manager_id": manager, "name": f"WH-{uuid4().hex[:6]}", "capacity_kg": 10000})).inserted_id
    batch = (await db.produce_batches.insert_one({
        "batch_id": f"TOM-{uuid4().hex[:8]}", "farmer_id": farmer, "farm_id": str(farm_id),
        "produce_type": "TOMATO", "initial_quantity_kg": 200,
        "status": "CREATED", "quality_grade": "GRADE_A", "packaging_type": "CRATE",
        "harvest_location": "Nashik", "estimated_shelf_life_end": (ist_today() + timedelta(days=14)).isoformat(),
    })).inserted_id
    await receive(db, manager, wh, batch, accepted=200)
    await create_indexes(db)
    order = await purchase_orders.create_purchase_order(
        purchase_orders.PurchaseOrderCreate(
            produce_type="TOMATO",
            batch_id=str(batch),
            requested_quantity_kg=100,
            unit_price_paise=100,
            preferred_delivery_date=date.today() + timedelta(days=1),
        ),
        {"role": "BUYER", "sub": buyer},
        db,
    )
    await purchase_orders.accept_purchase_order(order.id, {"role": "FARMER", "sub": farmer}, db)
    order_id = ObjectId(order.id)
    transporter_id = (
        await db.transporters.insert_one({
            "user_id": transporter_user, "approval_status": "APPROVED", "is_active": True,
        })
    ).inserted_id
    vehicle_id = (
        await db.vehicles.insert_one({
            "transporter_id": str(transporter_id), "vehicle_id": f"VEH-{uuid4().hex[:6]}",
            "category": "REFRIGERATED_TRUCK", "max_payload_kg": 1000,
            "refrigeration_available": True, "status": "ASSIGNED",
        })
    ).inserted_id
    driver_id = (
        await db.drivers.insert_one({
            "transporter_id": str(transporter_id), "driver_id": f"DRV-{uuid4().hex[:6]}",
            "user_id": driver_user, "status": "ASSIGNED",
        })
    ).inserted_id
    await db.drivers.insert_one({
        "transporter_id": str(transporter_id), "driver_id": f"DRV-OTHER-{uuid4().hex[:6]}",
        "user_id": other_driver_user, "status": "AVAILABLE",
    })
    booking_id = (
        await db.freight_bookings.insert_one({
            "booking_id": f"FB-{uuid4().hex[:6]}", "status": "CONFIRMED",
            "purchase_order_id": str(order_id), "cargo_quantity_kg": 100,
            "batch_ids": [str(batch)], "package_count": 5,
        })
    ).inserted_id
    quote_id = ObjectId()
    shipment_id = ObjectId()
    await db.shipments.insert_one({
        "_id": shipment_id,
        "shipment_id": f"SHIP-{uuid4().hex[:6]}",
        "purchase_order_id": str(order_id),
        "booking_id": str(booking_id),
        "accepted_quotation_id": str(quote_id),
        "transporter_id": str(transporter_id),
        "vehicle_id": str(vehicle_id),
        "driver_id": str(driver_id),
        "buyer_id": buyer,
        "farmer_id": farmer,
        "batch_ids": [str(batch)],
        "produce_type": "TOMATO",
        "cargo_quantity_kg": 100,
        "loaded_weight_kg": 100,
        "package_count": 5,
        "status": status,
    })
    await db.vehicles.update_one({"_id": vehicle_id}, {"$set": {"current_assignment": str(shipment_id)}})
    await db.drivers.update_one({"_id": driver_id}, {"$set": {"current_assignment": str(shipment_id)}})
    return {
        "shipment_id": str(shipment_id),
        "driver": {"sub": driver_user, "role": "DRIVER"},
        "other_driver": {"sub": other_driver_user, "role": "DRIVER"},
        "transporter": {"sub": transporter_user, "role": "TRANSPORTER"},
        "buyer": {"sub": buyer, "role": "BUYER"},
        "admin": {"sub": str(ObjectId()), "role": "ADMIN"},
        "vehicle_id": vehicle_id,
        "driver_id": driver_id,
    }


async def test_simulation_session_lifecycle_manual_pause_resume_and_rbac(db):
    ctx = await _simulator_shipment_fixture(db)
    sid = ctx["shipment_id"]
    driver = ctx["driver"]

    # Unauthorized roles and unassigned drivers are rejected before modifying state
    with pytest.raises(ForbiddenError):
        await sensors.start_simulation(sid, sensors.SimulationStart(scenario="NORMAL"), ctx["buyer"], db)
    with pytest.raises(ForbiddenError):
        await sensors.next_reading_endpoint(sid, sensors.ReadingRequest(scenario="NORMAL"), ctx["buyer"], db)
    with pytest.raises(ForbiddenError):
        await sensors.start_simulation(sid, sensors.SimulationStart(scenario="NORMAL"), ctx["other_driver"], db)

    # Start creates 1 active session; duplicate start raises 409 Conflict
    session = await sensors.start_simulation(
        sid,
        sensors.SimulationStart(scenario="TRANSIT_DELAY", playback_speed=10),
        driver,
        db,
    )
    assert session["state"] == "RUNNING"
    assert session["sequence"] == 0
    assert session["auto_play"] is False
    with pytest.raises(ConflictError):
        await sensors.start_simulation(sid, sensors.SimulationStart(scenario="NORMAL"), driver, db)
    assert await db.simulation_sessions.count_documents({"shipment_id": sid}) == 1

    # Manual stepping persists reading cleanly with simulated_delay & increments sequence
    r1 = await sensors.next_reading_endpoint(sid, sensors.ReadingRequest(session_id=session["simulation_id"]), driver, db)
    assert r1["sequence"] == 0
    assert r1["simulated_delay"] is True
    sess_after_r1 = await db.simulation_sessions.find_one({"simulation_id": session["simulation_id"]})
    assert sess_after_r1["sequence"] == 1

    # Pause rejects manual stepping; resume continues from preserved sequence; stop rejects stepping
    paused = await sensors.control_simulation(sid, session["simulation_id"], "pause", driver, db)
    assert paused["state"] == "PAUSED"
    with pytest.raises(ConflictError):
        await sensors.next_reading_endpoint(sid, sensors.ReadingRequest(session_id=session["simulation_id"]), driver, db)

    resumed = await sensors.control_simulation(sid, session["simulation_id"], "resume", driver, db)
    assert resumed["state"] == "RUNNING"
    assert resumed["sequence"] == 1
    r2 = await sensors.next_reading_endpoint(sid, sensors.ReadingRequest(session_id=session["simulation_id"]), driver, db)
    assert r2["sequence"] == 1

    stopped = await sensors.control_simulation(sid, session["simulation_id"], "stop", driver, db)
    assert stopped["state"] == "STOPPED"
    assert stopped["auto_play"] is False
    with pytest.raises(ConflictError):
        await sensors.next_reading_endpoint(sid, sensors.ReadingRequest(session_id=session["simulation_id"]), driver, db)

    assert await db.sensor_readings.count_documents({"simulation_id": session["simulation_id"]}) == 2
    assert await reconcile(db) == []


async def test_simulation_auto_play_concurrency_and_expired_lease_recovery(db):
    from datetime import datetime, timezone
    from types import SimpleNamespace
    from unittest.mock import MagicMock
    from app.services.simulation_worker import process_one_auto_tick

    ctx = await _simulator_shipment_fixture(db)
    sid = ctx["shipment_id"]
    driver = ctx["driver"]
    now = datetime.now(timezone.utc)

    # Starting auto_play when worker is offline must be rejected cleanly
    unhealthy_req = SimpleNamespace(
        app=SimpleNamespace(state=SimpleNamespace(supports_transactions=True, simulation_worker_task=None, simulation_worker_status=None))
    )
    with pytest.raises(ConflictError):
        await sensors.start_simulation(
            sid,
            sensors.SimulationStart(scenario="TEMP_EXCURSION", playback_speed=60, auto_play=True),
            driver,
            db,
            request=unhealthy_req,
        )

    # Healthy worker -> auto_play session starts
    task_ok = MagicMock()
    task_ok.done.return_value = False
    healthy_req = SimpleNamespace(
        app=SimpleNamespace(
            state=SimpleNamespace(
                supports_transactions=True,
                simulation_worker_task=task_ok,
                simulation_worker_status={
                    "running": True,
                    "started_at": now,
                    "last_heartbeat_at": now,
                    "consecutive_failures": 0,
                    "restart_count": 0,
                },
            )
        )
    )
    session = await sensors.start_simulation(
        sid,
        sensors.SimulationStart(scenario="TEMP_EXCURSION", playback_speed=60, auto_play=True),
        driver,
        db,
        request=healthy_req,
    )
    assert session["auto_play"] is True

    # Two concurrent ticks cannot claim/duplicate the same sequence=0 reading
    outcomes = await asyncio.gather(
        process_one_auto_tick(db, "worker-A"),
        process_one_auto_tick(db, "worker-B"),
    )
    assert outcomes.count("processed") == 1
    assert await db.sensor_readings.count_documents({"simulation_id": session["simulation_id"]}) == 1
    assert (await db.sensor_readings.find_one({"simulation_id": session["simulation_id"]}))["sequence"] == 0

    # Simulate crashed worker leaving an expired lease -> another worker recovers & releases lease
    past = now - timedelta(seconds=120)
    await db.simulation_sessions.update_one(
        {"simulation_id": session["simulation_id"]},
        {"$set": {"auto_lease_owner": "crashed-worker", "auto_lease_until": past, "auto_next_at": past}},
    )
    outcome2 = await process_one_auto_tick(db, "worker-rescue")
    assert outcome2 == "processed"
    assert await db.sensor_readings.count_documents({"simulation_id": session["simulation_id"]}) == 2
    sess_doc = await db.simulation_sessions.find_one({"simulation_id": session["simulation_id"]})
    assert sess_doc["sequence"] == 2
    assert sess_doc["auto_lease_owner"] is None
    assert sess_doc["auto_lease_until"] is None
    assert await reconcile(db) == []


async def test_shipment_arrival_and_cancellation_stop_simulations_and_reconcile(db):
    from datetime import datetime, timezone
    from app.api.v1.endpoints import shipments
    from app.services.simulation_worker import reconcile_orphaned_simulation_sessions

    # Part A: Arrival at destination stops RUNNING session, rejects post-transit reads, keeps history & idempotent stop
    ctx1 = await _simulator_shipment_fixture(db)
    sid1 = ctx1["shipment_id"]
    sess1 = await sensors.start_simulation(
        sid1,
        sensors.SimulationStart(scenario="TEMP_EXCURSION", playback_speed=60, auto_play=False),
        ctx1["driver"],
        db,
    )
    for _ in range(4):
        await sensors.next_reading_endpoint(sid1, sensors.ReadingRequest(session_id=sess1["simulation_id"]), ctx1["driver"], db)

    # Alert exists, acknowledge keeps ACTIVE distinct from resolution
    alerts = await sensors.get_sensor_alerts(sid1, page=1, page_size=20, status=None, severity=None, current_user=ctx1["driver"], db=db)
    assert len(alerts) == 1
    assert alerts[0].severity == "WARNING"
    await sensors.acknowledge_alert(alerts[0].id, ctx1["driver"], db)
    ack_doc = await db.sensor_alerts.find_one({"_id": ObjectId(alerts[0].id)})
    assert ack_doc["status"] == "ACTIVE" and ack_doc["acknowledged_by"] == ctx1["driver"]["sub"]

    # Arrive at destination atomically stops simulation session
    arrived = await shipments.arrive_at_destination(sid1, ctx1["driver"], db)
    assert arrived.status == "ARRIVED_AT_DESTINATION"
    stopped_sess1 = await db.simulation_sessions.find_one({"simulation_id": sess1["simulation_id"]})
    assert stopped_sess1["state"] == "STOPPED"
    assert stopped_sess1["auto_play"] is False
    assert stopped_sess1["stop_reason"] == "SHIPMENT_NO_LONGER_IN_TRANSIT"

    with pytest.raises(ConflictError):
        await sensors.next_reading_endpoint(sid1, sensors.ReadingRequest(session_id=sess1["simulation_id"]), ctx1["driver"], db)

    # Idempotent stop succeeds cleanly even post-arrival; historical readings & alerts remain accessible
    idempotent_stop = await sensors.control_simulation(sid1, sess1["simulation_id"], "stop", ctx1["driver"], db)
    assert idempotent_stop["state"] == "STOPPED"
    hist_readings = await sensors.get_sensor_readings(sid1, page=1, page_size=50, current_user=ctx1["buyer"], db=db)
    assert len(hist_readings) == 4
    assert (await sensors.get_sensor_alerts(sid1, page=1, page_size=20, status=None, severity=None, current_user=ctx1["buyer"], db=db))[0].status == "ACTIVE"

    # Part B: Cancellation stops PAUSED session cleanly too
    ctx2 = await _simulator_shipment_fixture(db)
    sid2 = ctx2["shipment_id"]
    sess2 = await sensors.start_simulation(sid2, sensors.SimulationStart(scenario="NORMAL"), ctx2["driver"], db)
    await sensors.control_simulation(sid2, sess2["simulation_id"], "pause", ctx2["driver"], db)
    cancelled = await shipments.cancel_shipment_endpoint(
        sid2,
        shipments.ShipmentCancelRequest(reason="Route aborted"),
        ctx2["transporter"],
        db,
    )
    assert cancelled.status == "CANCELLED"
    stopped_sess2 = await db.simulation_sessions.find_one({"simulation_id": sess2["simulation_id"]})
    assert stopped_sess2["state"] == "STOPPED"
    assert stopped_sess2["stop_reason"] == "SHIPMENT_NO_LONGER_IN_TRANSIT"

    # Part C: Startup/CLI reconciliation cleans pre-existing orphan without deleting telemetry
    now = datetime.now(timezone.utc)
    await db.simulation_sessions.insert_one({
        "simulation_id": "SIM-ORPHAN-1",
        "shipment_id": sid1,
        "scenario": "NORMAL",
        "state": "RUNNING",
        "auto_play": True,
        "sequence": 4,
        "created_at": now,
        "updated_at": now,
    })
    rec_result = await reconcile_orphaned_simulation_sessions(db)
    assert rec_result["orphaned"] == 1
    assert rec_result["stopped"] == 1
    assert "SIM-ORPHAN-1" in rec_result["session_ids"]
    orphan_after = await db.simulation_sessions.find_one({"simulation_id": "SIM-ORPHAN-1"})
    assert orphan_after["state"] == "STOPPED"
    assert orphan_after["stop_reason"] == "SHIPMENT_NO_LONGER_IN_TRANSIT"
    assert await db.sensor_readings.count_documents({"shipment_id": sid1}) == 4

    assert (await verify_ledger_integrity(db))["valid"]
    assert await reconcile(db) == []


async def test_confirmed_booking_replacement_preserves_reservation(db):
    from app.api.v1.endpoints import freight_bookings as freight

    farmer, manager, buyer, wh, batch = await stock_fixture(db)
    await receive(db, manager, wh, batch)
    actor = {"role": "BUYER", "sub": buyer}
    order = await purchase_orders.create_purchase_order(
        purchase_orders.PurchaseOrderCreate(produce_type="TOMATO", batch_id=str(batch),
            requested_quantity_kg=80, unit_price_paise=100, preferred_delivery_date=date.today()+timedelta(days=3)), actor, db)
    await purchase_orders.accept_purchase_order(order.id, {"role": "FARMER", "sub": farmer}, db)
    request = freight.FreightBookingCreate(
        purchase_order_id=order.id, batch_ids=[str(batch)], cargo_quantity_kg=80, package_count=4,
        pickup_city="Nashik", pickup_state="Maharashtra", destination_city="Pune", destination_state="Maharashtra",
        requested_pickup_date=date.today()+timedelta(days=1), required_delivery_date=date.today()+timedelta(days=2),
        preferred_vehicle_category="REFRIGERATED_TRUCK", refrigeration_required=True, temperature_min=8, temperature_max=11)
    booking = await freight.create_freight_booking(request, actor, db)
    quote = await db.freight_quotations.insert_one({"booking_id": booking.id, "status": "ACCEPTED"})
    await db.freight_bookings.update_one({"_id": ObjectId(booking.id)}, {"$set": {"status": "CONFIRMED", "accepted_quotation_id": str(quote.inserted_id)}})
    shipment = await db.shipments.insert_one({"booking_id": booking.id, "status": "LOADED"})
    with pytest.raises(ConflictError):
        await freight.cancel_freight_booking(booking.id, actor, db)
    await db.shipments.update_one({"_id": shipment.inserted_id}, {"$set": {"status": "CANCELLED"}})
    before = await db.inventory_items.find_one({})
    assert (await freight.cancel_freight_booking(booking.id, actor, db)).status == "CANCELLED"
    assert (await db.freight_quotations.find_one({}))["status"] == "REJECTED"
    assert (await db.purchase_orders.find_one({}))["accepted_quantity_kg"] == 80
    assert (await db.inventory_items.find_one({}))["available_g"] == before["available_g"]
    assert (await freight.create_freight_booking(request, actor, db)).id != booking.id
    assert (await verify_ledger_integrity(db))["valid"]


async def test_suspended_carrier_reads_history_admin_completes_shipment(db):
    from app.api.v1.endpoints import shipments
    ctx = await _simulator_shipment_fixture(db)
    user, sid = ctx["transporter"], ctx["shipment_id"]
    await db.transporters.update_one({"user_id": user["sub"]}, {"$set": {"is_active": False}})
    response = await shipments.get_shipment(sid, user, db)
    assert not any(response.allowed_actions.values())
    with pytest.raises(ForbiddenError):
        await sensors.start_simulation(sid, sensors.SimulationStart(scenario="NORMAL"), user, db)
    with pytest.raises(ForbiddenError):
        await shipments.arrive_at_destination(sid, user, db)
    assert (await shipments.arrive_at_destination(sid, {"role": "ADMIN", "sub": str(ObjectId())}, db)).status == "ARRIVED_AT_DESTINATION"


async def test_expiry_blocks_new_order_and_reservation_but_preserves_stock(db):
    from app.services.inventory_service import effective_inventory_status
    farmer, manager, buyer, wh, batch = await stock_fixture(db)
    await receive(db, manager, wh, batch)
    request = purchase_orders.PurchaseOrderCreate(produce_type="TOMATO", batch_id=str(batch),
        requested_quantity_kg=50, unit_price_paise=100, preferred_delivery_date=date.today()+timedelta(days=2))
    actor = {"role": "BUYER", "sub": buyer}
    order = await purchase_orders.create_purchase_order(request, actor, db)
    expired = (date.today() - timedelta(days=1)).isoformat()
    for coll in [db.produce_batches, db.inventory_items]:
        await coll.update_one({}, {"$set": {"estimated_shelf_life_end": expired}})
    with pytest.raises(ConflictError, match="expired"):
        await purchase_orders.create_purchase_order(request, actor, db)
    with pytest.raises(ConflictError, match="expired"):
        await purchase_orders.accept_purchase_order(order.id, {"role": "FARMER", "sub": farmer}, db)
    stock = await db.inventory_items.find_one({})
    assert effective_inventory_status(stock) == "EXPIRED"
    assert stock["available_g"] == 100000
    assert (await db.purchase_orders.find_one({}))["status"] == "PLACED"


async def test_concurrent_manual_retry_and_playback_controller(db):
    ctx = await _simulator_shipment_fixture(db)
    sid, creator = ctx["shipment_id"], ctx["driver"]
    session = await sensors.start_simulation(sid, sensors.SimulationStart(scenario="NORMAL"), creator, db)
    simulation_id = session["simulation_id"]
    request = sensors.ReadingRequest(session_id=simulation_id, operation_id="manual-1")
    replies = await asyncio.gather(*(sensors.next_reading_endpoint(sid, request, creator, db) for _ in range(2)))
    assert replies[0]["reading_id"] == replies[1]["reading_id"]
    assert await db.sensor_readings.count_documents({"simulation_id": simulation_id}) == 1
    controller = ctx["transporter"]
    updated = await sensors.control_simulation(sid, simulation_id, "auto-start", controller, db)
    assert updated["auto_play_started_by"] == controller["sub"]
    assert updated["created_by"] == creator["sub"]
    with pytest.raises(ConflictError, match="automatic playback"):
        await sensors.next_reading_endpoint(sid, sensors.ReadingRequest(session_id=simulation_id,
            operation_id="manual-2"), creator, db)
    await sensors.control_simulation(sid, simulation_id, "auto-stop", controller, db)
    reply = await sensors.next_reading_endpoint(sid, sensors.ReadingRequest(session_id=simulation_id,
        operation_id="manual-2"), creator, db)
    assert reply["sequence"] == 1


async def test_replica_concurrent_receipt_after_manager_reassignment_and_cold_zone(db):
    from app.api.v1.endpoints import inventory as inv_ep

    farmer, mgr_a, _buyer, wh, batch = await stock_fixture(db)
    mgr_b_oid = ObjectId()
    await db.users.insert_one({"_id": mgr_b_oid, "email": "mgrb@test", "role": "WAREHOUSE_MANAGER", "is_active": True, "is_approved": True})
    await db.warehouses.update_one({"_id": wh}, {"$set": {
        "has_refrigeration": True, "cold_storage_capacity_kg": 1000,
        "temperature_range_min": 2.0, "temperature_range_max": 6.0,
    }})
    bad_req = inv_ep.WarehouseReceiptCreate(
        warehouse_id=str(wh),
        batch_id=str(batch),
        received_weight_kg=100.0,
        accepted_weight_kg=100.0,
        damaged_weight_kg=0.0,
        rejected_weight_kg=0.0,
        inspection_result="PASSED",
        packaging_condition="GOOD",
        storage_location="Bay 1",
        cold_storage=True,
    )
    with pytest.raises(ValidationError, match="incompatible"):
        await inv_ep.create_warehouse_receipt(str(wh), bad_req, {"sub": mgr_a, "role": "WAREHOUSE_MANAGER"}, db)

    await db.warehouses.update_one({"_id": wh}, {"$set": {"manager_id": str(mgr_b_oid), "temperature_range_min": 7.0, "temperature_range_max": 12.0}})
    with pytest.raises(ForbiddenError):
        await inv_ep.create_warehouse_receipt(str(wh), bad_req, {"sub": mgr_a, "role": "WAREHOUSE_MANAGER"}, db)


async def test_replica_two_scope_revocation_and_multi_session_alert_provenance(db):
    from app.api.v1.endpoints.auth import forget_session, logout_everywhere
    from app.core.permissions import validate_token_user_session
    from types import SimpleNamespace
    from app.core.exceptions import UnauthorizedError
    from app.core.security import decode_token
    from app.api.v1.endpoints.auth import _issue_access
    from app.services.auth_service import create_session

    uid = str(ObjectId())
    await db.users.insert_one({
        "_id": ObjectId(uid),
        "email": "rev@test",
        "role": "DRIVER",
        "is_active": True,
        "is_approved": True,
        "token_version": 0,
    })
    user = await db.users.find_one({"_id": ObjectId(uid)})
    first, _ = await create_session(db, user)
    second, _ = await create_session(db, user)
    t1 = _issue_access(first, user).access_token
    t2 = _issue_access(second, user).access_token
    req_out = SimpleNamespace(headers={"Authorization": f"Bearer {t1}", "origin": "http://localhost:3000"}, cookies={}, url=SimpleNamespace(scheme="http"))
    resp = SimpleNamespace(headers={}, delete_cookie=lambda *a, **kw: None)
    await forget_session(first["session_id"], req_out, resp, db)
    with pytest.raises(UnauthorizedError):
        await validate_token_user_session(db, t1)
    assert (await validate_token_user_session(db, t2))[0]["sub"] == uid
    await logout_everywhere(req_out, resp, decode_token(t2), db)
    with pytest.raises(UnauthorizedError):
        await validate_token_user_session(db, t2)

    ctx = await _simulator_shipment_fixture(db)
    sid, driver = ctx["shipment_id"], ctx["driver"]
    s1 = await sensors.start_simulation(sid, sensors.SimulationStart(scenario="TEMP_EXCURSION"), driver, db)
    for step in range(4):
        await sensors.next_reading_endpoint(sid, sensors.ReadingRequest(session_id=s1["simulation_id"], operation_id=f"s1-{step}"), driver, db)
    await sensors.control_simulation(sid, s1["simulation_id"], "stop", driver, db)
    s2 = await sensors.start_simulation(sid, sensors.SimulationStart(scenario="TEMP_EXCURSION"), driver, db)
    for step in range(4):
        await sensors.next_reading_endpoint(sid, sensors.ReadingRequest(session_id=s2["simulation_id"], operation_id=f"s2-{step}"), driver, db)
    res_s1 = await sensors.get_sensor_alerts(sid, page=1, page_size=20, simulation_id=s1["simulation_id"], current_user=driver, db=db)
    assert len(res_s1) >= 1 and s2["simulation_id"] in res_s1[0].session_ids



async def test_real_cookie_isolation_activity_and_account_revocation(db, monkeypatch):
    from datetime import datetime, timezone
    import hashlib
    import httpx
    from app.core.config import get_settings
    from app.core.security import create_access_token, decode_token
    from app.db.indexes import create_indexes
    from app.db.mongodb import get_database
    from app.main import app

    await create_indexes(db)
    indexes = await db.auth_sessions.index_information()
    assert indexes["session_id_1"]["unique"]
    assert indexes["expires_at_1"]["expireAfterSeconds"] == 0
    monkeypatch.setitem(app.dependency_overrides, get_database, lambda: db)
    origin = get_settings().cors_origins[0]
    headers = {"origin": origin, "X-AgriChain-Session": "1"}
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="https://test/api/v1/auth/", headers=headers) as client:
        credentials = {"email": "buyer@example.com", "password": "user-pass"}
        buyer = await client.post("register", json={**credentials, "full_name": "Buyer Test", "role": "BUYER"})
        assert buyer.status_code == 200
        a = buyer.json()
        b = (await client.post("login", json=credentials)).json()
        farmer = (await client.post("register", json={
            **credentials, "full_name": "Farmer Test", "email": "farmer@example.com",
        })).json()
        assert len({x["session_id"] for x in (a, b, farmer)}) == 3
        assert (await client.post("login", json={**credentials, "password": "wrong"})).status_code == 401
        assert (await client.post("register", json={**credentials, "full_name": "Buyer Test"})).status_code == 409
        assert await db.auth_sessions.count_documents({}) == 3
        sid = a["session_id"]
        path = f"sessions/{sid}"
        cookie = f"agri_sid_{sid}"
        secret = buyer.cookies[cookie]
        assert secret not in buyer.text
        flags = next(c for c in buyer.headers.get_list("set-cookie") if c.startswith(cookie))
        assert all(flag in flags for flag in ("HttpOnly", "Secure", "SameSite=strict", f"Path=/api/v1/auth/{path}"))
        assert "Domain=" not in flags and "agri_session=" in buyer.headers["set-cookie"]
        record = await db.auth_sessions.find_one({"session_id": sid})
        assert record["session_secret_hash"] == hashlib.sha256(secret.encode()).hexdigest()
        assert secret not in str(record) and a["access_token"] not in str(record)

        def bearer(data):
            return {"Authorization": "Bearer " + data["access_token"]}

        async def me(data):
            return (await client.get("me", headers=bearer(data))).status_code

        for attempt in ({"Origin": "https://evil.example"}, {"X-AgriChain-Session": ""}, {"Origin": ""}):
            assert (await client.post(path + "/restore", headers=attempt)).status_code == 403
            assert (await client.delete(path, headers=attempt)).status_code == 403
        async with httpx.AsyncClient(transport=transport, base_url=client.base_url, headers=headers) as empty:
            assert (await empty.post(path + "/restore")).status_code == 401
            assert (await empty.post(path + "/restore", headers={"cookie": cookie + "=" + client.cookies["agri_sid_" + b["session_id"]]})).status_code == 401
            assert (await empty.delete(path, headers=bearer(b))).status_code == 401
        forged = decode_token(a["access_token"])
        forged["sid"] = farmer["session_id"]
        assert await me({"access_token": create_access_token(forged)}) == 401
        forged.pop("sid")
        assert await me({"access_token": create_access_token(forged)}) == 401

        now = datetime.now(timezone.utc).replace(tzinfo=None)
        await db.auth_sessions.update_one({"session_id": sid}, {"$set": {
            "last_activity_at": now - timedelta(minutes=3), "idle_expires_at": now + timedelta(minutes=1),
            "expires_at": now + timedelta(minutes=1), "absolute_expires_at": now + timedelta(minutes=5),
        }})
        before = await db.auth_sessions.find_one({"session_id": sid})
        results = await asyncio.gather(*(client.post(path + "/" + action) for action in ("restore", "refresh", "refresh")))
        for result in results:
            assert result.status_code == 200 and result.json()["user"]["id"] == a["user"]["id"]
            assert result.headers["cache-control"] == "no-store"
        assert (await db.auth_sessions.find_one({"session_id": sid}))["expires_at"] == before["expires_at"]
        assert (await client.post("activity", headers=bearer(a))).status_code == 200
        updated = await db.auth_sessions.find_one({"session_id": sid})
        assert updated["expires_at"] == updated["idle_expires_at"] == before["absolute_expires_at"]
        assert (await client.delete(path)).status_code == 200
        assert await me(a) == await me(results[0].json()) == 401
        assert await me(b) == await me(farmer) == 200
        assert (await client.post(path + "/restore", headers={"cookie": cookie + "=" + secret})).status_code == 401
        c = (await client.post("login", json=credentials)).json()
        assert (await client.post("logout-everywhere", headers=bearer(b))).status_code == 200
        assert await me(b) == await me(c) == 401
        assert await me(farmer) == 200
        uid = ObjectId(farmer["user"]["id"])
        refresh = f"sessions/{farmer['session_id']}/refresh"
        for field in ("is_active", "is_approved"):
            await db.users.update_one({"_id": uid}, {"$set": {field: False}})
            assert (await client.post(refresh)).status_code == 403
            assert await me(farmer) == 403
            await db.users.update_one({"_id": uid}, {"$set": {field: True}})
        for field in ("absolute_expires_at", "idle_expires_at"):
            query = {"session_id": farmer["session_id"]}
            await db.auth_sessions.update_one(query, {"$set": {field: now - timedelta(minutes=1)}})
            assert (await client.post(refresh)).json()["error"]["code"] == "SESSION_EXPIRED"
            assert await me(farmer) == 401
            await db.auth_sessions.update_one(query, {"$set": {field: now + timedelta(minutes=10)}})


async def test_administrative_revocation_survives_reactivation(db):
    from app.api.v1.endpoints import users
    from app.api.v1.endpoints.auth import _issue_access
    from app.core.exceptions import AccountDisabledError, AccountPendingApprovalError, UnauthorizedError
    from app.core.permissions import validate_token_user_session
    from app.services.auth_service import create_session, renew_session

    admin = {"sub": str(ObjectId()), "role": "ADMIN"}
    farmer = {"_id": ObjectId(), "full_name": "Test Farmer", "role": "FARMER", "is_approved": True}
    buyer = {"_id": ObjectId(), "full_name": "Test Buyer", "role": "BUYER"}
    await db.users.insert_many([farmer, buyer])
    buyer_session, _ = await create_session(db, buyer)
    buyer_token = _issue_access(buyer_session, buyer).access_token
    uid = str(farmer["_id"])
    for field, error in (("is_active", AccountDisabledError), ("is_approved", AccountPendingApprovalError)):
        farmer = await db.users.find_one({"_id": farmer["_id"]})
        record, secret = await create_session(db, farmer)
        token = _issue_access(record, farmer).access_token
        await users.update_user(uid, users.UserUpdate(**{field: False}, reason="Account review"), admin, db)
        with pytest.raises(error):
            await renew_session(db, record["session_id"], secret)
        if field == "is_active":
            await users.update_user(uid, users.UserUpdate(is_active=True, reason="Restored"), admin, db)
        else:
            await users.approve_user(uid, admin, db)
        with pytest.raises(UnauthorizedError):
            await validate_token_user_session(db, token)
        with pytest.raises(UnauthorizedError):
            await renew_session(db, record["session_id"], secret)
        assert (await validate_token_user_session(db, buyer_token))[0]["role"] == "BUYER"
