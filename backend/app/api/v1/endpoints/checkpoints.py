import uuid
from datetime import datetime, timezone
from typing import Optional, List
from bson import ObjectId
from fastapi import APIRouter, Depends, Query
from motor.motor_asyncio import AsyncIOMotorDatabase
from pydantic import BaseModel, ConfigDict, field_validator

from app.core.access import assert_can_view_shipment
from app.core.constants import LedgerEventType, UserRole
from app.core.exceptions import ForbiddenError, ValidationError
from app.core.permissions import get_current_user
from app.db.mongodb import get_database
from app.db.unit_of_work import run_in_txn
from app.schemas.validators import clean_schema_str
from app.services.ledger_service import append_ledger_block
from app.utils.mongo import resolve_doc, to_mongo
from app.utils.serialization import to_response

router = APIRouter()


class CheckpointCreate(BaseModel):
    shipment_id: str
    name: str
    city: str
    model_config = ConfigDict(extra="forbid")

    @field_validator("shipment_id", mode="before")
    @classmethod
    def _clean_sid(cls, v):
        return clean_schema_str(v, "shipment_id", min_length=1, max_length=100)

    @field_validator("name", mode="before")
    @classmethod
    def _clean_name(cls, v):
        return clean_schema_str(v, "name", min_length=2, max_length=160)

    @field_validator("city", mode="before")
    @classmethod
    def _clean_city(cls, v):
        return clean_schema_str(v, "city", min_length=2, max_length=120)


class CheckpointResponse(BaseModel):
    id: str
    checkpoint_id: str
    shipment_id: str
    shipment_public_id: Optional[str] = None
    name: str
    city: str
    recorded_at: datetime
    recorded_by: str
    recorded_by_name: Optional[str] = None


@router.post("", response_model=CheckpointResponse)
async def create_checkpoint(
    checkpoint_data: CheckpointCreate,
    current_user: dict = Depends(get_current_user),
    db: AsyncIOMotorDatabase = Depends(get_database),
):
    if current_user["role"] != UserRole.DRIVER:
        raise ForbiddenError("Only the assigned driver can record checkpoints")

    shipment = await resolve_doc(db.shipments, checkpoint_data.shipment_id, "Shipment", business_key="shipment_id")
    await assert_can_view_shipment(db, current_user, shipment)

    canonical_shipment_id = str(shipment["_id"])
    if shipment.get("status") != "IN_TRANSIT":
        raise ValidationError("Checkpoints can only be recorded in transit")

    checkpoint_id = f"CP-{uuid.uuid4().hex[:8].upper()}"
    now = datetime.now(timezone.utc)

    checkpoint_doc = {
        "checkpoint_id": checkpoint_id,
        "shipment_id": canonical_shipment_id,
        "name": checkpoint_data.name,
        "city": checkpoint_data.city,
        "recorded_by": current_user["sub"],
        "recorded_at": now,
    }

    async def _transaction(session):
        claimed = await db.shipments.update_one(
            {"_id": shipment["_id"], "status": "IN_TRANSIT"},
            {"$set": {"updated_at": now}},
            session=session,
        )
        if claimed.matched_count == 0:
            raise ValidationError("Shipment is no longer in transit")
        result = await db.route_checkpoints.insert_one(to_mongo(checkpoint_doc), session=session)
        checkpoint_doc["_id"] = result.inserted_id

        await append_ledger_block(
            db,
            event_type=LedgerEventType.CHECKPOINT_RECORDED,
            entity_type="SHIPMENT",
            entity_id=canonical_shipment_id,
            actor_id=current_user["sub"],
            actor_role=current_user["role"],
            event_summary=f"Checkpoint {checkpoint_data.name} created for shipment {shipment.get('shipment_id')}",
            payload={
                "checkpoint_id": checkpoint_id,
                "name": checkpoint_data.name,
                "city": checkpoint_data.city,
            },
            session=session,
        )

    await run_in_txn(_transaction)
    checkpoint_doc["shipment_public_id"] = shipment.get("shipment_id")
    return to_response(CheckpointResponse, checkpoint_doc)


@router.get("", response_model=List[CheckpointResponse])
async def list_checkpoints(
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    shipment_id: Optional[str] = None,
    current_user: dict = Depends(get_current_user),
    db: AsyncIOMotorDatabase = Depends(get_database),
):
    if not shipment_id:
        raise ValidationError("shipment_id is required")
    shipment = await resolve_doc(db.shipments, shipment_id, "Shipment", business_key="shipment_id")
    await assert_can_view_shipment(db, current_user, shipment)
    query = {"shipment_id": str(shipment["_id"])}

    checkpoints = await db.route_checkpoints.find(query).sort([("recorded_at", 1), ("_id", 1)]).skip((page - 1) * page_size).limit(page_size).to_list(page_size)
    actor_oids = [ObjectId(c["recorded_by"]) for c in checkpoints if ObjectId.is_valid(c.get("recorded_by", ""))]
    actors = {str(u["_id"]): u.get("full_name") for u in await db.users.find({"_id": {"$in": actor_oids}}, {"full_name": 1}).to_list(None)} if actor_oids else {}
    return [
        to_response(
            CheckpointResponse,
            {**c, "shipment_public_id": shipment.get("shipment_id"), "recorded_by_name": actors.get(c.get("recorded_by"))},
        )
        for c in checkpoints
    ]


@router.get("/{checkpoint_id}", response_model=CheckpointResponse)
async def get_checkpoint(
    checkpoint_id: str,
    current_user: dict = Depends(get_current_user),
    db: AsyncIOMotorDatabase = Depends(get_database),
):
    checkpoint = await resolve_doc(db.route_checkpoints, checkpoint_id, "Checkpoint", business_key="checkpoint_id")
    shipment = await resolve_doc(db.shipments, checkpoint["shipment_id"], "Shipment", business_key="shipment_id")
    await assert_can_view_shipment(db, current_user, shipment)

    actor_name = None
    if ObjectId.is_valid(checkpoint.get("recorded_by", "")):
        user = await db.users.find_one({"_id": ObjectId(checkpoint["recorded_by"])}, {"full_name": 1})
        actor_name = user.get("full_name") if user else None
    return to_response(
        CheckpointResponse,
        {**checkpoint, "shipment_public_id": shipment.get("shipment_id"), "recorded_by_name": actor_name},
    )
