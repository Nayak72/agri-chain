"""Workflow stabilization regression tests covering BUG-01 through BUG-07."""

from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from bson import ObjectId
from pydantic import ValidationError as PydanticValidationError

from app.api.v1.endpoints.batches import BatchCreate
from app.api.v1.endpoints.delivery import ConfirmDeliveryRequest
from app.api.v1.endpoints.freight_bookings import FreightBookingCreate
from app.api.v1.endpoints.inventory import WarehouseReceiptCreate, create_warehouse_receipt
from app.api.v1.endpoints.purchase_orders import PurchaseOrderCreate, create_purchase_order
from app.api.v1.endpoints.shipments import ShipmentLoad, ShipmentPartialReturn
from app.api.v1.endpoints.warehouses import WarehouseCreate, WarehouseUpdate, update_warehouse
from app.core.constants import InspectionResult, QualityGrade, UserRole
from app.core.exceptions import ConflictError, ForbiddenError, ValidationError
from app.schemas.validators import (
    ist_today,
    parse_whole_gram_kg,
    validate_date_not_past_ist,
    validate_patch_payload,
)
from app.services.warehouse_capacity import check_capacity, evaluate_shared_cold_zone
from app.utils.serialization import serialize_doc, to_response


class TestWholeGramPrecisionParity:
    """BUG-01: Whole-gram weight validation is consistent across every entry point."""

    def test_valid_whole_gram_accepted_everywhere(self):
        b = BatchCreate(
            farm_id=str(ObjectId()),
            produce_type="TOMATO",
            initial_quantity_kg=100.123,
            quality_grade=QualityGrade.GRADE_A,
            packaging_type="CRATE",
            harvest_location="Nashik Plot 1",
            estimated_shelf_life_days=14,
        )
        r = WarehouseReceiptCreate(
            warehouse_id=str(ObjectId()),
            batch_id=str(ObjectId()),
            received_weight_kg=100.123,
            accepted_weight_kg=100.123,
            damaged_weight_kg=0,
            rejected_weight_kg=0,
            inspection_result=InspectionResult.PASSED,
            packaging_condition="GOOD",
            storage_location="Bay-A1",
            cold_storage=True,
        )
        po = PurchaseOrderCreate(
            produce_type="TOMATO",
            batch_id=str(ObjectId()),
            requested_quantity_kg=100.123,
            unit_price_paise=2500,
            preferred_delivery_date=ist_today() + timedelta(days=2),
        )
        load = ShipmentLoad(actual_weight_kg=100.123, actual_package_count=5)
        ret = ShipmentPartialReturn(
            usable_quantity_kg=80.123,
            damaged_quantity_kg=10.0,
            rejected_quantity_kg=10.0,
            condition="Partial inspection ok",
            received_by="Operator A",
            inspected_usable=True,
        )
        pod = ConfirmDeliveryRequest(delivered_quantity_kg=100.123, received_by="Buyer A")
        wh = WarehouseCreate(
            name="Precision Hub",
            city="Nashik",
            state="Maharashtra",
            capacity_kg=5000.123,
            cold_storage_capacity_kg=2500.123,
            has_refrigeration=True,
            temperature_range_min=5.0,
            temperature_range_max=10.0,
        )
        assert b.initial_quantity_kg == r.received_weight_kg == po.requested_quantity_kg == load.actual_weight_kg == pod.delivered_quantity_kg
        assert ret.usable_quantity_kg == 80.123
        assert wh.capacity_kg == 5000.123

    @pytest.mark.parametrize("bad_val", [100.1234, 0.0004, True, float("nan"), float("inf")])
    def test_subgram_and_invalid_values_rejected_on_batch_create(self, bad_val):
        with pytest.raises((PydanticValidationError, ValidationError, ValueError)):
            BatchCreate(
                farm_id=str(ObjectId()),
                produce_type="TOMATO",
                initial_quantity_kg=bad_val,
                quality_grade=QualityGrade.GRADE_A,
                packaging_type="CRATE",
                harvest_location="Nashik Plot 1",
                estimated_shelf_life_days=14,
            )

    def test_rejects_boolean_and_scientific_precision_loss(self):
        with pytest.raises(ValueError):
            parse_whole_gram_kg(True)
        with pytest.raises(ValueError):
            parse_whole_gram_kg(1.9999)
        assert parse_whole_gram_kg("10.500") == 10.5


class TestSharedColdZoneCompatibility:
    """BUG-02: Hardware Capability + Single Shared Cold Zone intersection rules."""

    def test_shared_zone_overlap_without_arbitrary_one_degree_span(self):
        # Example from review decision: Warehouse 5-10C + Tomato 7-13C -> overlap 7-10C (compatible)
        wh = {"has_refrigeration": True, "temperature_range_min": 5.0, "temperature_range_max": 10.0}
        ok, eff_range, reason = evaluate_shared_cold_zone(wh, [], incoming_produce_type="TOMATO")
        assert ok is True
        assert eff_range == (7.0, 10.0)
        assert reason is None

        # Narrow 0.1C overlap point [7.0, 7.0] must be accepted
        wh_exact = {"has_refrigeration": True, "temperature_range_min": 5.0, "temperature_range_max": 7.0}
        ok_exact, eff_exact, _ = evaluate_shared_cold_zone(wh_exact, [], incoming_produce_type="TOMATO")
        assert ok_exact is True
        assert eff_exact == (7.0, 7.0)

        # Sub-0.1C infeasible interval without a tenth-precision setpoint must fail
        wh_bad_grid = {"has_refrigeration": True, "temperature_range_min": 1.01, "temperature_range_max": 1.04}
        ok_grid, _, grid_reason = evaluate_shared_cold_zone(wh_bad_grid, [])
        assert ok_grid is False
        assert "0.1" in grid_reason

    def test_rejects_incompatible_warehouse_and_multi_commodity_conflict(self):
        # 2-6C warehouse cannot chill Tomato (7-13C)
        wh_cold = {"has_refrigeration": True, "temperature_range_min": 2.0, "temperature_range_max": 6.0}
        ok, _, reason = evaluate_shared_cold_zone(wh_cold, [], incoming_produce_type="TOMATO")
        assert ok is False
        assert "incompatible" in reason.lower()

        # Warehouse 0-15C already holding Apple (-1-1C) cannot store Banana (13-15C) in same zone
        wh_wide = {"has_refrigeration": True, "temperature_range_min": -1.0, "temperature_range_max": 15.0}
        ok_mix, _, reason_mix = evaluate_shared_cold_zone(wh_wide, ["APPLE"], incoming_produce_type="BANANA")
        assert ok_mix is False
        assert "APPLE" in reason_mix and "BANANA" in reason_mix

    @pytest.mark.asyncio
    async def test_warehouse_update_rejects_temp_change_incompatible_with_occupied_cold_stock(self, monkeypatch):
        wh_oid = ObjectId()
        mgr_id = str(ObjectId())
        current_wh = {
            "_id": wh_oid,
            "name": "Cold Hub",
            "manager_id": mgr_id,
            "city": "Nashik",
            "state": "Maharashtra",
            "capacity_kg": 10000.0,
            "cold_storage_capacity_kg": 5000.0,
            "has_refrigeration": True,
            "temperature_range_min": 5.0,
            "temperature_range_max": 12.0,
            "is_active": True,
        }

        async def _fake_txn(cb):
            return await cb(None)

        monkeypatch.setattr("app.api.v1.endpoints.warehouses.run_in_txn", _fake_txn)
        monkeypatch.setattr(
            "app.api.v1.endpoints.warehouses.occupied_inventory_breakdown",
            AsyncMock(return_value={
                "occupied_g": 1000_000,
                "occupied_kg": 1000.0,
                "occupied_cold_g": 1000_000,
                "occupied_cold_kg": 1000.0,
                "occupied_cold_produce_types": ["TOMATO"],
            }),
        )

        mock_db = MagicMock()
        mock_db.warehouses.find_one = AsyncMock(return_value=current_wh)
        monkeypatch.setattr("app.api.v1.endpoints.warehouses.lock_warehouse", AsyncMock(return_value=current_wh))

        payload = WarehouseUpdate(temperature_range_min=0.0, temperature_range_max=5.0)
        with pytest.raises(ConflictError, match="TOMATO"):
            await update_warehouse(
                warehouse_id=str(wh_oid),
                warehouse_data=payload,
                current_user={"sub": mgr_id, "role": UserRole.WAREHOUSE_MANAGER},
                db=mock_db,
            )


class TestReceiptConcurrencyActiveLocksAndExpiry:
    """BUG-03 & BUG-04: Unconditional locking/revalidation inside receipt transaction + expiry rules."""

    @pytest.mark.asyncio
    async def test_zero_accepted_receipt_still_locks_and_rejects_inactive_warehouse(self, monkeypatch):
        wh_oid = ObjectId()
        batch_oid = ObjectId()
        mgr_id = str(ObjectId())
        inactive_wh = {
            "_id": wh_oid,
            "name": "Decommissioned WH",
            "manager_id": mgr_id,
            "capacity_kg": 5000.0,
            "cold_storage_capacity_kg": 0.0,
            "has_refrigeration": False,
            "is_active": False,
        }
        batch_doc = {
            "_id": batch_oid,
            "batch_id": "BATCH-1",
            "farmer_id": str(ObjectId()),
            "produce_type": "TOMATO",
            "initial_quantity_kg": 100.0,
            "status": "CREATED",
            "requires_cold_storage": False,
            "estimated_shelf_life_end": (ist_today() + timedelta(days=5)).isoformat(),
        }

        async def _fake_txn(cb):
            return await cb(None)

        monkeypatch.setattr("app.api.v1.endpoints.inventory.run_in_txn", _fake_txn)
        monkeypatch.setattr("app.services.warehouse_capacity.occupied_inventory_breakdown", AsyncMock(return_value={
            "occupied_g": 0, "occupied_kg": 0.0, "occupied_cold_g": 0, "occupied_cold_kg": 0.0,
            "occupied_cold_produce_types": [], "active_reserved_g": 0, "expired_available_g": 0, "non_sellable_g": 0,
        }))

        mock_db = MagicMock()
        mock_db.warehouses.find_one = AsyncMock(return_value=inactive_wh)
        mock_db.warehouses.update_one = AsyncMock(return_value=SimpleNamespace(matched_count=1))
        mock_db.produce_batches.find_one = AsyncMock(return_value=batch_doc)
        monkeypatch.setattr("app.core.access.ObjectId.is_valid", lambda _x: True)
        mock_db.users.find_one = AsyncMock(return_value={"_id": ObjectId(mgr_id), "role": UserRole.WAREHOUSE_MANAGER, "is_active": True, "is_approved": True})

        receipt = WarehouseReceiptCreate(
            warehouse_id=str(wh_oid),
            batch_id=str(batch_oid),
            received_weight_kg=100.0,
            accepted_weight_kg=0.0,
            damaged_weight_kg=0.0,
            rejected_weight_kg=100.0,
            inspection_result=InspectionResult.FAILED,
            packaging_condition="SPOILED",
            storage_location="Quarantine",
            cold_storage=False,
        )
        with pytest.raises(ConflictError, match="inactive"):
            await create_warehouse_receipt(
                warehouse_id=str(wh_oid),
                receipt_data=receipt,
                current_user={"sub": mgr_id, "role": UserRole.WAREHOUSE_MANAGER},
                db=mock_db,
            )

    @pytest.mark.asyncio
    async def test_concurrent_manager_reassignment_detected_inside_transaction(self, monkeypatch):
        wh_oid = ObjectId()
        mgr_a = str(ObjectId())
        mgr_b = str(ObjectId())
        reassigned_wh = {
            "_id": wh_oid,
            "manager_id": mgr_b,
            "capacity_kg": 5000.0,
            "cold_storage_capacity_kg": 0.0,
            "has_refrigeration": False,
            "is_active": True,
        }
        mock_db = MagicMock()
        mock_db.warehouses.update_one = AsyncMock(return_value=SimpleNamespace(matched_count=1))
        mock_db.warehouses.find_one = AsyncMock(return_value=reassigned_wh)
        with pytest.raises(ForbiddenError):
            await check_capacity(
                mock_db,
                str(wh_oid),
                10.0,
                False,
                session=None,
                current_user={"sub": mgr_a, "role": UserRole.WAREHOUSE_MANAGER},
            )

    @pytest.mark.asyncio
    async def test_expired_batch_cannot_accept_positive_weight_on_receipt(self):
        wh_oid = ObjectId()
        batch_oid = ObjectId()
        mgr_id = str(ObjectId())
        wh_doc = {"_id": wh_oid, "manager_id": mgr_id, "is_active": True}
        expired_batch = {
            "_id": batch_oid,
            "farmer_id": str(ObjectId()),
            "produce_type": "TOMATO",
            "initial_quantity_kg": 100.0,
            "status": "CREATED",
            "estimated_shelf_life_end": (ist_today() - timedelta(days=1)).isoformat(),
        }
        mock_db = MagicMock()
        mock_db.warehouses.find_one = AsyncMock(return_value=wh_doc)
        mock_db.produce_batches.find_one = AsyncMock(return_value=expired_batch)

        receipt = WarehouseReceiptCreate(
            warehouse_id=str(wh_oid),
            batch_id=str(batch_oid),
            received_weight_kg=100.0,
            accepted_weight_kg=100.0,
            damaged_weight_kg=0.0,
            rejected_weight_kg=0.0,
            inspection_result=InspectionResult.PASSED,
            packaging_condition="GOOD",
            storage_location="Bay-1",
            cold_storage=False,
        )
        with pytest.raises(ValidationError, match="Expired produce"):
            await create_warehouse_receipt(
                warehouse_id=str(wh_oid),
                receipt_data=receipt,
                current_user={"sub": mgr_id, "role": UserRole.WAREHOUSE_MANAGER},
                db=mock_db,
            )


class TestStrictPatchAndShelfLifeDates:
    """BUG-06 & BUG-07: Strict PATCH null/blank rules + Asia/Kolkata date/shelf-life enforcement."""

    def test_patch_payload_rejects_null_on_required_and_normalizes_blank_optional(self):
        with pytest.raises(ValidationError, match="name cannot be null"):
            validate_patch_payload({"name": None}, required_fields={"name"}, nullable_fields={"description"})

        with pytest.raises(ValidationError, match="non-whitespace"):
            validate_patch_payload(
                {"name": "   "},
                required_fields={"name"},
                nullable_fields={"description"},
                string_fields={"name": (2, 100), "description": (0, 500)},
            )

        cleaned = validate_patch_payload(
            {"name": "  Fresh Farm  ", "description": "   "},
            required_fields={"name"},
            nullable_fields={"description"},
            string_fields={"name": (2, 100), "description": (0, 500)},
        )
        assert cleaned == {"name": "Fresh Farm", "description": None}

    def test_past_date_rejected_using_ist_calendar(self):
        yesterday = ist_today() - timedelta(days=1)
        with pytest.raises(ValidationError, match="IST"):
            validate_date_not_past_ist(yesterday, "Preferred delivery date")
        assert validate_date_not_past_ist(ist_today(), "Preferred delivery date") == ist_today()

    @pytest.mark.asyncio
    async def test_purchase_order_rejects_delivery_after_shelf_life_end(self):
        batch_oid = ObjectId()
        seller_oid = ObjectId()
        buyer_oid = ObjectId()
        shelf_end = ist_today() + timedelta(days=3)
        mock_db = MagicMock()
        mock_db.produce_batches.find_one = AsyncMock(return_value={
            "_id": batch_oid,
            "batch_id": "TOM-10",
            "farmer_id": str(seller_oid),
            "produce_type": "TOMATO",
            "status": "AT_WAREHOUSE",
            "estimated_shelf_life_end": shelf_end.isoformat(),
        })
        mock_db.users.find_one = AsyncMock(return_value={
            "_id": seller_oid,
            "role": UserRole.FARMER,
            "is_active": True,
            "is_approved": True,
        })
        order_req = PurchaseOrderCreate(
            produce_type="TOMATO",
            batch_id=str(batch_oid),
            requested_quantity_kg=50.0,
            unit_price_paise=2000,
            preferred_delivery_date=shelf_end + timedelta(days=1),
        )
        with pytest.raises(ValidationError, match="shelf-life end"):
            await create_purchase_order(
                order_data=order_req,
                current_user={"sub": str(buyer_oid), "role": UserRole.BUYER},
                db=mock_db,
            )

    def test_serialization_converts_nested_objectids_inside_lists(self):
        oid1, oid2 = ObjectId(), ObjectId()
        doc = serialize_doc({"_id": oid1, "batch_ids": [oid2, {"nested_id": oid1}]})
        assert doc["_id"] == str(oid1)
        assert doc["batch_ids"][0] == str(oid2)
        assert doc["batch_ids"][1]["nested_id"] == str(oid1)
