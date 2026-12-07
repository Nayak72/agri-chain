from datetime import datetime, timedelta, timezone
import inspect
from typing import Optional, List
from bson import ObjectId
from fastapi import APIRouter, Depends
from motor.motor_asyncio import AsyncIOMotorDatabase
from pydantic import BaseModel

from app.core.access import shipment_reference_scope, shipment_scope
from app.core.constants import (
    AlertStatus,
    DriverStatus,
    SensorStatus,
    ShipmentStatus,
    UserRole,
    VehicleStatus,
)
from app.core.exceptions import ForbiddenError
from app.core.permissions import get_current_user
from app.db.mongodb import get_database
from app.schemas.validators import ist_today

router = APIRouter()


class DashboardMetrics(BaseModel):
    total_shipments: int
    active_shipments: int
    completed_shipments: int
    delayed_shipments: int
    cancelled_shipments: int
    average_transit_hours: Optional[float] = None
    on_time_delivery_percentage: Optional[float] = None


class FleetMetrics(BaseModel):
    total_vehicles: int
    available_vehicles: int
    assigned_vehicles: int
    maintenance_vehicles: int
    total_drivers: int
    available_drivers: int
    vehicle_utilization_percentage: Optional[float] = None


class FreightMetrics(BaseModel):
    total_quoted_paise: int = 0
    total_accepted_freight_charges_paise: int = 0
    active_freight_commitments_paise: int = 0
    completed_freight_charges_paise: int = 0
    cancelled_freight_commitments_paise: int = 0
    completed_freight_cost_per_kg: Optional[float] = None
    average_accepted_freight_charge_paise: Optional[int] = None
    # Backward-compatible aliases
    total_freight_expenditure_paise: int
    settled_freight_expenditure_paise: Optional[int] = None
    committed_freight_expenditure_paise: Optional[int] = None
    average_freight_cost_paise: Optional[int] = None
    freight_cost_per_kg: Optional[float] = None
    average_quotation_value_paise: Optional[int] = None
    transporter_wise_cost: List[dict]
    route_wise_cost: List[dict]
    financial_semantics: Optional[dict] = None


class QualityMetrics(BaseModel):
    total_dispatched_quantity_kg: float
    inspected_quantity_kg: float = 0.0
    accepted_quantity_kg: float
    delivered_quantity_kg: float = 0.0
    damaged_quantity_kg: float
    missing_quantity_kg: float
    rejected_quantity_kg: float
    damage_rate_percentage: Optional[float] = None
    rejection_rate_percentage: Optional[float] = None
    cold_chain_compliance_percentage: Optional[float] = None
    temperature_excursion_count: int
    humidity_excursion_count: int = 0
    active_temperature_alerts: int = 0
    active_humidity_alerts: int = 0
    total_excursion_duration_hours: Optional[float] = None
    alert_open_duration_hours: Optional[float] = None
    simulated_excursion_duration_hours: Optional[float] = None


class WorkspaceMetric(BaseModel):
    key: str
    label: str
    value: float
    unit: Optional[str] = None


class WorkspaceMetrics(BaseModel):
    role: UserRole
    metrics: List[WorkspaceMetric]


async def _safe_lookup_names(collection, ids: list[str], name_field: str) -> dict[str, str]:
    oids = [ObjectId(str(i)) for i in set(ids) if i and ObjectId.is_valid(str(i))]
    if not oids or not callable(getattr(collection, "find", None)):
        return {}
    cur = collection.find({"_id": {"$in": oids}}, {name_field: 1})
    to_list = getattr(cur, "to_list", None)
    if not callable(to_list):
        return {}
    res = to_list(None)
    if not inspect.isawaitable(res):
        return {}
    docs = await res
    return {str(d["_id"]): d.get(name_field) for d in docs if isinstance(d, dict) and d.get("_id") and d.get(name_field)}


@router.get('/workspace', response_model=WorkspaceMetrics)
async def get_workspace_metrics(current_user: dict = Depends(get_current_user),
                                db: AsyncIOMotorDatabase = Depends(get_database)):
    """Current role's operational counts; no page-size-limited client totals."""
    role, uid = current_user['role'], current_user['sub']
    metrics = []
    def add(key, label, value, unit=None):
        metrics.append(WorkspaceMetric(key=key, label=label, value=value, unit=unit))
    if role == UserRole.ADMIN:
        add('farms', 'Registered farms', await db.farms.count_documents({}))
        add('batches', 'Harvest batches', await db.produce_batches.count_documents({}))
        add('warehouses', 'Terminal warehouses', await db.warehouses.count_documents({}))
        add('transporters', 'Registered transporters', await db.transporters.count_documents({}))
        add('active_shipments', 'Active shipments', await db.shipments.count_documents({'status': {'$in': [
            'DRIVER_ASSIGNED', 'LOADED', 'DISPATCHED', 'IN_TRANSIT', 'ARRIVED_AT_DESTINATION', 'OUT_FOR_DELIVERY'
        ]}}))
        add('pending_users', 'Accounts awaiting approval', await db.users.count_documents({'is_approved': False}))
        add('alerts', 'Active shipment alerts', await db.sensor_alerts.count_documents({'status': 'ACTIVE'}))
    elif role == UserRole.FARMER:
        add('farms', 'My farms', await db.farms.count_documents({'farmer_id': uid}))
        add('batches', 'My batches', await db.produce_batches.count_documents({'farmer_id': uid}))
        add('pending_orders', 'Orders awaiting my decision', await db.purchase_orders.count_documents({'seller_id': uid, 'status': 'PLACED'}))
        add('accepted_orders', 'Accepted orders', await db.purchase_orders.count_documents({'seller_id': uid, 'status': 'ACCEPTED'}))
        add('fulfilled_orders', 'Fulfilled orders', await db.purchase_orders.count_documents({'seller_id': uid, 'status': 'FULFILLED'}))
        add('cancelled_orders', 'Cancelled orders', await db.purchase_orders.count_documents({'seller_id': uid, 'status': 'CANCELLED'}))
    elif role == UserRole.BUYER:
        add('orders', 'My orders', await db.purchase_orders.count_documents({'buyer_id': uid}))
        add('pending_orders', 'Orders awaiting seller', await db.purchase_orders.count_documents({'buyer_id': uid, 'status': 'PLACED'}))
        add('accepted_orders', 'Accepted orders', await db.purchase_orders.count_documents({'buyer_id': uid, 'status': 'ACCEPTED'}))
        add('pending_deliveries', 'Awaiting my delivery decision', await db.shipments.count_documents({'buyer_id': uid, 'status': 'OUT_FOR_DELIVERY'}))
        add('completed_deliveries', 'Completed orders', await db.purchase_orders.count_documents({'buyer_id': uid, 'status': 'FULFILLED'}))
    elif role == UserRole.WAREHOUSE_MANAGER:
        warehouses = await db.warehouses.find({'manager_id': uid}, {'_id': 1}).to_list(None)
        ids = [str(warehouse['_id']) for warehouse in warehouses]
        scope = {'warehouse_id': {'$in': ids}}
        add('warehouses', 'Assigned warehouses', len(ids))
        add('stock_rows', 'Inventory lots', await db.inventory_items.count_documents(scope))
        today_ist = ist_today()
        today_iso = today_ist.isoformat()
        today_dt = datetime.combine(today_ist, datetime.min.time(), tzinfo=timezone.utc)
        unexpired_match = {
            **scope,
            'status': {'$nin': ['REJECTED', 'DAMAGED', 'DISPATCHED', 'EXPIRED']},
            '$or': [
                {'estimated_shelf_life_end': None},
                {'estimated_shelf_life_end': {'$type': 'date', '$gte': today_dt}},
                {'estimated_shelf_life_end': {'$type': 'string', '$gte': today_iso}},
            ],
        }
        totals = await db.inventory_items.aggregate([
            {'$match': unexpired_match},
            {'$group': {'_id': None, 'available': {'$sum': '$available_kg'}}},
        ]).to_list(1)
        add('available_stock', 'Available non-expired stock', round(float(totals[0]['available']), 3) if totals and totals[0].get('available') is not None else 0.0, 'kg')
        add('receipts', 'Recorded receipts', await db.warehouse_receipts.count_documents(scope))
        add('pending_receipts', 'Batches awaiting intake', await db.produce_batches.count_documents({'status': {'$in': ['CREATED', 'HARVESTED']}}))
        related = await shipment_reference_scope(db, current_user)
        add('active_alerts', 'Active alerts on assigned stock', await db.sensor_alerts.count_documents({**related, 'status': 'ACTIVE'}))
    elif role == UserRole.TRANSPORTER:
        transporter = await db.transporters.find_one({'user_id': uid}, {'_id': 1})
        scope = {'transporter_id': str(transporter['_id'])} if transporter else {'_id': {'$in': []}}
        add('available_vehicles', 'Available vehicles', await db.vehicles.count_documents({**scope, 'status': 'AVAILABLE'}))
        add('assigned_vehicles', 'Assigned vehicles', await db.vehicles.count_documents({**scope, 'status': 'ASSIGNED'}))
        add('available_drivers', 'Available drivers', await db.drivers.count_documents({**scope, 'status': 'AVAILABLE'}))
        add('active_shipments', 'Active shipments', await db.shipments.count_documents({**scope, 'status': {'$in': [
            'DRIVER_ASSIGNED', 'LOADED', 'DISPATCHED', 'IN_TRANSIT', 'ARRIVED_AT_DESTINATION', 'OUT_FOR_DELIVERY'
        ]}}))
        add('completed_shipments', 'Completed shipments', await db.shipments.count_documents({**scope, 'status': {'$in': [
            'DELIVERED', 'PARTIALLY_DELIVERED'
        ]}}))
        add('quotes', 'My submitted quotations', await db.freight_quotations.count_documents({**scope, 'status': 'SUBMITTED'}))
    elif role == UserRole.DRIVER:
        scope = await shipment_scope(db, current_user)
        add('assigned', 'My assigned shipments', await db.shipments.count_documents(scope))
        add('awaiting_load', 'Awaiting loading', await db.shipments.count_documents({**scope, 'status': 'DRIVER_ASSIGNED'}))
        add('in_transit', 'In transit', await db.shipments.count_documents({**scope, 'status': 'IN_TRANSIT'}))
        add('out_for_delivery', 'Out for delivery', await db.shipments.count_documents({**scope, 'status': 'OUT_FOR_DELIVERY'}))
        related = await shipment_reference_scope(db, current_user)
        add('alerts', 'Active shipment alerts', await db.sensor_alerts.count_documents({**related, 'status': 'ACTIVE'}))
    else:
        raise ForbiddenError('No workspace available for this role')
    return WorkspaceMetrics(role=role, metrics=metrics)


@router.get("/dashboard", response_model=DashboardMetrics)
async def get_dashboard_metrics(
    current_user: dict = Depends(get_current_user),
    db: AsyncIOMotorDatabase = Depends(get_database)
):
    query = await shipment_scope(db, current_user)

    total = await db.shipments.count_documents(query)
    active_states = [
        ShipmentStatus.DRIVER_ASSIGNED, ShipmentStatus.LOADED, ShipmentStatus.DISPATCHED,
        ShipmentStatus.IN_TRANSIT, ShipmentStatus.ARRIVED_AT_DESTINATION, ShipmentStatus.OUT_FOR_DELIVERY,
    ]
    completed_states = [ShipmentStatus.DELIVERED, ShipmentStatus.PARTIALLY_DELIVERED, ShipmentStatus.DELIVERY_REJECTED]
    active = await db.shipments.count_documents({**query, "status": {"$in": active_states}})
    completed = await db.shipments.count_documents({**query, "status": {"$in": completed_states}})
    now = datetime.now(timezone.utc)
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

    pipeline = [
        {"$match": {**query, "actual_dispatch_time": {"$type": "date"}, "actual_arrival_time": {"$type": "date"}}},
        {"$group": {"_id": None, "avg_transit": {"$avg": {"$divide": [
            {"$subtract": ["$actual_arrival_time", "$actual_dispatch_time"]}, 3600000]}}}},
    ]
    transit_result = await db.shipments.aggregate(pipeline).to_list(1)
    avg_transit = transit_result[0].get("avg_transit") if transit_result else None

    pipeline = [
        {"$match": {**query, "status": {"$in": [ShipmentStatus.DELIVERED, ShipmentStatus.PARTIALLY_DELIVERED]},
                    "actual_arrival_time": {"$type": "date"}, "expected_arrival_time": {"$type": "date"}}},
        {"$group": {
            "_id": None,
            "on_time": {"$sum": {"$cond": [{"$lte": ["$actual_arrival_time", "$expected_arrival_time"]}, 1, 0]}},
            "total": {"$sum": 1},
        }},
    ]
    ontime_result = await db.shipments.aggregate(pipeline).to_list(1)
    on_time_pct = None
    if ontime_result and ontime_result[0].get("total", 0) > 0:
        on_time_pct = (ontime_result[0]["on_time"] / ontime_result[0]["total"]) * 100

    return DashboardMetrics(
        total_shipments=total,
        active_shipments=active,
        completed_shipments=completed,
        delayed_shipments=delayed,
        cancelled_shipments=cancelled,
        average_transit_hours=round(avg_transit, 2) if avg_transit is not None else None,
        on_time_delivery_percentage=round(on_time_pct, 2) if on_time_pct is not None else None,
    )


@router.get("/shipments")
async def get_shipment_analytics(
    start_date: Optional[datetime] = None,
    end_date: Optional[datetime] = None,
    current_user: dict = Depends(get_current_user),
    db: AsyncIOMotorDatabase = Depends(get_database)
):
    query = await shipment_scope(db, current_user)

    if start_date or end_date:
        date_query = {}
        if start_date:
            date_query["$gte"] = start_date
        if end_date:
            date_query["$lte"] = end_date
        query["created_at"] = date_query

    status_dist = await db.shipments.aggregate([
        {"$match": query},
        {"$group": {"_id": "$status", "count": {"$sum": 1}}},
        {"$sort": {"count": -1}},
    ]).to_list(None)

    monthly_volume = await db.shipments.aggregate([
        {"$match": query},
        {"$group": {
            "_id": {"$dateToString": {"format": "%Y-%m", "date": "$created_at"}},
            "count": {"$sum": 1},
        }},
        {"$sort": {"_id": 1}},
    ]).to_list(None)

    return {
        "status_distribution": status_dist,
        "monthly_volume": monthly_volume,
        "total": sum(s["count"] for s in status_dist),
    }


@router.get("/freight", response_model=FreightMetrics)
async def get_freight_analytics(
    current_user: dict = Depends(get_current_user),
    db: AsyncIOMotorDatabase = Depends(get_database)
):
    role = current_user["role"]
    if role == UserRole.ADMIN:
        query = {}
    elif role == UserRole.TRANSPORTER:
        transporter = await db.transporters.find_one({"user_id": current_user["sub"]})
        query = {"transporter_id": str(transporter["_id"])} if transporter else {"_id": {"$in": []}}
    elif role in (UserRole.BUYER, UserRole.FARMER):
        field = "buyer_id" if role == UserRole.BUYER else "seller_id"
        bookings = await db.freight_bookings.find({field: current_user["sub"]}, {"_id": 1}).to_list(None)
        query = {"booking_id": {"$in": [str(booking["_id"]) for booking in bookings]}}
    else:
        raise ForbiddenError("Not authorized to view freight analytics")
    shipment_query = await shipment_scope(db, current_user)
    related_query = await shipment_reference_scope(db, current_user)

    cost_result = await db.freight_quotations.aggregate([
        {"$match": query},
        {"$group": {
            "_id": None,
            "total_quoted": {"$sum": "$total_freight_charge_paise"},
            "count": {"$sum": 1},
        }},
    ]).to_list(1)

    accepted_result = await db.freight_quotations.aggregate([
        {"$match": {**query, "status": "ACCEPTED"}},
        {"$group": {
            "_id": None,
            "total_accepted": {"$sum": "$total_freight_charge_paise"},
            "count": {"$sum": 1},
        }},
    ]).to_list(1)

    completed_shipments = await db.shipments.find(
        {**shipment_query, "status": {"$in": [ShipmentStatus.DELIVERED, ShipmentStatus.PARTIALLY_DELIVERED]}},
        {"accepted_quotation_id": 1},
    ).to_list(None)
    completed_quote_ids = [
        ObjectId(s["accepted_quotation_id"])
        for s in completed_shipments
        if ObjectId.is_valid(str(s.get("accepted_quotation_id", "")))
    ]
    completed_set = set(completed_quote_ids)

    cancelled_shipments = await db.shipments.find(
        {**shipment_query, "status": ShipmentStatus.CANCELLED},
        {"accepted_quotation_id": 1},
    ).to_list(None)
    cancelled_quote_ids = [
        ObjectId(s["accepted_quotation_id"])
        for s in cancelled_shipments
        if ObjectId.is_valid(str(s.get("accepted_quotation_id", "")))
        and ObjectId(str(s["accepted_quotation_id"])) not in completed_set
    ]
    cancelled_str_ids = [str(qid) for qid in cancelled_quote_ids]

    settled_res = await db.freight_quotations.aggregate([
        {"$match": {**query, "_id": {"$in": completed_quote_ids}, "status": "ACCEPTED"}},
        {"$group": {"_id": None, "total": {"$sum": "$total_freight_charge_paise"}}},
    ]).to_list(1) if completed_quote_ids else []
    completed_charges = int(settled_res[0].get("total") or 0) if settled_res else 0

    cancelled_res = await db.freight_quotations.aggregate([
        {"$match": {**query, "_id": {"$in": cancelled_quote_ids}}},
        {"$group": {"_id": None, "total": {"$sum": "$total_freight_charge_paise"}}},
    ]).to_list(1) if cancelled_quote_ids else []
    cancelled_commitments = int(cancelled_res[0].get("total") or 0) if cancelled_res else 0

    total_quoted = int(cost_result[0].get("total_quoted", 0) or 0) if cost_result else 0
    quote_count = int(cost_result[0].get("count", 0) or 0) if cost_result else 0
    avg_quote = int(round(total_quoted / quote_count)) if quote_count > 0 else None

    raw_accepted = int(accepted_result[0].get("total_accepted", 0) or 0) if accepted_result else 0
    accepted_count = int(accepted_result[0].get("count", 0) or 0) if accepted_result else 0
    total_accepted_charges = max(0, raw_accepted - cancelled_commitments)
    active_commitments = max(0, total_accepted_charges - completed_charges)
    avg_accepted = int(round(total_accepted_charges / max(1, accepted_count - len(cancelled_quote_ids)))) if (accepted_count - len(cancelled_quote_ids)) > 0 else None

    # Transporter costs from ACCEPTED non-cancelled quotations
    t_match: dict = {**query, "status": "ACCEPTED"}
    if cancelled_quote_ids:
        t_match["_id"] = {"$nin": cancelled_quote_ids}
    transporter_costs_raw = await db.freight_quotations.aggregate([
        {"$match": t_match},
        {"$group": {"_id": "$transporter_id", "total_cost": {"$sum": "$total_freight_charge_paise"}, "count": {"$sum": 1}}},
        {"$sort": {"total_cost": -1}},
    ]).to_list(None)
    transporter_costs_clean = [r for r in transporter_costs_raw if r.get("_id")]
    t_names = await _safe_lookup_names(db.transporters, [str(r["_id"]) for r in transporter_costs_clean], "company_name")
    transporter_costs = [
        {
            "_id": r["_id"],
            "transporter_id": str(r["_id"]),
            "transporter_name": t_names.get(str(r["_id"])),
            "total_cost_paise": int(r.get("total_cost") or 0),
            "total_cost": int(r.get("total_cost") or 0),
            "count": int(r.get("count") or 0),
        }
        for r in transporter_costs_clean
    ]

    # Route-wise costs from non-cancelled shipments with booking city fallback lookup
    route_costs = await db.shipments.aggregate([
        {"$match": {**shipment_query, "status": {"$ne": ShipmentStatus.CANCELLED}}},
        {"$lookup": {
            "from": "freight_bookings",
            "let": {"bid": "$booking_id"},
            "pipeline": [
                {"$match": {"$expr": {"$eq": [{"$toString": "$_id"}, "$$bid"]}}},
                {"$project": {"pickup_city": 1, "destination_city": 1}},
            ],
            "as": "booking_info",
        }},
        {"$set": {
            "origin_city_eff": {"$ifNull": ["$pickup_city", {"$arrayElemAt": ["$booking_info.pickup_city", 0]}]},
            "dest_city_eff": {"$ifNull": ["$destination_city", {"$arrayElemAt": ["$booking_info.destination_city", 0]}]},
        }},
        {"$match": {"origin_city_eff": {"$nin": [None, ""]}, "dest_city_eff": {"$nin": [None, ""]}}},
        {"$group": {
            "_id": {"origin": "$origin_city_eff", "dest": "$dest_city_eff"},
            "count": {"$sum": 1},
            "total_weight": {"$sum": {"$ifNull": ["$loaded_weight_kg", "$cargo_quantity_kg"]}},
        }},
        {"$sort": {"count": -1}},
        {"$limit": 5},
    ]).to_list(None)

    # Delivered weight for completed cargo cost per kg
    weight_res = await db.delivery_reports.aggregate([
        {"$match": related_query},
        {"$group": {"_id": None, "total": {"$sum": "$delivered_quantity_kg"}}},
    ]).to_list(1)
    total_delivered_kg = float(weight_res[0].get("total") or 0.0) if weight_res else 0.0
    completed_cost_per_kg = (
        round((completed_charges / 100.0) / total_delivered_kg, 2)
        if total_delivered_kg > 0 and completed_charges >= 0
        else None
    )

    financial_semantics = {
        "currency": "INR",
        "smallest_unit": "paise (1/100 INR)",
        "data_nature": "Contracted quotation amounts (payment gateway / settlement status is not modeled)",
        "settled_expenditure_criteria": "Accepted quotations for delivered shipments (DELIVERED, PARTIALLY_DELIVERED)",
        "committed_expenditure_criteria": "Accepted quotations for active or pending non-cancelled shipments",
        "cancellations": f"Excluded cancelled freight commitments ({len(cancelled_str_ids)} shipment(s)); tracked in cancelled_freight_commitments_paise",
    }

    return {
        "total_quoted_paise": total_quoted,
        "total_accepted_freight_charges_paise": total_accepted_charges,
        "active_freight_commitments_paise": active_commitments,
        "completed_freight_charges_paise": completed_charges,
        "cancelled_freight_commitments_paise": cancelled_commitments,
        "completed_freight_cost_per_kg": completed_cost_per_kg,
        "average_accepted_freight_charge_paise": avg_accepted,
        "total_freight_expenditure_paise": total_accepted_charges,
        "settled_freight_expenditure_paise": completed_charges,
        "committed_freight_expenditure_paise": active_commitments,
        "average_freight_cost_paise": avg_accepted,
        "freight_cost_per_kg": completed_cost_per_kg,
        "average_quotation_value_paise": avg_quote,
        "transporter_wise_cost": transporter_costs,
        "route_wise_cost": [
            {"route": f"{r['_id']['origin']} → {r['_id']['dest']}", "shipments": r["count"], "weight_kg": r["total_weight"]}
            for r in route_costs
            if isinstance(r.get("_id"), dict) and r["_id"].get("origin") and r["_id"].get("dest")
        ],
        "financial_semantics": financial_semantics,
    }


@router.get("/fleet", response_model=FleetMetrics)
async def get_fleet_analytics(
    current_user: dict = Depends(get_current_user),
    db: AsyncIOMotorDatabase = Depends(get_database)
):
    if current_user["role"] not in [UserRole.ADMIN, UserRole.TRANSPORTER]:
        raise ForbiddenError("Not authorized to view fleet analytics")
    query = {}
    if current_user["role"] == UserRole.TRANSPORTER:
        transporter = await db.transporters.find_one({"user_id": current_user["sub"]})
        if transporter:
            query["transporter_id"] = str(transporter["_id"])
        else:
            query["transporter_id"] = {"$in": []}

    total_vehicles = await db.vehicles.count_documents(query)
    available = await db.vehicles.count_documents({**query, "status": VehicleStatus.AVAILABLE})
    assigned = await db.vehicles.count_documents({**query, "status": VehicleStatus.ASSIGNED})
    maintenance = await db.vehicles.count_documents({**query, "status": VehicleStatus.MAINTENANCE})

    driver_query = dict(query)
    total_drivers = await db.drivers.count_documents(driver_query)
    available_drivers = await db.drivers.count_documents({**driver_query, "status": DriverStatus.AVAILABLE})

    utilization = round((assigned / total_vehicles) * 100, 2) if total_vehicles > 0 else None

    return {
        "total_vehicles": total_vehicles,
        "available_vehicles": available,
        "assigned_vehicles": assigned,
        "maintenance_vehicles": maintenance,
        "total_drivers": total_drivers,
        "available_drivers": available_drivers,
        "vehicle_utilization_percentage": utilization,
    }


@router.get("/quality", response_model=QualityMetrics)
async def get_quality_analytics(
    current_user: dict = Depends(get_current_user),
    db: AsyncIOMotorDatabase = Depends(get_database)
):
    query = await shipment_scope(db, current_user)
    related_query = await shipment_reference_scope(db, current_user)

    dispatched_states = [
        ShipmentStatus.DISPATCHED,
        ShipmentStatus.IN_TRANSIT,
        ShipmentStatus.ARRIVED_AT_DESTINATION,
        ShipmentStatus.OUT_FOR_DELIVERY,
        ShipmentStatus.DELIVERED,
        ShipmentStatus.PARTIALLY_DELIVERED,
        ShipmentStatus.DELIVERY_REJECTED,
    ]
    dispatched_res = await db.shipments.aggregate([
        {"$match": {"$and": [
            query,
            {"$or": [
                {"status": {"$in": dispatched_states}},
                {"status": ShipmentStatus.CANCELLED, "actual_dispatch_time": {"$ne": None}},
            ]},
        ]}},
        {"$group": {"_id": None, "total_weight": {"$sum": {"$ifNull": ["$loaded_weight_kg", 0]}}, "recovered": {"$sum": {"$ifNull": ["$recovered_quantity_kg", 0]}}}},
    ]).to_list(1)
    total_dispatched_kg = float(dispatched_res[0]["total_weight"]) if dispatched_res and dispatched_res[0].get("total_weight") else 0.0
    recovered_qty = float(dispatched_res[0].get("recovered", 0)) if dispatched_res else 0.0

    delivery_result = await db.delivery_reports.aggregate([
        {"$match": related_query},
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
        inspected_kg = delivered_qty + damaged_qty + missing_qty + rejected_qty
        if total_dispatched_kg == 0.0:
            total_dispatched_kg = inspected_kg
        accepted_qty = delivered_qty
    else:
        inspected_kg = 0.0
        damaged_qty = 0.0
        missing_qty = 0.0
        rejected_qty = 0.0
        accepted_qty = 0.0

    damage_rate = round((damaged_qty / inspected_kg) * 100, 2) if inspected_kg > 0 else None
    rejection_rate = round((rejected_qty / inspected_kg) * 100, 2) if inspected_kg > 0 else None

    temp_excursions = await db.sensor_alerts.count_documents({**related_query, "alert_type": "TEMPERATURE"})
    hum_excursions = await db.sensor_alerts.count_documents({**related_query, "alert_type": "HUMIDITY"})
    active_temp = await db.sensor_alerts.count_documents({**related_query, "alert_type": "TEMPERATURE", "status": AlertStatus.ACTIVE})
    active_hum = await db.sensor_alerts.count_documents({**related_query, "alert_type": "HUMIDITY", "status": AlertStatus.ACTIVE})

    total_readings = await db.sensor_readings.count_documents(related_query)
    normal_readings = await db.sensor_readings.count_documents({**related_query, "status": SensorStatus.NORMAL})
    compliance = round((normal_readings / total_readings) * 100, 2) if total_readings > 0 else None

    duration_result = await db.sensor_alerts.aggregate([
        {"$match": {**related_query, "alert_type": "TEMPERATURE", "created_at": {"$type": "date"}}},
        {"$group": {"_id": None, "milliseconds": {"$sum": {"$max": [0, {"$subtract": [
            {"$ifNull": ["$resolved_at", datetime.now(timezone.utc)]}, "$created_at"]}]}}}},
    ]).to_list(1)
    alert_open_hours = round(duration_result[0].get("milliseconds", 0) / 3_600_000, 2) if duration_result else None

    sim_excursion_res = await db.sensor_readings.aggregate([
        {"$match": {**related_query, "status": {"$in": [SensorStatus.WARNING, SensorStatus.CRITICAL]}}},
        {"$lookup": {
            "from": "simulation_sessions",
            "localField": "simulation_id",
            "foreignField": "simulation_id",
            "as": "sim",
        }},
        {"$group": {"_id": None, "seconds": {"$sum": {"$ifNull": [{"$arrayElemAt": ["$sim.interval_seconds", 0]}, 60]}}}},
    ]).to_list(1)
    sim_duration_hours = round(float(sim_excursion_res[0].get("seconds", 0)) / 3600.0, 2) if sim_excursion_res else None

    return {
        "total_dispatched_quantity_kg": round(total_dispatched_kg, 2),
        "inspected_quantity_kg": round(inspected_kg, 2),
        "accepted_quantity_kg": round(accepted_qty, 2),
        "delivered_quantity_kg": round(accepted_qty, 2),
        "damaged_quantity_kg": round(damaged_qty, 2),
        "missing_quantity_kg": round(max(0.0, missing_qty - recovered_qty), 3),
        "rejected_quantity_kg": round(rejected_qty, 2),
        "damage_rate_percentage": damage_rate,
        "rejection_rate_percentage": rejection_rate,
        "cold_chain_compliance_percentage": compliance,
        "temperature_excursion_count": temp_excursions,
        "humidity_excursion_count": hum_excursions,
        "active_temperature_alerts": active_temp,
        "active_humidity_alerts": active_hum,
        "total_excursion_duration_hours": sim_duration_hours if sim_duration_hours is not None else alert_open_hours,
        "alert_open_duration_hours": alert_open_hours,
        "simulated_excursion_duration_hours": sim_duration_hours,
    }


@router.get("/cold-chain")
async def get_cold_chain_analytics(
    current_user: dict = Depends(get_current_user),
    db: AsyncIOMotorDatabase = Depends(get_database)
):
    related_query = await shipment_reference_scope(db, current_user)
    total_readings = await db.sensor_readings.count_documents(related_query)
    normal_readings = await db.sensor_readings.count_documents({**related_query, "status": SensorStatus.NORMAL})
    warning_readings = await db.sensor_readings.count_documents({**related_query, "status": SensorStatus.WARNING})
    critical_readings = await db.sensor_readings.count_documents({**related_query, "status": SensorStatus.CRITICAL})
    unknown_readings = max(0, total_readings - normal_readings - warning_readings - critical_readings)

    compliance = (normal_readings / total_readings * 100) if total_readings > 0 else None

    return {
        "total_readings": total_readings,
        "normal_readings": normal_readings,
        "warning_readings": warning_readings,
        "critical_readings": critical_readings,
        "unknown_readings": unknown_readings,
        "compliance_percentage": round(compliance, 2) if compliance is not None else None,
        "active_alerts": await db.sensor_alerts.count_documents({**related_query, "status": AlertStatus.ACTIVE}),
        "resolved_alerts": await db.sensor_alerts.count_documents({**related_query, "status": AlertStatus.RESOLVED}),
        "active_temperature_alerts": await db.sensor_alerts.count_documents({**related_query, "alert_type": "TEMPERATURE", "status": AlertStatus.ACTIVE}),
        "active_humidity_alerts": await db.sensor_alerts.count_documents({**related_query, "alert_type": "HUMIDITY", "status": AlertStatus.ACTIVE}),
        "temperature_excursion_count": await db.sensor_alerts.count_documents({**related_query, "alert_type": "TEMPERATURE"}),
        "humidity_excursion_count": await db.sensor_alerts.count_documents({**related_query, "alert_type": "HUMIDITY"}),
    }
