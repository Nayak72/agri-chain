from typing import List, Optional
from bson import ObjectId
from motor.motor_asyncio import AsyncIOMotorDatabase
from app.core.constants import UserRole
from app.core.exceptions import ForbiddenError, NotFoundError


async def get_transporter_for_user(db: AsyncIOMotorDatabase, user: any, require_approved: bool = True) -> dict:
    """Resolve transporter profile for the authenticated user (user dict or user_id string)."""
    user_id = user if isinstance(user, str) else (user.get("sub") if isinstance(user, dict) else str(user))
    role = user.get("role") if isinstance(user, dict) else None
    
    if role == UserRole.ADMIN:
        return None

    transporter = await db.transporters.find_one({"user_id": user_id})
    if not transporter:
        raise ForbiddenError("No transporter profile linked to this user account")

    if require_approved:
        if transporter.get("approval_status") != "APPROVED" or not transporter.get("is_active", True):
            raise ForbiddenError("Transporter account is not approved or is inactive")

    return transporter


async def claim_operational_user(db, user_id, roles, session):
    if not user_id or not ObjectId.is_valid(str(user_id)):
        raise ForbiddenError("User role or account eligibility changed")
    result = await db.users.update_one(
        {"_id": ObjectId(user_id), "role": {"$in": roles},
         "is_active": {"$ne": False}, "is_approved": {"$ne": False}},
        {"$inc": {"assignment_version": 1}}, session=session)
    if not result.matched_count:
        raise ForbiddenError("User role or account eligibility changed")


async def claim_operational_carrier(db, carrier_id, session):
    if not carrier_id or not ObjectId.is_valid(str(carrier_id)):
        raise ForbiddenError("Carrier is no longer active and approved")
    result = await db.transporters.update_one(
        {"_id": ObjectId(carrier_id), "approval_status": "APPROVED", "is_active": {"$ne": False}},
        {"$inc": {"assignment_version": 1}}, session=session)
    if not result.matched_count:
        raise ForbiddenError("Carrier is no longer active and approved")


async def carrier_operations_allowed(db, user):
    if user.get("role") != UserRole.TRANSPORTER:
        return True
    carrier = await get_transporter_for_user(db, user, require_approved=False)
    return carrier.get("approval_status") == "APPROVED" and carrier.get("is_active", True)


async def assert_carrier_operational(db, user):
    if not await carrier_operations_allowed(db, user):
        raise ForbiddenError("Carrier operations are suspended. Contact an administrator for shipment recovery.")


async def get_driver_for_user(db: AsyncIOMotorDatabase, user: any) -> dict:
    """Resolve driver record linked to the authenticated user account (user dict or user_id string)."""
    user_id = user if isinstance(user, str) else (user.get("sub") if isinstance(user, dict) else str(user))
    role = user.get("role") if isinstance(user, dict) else None

    if role == UserRole.ADMIN:
        return None

    driver = await db.drivers.find_one({"user_id": user_id})
    if not driver:
        raise ForbiddenError("No driver profile linked to this user account")

    return driver


async def get_warehouses_for_user(db: AsyncIOMotorDatabase, user: any) -> List[str]:
    """Return all warehouse string IDs owned/managed by the user (user dict or user_id string)."""
    user_id = user if isinstance(user, str) else (user.get("sub") if isinstance(user, dict) else str(user))
    role = user.get("role") if isinstance(user, dict) else None

    if role == UserRole.ADMIN:
        warehouses = await db.warehouses.find({}, {"_id": 1}).to_list(1000)
    else:
        warehouses = await db.warehouses.find({"manager_id": user_id}, {"_id": 1}).to_list(1000)
    return [str(w["_id"]) for w in warehouses]


async def assert_can_view_shipment(db: AsyncIOMotorDatabase, user: dict, shipment: dict) -> None:
    """Unified shipment authorization check across endpoints."""
    role = user.get("role")
    user_id = user.get("sub")

    if role == UserRole.ADMIN:
        return

    if role == UserRole.FARMER:
        if shipment.get("farmer_id") != user_id:
            raise ForbiddenError("Not authorized to view this shipment")
        return

    if role == UserRole.BUYER:
        if shipment.get("buyer_id") != user_id:
            raise ForbiddenError("Not authorized to view this shipment")
        return

    if role == UserRole.TRANSPORTER:
        transporter = await db.transporters.find_one({"user_id": user_id})
        if not transporter or shipment.get("transporter_id") != str(transporter["_id"]):
            raise ForbiddenError("Shipment does not belong to your transport company")
        return

    if role == UserRole.DRIVER:
        driver = await get_driver_for_user(db, user)
        if shipment.get("driver_id") != str(driver["_id"]):
            raise ForbiddenError("You are not the assigned driver for this shipment")
        return

    if role == UserRole.WAREHOUSE_MANAGER:
        warehouse_ids = await get_warehouses_for_user(db, user)
        inventory = await db.inventory_items.find_one({
            "warehouse_id": {"$in": warehouse_ids},
            "batch_id": {"$in": shipment.get("batch_ids", [])},
        })
        if inventory:
            return
        raise ForbiddenError("Shipment does not contain stock from your warehouse")

    raise ForbiddenError("Role not permitted to view this shipment")


async def shipment_scope(db, user: dict) -> dict:
    """Build a default-deny Mongo filter for shipments visible to a user."""
    role, user_id = user.get("role"), user.get("sub")
    if role == UserRole.ADMIN:
        return {}
    if role == UserRole.FARMER:
        return {"farmer_id": user_id}
    if role == UserRole.BUYER:
        return {"buyer_id": user_id}
    if role == UserRole.TRANSPORTER:
        transporter = await db.transporters.find_one({"user_id": user_id})
        return {"transporter_id": str(transporter["_id"])} if transporter else {"_id": {"$in": []}}
    if role == UserRole.DRIVER:
        driver = await db.drivers.find_one({"user_id": user_id})
        return {"driver_id": str(driver["_id"])} if driver else {"_id": {"$in": []}}
    if role == UserRole.WAREHOUSE_MANAGER:
        warehouses = await db.warehouses.find({"manager_id": user_id}, {"_id": 1}).to_list(None)
        inventories = await db.inventory_items.find({"warehouse_id": {"$in": [str(w["_id"]) for w in warehouses]}}, {"batch_id": 1}).to_list(None)
        return {"batch_ids": {"$in": list({i["batch_id"] for i in inventories if i.get("batch_id")})}}
    raise ForbiddenError("Role not permitted to view shipments")


async def shipment_reference_scope(db, user: dict) -> dict:
    """Filter related records by authorized canonical or public shipment ID."""
    if user.get("role") == UserRole.ADMIN:
        return {}
    scope = await shipment_scope(db, user)
    shipments = await db.shipments.find(scope, {"_id": 1, "shipment_id": 1}).to_list(None)
    ids = [identifier for shipment in shipments for identifier in (str(shipment["_id"]), shipment.get("shipment_id")) if identifier]
    return {"shipment_id": {"$in": ids}}
