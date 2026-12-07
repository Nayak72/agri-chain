from datetime import datetime, timezone
from bson import ObjectId
from app.core.constants import AlertStatus, SensorStatus, ShipmentStatus
from app.db.mongodb import get_database


class AnalyticsService:
    @staticmethod
    async def get_dashboard_metrics(filters: dict = None):
        db = get_database()
        query = filters or {}
        active_states = [
            ShipmentStatus.DRIVER_ASSIGNED,
            ShipmentStatus.LOADED,
            ShipmentStatus.DISPATCHED,
            ShipmentStatus.IN_TRANSIT,
            ShipmentStatus.ARRIVED_AT_DESTINATION,
            ShipmentStatus.OUT_FOR_DELIVERY,
        ]
        completed_states = [
            ShipmentStatus.DELIVERED,
            ShipmentStatus.PARTIALLY_DELIVERED,
            ShipmentStatus.DELIVERY_REJECTED,
        ]
        now = datetime.now(timezone.utc)
        total = await db.shipments.count_documents(query)
        active = await db.shipments.count_documents({**query, "status": {"$in": active_states}})
        completed = await db.shipments.count_documents({**query, "status": {"$in": completed_states}})
        delayed = await db.shipments.count_documents({
            "$and": [
                query,
                {
                    "$or": [
                        {
                            "status": {"$in": active_states},
                            "actual_arrival_time": None,
                            "expected_arrival_time": {"$type": "date", "$lt": now},
                        },
                        {
                            "$expr": {
                                "$and": [
                                    {"$eq": [{"$type": "$actual_arrival_time"}, "date"]},
                                    {"$eq": [{"$type": "$expected_arrival_time"}, "date"]},
                                    {"$gt": ["$actual_arrival_time", "$expected_arrival_time"]},
                                ]
                            }
                        },
                    ]
                },
            ]
        })
        cancelled = await db.shipments.count_documents({**query, "status": ShipmentStatus.CANCELLED})

        transit_result = await db.shipments.aggregate([
            {"$match": {**query, "actual_dispatch_time": {"$type": "date"}, "actual_arrival_time": {"$type": "date"}}},
            {"$group": {"_id": None, "avg_transit": {"$avg": {"$divide": [
                {"$subtract": ["$actual_arrival_time", "$actual_dispatch_time"]}, 3600000]}}}},
        ]).to_list(1)
        avg_transit = transit_result[0].get("avg_transit") if transit_result else None

        ontime_result = await db.shipments.aggregate([
            {"$match": {**query, "status": {"$in": [ShipmentStatus.DELIVERED, ShipmentStatus.PARTIALLY_DELIVERED]},
                        "actual_arrival_time": {"$type": "date"}, "expected_arrival_time": {"$type": "date"}}},
            {"$group": {
                "_id": None,
                "on_time": {"$sum": {"$cond": [{"$lte": ["$actual_arrival_time", "$expected_arrival_time"]}, 1, 0]}},
                "total": {"$sum": 1},
            }},
        ]).to_list(1)
        on_time_pct = (ontime_result[0]["on_time"] / ontime_result[0]["total"] * 100) if (ontime_result and ontime_result[0].get("total", 0) > 0) else None

        return {
            "total_shipments": total,
            "active_shipments": active,
            "completed_shipments": completed,
            "delayed_shipments": delayed,
            "cancelled_shipments": cancelled,
            "average_transit_hours": round(avg_transit, 2) if avg_transit is not None else None,
            "on_time_delivery_percentage": round(on_time_pct, 2) if on_time_pct is not None else None,
        }

    @staticmethod
    async def get_shipment_analytics(filters: dict = None):
        db = get_database()
        query = filters or {}
        status_dist = await db.shipments.aggregate([
            {"$match": query},
            {"$group": {"_id": "$status", "count": {"$sum": 1}}},
            {"$sort": {"count": -1}},
        ]).to_list(None)
        monthly_volume = await db.shipments.aggregate([
            {"$match": query},
            {"$group": {"_id": {"$dateToString": {"format": "%Y-%m", "date": "$created_at"}}, "count": {"$sum": 1}}},
            {"$sort": {"_id": 1}},
        ]).to_list(None)
        return {
            "status_distribution": status_dist,
            "monthly_volume": monthly_volume,
            "total": sum(s["count"] for s in status_dist),
        }

    @staticmethod
    async def get_freight_analytics(filters: dict = None):
        db = get_database()
        query = filters or {}
        cost_result = await db.freight_quotations.aggregate([
            {"$match": query},
            {"$group": {"_id": None, "total": {"$sum": "$total_freight_charge_paise"}, "count": {"$sum": 1}}},
        ]).to_list(1)
        total_quoted = int(cost_result[0]["total"] or 0) if cost_result else 0
        quote_count = int(cost_result[0]["count"] or 0) if cost_result else 0
        avg_quote = int(round(total_quoted / quote_count)) if quote_count > 0 else None

        accepted_result = await db.freight_quotations.aggregate([
            {"$match": {**query, "status": "ACCEPTED"}},
            {"$group": {"_id": None, "total": {"$sum": "$total_freight_charge_paise"}, "count": {"$sum": 1}}},
        ]).to_list(1)
        total_accepted = int(accepted_result[0]["total"] or 0) if accepted_result else 0
        accepted_count = int(accepted_result[0]["count"] or 0) if accepted_result else 0
        avg_freight = int(round(total_accepted / accepted_count)) if accepted_count > 0 else None

        completed_shipments = await db.shipments.find(
            {"status": {"$in": [ShipmentStatus.DELIVERED, ShipmentStatus.PARTIALLY_DELIVERED]}},
            {"accepted_quotation_id": 1},
        ).to_list(None)
        completed_quote_ids = [ObjectId(s["accepted_quotation_id"]) for s in completed_shipments if ObjectId.is_valid(str(s.get("accepted_quotation_id", "")))]
        completed_res = await db.freight_quotations.aggregate([
            {"$match": {**query, "_id": {"$in": completed_quote_ids}, "status": "ACCEPTED"}},
            {"$group": {"_id": None, "total": {"$sum": "$total_freight_charge_paise"}}},
        ]).to_list(1) if completed_quote_ids else []
        completed_charges = int(completed_res[0]["total"] or 0) if completed_res else 0

        weight_res = await db.delivery_reports.aggregate([
            {"$group": {"_id": None, "total": {"$sum": "$delivered_quantity_kg"}}},
        ]).to_list(1)
        total_kg = float(weight_res[0]["total"] or 0.0) if weight_res else 0.0
        cost_per_kg = round((completed_charges / 100.0) / total_kg, 2) if total_kg > 0 else None

        return {
            "total_quoted_paise": total_quoted,
            "total_accepted_freight_charges_paise": total_accepted,
            "completed_freight_charges_paise": completed_charges,
            "active_freight_commitments_paise": max(0, total_accepted - completed_charges),
            "completed_freight_cost_per_kg": cost_per_kg,
            "total_freight_expenditure_paise": total_accepted,
            "average_freight_cost_paise": avg_freight,
            "freight_cost_per_kg": cost_per_kg,
            "average_quotation_value_paise": avg_quote,
            "transporter_wise_cost": [],
            "route_wise_cost": [],
        }

    @staticmethod
    async def get_fleet_analytics(filters: dict = None):
        db = get_database()
        query = filters or {}
        total_vehicles = await db.vehicles.count_documents(query)
        available = await db.vehicles.count_documents({**query, "status": "AVAILABLE"})
        assigned = await db.vehicles.count_documents({**query, "status": "ASSIGNED"})
        maintenance = await db.vehicles.count_documents({**query, "status": "MAINTENANCE"})
        utilization = round((assigned / total_vehicles * 100), 2) if total_vehicles > 0 else None
        return {
            "total_vehicles": total_vehicles,
            "available_vehicles": available,
            "assigned_vehicles": assigned,
            "maintenance_vehicles": maintenance,
            "total_drivers": await db.drivers.count_documents(query),
            "available_drivers": await db.drivers.count_documents({**query, "status": "AVAILABLE"}),
            "vehicle_utilization_percentage": utilization,
        }

    @staticmethod
    async def get_quality_analytics(filters: dict = None):
        db = get_database()
        query = filters or {}
        dispatched_states = [
            ShipmentStatus.DISPATCHED,
            ShipmentStatus.IN_TRANSIT,
            ShipmentStatus.ARRIVED_AT_DESTINATION,
            ShipmentStatus.OUT_FOR_DELIVERY,
            ShipmentStatus.DELIVERED,
            ShipmentStatus.PARTIALLY_DELIVERED,
            ShipmentStatus.DELIVERY_REJECTED,
        ]
        weight_res = await db.shipments.aggregate([
            {"$match": {**query, "status": {"$in": dispatched_states}}},
            {"$group": {"_id": None, "total_weight": {"$sum": "$loaded_weight_kg"}}},
        ]).to_list(1)
        total_dispatched_kg = float(weight_res[0]["total_weight"]) if weight_res and weight_res[0].get("total_weight") else 0.0

        delivery_result = await db.delivery_reports.aggregate([
            {"$group": {
                "_id": None,
                "delivered": {"$sum": "$delivered_quantity_kg"},
                "damaged": {"$sum": "$damaged_quantity_kg"},
                "missing": {"$sum": {"$cond": [{"$eq": ["$status", "REJECTED"]}, 0, "$missing_quantity_kg"]}},
                "rejected": {"$sum": {"$cond": [{"$eq": ["$status", "REJECTED"]}, {"$ifNull": ["$rejected_quantity_kg", "$missing_quantity_kg"]}, 0]}},
            }},
        ]).to_list(1)

        if delivery_result:
            delivered_qty = float(delivery_result[0].get("delivered") or 0.0)
            damaged_qty = float(delivery_result[0].get("damaged") or 0.0)
            missing_qty = float(delivery_result[0].get("missing") or 0.0)
            rejected_qty = float(delivery_result[0].get("rejected") or 0.0)
            inspected_kg = delivered_qty + damaged_qty + rejected_qty + missing_qty
            if total_dispatched_kg == 0.0:
                total_dispatched_kg = inspected_kg
            accepted_qty = delivered_qty
        else:
            inspected_kg = 0.0
            damaged_qty = 0.0
            missing_qty = 0.0
            rejected_qty = 0.0
            accepted_qty = 0.0

        damage_rate = round((damaged_qty / inspected_kg * 100), 2) if inspected_kg > 0 else None
        rejection_rate = round((rejected_qty / inspected_kg * 100), 2) if inspected_kg > 0 else None

        temp_excursions = await db.sensor_alerts.count_documents({"alert_type": "TEMPERATURE"})
        hum_excursions = await db.sensor_alerts.count_documents({"alert_type": "HUMIDITY"})
        total_readings = await db.sensor_readings.count_documents({})
        normal_readings = await db.sensor_readings.count_documents({"status": SensorStatus.NORMAL})
        compliance = round((normal_readings / total_readings * 100), 2) if total_readings > 0 else None

        return {
            "total_dispatched_quantity_kg": round(total_dispatched_kg, 2),
            "inspected_quantity_kg": round(inspected_kg, 2),
            "accepted_quantity_kg": round(accepted_qty, 2),
            "delivered_quantity_kg": round(accepted_qty, 2),
            "damaged_quantity_kg": round(damaged_qty, 2),
            "missing_quantity_kg": round(missing_qty, 2),
            "rejected_quantity_kg": round(rejected_qty, 2),
            "damage_rate_percentage": damage_rate,
            "rejection_rate_percentage": rejection_rate,
            "cold_chain_compliance_percentage": compliance,
            "temperature_excursion_count": temp_excursions,
            "humidity_excursion_count": hum_excursions,
            "total_excursion_duration_hours": None,
        }

    @staticmethod
    async def get_cold_chain_analytics(filters: dict = None):
        db = get_database()
        total_readings = await db.sensor_readings.count_documents({})
        normal_readings = await db.sensor_readings.count_documents({"status": SensorStatus.NORMAL})
        warning_readings = await db.sensor_readings.count_documents({"status": SensorStatus.WARNING})
        critical_readings = await db.sensor_readings.count_documents({"status": SensorStatus.CRITICAL})
        unknown_readings = max(0, total_readings - normal_readings - warning_readings - critical_readings)
        compliance = round((normal_readings / total_readings * 100), 2) if total_readings > 0 else None
        return {
            "total_readings": total_readings,
            "normal_readings": normal_readings,
            "warning_readings": warning_readings,
            "critical_readings": critical_readings,
            "unknown_readings": unknown_readings,
            "compliance_percentage": compliance,
            "active_alerts": await db.sensor_alerts.count_documents({"status": AlertStatus.ACTIVE}),
            "resolved_alerts": await db.sensor_alerts.count_documents({"status": AlertStatus.RESOLVED}),
            "temperature_excursion_count": await db.sensor_alerts.count_documents({"alert_type": "TEMPERATURE"}),
            "humidity_excursion_count": await db.sensor_alerts.count_documents({"alert_type": "HUMIDITY"}),
        }
