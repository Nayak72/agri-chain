"""
One-off idempotent database migration script to backfill missing fields
in legacy documents without modifying user-managed fields like is_active.
Defaults to dry-run; pass --apply to persist updates.
"""
import argparse
import asyncio
from datetime import datetime, timezone
import logging
import os
import sys
import uuid

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from app.db.mongodb import connect_to_mongo, close_mongo_connection, get_database

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("migrate_backfill")


async def run_migration(apply: bool = False):
    logger.info("Starting legacy data backfill inspection (apply=%s)...", apply)
    await connect_to_mongo()
    try:
        db = get_database()
        now = datetime.now(timezone.utc)

        missing_created = await db.produce_catalogue.count_documents({"created_at": {"$exists": False}})
        missing_updated = await db.produce_catalogue.count_documents({"updated_at": {"$exists": False}})
        missing_certs = await db.farms.count_documents({"certifications": {"$exists": False}})
        missing_inv_ids = await db.inventory_items.count_documents(
            {"$or": [{"inventory_id": {"$exists": False}}, {"inventory_id": None}]}
        )

        if not apply:
            logger.info(
                "Dry-run summary: produce_created_at=%d, produce_updated_at=%d, farm_certifications=%d, inventory_id=%d",
                missing_created, missing_updated, missing_certs, missing_inv_ids,
            )
            return {
                "apply": False,
                "produce_created_at": missing_created,
                "produce_updated_at": missing_updated,
                "farm_certifications": missing_certs,
                "inventory_id": missing_inv_ids,
            }

        res1 = await db.produce_catalogue.update_many(
            {"created_at": {"$exists": False}},
            {"$set": {"created_at": now}},
        )
        res2 = await db.produce_catalogue.update_many(
            {"updated_at": {"$exists": False}},
            {"$set": {"updated_at": now}},
        )
        res3 = await db.farms.update_many(
            {"certifications": {"$exists": False}},
            {"$set": {"certifications": []}},
        )

        cursor = db.inventory_items.find({"$or": [{"inventory_id": {"$exists": False}}, {"inventory_id": None}]})
        count = 0
        async for item in cursor:
            wh_prefix = str(item.get("warehouse_id") or "WH")[:6]
            inv_id = f"INV-{wh_prefix}-{uuid.uuid4().hex[:6].upper()}"
            await db.inventory_items.update_one({"_id": item["_id"]}, {"$set": {"inventory_id": inv_id}})
            count += 1

        logger.info(
            "Applied backfill: produce_created=%d, produce_updated=%d, farm_certs=%d, inventory_id=%d",
            res1.modified_count, res2.modified_count, res3.modified_count, count,
        )
        return {
            "apply": True,
            "produce_created_at": res1.modified_count,
            "produce_updated_at": res2.modified_count,
            "farm_certifications": res3.modified_count,
            "inventory_id": count,
        }
    finally:
        await close_mongo_connection()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Backfill missing legacy AgriChain document fields.")
    parser.add_argument("--apply", action="store_true", help="Persist changes (defaults to dry-run).")
    args = parser.parse_args()
    asyncio.run(run_migration(apply=args.apply))
