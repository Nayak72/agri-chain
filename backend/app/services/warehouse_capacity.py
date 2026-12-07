"""Transaction-serialized warehouse capacity and temperature compatibility accounting.

Occupancy reflects physical goods currently held in warehouse custody:
accepted stock minus net outbound dispatches plus physical returns (usable,
damaged, and rejected returned cargo). Dock-rejected or dock-damaged cargo on
initial receipt does not enter sellable storage capacity.

Unknown cold-storage classification on legacy items is conservatively counted
as cold storage in refrigerated facilities.
"""
from datetime import datetime, timezone
from decimal import Decimal
from bson import ObjectId

from app.core.access import claim_operational_user
from app.core.constants import PRODUCE_HANDLING_PROFILES, UserRole
from app.core.exceptions import ConflictError, ForbiddenError, ValidationError
from app.schemas.validators import is_tenth_precision_interval_feasible
from app.services.inventory_service import grams_to_kilograms, kilograms_to_grams


async def lock_warehouse(db, warehouse_id, session):
    if not warehouse_id or not ObjectId.is_valid(warehouse_id):
        raise ConflictError("Warehouse allocation is missing or invalid")
    result = await db.warehouses.update_one(
        {"_id": ObjectId(warehouse_id)},
        {"$inc": {"capacity_revision": 1}, "$set": {"capacity_checked_at": datetime.now(timezone.utc)}},
        session=session,
    )
    if not result.matched_count:
        raise ConflictError("Warehouse allocation no longer exists")
    return await db.warehouses.find_one({"_id": ObjectId(warehouse_id)}, session=session)


async def authorize_locked_warehouse(db, warehouse_id, current_user: dict, session):
    """Lock warehouse inside transaction and revalidate active status and manager authorization."""
    warehouse = await lock_warehouse(db, warehouse_id, session)
    if warehouse.get("is_active") is False:
        raise ConflictError("Warehouse is inactive")
    role = current_user.get("role")
    if role == UserRole.WAREHOUSE_MANAGER:
        if warehouse.get("manager_id") != current_user.get("sub"):
            raise ForbiddenError("Not authorized for this warehouse")
        await claim_operational_user(db, current_user["sub"], [UserRole.WAREHOUSE_MANAGER.value], session)
    return warehouse


async def occupied_inventory_breakdown(db, warehouse_id, warehouse, session=None) -> dict:
    """Compute authoritative physical occupancy breakdown in integer grams and kilograms."""
    pipeline = [
        {"$match": {"warehouse_id": str(warehouse_id)}},
        {"$lookup": {
            "from": "inventory_movements",
            "let": {"inv": {"$toString": "$_id"}},
            "pipeline": [
                {"$match": {"$expr": {"$and": [
                    {"$eq": ["$inventory_id", "$$inv"]},
                    {"$in": ["$type", [
                        "DISPATCH",
                        "RETURN_RECEIPT_RESERVED",
                        "RETURN_RECEIPT_USABLE",
                        "RETURN_RECEIPT_DAMAGED",
                        "RETURN_RECEIPT_REJECTED",
                    ]]},
                ]}}},
                {"$group": {
                    "_id": None,
                    "dispatched_g": {"$sum": {"$cond": [
                        {"$eq": ["$type", "DISPATCH"]},
                        {"$ifNull": ["$quantity_g", {"$round": [{"$multiply": [{"$ifNull": ["$quantity_kg", 0]}, 1000]}, 0]}]},
                        0,
                    ]}},
                    "returned_g": {"$sum": {"$cond": [
                        {"$eq": ["$type", "DISPATCH"]},
                        0,
                        {"$ifNull": ["$quantity_g", {"$round": [{"$multiply": [{"$ifNull": ["$quantity_kg", 0]}, 1000]}, 0]}]},
                    ]}},
                    "returned_quarantine_g": {"$sum": {"$cond": [
                        {"$in": ["$type", ["RETURN_RECEIPT_DAMAGED", "RETURN_RECEIPT_REJECTED"]]},
                        {"$ifNull": ["$quantity_g", {"$round": [{"$multiply": [{"$ifNull": ["$quantity_kg", 0]}, 1000]}, 0]}]},
                        0,
                    ]}},
                }},
            ],
            "as": "custody",
        }},
        {"$set": {
            "acc_g": {"$ifNull": ["$accepted_g", {"$round": [{"$multiply": [{"$ifNull": ["$accepted_kg", 0]}, 1000]}, 0]}]},
            "avail_g": {"$ifNull": ["$available_g", {"$round": [{"$multiply": [{"$ifNull": ["$available_kg", 0]}, 1000]}, 0]}]},
            "dispatched_g": {"$ifNull": [{"$arrayElemAt": ["$custody.dispatched_g", 0]}, 0]},
            "returned_g": {"$ifNull": [{"$arrayElemAt": ["$custody.returned_g", 0]}, 0]},
            "returned_quarantine_g": {"$ifNull": [{"$arrayElemAt": ["$custody.returned_quarantine_g", 0]}, 0]},
        }},
        {"$set": {
            "net_out_g": {"$subtract": ["$dispatched_g", "$returned_g"]},
        }},
        {"$set": {
            "stored_g": {"$max": [0, {"$subtract": ["$acc_g", "$net_out_g"]}]},
            "is_cold": {"$ifNull": ["$cold_storage", bool(warehouse.get("has_refrigeration"))]},
        }},
        {"$project": {
            "produce_type": 1,
            "stored_g": 1,
            "avail_g": 1,
            "acc_g": 1,
            "dispatched_g": 1,
            "returned_g": 1,
            "returned_quarantine_g": 1,
            "is_cold": 1,
        }},
    ]
    rows = await db.inventory_items.aggregate(pipeline, session=session).to_list(None)
    total_g = 0
    cold_g = 0
    available_g = 0
    accepted_g = 0
    dispatched_g = 0
    returned_g = 0
    returned_quarantine_g = 0
    occupied_cold_produce: set[str] = set()

    for row in rows:
        if "stored_g" not in row and "total" in row:
            total_g += kilograms_to_grams(row.get("total") or 0)
            cold_g += kilograms_to_grams(row.get("cold") or 0)
            continue
        stored = int(round(row.get("stored_g") or 0))
        acc = int(round(row.get("acc_g") or 0))
        avail = int(round(row.get("avail_g") or 0))
        disp = int(round(row.get("dispatched_g") or 0))
        ret = int(round(row.get("returned_g") or 0))
        ret_q = int(round(row.get("returned_quarantine_g") or 0))
        total_g += stored
        accepted_g += acc
        available_g += avail
        dispatched_g += disp
        returned_g += ret
        returned_quarantine_g += ret_q
        if row.get("is_cold"):
            cold_g += stored
            if stored > 0 and row.get("produce_type"):
                occupied_cold_produce.add(row["produce_type"])

    reserved_present_g = max(0, total_g - available_g - returned_quarantine_g)
    capacity_kg = float(warehouse.get("capacity_kg") or 0)
    cold_cap_kg = float(warehouse.get("cold_storage_capacity_kg") or 0)
    occupied_kg = grams_to_kilograms(total_g)
    occupied_cold_kg = grams_to_kilograms(cold_g)

    return {
        "occupied_g": total_g,
        "occupied_cold_g": cold_g,
        "occupied_kg": occupied_kg,
        "occupied_cold_kg": occupied_cold_kg,
        "remaining_kg": max(0.0, float(Decimal(str(capacity_kg)) - Decimal(str(occupied_kg)))),
        "remaining_cold_kg": max(0.0, float(Decimal(str(cold_cap_kg)) - Decimal(str(occupied_cold_kg)))) if warehouse.get("has_refrigeration") else 0.0,
        "available_present_kg": grams_to_kilograms(available_g),
        "reserved_present_kg": grams_to_kilograms(reserved_present_g),
        "dispatched_kg": grams_to_kilograms(dispatched_g),
        "returned_kg": grams_to_kilograms(returned_g),
        "returned_quarantine_kg": grams_to_kilograms(returned_quarantine_g),
        "occupied_cold_produce_types": sorted(occupied_cold_produce),
    }


async def occupancy(db, warehouse_id, warehouse, session):
    breakdown = await occupied_inventory_breakdown(db, warehouse_id, warehouse, session)
    return breakdown["occupied_kg"], breakdown["occupied_cold_kg"]


def evaluate_shared_cold_zone(
    warehouse: dict,
    occupied_cold_produce_types: list[str],
    incoming_produce_type: str | None = None,
) -> tuple[bool, tuple[float, float] | None, str | None]:
    """Check Hardware Capability + Single Shared Cold Zone intersection compatibility."""
    if not warehouse.get("has_refrigeration"):
        return False, None, "Selected warehouse does not support refrigeration"
    w_min = warehouse.get("temperature_range_min")
    w_max = warehouse.get("temperature_range_max")
    if w_min is None or w_max is None or w_min >= w_max:
        return False, None, "Refrigerated warehouse has no valid temperature range configured"

    eff_min = float(w_min)
    eff_max = float(w_max)

    commodities = list(occupied_cold_produce_types)
    if incoming_produce_type and incoming_produce_type not in commodities:
        commodities.append(incoming_produce_type)

    for p_type in commodities:
        profile = PRODUCE_HANDLING_PROFILES.get(p_type)
        if not profile:
            continue
        p_min = float(profile["min_temp_c"])
        p_max = float(profile["max_temp_c"])
        eff_min = max(eff_min, p_min)
        eff_max = min(eff_max, p_max)
        if eff_min > eff_max:
            if incoming_produce_type == p_type and occupied_cold_produce_types:
                return (
                    False,
                    None,
                    f"Warehouse cold zone ({w_min:g}–{w_max:g}°C) with existing stock "
                    f"({', '.join(occupied_cold_produce_types)}) has no compatible setpoint for "
                    f"{p_type} ({p_min:g}–{p_max:g}°C)",
                )
            return (
                False,
                None,
                f"Warehouse temperature capability ({w_min:g}–{w_max:g}°C) is incompatible with "
                f"{p_type} ({p_min:g}–{p_max:g}°C)",
            )

    if not is_tenth_precision_interval_feasible(eff_min, eff_max):
        return (
            False,
            None,
            f"Shared temperature range ({eff_min:g}–{eff_max:g}°C) has no feasible 0.1°C operating setpoint",
        )
    return True, (eff_min, eff_max), None


async def check_capacity(
    db,
    warehouse_id,
    added_kg,
    cold_storage,
    session,
    *,
    current_user: dict | None = None,
    produce_type: str | None = None,
    enforce_temperature_compatibility: bool = False,
):
    warehouse = (
        await authorize_locked_warehouse(db, warehouse_id, current_user, session)
        if current_user is not None
        else await lock_warehouse(db, warehouse_id, session)
    )
    if warehouse.get("is_active") is False:
        raise ConflictError("Warehouse is inactive")
    capacity = warehouse.get("capacity_kg")
    if capacity is None:
        raise ConflictError("Warehouse capacity must be configured before receiving stock")

    breakdown = await occupied_inventory_breakdown(db, str(warehouse["_id"]), warehouse, session)
    added_g = kilograms_to_grams(added_kg)
    capacity_g = kilograms_to_grams(capacity)
    if breakdown["occupied_g"] + added_g > capacity_g:
        raise ConflictError("Warehouse capacity would be exceeded")

    if cold_storage:
        if not warehouse.get("has_refrigeration"):
            raise ValidationError("Selected warehouse has no refrigeration")
        cold_cap_g = kilograms_to_grams(warehouse.get("cold_storage_capacity_kg") or 0)
        if breakdown["occupied_cold_g"] + added_g > cold_cap_g:
            raise ConflictError("Warehouse cold-storage capacity would be exceeded")
        if enforce_temperature_compatibility:
            ok, _, reason = evaluate_shared_cold_zone(
                warehouse,
                breakdown["occupied_cold_produce_types"],
                incoming_produce_type=produce_type,
            )
            if not ok:
                raise ValidationError(reason or "Warehouse temperature capability is incompatible with produce")
    return warehouse
