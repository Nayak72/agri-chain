#!/usr/bin/env python3
"""Non-destructively stop orphaned RUNNING/PAUSED simulation sessions for non-IN_TRANSIT shipments."""
import argparse
import asyncio
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from app.core.config import get_settings
from app.db.mongodb import connect_to_mongo, close_mongo_connection, get_database
from app.services.simulation_worker import reconcile_orphaned_simulation_sessions


async def run(apply: bool = False) -> int:
    settings = get_settings()
    test_uri = os.getenv("TEST_MONGODB_URI")
    if test_uri:
        settings.mongodb_uri = test_uri
        settings.database_name = os.getenv("TEST_DATABASE_NAME", "agri_chain_test")
    await connect_to_mongo()
    try:
        summary = await reconcile_orphaned_simulation_sessions(get_database(), dry_run=not apply)
        mode = "APPLY" if apply else "DRY-RUN"
        print(
            f"[{mode}] Checked {summary['checked']} active/paused sessions; "
            f"orphaned={summary['orphaned']}, stopped={summary['stopped']}"
        )
        if summary["session_ids"]:
            print("Affected sessions:", ", ".join(summary["session_ids"]))
        return 0
    finally:
        await close_mongo_connection()


def main() -> int:
    parser = argparse.ArgumentParser(description="Reconcile orphaned cold-chain simulation sessions")
    parser.add_argument("--apply", action="store_true", help="Persist STOPPED state for orphaned sessions")
    args = parser.parse_args()
    return asyncio.run(run(apply=args.apply))


if __name__ == "__main__":
    raise SystemExit(main())
