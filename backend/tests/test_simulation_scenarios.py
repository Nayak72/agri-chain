from app.core.constants import PRODUCE_HANDLING_PROFILES, SensorScenario
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
from bson import ObjectId
import pytest
from pymongo.errors import ConnectionFailure
from app.api.v1.endpoints.sensors import SensorReadingResponse, get_simulation_capabilities
from app.core.constants import UserRole
from app.services.sensor_simulator import classify_reading, generate_stateless_reading
from app.services.simulation_worker import (
    _sanitize_worker_error,
    create_worker_status,
    get_worker_health,
    process_one_auto_tick,
)


@pytest.mark.parametrize('scenario,field,step,limit', [
    ('TEMP_EXCURSION', 'temperature', 3, 'configured_temp_max'),
    ('HUMIDITY_EXCURSION', 'humidity', 3, 'configured_humidity_max'),
    ('DOOR_OPEN_EVENT', 'temperature', 2, 'configured_temp_max'),
    ('REFRIGERATION_FAILURE', 'temperature', 3, 'configured_temp_max'),
    ('RECOVERY_AFTER_EXCURSION', 'temperature', 0, 'configured_temp_max'),
])
def test_scenarios_are_reproducible_and_cross_correct_limit(scenario, field, step, limit):
    first = generate_stateless_reading('same-seed', 'TOMATO', scenario, step)
    assert first == generate_stateless_reading('same-seed', 'TOMATO', scenario, step)
    assert first[field] > first[limit]


@pytest.mark.parametrize('scenario', [
    'NORMAL',
    'TRANSIT_DELAY',
    'TEMP_EXCURSION',
    'HUMIDITY_EXCURSION',
    'DOOR_OPEN_EVENT',
    'REFRIGERATION_FAILURE',
    'RECOVERY_AFTER_EXCURSION',
])
def test_all_seven_scenarios_are_deterministic(scenario):
    first = generate_stateless_reading('seed-all-7', 'TOMATO', scenario, 3)
    second = generate_stateless_reading('seed-all-7', 'TOMATO', scenario, 3)
    assert first == second


def test_normal_readings_stay_within_produce_ranges():
    for step in range(100):
        reading = generate_stateless_reading('seed', 'TOMATO', 'NORMAL', step)
        assert reading['configured_temp_min'] <= reading['temperature'] <= reading['configured_temp_max']
        assert reading['configured_humidity_min'] <= reading['humidity'] <= reading['configured_humidity_max']
        assert classify_reading(reading, None) == 'NORMAL'


def test_transit_delay_stays_within_limits_and_sets_simulated_delay_flag():
    for step in range(25):
        reading = generate_stateless_reading('seed-delay', 'TOMATO', 'TRANSIT_DELAY', step)
        assert reading['simulated_delay'] is True
        assert reading['configured_temp_min'] <= reading['temperature'] <= reading['configured_temp_max']
        assert reading['configured_humidity_min'] <= reading['humidity'] <= reading['configured_humidity_max']
        assert classify_reading(reading, None) == 'NORMAL'

    model = SensorReadingResponse(
        id='SR-DELAY-1',
        shipment_id='SHIP-1',
        temperature=reading['temperature'],
        humidity=reading['humidity'],
        simulated_delay=reading['simulated_delay'],
        status='NORMAL',
    )
    assert model.simulated_delay is True


def test_temp_excursion_4th_reading_warns_and_5th_reading_escalates_critical():
    prev = None
    statuses = []
    for step in range(5):
        reading = generate_stateless_reading('demo-seed', 'TOMATO', 'TEMP_EXCURSION', step)
        severity = classify_reading(reading, prev)
        statuses.append(severity)
        prev = {**reading, 'status': severity}

    assert statuses[:3] == ['NORMAL', 'NORMAL', 'NORMAL']
    assert statuses[3] == 'WARNING'
    assert statuses[4] == 'CRITICAL'


def test_humidity_excursion_and_hysteresis_classification():
    prev = None
    statuses = []
    for step in range(5):
        reading = generate_stateless_reading('hum-seed', 'TOMATO', 'HUMIDITY_EXCURSION', step)
        severity = classify_reading(reading, prev)
        statuses.append(severity)
        prev = {**reading, 'status': severity}

    assert statuses[:3] == ['NORMAL', 'NORMAL', 'NORMAL']
    assert statuses[3] == 'WARNING'
    assert statuses[4] == 'CRITICAL'

    # Recovery barely inside upper humidity bound stays WARNING until 1% hysteresis margin clears.
    borderline = {
        'temperature': 10.0,
        'humidity': 94.5,
        'configured_temp_min': 7.0,
        'configured_temp_max': 13.0,
        'configured_humidity_min': 85.0,
        'configured_humidity_max': 95.0,
    }
    assert classify_reading(borderline, prev) == 'WARNING'
    safe = {**borderline, 'humidity': 92.0}
    assert classify_reading(safe, {**borderline, 'status': 'WARNING'}) == 'NORMAL'


def test_worker_error_sanitization_strips_credentials():
    raw_exc = RuntimeError('Failed connecting to mongodb+srv://admin:supersecret@cluster0.tlzc73k.mongodb.net/agri_chain')
    sanitized = _sanitize_worker_error(raw_exc)
    assert 'supersecret' not in sanitized
    assert 'mongodb://[REDACTED]' in sanitized

    db_exc = ConnectionFailure('mongodb://user:pass@127.0.0.1:27137 unreachable')
    assert _sanitize_worker_error(db_exc) == 'Database unavailable (ConnectionFailure)'


@pytest.mark.asyncio
async def test_worker_transient_db_error_backs_off_without_disabling_auto_play():
    actor_id = ObjectId()
    claimed = {
        '_id': ObjectId(),
        'simulation_id': 'SIM-TRANSIENT',
        'shipment_id': str(ObjectId()),
        'created_by': str(actor_id),
        'state': 'RUNNING',
        'auto_play': True,
    }
    db = MagicMock()
    db.simulation_sessions = MagicMock()
    db.simulation_sessions.find_one_and_update = AsyncMock(return_value=claimed)
    db.simulation_sessions.update_one = AsyncMock(side_effect=ConnectionFailure('still down'))
    db.users = MagicMock()
    db.users.find_one = AsyncMock(return_value={'_id': actor_id, 'role': UserRole.DRIVER.value, 'is_active': True, 'is_approved': True})

    status = create_worker_status()
    status['running'] = True

    with patch('app.api.v1.endpoints.sensors._generate_reading', new=AsyncMock(side_effect=ConnectionFailure('socket timeout'))):
        outcome = await process_one_auto_tick(db, 'worker-1', status)

    assert outcome == 'backoff'
    assert status['consecutive_failures'] == 1
    assert 'Database unavailable' in status['last_error']
    # Recovery update was attempted cleanly and did NOT set auto_play: False.
    update_doc = db.simulation_sessions.update_one.call_args.args[1]['$set']
    assert 'auto_play' not in update_doc
    assert update_doc['auto_lease_owner'] is None


@pytest.mark.asyncio
async def test_worker_permanent_error_disables_auto_play_and_records_error():
    claimed = {
        '_id': ObjectId(),
        'simulation_id': 'SIM-PERM',
        'shipment_id': str(ObjectId()),
        'created_by': 'not-an-object-id',
        'state': 'RUNNING',
        'auto_play': True,
    }
    db = MagicMock()
    db.simulation_sessions = MagicMock()
    db.simulation_sessions.find_one_and_update = AsyncMock(return_value=claimed)
    db.simulation_sessions.update_one = AsyncMock()

    status = create_worker_status()
    outcome = await process_one_auto_tick(db, 'worker-1', status)

    assert outcome == 'permanent_error'
    update_doc = db.simulation_sessions.update_one.call_args.args[1]['$set']
    assert update_doc['auto_play'] is False
    assert update_doc['auto_lease_owner'] is None
    assert 'unavailable' in update_doc['auto_error'].lower()


@pytest.mark.asyncio
async def test_simulation_capabilities_reports_worker_health_and_driver_link():
    now = datetime.now(timezone.utc)
    healthy_task = MagicMock()
    healthy_task.done.return_value = False
    healthy_app = SimpleNamespace(
        state=SimpleNamespace(
            supports_transactions=True,
            simulation_worker_task=healthy_task,
            simulation_worker_status={
                'running': True,
                'started_at': now - timedelta(seconds=10),
                'last_heartbeat_at': now - timedelta(seconds=2),
                'last_success_at': now - timedelta(seconds=5),
                'last_error': None,
                'consecutive_failures': 0,
                'restart_count': 0,
            },
        )
    )
    req_ok = SimpleNamespace(app=healthy_app)

    db_linked = MagicMock()
    db_linked.drivers = MagicMock()
    db_linked.drivers.find_one = AsyncMock(return_value={'_id': ObjectId()})

    caps_ok = await get_simulation_capabilities(
        request=req_ok,
        current_user={'sub': str(ObjectId()), 'role': UserRole.DRIVER},
        db=db_linked,
    )
    assert caps_ok['manual_simulation_available'] is True
    assert caps_ok['automatic_simulation_available'] is True
    assert caps_ok['worker_running'] is True
    assert caps_ok['worker_healthy'] is True
    assert caps_ok['driver_profile_linked'] is True

    # Stale heartbeat / down worker -> automatic disabled, manual still true
    stale_app = SimpleNamespace(
        state=SimpleNamespace(
            supports_transactions=True,
            simulation_worker_task=healthy_task,
            simulation_worker_status={
                'running': True,
                'started_at': now - timedelta(minutes=10),
                'last_heartbeat_at': now - timedelta(minutes=5),
                'last_success_at': None,
                'last_error': 'Transient issue',
                'consecutive_failures': 1,
                'restart_count': 1,
            },
        )
    )
    req_down = SimpleNamespace(app=stale_app)
    db_unlinked = MagicMock()
    db_unlinked.drivers = MagicMock()
    db_unlinked.drivers.find_one = AsyncMock(return_value=None)

    caps_down = await get_simulation_capabilities(
        request=req_down,
        current_user={'sub': str(ObjectId()), 'role': UserRole.DRIVER},
        db=db_unlinked,
    )
    assert caps_down['manual_simulation_available'] is False
    assert caps_down['automatic_simulation_available'] is False
    assert caps_down['worker_running'] is True
    assert caps_down['worker_healthy'] is False
    assert caps_down['driver_profile_linked'] is False

    # No app -> health helper returns stopped
    assert get_worker_health(None)['worker_running'] is False
    caps_buyer = await get_simulation_capabilities(
        request=None,
        current_user={'sub': str(ObjectId()), 'role': UserRole.BUYER},
        db=db_linked,
    )
    assert caps_buyer['driver_profile_linked'] is None


def test_narrow_booking_range_controls_classification_and_is_repeatable():
    from app.services.sensor_simulator import generate_stateless_reading
    readings = [generate_stateless_reading("route", "TOMATO", "TEMP_EXCURSION", step, (8, 10)) for step in range(8)]
    assert all((r["configured_temp_min"], r["configured_temp_max"]) == (8, 10) for r in readings)
    assert readings[3]["temperature"] > 10
    assert readings[3]["temperature"] < 13
    assert readings[3]["status"] == "CRITICAL"
    assert readings[3] == generate_stateless_reading("route", "TOMATO", "TEMP_EXCURSION", 3, (8, 10))

@pytest.mark.parametrize("produce", list(PRODUCE_HANDLING_PROFILES))
@pytest.mark.parametrize("scenario", list(SensorScenario))
def test_profile_scenario_boundaries(produce, scenario):
    import math
    profile = PRODUCE_HANDLING_PROFILES[produce]
    for step in range(9):
        reading = generate_stateless_reading("seed", produce, scenario, step)
        assert reading == generate_stateless_reading("seed", produce, scenario, step)
        assert math.isfinite(reading["temperature"]) and 0 <= reading["humidity"] <= 100
        assert reading["configured_temp_min"] == profile["min_temp_c"]
        assert reading["configured_temp_max"] == profile["max_temp_c"]
        if scenario in ("NORMAL", "TRANSIT_DELAY"):
            assert reading["temperature_status"] == "NORMAL"
            assert reading["humidity_status"] == "NORMAL"
            assert reading["status"] == "NORMAL"
        if scenario == "HUMIDITY_EXCURSION" and 3 <= step < 7:
            assert reading["humidity_status"] == "CRITICAL"


@pytest.mark.parametrize("produce", ["SPINACH", "CABBAGE", "CARROT", "CAULIFLOWER"])
def test_high_humidity_crops_use_downward_humidity_excursion(produce):
    profile = PRODUCE_HANDLING_PROFILES[produce]
    reading = generate_stateless_reading("high-rh", produce, "HUMIDITY_EXCURSION", 4, sim_algo_version=2)
    assert reading["humidity"] < profile["min_humidity_pct"]
    assert reading["humidity_status"] == "CRITICAL"
    assert reading["status"] == "CRITICAL"


def test_independent_metric_hysteresis_and_warning_escalation():
    from app.services.sensor_simulator import classify_reading_detailed

    # Humidity is CRITICAL while temperature drops back just within hysteresis (cannot hide temp hysteresis or vice versa)
    prev = {
        "temperature": 15.5,
        "humidity": 88.0,
        "configured_temp_min": 7.0,
        "configured_temp_max": 13.0,
        "configured_humidity_min": 85.0,
        "configured_humidity_max": 95.0,
        "temperature_status": "CRITICAL",
        "humidity_status": "NORMAL",
        "status": "CRITICAL",
    }
    curr = {
        "temperature": 12.9,  # within 0.2C hysteresis of 13.0 max -> WARNING for temp
        "humidity": 88.0,     # NORMAL for humidity
        "configured_temp_min": 7.0,
        "configured_temp_max": 13.0,
        "configured_humidity_min": 85.0,
        "configured_humidity_max": 95.0,
    }
    res = classify_reading_detailed(curr, prev)
    assert res["temperature_status"] == "WARNING"
    assert res["humidity_status"] == "NORMAL"
    assert res["status"] == "WARNING"


@pytest.mark.asyncio
async def test_multi_session_alert_provenance_and_sequence_scoping(monkeypatch):
    from app.api.v1.endpoints import sensors

    ship_oid = ObjectId()
    user_id = str(ObjectId())
    alert_oid = ObjectId()
    inserted_readings = []
    session_links = {}
    alerts_store = {}
    recorded_sorts = []

    async def _fake_txn(cb):
        return await cb(None)

    monkeypatch.setattr("app.api.v1.endpoints.sensors.run_in_txn", _fake_txn)
    monkeypatch.setattr("app.api.v1.endpoints.sensors.assert_carrier_operational", AsyncMock())
    monkeypatch.setattr("app.api.v1.endpoints.sensors.assert_can_view_shipment", AsyncMock())
    monkeypatch.setattr("app.api.v1.endpoints.sensors.append_ledger_block", AsyncMock())

    shipment_doc = {"_id": ship_oid, "shipment_id": "SHIP-SIM-01", "status": "IN_TRANSIT", "batch_ids": []}
    run_doc = {
        "_id": ObjectId(),
        "simulation_id": "SIM-2",
        "shipment_id": str(ship_oid),
        "state": "RUNNING",
        "auto_play": False,
        "sequence": 4,
        "interval_seconds": 60,
        "scenario": "TEMP_EXCURSION",
        "seed": "seed-2",
        "sim_algo_version": 2,
    }

    class _MockCursor:
        def sort(self, sort_spec, *_args):
            recorded_sorts.append(sort_spec)
            return self
        def skip(self, _n):
            return self
        def limit(self, _n):
            return self
        async def to_list(self, _n):
            return []

    async def _upsert_link(filt, update, upsert=False, session=None):
        key = (filt["alert_id"], filt["simulation_id"])
        is_new = key not in session_links
        doc = session_links.setdefault(key, dict(update.get("$setOnInsert", {})))
        doc.update(update.get("$set", {}))
        return SimpleNamespace(upserted_id=ObjectId() if is_new else None)

    mock_db = MagicMock()
    mock_db.shipments.find_one = AsyncMock(return_value=shipment_doc)
    mock_db.shipments.update_one = AsyncMock(return_value=SimpleNamespace(matched_count=1))
    mock_db.simulation_sessions.find_one = AsyncMock(return_value=run_doc)
    mock_db.simulation_sessions.update_one = AsyncMock(return_value=SimpleNamespace(matched_count=1))
    mock_db.sensor_readings.find = MagicMock(return_value=_MockCursor())
    mock_db.sensor_readings.insert_one = AsyncMock(side_effect=lambda d, **_kw: inserted_readings.append(d))
    # Simulate an existing ACTIVE alert created by SIM-1
    alerts_store["ALERT-EXIST"] = {
        "_id": alert_oid,
        "alert_id": "ALERT-EXIST",
        "shipment_id": str(ship_oid),
        "simulation_id": "SIM-1",
        "last_simulation_id": "SIM-1",
        "session_count": 1,
        "alert_type": "TEMPERATURE",
        "severity": "WARNING",
        "status": "ACTIVE",
        "peak_excursion": 0.5,
    }
    mock_db.sensor_alerts.find_one = AsyncMock(side_effect=lambda q, **_kw: alerts_store["ALERT-EXIST"] if q.get("alert_type") == "TEMPERATURE" else None)
    mock_db.sensor_alerts.update_one = AsyncMock(side_effect=lambda f, u, **_kw: alerts_store["ALERT-EXIST"].update(u.get("$set", {})))
    mock_db.sensor_alerts.insert_one = AsyncMock(return_value=SimpleNamespace(inserted_id=ObjectId()))
    mock_db.sensor_alert_sessions.update_one = AsyncMock(side_effect=_upsert_link)

    await sensors._generate_reading(
        str(ship_oid),
        sensors.ReadingRequest(session_id="SIM-2"),
        {"sub": user_id, "role": UserRole.DRIVER},
        mock_db,
    )
    assert [("sequence", -1), ("timestamp", -1)] in recorded_sorts
    assert ("ALERT-EXIST", "SIM-2") in session_links
    assert alerts_store["ALERT-EXIST"]["last_simulation_id"] == "SIM-2"

