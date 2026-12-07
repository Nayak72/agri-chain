from datetime import datetime, timezone
from typing import Optional, List
import math
import uuid
from bson import ObjectId
from fastapi import APIRouter, Depends, Query
from motor.motor_asyncio import AsyncIOMotorDatabase
from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.core.access import claim_operational_carrier
from app.core.constants import FreightBookingStatus, LedgerEventType, UserRole, VehicleCategory
from app.core.exceptions import ConflictError, ForbiddenError, NotFoundError, ValidationError
from app.core.permissions import get_current_user
from app.db.mongodb import get_database
from app.db.unit_of_work import run_in_txn
from app.schemas.validators import clean_schema_str, parse_strict_int
from app.services.ledger_service import append_ledger_block
from app.utils.mongo import resolve_doc, to_mongo
from app.utils.serialization import to_response

router = APIRouter()


class FreightQuotationCreate(BaseModel):
    booking_id: str
    proposed_vehicle_category: VehicleCategory
    freight_base_charge_paise: int = Field(..., ge=0)
    fuel_surcharge_paise: int = Field(0, ge=0)
    planned_distance_km: float = Field(..., gt=0, le=100_000, allow_inf_nan=False)
    estimated_transit_hours: float = Field(..., gt=0, le=8_760, allow_inf_nan=False)
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    @field_validator("booking_id", mode="before")
    @classmethod
    def _clean_bid(cls, v):
        return clean_schema_str(v, "booking_id", min_length=1, max_length=100)

    @field_validator("freight_base_charge_paise", "fuel_surcharge_paise", mode="before")
    @classmethod
    def _strict_paise(cls, v, info):
        return parse_strict_int(v, min_value=0, max_value=10_000_000_000, field_name=info.field_name)

    @field_validator("planned_distance_km", "estimated_transit_hours")
    @classmethod
    def _finite_positive(cls, v, info):
        if isinstance(v, bool) or not math.isfinite(v) or v <= 0:
            raise ValueError(f"{info.field_name} must be a finite positive number")
        return v


class FreightQuotationAccept(BaseModel):
    quotation_id: str
    model_config = ConfigDict(extra="forbid")


class FreightQuotationResponse(BaseModel):
    id: str
    quotation_id: str
    booking_id: str
    booking_public_id: Optional[str] = None
    pickup_city: Optional[str] = None
    destination_city: Optional[str] = None
    transporter_id: str
    transporter_public_id: Optional[str] = None
    transporter_name: Optional[str] = None
    proposed_vehicle_category: str
    freight_base_charge_paise: int
    fuel_surcharge_paise: int = 0
    total_freight_charge_paise: int
    planned_distance_km: float
    estimated_transit_hours: float
    status: str
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None


def generate_quotation_id() -> str:
    return f"FQ-{uuid.uuid4().hex[:10].upper()}"


async def _enrich_quotations(db: AsyncIOMotorDatabase, quotes: list[dict]) -> list[dict]:
    if not quotes:
        return []
    b_oids = list({ObjectId(q["booking_id"]) for q in quotes if ObjectId.is_valid(str(q.get("booking_id") or ""))})
    t_oids = list({ObjectId(q["transporter_id"]) for q in quotes if ObjectId.is_valid(str(q.get("transporter_id") or ""))})
    b_map = {str(b["_id"]): b for b in await db.freight_bookings.find({"_id": {"$in": b_oids}}, {"booking_id": 1, "pickup_city": 1, "destination_city": 1}).to_list(None)} if b_oids else {}
    t_map = {str(t["_id"]): t for t in await db.transporters.find({"_id": {"$in": t_oids}}, {"transporter_id": 1, "company_name": 1}).to_list(None)} if t_oids else {}
    out = []
    for q in quotes:
        b = b_map.get(q.get("booking_id"))
        t = t_map.get(q.get("transporter_id"))
        out.append({
            **q,
            "booking_public_id": b.get("booking_id") if b else None,
            "pickup_city": b.get("pickup_city") if b else None,
            "destination_city": b.get("destination_city") if b else None,
            "transporter_public_id": t.get("transporter_id") if t else None,
            "transporter_name": t.get("company_name") if t else None,
        })
    return out


@router.post("", response_model=FreightQuotationResponse)
async def create_freight_quotation(
    quotation_data: FreightQuotationCreate,
    current_user: dict = Depends(get_current_user),
    db: AsyncIOMotorDatabase = Depends(get_database),
):
    if current_user["role"] != UserRole.TRANSPORTER:
        raise ForbiddenError("Only transporters can submit quotations")

    transporter = await db.transporters.find_one({"user_id": current_user["sub"]})
    if not transporter:
        raise NotFoundError("Transporter profile", current_user["sub"])

    if transporter.get("approval_status") != "APPROVED" or not transporter.get("is_active", True):
        raise ForbiddenError("Transporter must be active and approved to quote")
    t_id = str(transporter["_id"])

    booking = await resolve_doc(db.freight_bookings, quotation_data.booking_id, "Freight Booking", business_key="booking_id")
    allowed_statuses = [
        FreightBookingStatus.REQUESTED.value,
        FreightBookingStatus.QUOTATION_PENDING.value,
        FreightBookingStatus.QUOTED.value,
        FreightBookingStatus.REQUESTED,
        FreightBookingStatus.QUOTATION_PENDING,
        FreightBookingStatus.QUOTED,
    ]
    if booking["status"] not in allowed_statuses:
        raise ValidationError(f"Booking is not accepting quotations (status: {booking['status']})")

    if quotation_data.proposed_vehicle_category != booking.get("preferred_vehicle_category"):
        raise ValidationError("Quotation vehicle category must match the booking")
    existing = await db.freight_quotations.find_one({
        "booking_id": str(booking["_id"]),
        "transporter_id": t_id,
        "status": {"$in": ["SUBMITTED", "ACCEPTED"]},
    })
    if existing:
        raise ConflictError("An active quotation has already been submitted for this booking by your company")

    total_charge = quotation_data.freight_base_charge_paise + quotation_data.fuel_surcharge_paise
    quotation_id = generate_quotation_id()
    while await db.freight_quotations.find_one({"quotation_id": quotation_id}):
        quotation_id = generate_quotation_id()

    now = datetime.now(timezone.utc)
    quotation_doc = {
        "quotation_id": quotation_id,
        "booking_id": str(booking["_id"]),
        "transporter_id": t_id,
        "proposed_vehicle_category": quotation_data.proposed_vehicle_category,
        "freight_base_charge_paise": quotation_data.freight_base_charge_paise,
        "fuel_surcharge_paise": quotation_data.fuel_surcharge_paise,
        "total_freight_charge_paise": total_charge,
        "planned_distance_km": quotation_data.planned_distance_km,
        "estimated_transit_hours": quotation_data.estimated_transit_hours,
        "status": "SUBMITTED",
        "created_at": now,
        "updated_at": now,
    }

    async def _transaction(session):
        await claim_operational_carrier(db, t_id, session)
        claim = await db.freight_bookings.update_one(
            {"_id": booking["_id"], "updated_at": booking.get("updated_at"), "status": {"$in": ["REQUESTED", "QUOTATION_PENDING", "QUOTED"]}},
            {"$set": {"status": "QUOTED", "updated_at": now}},
            session=session,
        )
        if not claim.matched_count:
            raise ConflictError("Booking is no longer accepting quotations")
        if await db.freight_quotations.find_one(
            {"booking_id": str(booking["_id"]), "transporter_id": t_id, "status": {"$in": ["SUBMITTED", "ACCEPTED"]}},
            session=session,
        ):
            raise ConflictError("An active quotation already exists for your company")
        result = await db.freight_quotations.insert_one(to_mongo(quotation_doc), session=session)
        quotation_doc["_id"] = result.inserted_id
        await append_ledger_block(
            db, event_type=LedgerEventType.FREIGHT_QUOTATION_SUBMITTED,
            entity_type="FREIGHT_QUOTATION", entity_id=str(result.inserted_id), actor_id=current_user["sub"],
            actor_role=current_user["role"], event_summary="Freight quotation submitted",
            payload={"booking_id": quotation_doc["booking_id"]}, session=session,
        )

    await run_in_txn(_transaction)
    quotation_doc["booking_public_id"] = booking.get("booking_id")
    quotation_doc["pickup_city"] = booking.get("pickup_city")
    quotation_doc["destination_city"] = booking.get("destination_city")
    quotation_doc["transporter_public_id"] = transporter.get("transporter_id")
    quotation_doc["transporter_name"] = transporter.get("company_name")
    return to_response(FreightQuotationResponse, quotation_doc)


@router.get("", response_model=List[FreightQuotationResponse])
async def list_freight_quotations(
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    booking_id: Optional[str] = None,
    status: Optional[str] = None,
    current_user: dict = Depends(get_current_user),
    db: AsyncIOMotorDatabase = Depends(get_database),
):
    query = {}
    if current_user["role"] == UserRole.TRANSPORTER:
        transporter = await db.transporters.find_one({"user_id": current_user["sub"]})
        if transporter:
            query["transporter_id"] = str(transporter["_id"])
        else:
            return []
    elif current_user["role"] in [UserRole.BUYER, UserRole.FARMER]:
        if booking_id:
            booking = await resolve_doc(db.freight_bookings, booking_id, "Freight Booking", business_key="booking_id")
            if current_user["role"] == UserRole.BUYER and booking.get("buyer_id") != current_user["sub"]:
                raise ForbiddenError("Not authorized to view quotations for this booking")
            if current_user["role"] == UserRole.FARMER and booking.get("seller_id") != current_user["sub"]:
                raise ForbiddenError("Not authorized to view quotations for this booking")
            query["booking_id"] = str(booking["_id"])
        else:
            match_field = "buyer_id" if current_user["role"] == UserRole.BUYER else "seller_id"
            my_bookings = await db.freight_bookings.find({match_field: current_user["sub"]}).to_list(None)
            b_ids = [str(b["_id"]) for b in my_bookings]
            query["booking_id"] = {"$in": b_ids}
    elif current_user["role"] != UserRole.ADMIN:
        raise ForbiddenError("Not authorized to view freight quotations")

    if booking_id and current_user["role"] in [UserRole.ADMIN, UserRole.TRANSPORTER]:
        b = await resolve_doc(db.freight_bookings, booking_id, "Freight Booking", business_key="booking_id")
        query["booking_id"] = str(b["_id"])
    if status:
        query["status"] = status

    quotations = await db.freight_quotations.find(query).sort([("created_at", -1), ("_id", -1)]).skip((page - 1) * page_size).limit(page_size).to_list(page_size)
    return [to_response(FreightQuotationResponse, q) for q in await _enrich_quotations(db, quotations)]


@router.get("/{quotation_id}", response_model=FreightQuotationResponse)
async def get_freight_quotation(
    quotation_id: str,
    current_user: dict = Depends(get_current_user),
    db: AsyncIOMotorDatabase = Depends(get_database),
):
    quotation = await resolve_doc(db.freight_quotations, quotation_id, "Freight Quotation", business_key="quotation_id")

    if current_user["role"] == UserRole.TRANSPORTER:
        transporter = await db.transporters.find_one({"user_id": current_user["sub"]})
        if not transporter or quotation["transporter_id"] != str(transporter["_id"]):
            raise ForbiddenError("Not authorized to view this quotation")
    elif current_user["role"] in [UserRole.BUYER, UserRole.FARMER]:
        booking = await db.freight_bookings.find_one({"_id": ObjectId(quotation["booking_id"]) if ObjectId.is_valid(quotation["booking_id"]) else quotation["booking_id"]})
        field = "buyer_id" if current_user["role"] == UserRole.BUYER else "seller_id"
        if not booking or booking.get(field) != current_user["sub"]:
            raise ForbiddenError("Not authorized to view this quotation")
    elif current_user["role"] != UserRole.ADMIN:
        raise ForbiddenError("Not authorized to view this quotation")

    return to_response(FreightQuotationResponse, (await _enrich_quotations(db, [quotation]))[0])


@router.post("/{quotation_id}/accept", response_model=FreightQuotationResponse)
async def accept_freight_quotation(
    quotation_id: str,
    current_user: dict = Depends(get_current_user),
    db: AsyncIOMotorDatabase = Depends(get_database),
):
    quotation = await resolve_doc(db.freight_quotations, quotation_id, "Freight Quotation", business_key="quotation_id")
    if quotation.get("status") != "SUBMITTED":
        raise ValidationError(f"Quotation cannot be accepted in status '{quotation.get('status')}'")

    booking = await resolve_doc(db.freight_bookings, quotation["booking_id"], "Freight Booking", business_key="booking_id")
    if booking.get("status") not in [
        FreightBookingStatus.REQUESTED.value, FreightBookingStatus.QUOTATION_PENDING.value, FreightBookingStatus.QUOTED.value,
        FreightBookingStatus.REQUESTED, FreightBookingStatus.QUOTATION_PENDING, FreightBookingStatus.QUOTED,
    ]:
        raise ValidationError(f"Booking is not open for quote acceptance (status: {booking.get('status')})")

    if current_user["role"] == UserRole.BUYER:
        if booking.get("buyer_id") != current_user["sub"]:
            raise ForbiddenError("Not authorized to accept quotation for this booking")
    elif current_user["role"] == UserRole.FARMER:
        if booking.get("seller_id") != current_user["sub"]:
            raise ForbiddenError("Not authorized to accept quotation for this booking")
    elif current_user["role"] != UserRole.ADMIN:
        raise ForbiddenError("Only the buyer, seller, or admin can accept quotation")

    qid = quotation["_id"]
    now = datetime.now(timezone.utc)

    async def _transaction(session):
        claim = await db.freight_bookings.update_one(
            {"_id": booking["_id"], "status": {"$in": ["REQUESTED", "QUOTATION_PENDING", "QUOTED"]}},
            {"$set": {"status": "CONFIRMED", "accepted_quotation_id": str(qid), "updated_at": now}},
            session=session,
        )
        if not claim.matched_count:
            raise ConflictError("Booking already confirmed or closed")
        carrier = await db.transporters.find_one({"_id": ObjectId(quotation["transporter_id"])}, session=session)
        if not carrier or carrier.get("approval_status") != "APPROVED" or not carrier.get("is_active", True):
            raise ValidationError("Quoted transporter is no longer active and approved")
        await claim_operational_carrier(db, quotation["transporter_id"], session)
        await db.freight_quotations.update_one(
            {"_id": qid},
            {"$set": {"status": "ACCEPTED", "updated_at": now}},
            session=session,
        )
        await db.freight_quotations.update_many(
            {"booking_id": quotation["booking_id"], "_id": {"$ne": qid}},
            {"$set": {"status": "REJECTED", "updated_at": now}},
            session=session,
        )
        await append_ledger_block(
            db,
            event_type=LedgerEventType.FREIGHT_QUOTATION_ACCEPTED,
            entity_type="FREIGHT_QUOTATION",
            entity_id=str(qid),
            actor_id=current_user["sub"],
            actor_role=current_user["role"],
            event_summary=f"Freight quotation {quotation['quotation_id']} accepted for booking {booking.get('booking_id')}",
            payload={
                "quotation_id": quotation["quotation_id"],
                "booking_id": booking.get("booking_id"),
                "transporter_id": quotation["transporter_id"],
            },
            session=session,
        )

    await run_in_txn(_transaction)
    updated = await db.freight_quotations.find_one({"_id": qid})
    return to_response(FreightQuotationResponse, (await _enrich_quotations(db, [updated]))[0])
