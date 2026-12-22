import argparse
import asyncio
import getpass
import sys
from datetime import datetime, timezone

from app.core.config import get_settings
from app.core.exceptions import ValidationError
from app.core.security import get_password_hash
from app.db.mongodb import close_mongo_connection, connect_to_mongo, get_database
from app.schemas.validators import normalize_email, validate_password_policy
from app.services.auth_service import revoke_user_sessions


async def create_admin(email: str, password: str) -> None:
    await connect_to_mongo()
    db = get_database()
    now = datetime.now(timezone.utc)
    await db.users.update_one(
        {"email": email},
        {"$set": {"password_hash": get_password_hash(password), "role": "ADMIN",
                  "is_active": True, "is_approved": True, "updated_at": now},
         "$inc": {"token_version": 1},
         "$setOnInsert": {"email": email, "full_name": "AgriChain Administrator", "phone": None, "created_at": now}},
        upsert=True,
    )
    await close_mongo_connection()
    print(f"Admin ready: {email}")


async def reset_admin_password(db, email: str, password: str) -> None:
    """Only rotate an existing administrator's password. Never upsert or grant access."""
    previous = await db.users.find_one_and_update(
        {"email": normalize_email(email), "role": "ADMIN", "is_active": True, "is_approved": True},
        {"$set": {"password_hash": get_password_hash(validate_password_policy(password)),
                  "updated_at": datetime.now(timezone.utc)},
         "$inc": {"token_version": 1}},
        projection={"_id": 1, "token_version": 1},
    )
    if not previous:
        raise SystemExit("No active, approved admin matched in this database. No changes made.")
    await revoke_user_sessions(db, str(previous["_id"]), previous.get("token_version", 0), "password_changed")


async def prompt_admin_reset(email: str) -> None:
    if not sys.stdin.isatty():
        raise SystemExit("Use an interactive terminal to reset an admin password.")
    try:
        email = normalize_email(email)
        print(f"Resetting {email} in {get_settings().database_name} will sign out all sessions for this admin.")
        password = validate_password_policy(getpass.getpass("New admin password: "))
        if password != getpass.getpass("Confirm new password: "):
            raise SystemExit("Passwords do not match. No changes made.")
        await connect_to_mongo()
        await reset_admin_password(get_database(), email, password)
    except ValidationError as exc:
        raise SystemExit(exc.message) from None
    finally:
        await close_mongo_connection()
    print("Admin password updated. Sign in again with the new password.")


def main() -> None:
    parser = argparse.ArgumentParser(description="AgriChain administration CLI")
    subparsers = parser.add_subparsers(dest="command", required=True)
    subparsers.add_parser("create-admin")
    reset = subparsers.add_parser("reset-admin-password", help="Rotate an existing active admin's password")
    reset.add_argument("email")
    args = parser.parse_args()
    if args.command == "reset-admin-password":
        asyncio.run(prompt_admin_reset(args.email))
        return
    if args.command == "create-admin":
        settings = get_settings()
        email = settings.admin_email or input("Admin email: ").strip()
        password = settings.admin_password or getpass.getpass("Admin password: ")
        if len(password) < 8:
            raise SystemExit("Admin password must be at least 8 characters")
        asyncio.run(create_admin(email, password))


if __name__ == "__main__":
    main()
