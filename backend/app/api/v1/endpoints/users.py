from datetime import datetime, timezone
from typing import Literal, Optional, List
from bson import ObjectId
from fastapi import APIRouter, Depends, Query
from motor.motor_asyncio import AsyncIOMotorDatabase
from pydantic import BaseModel, Field, ConfigDict

from app.core.constants import LedgerEventType, UserRole
from app.core.exceptions import ConflictError, ForbiddenError, NotFoundError, ValidationError
from app.core.permissions import get_current_admin_user
from app.db.mongodb import get_database
from app.db.unit_of_work import run_in_txn
from app.schemas.validators import escape_search, normalize_phone, validate_patch_payload
from app.services.auth_service import revoke_user_sessions
from app.services.ledger_service import append_ledger_block

router = APIRouter()


class UserUpdate(BaseModel):
    full_name: Optional[str] = Field(None)
    phone: Optional[str] = Field(None)
    is_active: Optional[bool] = None
    is_approved: Optional[Literal[False]] = None  # Granting approval uses the audited /approve action.
    role: Optional[UserRole] = None
    reason: str = Field(..., min_length=1, max_length=500)
    model_config = ConfigDict(extra="forbid")


class UserStatusChange(BaseModel):
    reason: str = Field(..., min_length=1, max_length=500)
    model_config = ConfigDict(extra="forbid")


class UserListResponse(BaseModel):
    users: List[dict]
    total: int
    page: int
    page_size: int
    active_count: int
    pending_approval_count: int


@router.get("", response_model=UserListResponse)
async def list_users(
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    role: Optional[UserRole] = None,
    is_active: Optional[bool] = None,
    search: Optional[str] = None,
    current_user: dict = Depends(get_current_admin_user),
    db: AsyncIOMotorDatabase = Depends(get_database),
):
    query = {}
    if role:
        query["role"] = role.value if hasattr(role, "value") else str(role)
    if is_active is not None:
        query["is_active"] = is_active
    escaped = escape_search(search)
    if escaped:
        query["$or"] = [
            {"full_name": {"$regex": escaped, "$options": "i"}},
            {"email": {"$regex": escaped, "$options": "i"}},
        ]

    total = await db.users.count_documents(query)
    active_count = await db.users.count_documents({"$and": [query, {"is_active": {"$ne": False}}]})
    pending_approval_count = await db.users.count_documents({"$and": [query, {"is_approved": False}]})
    users = await db.users.find(query).sort("created_at", -1).skip((page - 1) * page_size).limit(page_size).to_list(page_size)

    return UserListResponse(
        users=[{
            "id": str(u["_id"]),
            "email": u["email"],
            "full_name": u.get("full_name", ""),
            "phone": u.get("phone"),
            "role": u["role"],
            "is_active": u.get("is_active", True),
            "is_approved": u.get("is_approved", True),
            "created_at": u.get("created_at"),
            "updated_at": u.get("updated_at"),
        } for u in users],
        total=total,
        page=page,
        page_size=page_size,
        active_count=active_count,
        pending_approval_count=pending_approval_count,
    )


@router.get("/{user_id}")
async def get_user(
    user_id: str,
    current_user: dict = Depends(get_current_admin_user),
    db: AsyncIOMotorDatabase = Depends(get_database),
):
    if not ObjectId.is_valid(user_id):
        raise ValidationError("Invalid user ID")

    user = await db.users.find_one({"_id": ObjectId(user_id)})
    if not user:
        raise NotFoundError("User", user_id)

    return {
        "id": str(user["_id"]),
        "email": user["email"],
        "full_name": user.get("full_name", ""),
        "phone": user.get("phone"),
        "role": user["role"],
        "is_active": user.get("is_active", True),
        "is_approved": user.get("is_approved", True),
        "created_at": user.get("created_at"),
        "updated_at": user.get("updated_at"),
    }


@router.patch("/{user_id}")
async def update_user(
    user_id: str,
    user_data: UserUpdate,
    current_user: dict = Depends(get_current_admin_user),
    db: AsyncIOMotorDatabase = Depends(get_database),
):
    if not ObjectId.is_valid(user_id):
        raise ValidationError("Invalid user ID")

    raw_update = user_data.model_dump(exclude_unset=True)
    reason = (raw_update.pop("reason", "") or "").strip()
    if not reason:
        raise ValidationError("A reason is required for administrative changes")
    update_data = validate_patch_payload(
        raw_update,
        required_fields={"full_name", "is_active", "role"},
        nullable_fields={"phone"},
        string_fields={"full_name": (2, 100), "phone": (0, 30)},
    )
    if "phone" in update_data and update_data["phone"] is not None:
        update_data["phone"] = normalize_phone(update_data["phone"], required=False, schema_mode=False)

    now = datetime.now(timezone.utc)

    async def transaction(session):
        target = await db.users.find_one({"_id": ObjectId(user_id)}, session=session)
        if not target:
            raise NotFoundError("User", user_id)
        target_role = str(target.get("role", "")).strip().upper()
        role_changed = "role" in update_data and update_data["role"] != target_role
        if role_changed and (user_id == current_user["sub"] or target_role == UserRole.ADMIN or update_data["role"] == UserRole.ADMIN):
            raise ForbiddenError("Administrator roles cannot be assigned or changed through this operation")
        if role_changed:
            resource_checks = (
                (db.farms, {"farmer_id": user_id}),
                (db.warehouses, {"manager_id": user_id}),
                (db.transporters, {"user_id": user_id}),
                (db.drivers, {"user_id": user_id}),
                (db.purchase_orders, {"$or": [{"buyer_id": user_id}, {"seller_id": user_id}],
                                      "status": {"$in": ["PLACED", "ACCEPTED"]}}),
                (db.shipments, {"$or": [{"buyer_id": user_id}, {"farmer_id": user_id}, {"driver_user_id": user_id}],
                                "status": {"$in": ["DRIVER_ASSIGNED", "LOADED", "DISPATCHED", "IN_TRANSIT", "ARRIVED_AT_DESTINATION", "OUT_FOR_DELIVERY"]}}),
                (db.simulation_sessions, {"created_by": user_id, "state": {"$in": ["RUNNING", "PAUSED"]}}),
            )
            for collection, query in resource_checks:
                if await collection.find_one(query, {"_id": 1}, session=session):
                    raise ConflictError("Reassign or close the user's operational resources before changing their role")
        disabled = update_data.get("is_active") is False
        unapproved = update_data.get("is_approved") is False
        if (disabled or unapproved) and (str(target["_id"]) == current_user["sub"] or target_role == UserRole.ADMIN):
            raise ForbiddenError("Administrator accounts cannot be deactivated through this operation")

        merged_name = update_data.get("full_name", target.get("full_name"))
        if not isinstance(merged_name, str) or not (2 <= len(merged_name.strip()) <= 100):
            raise ValidationError("full_name must contain between 2 and 100 non-whitespace characters")

        before = {key: target.get(key) for key in update_data}
        after = {key: (value.value if hasattr(value, "value") else value) for key, value in update_data.items()}

        update_ops: dict = {"$set": {**after, "updated_at": now}}
        # Account-wide revocation on suspension or role change
        if role_changed or disabled or unapproved:
            update_ops["$inc"] = {"token_version": 1}

        result = await db.users.update_one({"_id": target["_id"]}, update_ops, session=session)
        if result.matched_count != 1:
            raise NotFoundError("User", user_id)
        if "$inc" in update_ops:
            cause = "disabled" if disabled else "approval_revoked" if unapproved else "role_changed"
            await revoke_user_sessions(db, str(target["_id"]), target.get("token_version", 0), cause, session=session)
        audit = {
            "user_id": user_id,
            "actor_id": current_user["sub"],
            "actor_role": current_user["role"],
            "reason": reason,
            "previous": before,
            "updated": after,
            "created_at": now,
        }
        await db.admin_audit_events.insert_one(audit.copy(), session=session)
        await append_ledger_block(
            db, event_type=LedgerEventType.USER_PROFILE_UPDATED, entity_type="USER", entity_id=user_id,
            actor_id=current_user["sub"], actor_role=current_user["role"],
            event_summary="Administrator updated user profile",
            payload={"user_id": user_id, "reason": reason, "previous": before, "updated": after},
            session=session,
        )

    await run_in_txn(transaction)
    return {"message": "User updated successfully"}


@router.get("/{user_id}/audit-history")
async def user_audit_history(
    user_id: str,
    current_user: dict = Depends(get_current_admin_user),
    db: AsyncIOMotorDatabase = Depends(get_database),
):
    if not ObjectId.is_valid(user_id):
        raise ValidationError("Invalid user ID")
    events = await db.admin_audit_events.find({"user_id": user_id}, {"_id": 0}).sort("created_at", -1).limit(100).to_list(100)
    actor_oids = [ObjectId(e["actor_id"]) for e in events if ObjectId.is_valid(e.get("actor_id", ""))]
    actors = {str(u["_id"]): u.get("full_name") for u in await db.users.find({"_id": {"$in": actor_oids}}, {"full_name": 1}).to_list(None)} if actor_oids else {}
    return [{**e, "actor_name": actors.get(e.get("actor_id"))} for e in events]


@router.post("/{user_id}/approve")
async def approve_user(
    user_id: str,
    current_user: dict = Depends(get_current_admin_user),
    db: AsyncIOMotorDatabase = Depends(get_database),
):
    if not ObjectId.is_valid(user_id):
        raise ValidationError("Invalid user ID")

    now = datetime.now(timezone.utc)

    async def approve_transaction(session):
        result = await db.users.update_one(
            {"_id": ObjectId(user_id), "is_approved": {"$ne": True}},
            {"$set": {"is_approved": True, "updated_at": now}},
            session=session,
        )
        if result.matched_count == 0:
            raise NotFoundError("Unapproved user", user_id)
        await append_ledger_block(
            db, event_type=LedgerEventType.USER_APPROVED,
            entity_type="USER", entity_id=user_id,
            actor_id=current_user["sub"], actor_role=current_user["role"],
            event_summary="User approved", payload={"user_id": user_id}, session=session,
        )

    await run_in_txn(approve_transaction)
    return {"message": "User approved successfully"}


@router.post("/{user_id}/suspend")
async def suspend_user(
    user_id: str,
    change: UserStatusChange,
    current_user: dict = Depends(get_current_admin_user),
    db: AsyncIOMotorDatabase = Depends(get_database),
):
    await update_user(user_id, UserUpdate(is_active=False, reason=change.reason), current_user, db)
    return {"message": "User suspended successfully"}


@router.post("/{user_id}/activate")
async def activate_user(
    user_id: str,
    change: UserStatusChange,
    current_user: dict = Depends(get_current_admin_user),
    db: AsyncIOMotorDatabase = Depends(get_database),
):
    await update_user(user_id, UserUpdate(is_active=True, reason=change.reason), current_user, db)
    return {"message": "User activated successfully"}
