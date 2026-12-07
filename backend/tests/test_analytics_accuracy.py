"""Analytics accuracy regression suite covering BUG-18 through BUG-23."""

from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock

import pytest
from bson import ObjectId

from app.api.v1.endpoints.analytics import (
    get_cold_chain_analytics,
    get_dashboard_metrics,
    get_freight_analytics,
    get_quality_analytics,
    get_workspace_metrics,
)
from app.core.constants import SensorStatus, ShipmentStatus, UserRole
from app.services.analytics_service import AnalyticsService


class _FakeCursor:
    def __init__(self, rows):
        self._rows = list(rows)

    async def to_list(self, _limit=None):
        return list(self._rows)


class TestAnalyticsAccuracyAndContracts:
    """Verify BUG-18..BUG-23 financial, reading-status, empty-rate, and scope accuracy."""

    @pytest.mark.asyncio
    async def test_cold_chain_reading_distribution_and_compliance_70_20_10(self):
        # 70 normal, 20 warning, 10 critical + 0 unknown -> 70.0%
        counts = {
            SensorStatus.NORMAL: 70,
            SensorStatus.WARNING: 20,
            SensorStatus.CRITICAL: 10,
        }

        async def _count(query):
            if "status" in query and "alert_type" not in query:
                st = query["status"]
                if st in counts:
                    return counts[st]
                return 0
            return 100

        mock_db = MagicMock()
        mock_db.shipments.find = MagicMock(return_value=_FakeCursor([{"_id": ObjectId(), "shipment_id": "S-1"}]))
        mock_db.sensor_readings.count_documents = AsyncMock(side_effect=_count)
        mock_db.sensor_alerts.count_documents = AsyncMock(return_value=0)

        res = await get_cold_chain_analytics(current_user={"sub": str(ObjectId()), "role": UserRole.ADMIN}, db=mock_db)
        assert res["total_readings"] == 100
        assert res["normal_readings"] == 70
        assert res["warning_readings"] == 20
        assert res["critical_readings"] == 10
        assert res["unknown_readings"] == 0
        assert res["compliance_percentage"] == 70.0

    @pytest.mark.asyncio
    async def test_empty_dataset_returns_none_for_undefined_rates_and_zero_for_counts(self):
        mock_db = MagicMock()
        mock_db.shipments.count_documents = AsyncMock(return_value=0)
        mock_db.shipments.aggregate = MagicMock(return_value=_FakeCursor([]))
        mock_db.shipments.find = MagicMock(return_value=_FakeCursor([]))
        mock_db.delivery_reports.aggregate = MagicMock(return_value=_FakeCursor([]))
        mock_db.freight_quotations.aggregate = MagicMock(return_value=_FakeCursor([]))
        mock_db.sensor_readings.count_documents = AsyncMock(return_value=0)
        mock_db.sensor_readings.aggregate = MagicMock(return_value=_FakeCursor([]))
        mock_db.sensor_alerts.count_documents = AsyncMock(return_value=0)
        mock_db.sensor_alerts.find = MagicMock(return_value=_FakeCursor([]))
        mock_db.sensor_alerts.aggregate = MagicMock(return_value=_FakeCursor([]))
        mock_db.simulation_sessions.aggregate = MagicMock(return_value=_FakeCursor([]))

        dash = await get_dashboard_metrics(current_user={"sub": str(ObjectId()), "role": UserRole.ADMIN}, db=mock_db)
        assert dash.total_shipments == 0
        assert dash.average_transit_hours is None
        assert dash.on_time_delivery_percentage is None

        qual = await get_quality_analytics(current_user={"sub": str(ObjectId()), "role": UserRole.ADMIN}, db=mock_db)
        assert qual["damage_rate_percentage"] is None
        assert qual["rejection_rate_percentage"] is None
        assert qual["cold_chain_compliance_percentage"] is None
        assert qual["delivered_quantity_kg"] == 0.0

        freight = await get_freight_analytics(current_user={"sub": str(ObjectId()), "role": UserRole.ADMIN}, db=mock_db)
        assert freight["completed_freight_cost_per_kg"] is None
        assert freight["average_freight_cost_paise"] is None
        assert freight["total_quoted_paise"] == 0

    @pytest.mark.asyncio
    async def test_freight_financials_cost_per_kg_cancelled_exclusion_and_lookup_routes(self):
        # Completed shipment: Rs 10,000 (1,000,000 paise) over 500 kg delivered => Rs 20.00 / kg
        # Active commitment: Rs 5,000 (500,000 paise)
        # Cancelled commitment: Rs 3,000 (300,000 paise) -> excluded from accepted total!
        q_done = ObjectId()
        q_act = ObjectId()
        q_canc = ObjectId()
        s_done = {"_id": ObjectId(), "shipment_id": "S-D", "status": ShipmentStatus.DELIVERED, "accepted_quotation_id": str(q_done)}
        s_act = {"_id": ObjectId(), "shipment_id": "S-A", "status": ShipmentStatus.IN_TRANSIT, "accepted_quotation_id": str(q_act)}
        s_canc = {"_id": ObjectId(), "shipment_id": "S-C", "status": ShipmentStatus.CANCELLED, "accepted_quotation_id": str(q_canc)}

        mock_db = MagicMock()
        mock_db.shipments.find = MagicMock(side_effect=[
            _FakeCursor([s_done]),   # completed_shipments
            _FakeCursor([s_canc]),   # cancelled_shipments
        ])

        fq_aggs = [
            _FakeCursor([{"total_quoted": 2_000_000, "count": 4}]),   # total_quoted
            _FakeCursor([{"total_accepted": 1_800_000, "count": 3}]), # raw accepted (done 10k + active 5k + cancelled 3k)
            _FakeCursor([{"total": 1_000_000}]),                      # completed_charges
            _FakeCursor([{"total": 300_000}]),                        # cancelled_commitments
            _FakeCursor([{"_id": "T-1", "total_cost": 1_500_000, "count": 2}]),  # transporter_res
        ]
        mock_db.freight_quotations.aggregate = MagicMock(side_effect=fq_aggs)
        mock_db.shipments.aggregate = MagicMock(return_value=_FakeCursor([
            {"_id": {"origin": "Nashik", "dest": "Pune"}, "count": 2, "total_weight": 500.0},
        ]))
        mock_db.delivery_reports.aggregate = MagicMock(return_value=_FakeCursor([{"total": 500.0}]))
        mock_db.transporters.find = MagicMock(return_value=_FakeCursor([]))

        res = await get_freight_analytics(current_user={"sub": str(ObjectId()), "role": UserRole.ADMIN}, db=mock_db)
        assert res["completed_freight_charges_paise"] == 1_000_000
        assert res["settled_freight_expenditure_paise"] == 1_000_000
        assert res["active_freight_commitments_paise"] == 500_000
        assert res["cancelled_freight_commitments_paise"] == 300_000
        assert res["total_accepted_freight_charges_paise"] == 1_500_000
        assert res["completed_freight_cost_per_kg"] == 20.0
        assert res["freight_cost_per_kg"] == 20.0
        assert res["route_wise_cost"][0]["route"] == "Nashik → Pune"

        # Verify shipments pipeline uses $lookup fallback from freight_bookings and excludes CANCELLED
        ship_pipeline = mock_db.shipments.aggregate.call_args[0][0]
        assert any("$lookup" in stage and stage["$lookup"]["from"] == "freight_bookings" for stage in ship_pipeline)
        assert ship_pipeline[0]["$match"]["status"] == {"$ne": ShipmentStatus.CANCELLED}

    @pytest.mark.asyncio
    async def test_workspace_metrics_exclude_expired_inventory_and_preserve_unit_precision(self):
        mgr_id = str(ObjectId())
        wh_id = str(ObjectId())
        today_str = datetime.now(timezone.utc).date().isoformat()
        past_str = (datetime.now(timezone.utc).date() - timedelta(days=5)).isoformat()

        mock_db = MagicMock()
        mock_db.warehouses.find = MagicMock(return_value=_FakeCursor([{"_id": ObjectId(wh_id)}]))
        mock_db.inventory_items.count_documents = AsyncMock(return_value=2)
        mock_db.inventory_items.find = MagicMock(return_value=_FakeCursor([]))
        mock_db.inventory_items.aggregate = MagicMock(return_value=_FakeCursor([{"_id": None, "available": 250.0}]))
        mock_db.warehouse_receipts.count_documents = AsyncMock(return_value=2)
        mock_db.produce_batches.count_documents = AsyncMock(return_value=1)
        mock_db.shipments.find = MagicMock(return_value=_FakeCursor([]))
        mock_db.shipments.count_documents = AsyncMock(return_value=1)
        mock_db.sensor_alerts.count_documents = AsyncMock(return_value=0)

        out = await get_workspace_metrics(current_user={"sub": mgr_id, "role": UserRole.WAREHOUSE_MANAGER}, db=mock_db)
        metrics_by_key = {m.key: m for m in out.metrics}
        assert metrics_by_key["available_stock"].value == 250.0
        agg_pipeline = mock_db.inventory_items.aggregate.call_args[0][0]
        match_stage = agg_pipeline[0]["$match"]
        assert "EXPIRED" in match_stage["status"]["$nin"]
        assert "$or" in match_stage
        assert today_str and past_str

    @pytest.mark.asyncio
    async def test_analytics_service_dashboard_query_includes_completed_late_shipments(self, monkeypatch):
        captured_queries = []

        async def _count(query):
            captured_queries.append(query)
            return 1 if "$and" in query else 2

        mock_db = MagicMock()
        mock_db.shipments.count_documents = AsyncMock(side_effect=_count)
        mock_db.shipments.aggregate = MagicMock(return_value=_FakeCursor([]))
        monkeypatch.setattr("app.services.analytics_service.get_database", lambda: mock_db)

        dash = await AnalyticsService.get_dashboard_metrics({})
        assert dash["delayed_shipments"] == 1
        delayed_q = [q for q in captured_queries if "$and" in q][0]
        or_clauses = delayed_q["$and"][1]["$or"]
        assert len(or_clauses) == 2  # in-progress overdue + completed actual > expected
