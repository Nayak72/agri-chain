#!/usr/bin/env python3
"""
Wipe the remote database while preserving the 5 default account logins.

This script will:
1. Keep the 5 default user accounts (admin, farmer1, warehouse1, transporter1, driver1, buyer1)
2. Delete all other data from all collections
3. Reset the database to a clean state with only the default accounts

SAFETY: This script requires confirmation before executing.
"""
import asyncio
import os
import sys
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from app.db.mongodb import connect_to_mongo, close_mongo_connection, get_database
from app.core.config import get_settings

# The 5 default accounts to preserve
DEFAULT_EMAILS = [
    "admin@agrichain.com",
    "farmer1@agrichain.com",
    "warehouse1@agrichain.com",
    "transporter1@agrichain.com",
    "driver1@agrichain.com",
    "buyer1@agrichain.com",
]


async def wipe_database_keep_defaults():
    """Wipe all data except the 5 default user accounts."""
    settings = get_settings()
    
    print("=" * 70)
    print("DATABASE WIPE WARNING")
    print("=" * 70)
    print(f"Environment: {settings.app_env}")
    print(f"Database: {settings.database_name}")
    print(f"MongoDB URI: {settings.mongodb_uri[:50]}...")
    print()
    print("This will DELETE ALL DATA except these 5 default accounts:")
    for email in DEFAULT_EMAILS:
        print(f"  - {email}")
    print()
    print("=" * 70)
    
    # Require explicit confirmation
    confirm = input("Type 'WIPE DATABASE' to confirm (case-sensitive): ")
    if confirm != "WIPE DATABASE":
        print("Cancelled. No changes made.")
        return
    
    print("\nConnecting to database...")
    await connect_to_mongo()
    
    try:
        db = get_database()
        
        # Step 1: Backup the 5 default users
        print("\nStep 1: Backing up default user accounts...")
        default_users = []
        async for user in db.users.find({"email": {"$in": DEFAULT_EMAILS}}):
            default_users.append(user)
        
        print(f"Found {len(default_users)} default accounts to preserve:")
        for user in default_users:
            print(f"  - {user['email']} ({user['role']})")
        
        if len(default_users) != 6:
            print(f"\nWARNING: Expected 6 default accounts but found {len(default_users)}")
            confirm_proceed = input("Continue anyway? (yes/no): ")
            if confirm_proceed.lower() != "yes":
                print("Cancelled.")
                return
        
        # Step 2: Get all collection names
        print("\nStep 2: Identifying collections to wipe...")
        collection_names = await db.list_collection_names()
        # Exclude system collections
        collection_names = [c for c in collection_names if not c.startswith("system.")]
        print(f"Found {len(collection_names)} collections: {', '.join(collection_names)}")
        
        # Step 3: Drop all collections
        print("\nStep 3: Dropping all collections...")
        for collection_name in collection_names:
            count = await db[collection_name].count_documents({})
            await db[collection_name].drop()
            print(f"  ✓ Dropped {collection_name} ({count} documents)")
        
        # Step 4: Restore the 5 default users
        print("\nStep 4: Restoring default user accounts...")
        now = datetime.now(timezone.utc)
        for user in default_users:
            # Update timestamps to current time
            user["updated_at"] = now
            await db.users.insert_one(user)
            print(f"  ✓ Restored {user['email']}")
        
        # Step 5: Create essential indexes (users collection)
        print("\nStep 5: Creating essential indexes...")
        await db.users.create_index("email", unique=True)
        print("  ✓ Created unique index on users.email")
        
        print("\n" + "=" * 70)
        print("DATABASE WIPE COMPLETE")
        print("=" * 70)
        print(f"✓ All data wiped except {len(default_users)} default accounts")
        print("✓ Database is now in clean state")
        print("\nDefault account credentials:")
        print("  - admin@agrichain.com / Admin123!")
        print("  - farmer1@agrichain.com / Farmer123!")
        print("  - warehouse1@agrichain.com / Warehouse123!")
        print("  - transporter1@agrichain.com / Transporter123!")
        print("  - driver1@agrichain.com / Driver123!")
        print("  - buyer1@agrichain.com / Buyer123!")
        print("\nYou can now start the application with a fresh database.")
        print("=" * 70)
        
    except Exception as e:
        print(f"\n❌ ERROR: {e}")
        import traceback
        traceback.print_exc()
        sys.exit(1)
    finally:
        await close_mongo_connection()


if __name__ == "__main__":
    asyncio.run(wipe_database_keep_defaults())
