#!/usr/bin/env python3
"""Non-destructive diagnostic report for AgriChain data & index compatibility."""
import asyncio
import json
import os
import sys
from decimal import Decimal, InvalidOperation

from bson import ObjectId

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from app.core.config import get_settings
from app.core.constants import PRODUCE_HANDLING_PROFILES
from app.db.mongodb import close_mongo_connection, connect_to_mongo, get_database


def _is_whole_grams(val) -> bool:
    if val is None or isinstance(val, bool):
        return False
    try:
        dec = Decimal(str(val))
        return dec.is_finite() and dec >= 0 and (dec * 1000) == (dec * 1000).to_integral_value()
    except (InvalidOperation, ValueError, TypeError):
        return False


def _is_blank_or_null(val) -> bool:
    return val is None or (isinstance(val, str) and not val.strip())


async def audit_database(db) -> dict:
    report = {
        "non_whole_gram_records": [],
        "null_or_blank_mandatory_fields": [],
        "unnormalized_batch_refs": [],
        "unnormalized_warehouse_refs": [],
        "incompatible_warehouse_temperatures": [],
        "invalid_booking_temperatures": [],
        "legacy_shelf_life_string_dates": [],
        "incompatible_indexes": [],
    }

    async for batch in db.produce_batches.find({}):
        if not _is_whole_grams(batch.get("initial_quantity_kg")) or float(batch.get("initial_quantity_kg") or 0) <= 0:
            report["non_whole_gram_records"].append({"collection": "produce_batches", "id": str(batch["_id"]), "value": batch.get("initial_quantity_kg")})
        if isinstance(batch.get("estimated_shelf_life_end"), str):
            report["legacy_shelf_life_string_dates"].append({"id": str(batch["_id"]), "batch_id": batch.get("batch_id"), "value": batch.get("estimated_shelf_life_end")})

    for coll_name, fields in (
        ("farms", ("name", "city", "state", "pincode")),
        ("produce_catalogue", ("name", "category", "unit")),
        ("freight_bookings", ("pickup_city", "pickup_state", "destination_city", "destination_state", "requested_pickup_date", "required_delivery_date")),
        ("drivers", ("name", "phone", "city", "state")),
        ("transporters", ("company_name", "contact_person", "email", "phone", "address", "city", "state", "pincode")),
        ("warehouses", ("name", "city", "state")),
    ):
        async for doc in db[coll_name].find({}):
            bad = [f for f in fields if _is_blank_or_null(doc.get(f))]
            if bad:
                report["null_or_blank_mandatory_fields"].append({"collection": coll_name, "id": str(doc["_id"]), "fields": bad})

    async for booking in db.freight_bookings.find({}):
        if not _is_whole_grams(booking.get("cargo_quantity_kg")):
            report["non_whole_gram_records"].append({"collection": "freight_bookings", "id": str(booking["_id"]), "value": booking.get("cargo_quantity_kg")})
        for bid in booking.get("batch_ids", []):
            if not ObjectId.is_valid(str(bid)):
                report["unnormalized_batch_refs"].append({"collection": "freight_bookings", "id": str(booking["_id"]), "batch_ref": bid})
        if booking.get("refrigeration_required"):
            t_min, t_max = booking.get("temperature_min"), booking.get("temperature_max")
            if t_min is None or t_max is None or t_min >= t_max:
                report["invalid_booking_temperatures"].append({"id": str(booking["_id"]), "range": [t_min, t_max]})

    async for shipment in db.shipments.find({}):
        for bid in shipment.get("batch_ids", []):
            if not ObjectId.is_valid(str(bid)):
                report["unnormalized_batch_refs"].append({"collection": "shipments", "id": str(shipment["_id"]), "batch_ref": bid})

    async for rec in db.warehouse_receipts.find({}):
        if rec.get("warehouse_id") and not ObjectId.is_valid(str(rec["warehouse_id"])):
            report["unnormalized_warehouse_refs"].append({"collection": "warehouse_receipts", "id": str(rec["_id"]), "warehouse_id": rec.get("warehouse_id")})

    async for veh in db.vehicles.find({}):
        if not _is_whole_grams(veh.get("max_payload_kg")):
            report["non_whole_gram_records"].append({"collection": "vehicles", "id": str(veh["_id"]), "value": veh.get("max_payload_kg")})

    async for wh in db.warehouses.find({}):
        wh_id = str(wh["_id"])
        w_min, w_max = wh.get("temperature_range_min"), wh.get("temperature_range_max")
        cold_items = await db.inventory_items.find({"warehouse_id": wh_id, "cold_storage": True, "available_kg": {"$gt": 0}}).to_list(None)
        if cold_items and (not wh.get("has_refrigeration") or w_min is None or w_max is None):
            report["incompatible_warehouse_temperatures"].append({"warehouse_id": wh_id, "reason": "Cold stock in warehouse without refrigeration or temp range"})
            continue
        if cold_items and w_min is not None and w_max is not None:
            eff_min, eff_max = float(w_min), float(w_max)
            for item in cold_items:
                prof = PRODUCE_HANDLING_PROFILES.get(item.get("produce_type"))
                if prof:
                    eff_min = max(eff_min, float(prof["min_temp_c"]))
                    eff_max = min(eff_max, float(prof["max_temp_c"]))
            if eff_min > eff_max:
                report["incompatible_warehouse_temperatures"].append({"warehouse_id": wh_id, "effective_range": [eff_min, eff_max]})

    return report


async def main() -> int:
    settings = get_settings()
    test_uri = os.getenv("TEST_MONGODB_URI")
    if test_uri:
        settings.mongodb_uri = test_uri
        settings.database_name = os.getenv("TEST_DATABASE_NAME", "agri_chain_test")
    await connect_to_mongo()
    try:
        report = await audit_database(get_database())
        print(json.dumps(report, indent=2, default=str))
        return 0
    finally:
        await close_mongo_connection()


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
