from datetime import date, datetime, timezone
from typing import Optional, List
import uuid
from bson import ObjectId
from fastapi import APIRouter, Depends, Query
from motor.motor_asyncio import AsyncIOMotorDatabase
from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.core.constants import (
    FreightBookingStatus,
    LedgerEventType,
    PRODUCE_HANDLING_PROFILES,
    ProduceType,
    UserRole,
    VehicleCategory,
)
from app.core.exceptions import ConflictError, ForbiddenError, ValidationError
from app.core.permissions import get_current_user
from app.db.mongodb import get_database
from app.db.unit_of_work import run_in_txn
from app.schemas.validators import (
    PositiveTradeWeight,
    clean_optional_schema_str,
    clean_schema_str,
    is_tenth_precision_interval_feasible,
    parse_calendar_date,
    parse_strict_int,
    parse_temperature_c,
    validate_date_not_past_ist,
    validate_date_order,
    validate_patch_payload,
    validate_temperature_range,
)
from app.services.inventory_service import assert_not_expired, kilograms_to_grams
from app.services.ledger_service import append_ledger_block
from app.utils.mongo import add_text_search, resolve_doc, to_mongo
from app.utils.serialization import to_response

router = APIRouter()


class FreightBookingCreate(BaseModel):
    purchase_order_id: str
    batch_ids: List[str]
    cargo_quantity_kg: PositiveTradeWeight
    package_count: int = Field(..., gt=0)
    pickup_city: str = Field(...)
    pickup_state: str = Field(...)
    destination_city: str = Field(...)
    destination_state: str = Field(...)
    requested_pickup_date: date
    required_delivery_date: date
    preferred_vehicle_category: VehicleCategory
    refrigeration_required: bool = False
    temperature_min: Optional[float] = None
    temperature_max: Optional[float] = None
    packaging_details: Optional[str] = Field(None)
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    @field_validator("purchase_order_id", mode="before")
    @classmethod
    def _clean_po(cls, v):
        return clean_schema_str(v, "purchase_order_id", min_length=1, max_length=100)

    @field_validator("package_count", mode="before")
    @classmethod
    def _clean_pkg_count(cls, v):
        return parse_strict_int(v, min_value=1, max_value=1_000_000, field_name="package_count")

    @field_validator("pickup_city", "pickup_state", "destination_city", "destination_state", mode="before")
    @classmethod
    def _clean_geo(cls, v, info):
        return clean_schema_str(v, info.field_name, min_length=2, max_length=120)

    @field_validator("packaging_details", mode="before")
    @classmethod
    def _clean_details(cls, v):
        return clean_optional_schema_str(v, "packaging_details", max_length=500)

    @field_validator("temperature_min", "temperature_max", mode="before")
    @classmethod
    def _clean_temp(cls, v, info):
        return parse_temperature_c(v, field_name=info.field_name, enforce_tenth_precision=True)


class FreightBookingUpdate(BaseModel):
    pickup_city: Optional[str] = Field(None)
    pickup_state: Optional[str] = Field(None)
    destination_city: Optional[str] = Field(None)
    destination_state: Optional[str] = Field(None)
    requested_pickup_date: Optional[date] = None
    required_delivery_date: Optional[date] = None
    packaging_details: Optional[str] = Field(None)
    model_config = ConfigDict(extra="forbid")


class FreightBookingResponse(BaseModel):
    id: str
    booking_id: str
    purchase_order_id: str
    order_public_id: Optional[str] = None
    buyer_id: Optional[str] = None
    buyer_name: Optional[str] = None
    seller_id: Optional[str] = None
    seller_name: Optional[str] = None
    batch_ids: List[str]
    batch_public_ids: List[str] = Field(default_factory=list)
    produce_type: Optional[ProduceType] = None
    estimated_shelf_life_end: Optional[date] = None
    delivery_after_shelf_life: bool = False
    cargo_quantity_kg: float
    package_count: int
    pickup_city: str
    pickup_state: str
    destination_city: str
    destination_state: str
    requested_pickup_date: date
    required_delivery_date: date
    preferred_vehicle_category: VehicleCategory
    refrigeration_required: bool
    temperature_min: Optional[float] = None
    temperature_max: Optional[float] = None
    packaging_details: Optional[str] = None
    accepted_quotation_id: Optional[str] = None
    quotation_public_id: Optional[str] = None
    status: FreightBookingStatus
    can_create_shipment: bool = False
    existing_shipment_id: Optional[str] = None
    existing_shipment_public_id: Optional[str] = None
    shipment_creation_reason: Optional[str] = None
    can_cancel: Optional[bool] = None
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None


def generate_booking_id() -> str:
    return f"FB-{uuid.uuid4().hex[:10].upper()}"


async def _shipment_availability(db, booking, carrier):
    if booking.get("status") != "CONFIRMED":
        return
    shipment = await db.shipments.find_one({"booking_id": str(booking["_id"]), "status": {"$ne": "CANCELLED"}})
    if shipment:
        booking.update(
            existing_shipment_id=str(shipment["_id"]),
            existing_shipment_public_id=shipment.get("shipment_id"),
            shipment_creation_reason="Shipment already assigned",
        )
        return
    if not carrier or carrier.get("approval_status") != "APPROVED" or not carrier.get("is_active", True):
        booking["shipment_creation_reason"] = "An approved active carrier is required"
        return
    order = await resolve_doc(db.purchase_orders, booking["purchase_order_id"], "Purchase Order")
    outstanding = await db.shipments.find_one({
        "purchase_order_id": str(order["_id"]),
        "status": "CANCELLED",
        "actual_dispatch_time": {"$ne": None},
        "return_received_at": None,
    })
    eligible = (
        order.get("status") == "ACCEPTED"
        and order.get("accepted_quantity_kg", 0) > 0
        and order.get("accepted_quantity_kg") == booking.get("cargo_quantity_kg")
        and not outstanding
    )
    booking.update(
        can_create_shipment=bool(eligible),
        shipment_creation_reason=None if eligible else "Reconcile cargo or rebook the current reservation",
    )


async def _enrich_bookings(db: AsyncIOMotorDatabase, bookings: list[dict]) -> list[dict]:
    if not bookings:
        return []
    po_oids = list({ObjectId(b["purchase_order_id"]) for b in bookings if ObjectId.is_valid(str(b.get("purchase_order_id") or ""))})
    q_oids = list({ObjectId(b["accepted_quotation_id"]) for b in bookings if ObjectId.is_valid(str(b.get("accepted_quotation_id") or ""))})
    u_oids = list({ObjectId(uid) for b in bookings for uid in (b.get("buyer_id"), b.get("seller_id")) if ObjectId.is_valid(str(uid or ""))})
    b_oids = list({ObjectId(bid) for b in bookings for bid in b.get("batch_ids", []) if ObjectId.is_valid(str(bid or ""))})

    po_map = {str(p["_id"]): p.get("order_id") for p in await db.purchase_orders.find({"_id": {"$in": po_oids}}, {"order_id": 1}).to_list(None)} if po_oids else {}
    q_map = {str(q["_id"]): q.get("quotation_id") for q in await db.freight_quotations.find({"_id": {"$in": q_oids}}, {"quotation_id": 1}).to_list(None)} if q_oids else {}
    u_map = {str(u["_id"]): u.get("full_name") for u in await db.users.find({"_id": {"$in": u_oids}}, {"full_name": 1}).to_list(None)} if u_oids else {}
    b_map = {str(bt["_id"]): bt for bt in await db.produce_batches.find({"_id": {"$in": b_oids}}, {"batch_id": 1, "produce_type": 1, "estimated_shelf_life_end": 1}).to_list(None)} if b_oids else {}

    out = []
    for bk in bookings:
        first_batch = next((b_map.get(str(bid)) for bid in bk.get("batch_ids", []) if b_map.get(str(bid))), None)
        expiry = parse_calendar_date(first_batch.get("estimated_shelf_life_end")) if first_batch else None
        req_deliv = parse_calendar_date(bk.get("required_delivery_date"))
        out.append({
            **bk,
            "order_public_id": po_map.get(bk.get("purchase_order_id")),
            "quotation_public_id": q_map.get(bk.get("accepted_quotation_id")),
            "buyer_name": u_map.get(bk.get("buyer_id")),
            "seller_name": u_map.get(bk.get("seller_id")),
            "batch_public_ids": [b_map[str(bid)]["batch_id"] for bid in bk.get("batch_ids", []) if str(bid) in b_map],
            "produce_type": first_batch.get("produce_type") if first_batch else None,
            "estimated_shelf_life_end": expiry,
            "delivery_after_shelf_life": bool(expiry and req_deliv and req_deliv > expiry),
        })
    return out


@router.post("", response_model=FreightBookingResponse)
async def create_freight_booking(
    booking_data: FreightBookingCreate,
    current_user: dict = Depends(get_current_user),
    db: AsyncIOMotorDatabase = Depends(get_database),
):
    if current_user["role"] not in [UserRole.BUYER, UserRole.FARMER, UserRole.ADMIN]:
        raise ForbiddenError("Only buyers, farmers, or admins can create freight bookings")

    validate_date_not_past_ist(booking_data.requested_pickup_date, "requested_pickup_date")
    validate_date_order(
        booking_data.requested_pickup_date,
        booking_data.required_delivery_date,
        "requested_pickup_date",
        "required_delivery_date",
    )
    if not booking_data.refrigeration_required and (
        booking_data.temperature_min is not None or booking_data.temperature_max is not None
    ):
        raise ValidationError("Temperature bounds require refrigeration_required=true")
    validate_temperature_range(
        booking_data.temperature_min,
        booking_data.temperature_max,
        booking_data.refrigeration_required,
        enforce_tenth_precision=True,
    )
    if booking_data.refrigeration_required and not is_tenth_precision_interval_feasible(
        booking_data.temperature_min, booking_data.temperature_max
    ):
        raise ValidationError("Booking temperature range must include a representable 0.1°C setpoint")

    po = await resolve_doc(db.purchase_orders, booking_data.purchase_order_id, "Purchase Order", business_key="order_id")
    if current_user["role"] == UserRole.BUYER and po["buyer_id"] != current_user["sub"]:
        raise ForbiddenError("Not authorized for this purchase order")
    if current_user["role"] == UserRole.FARMER and po["seller_id"] != current_user["sub"]:
        raise ForbiddenError("Not authorized for this purchase order")
    if po["status"] != "ACCEPTED":
        raise ValidationError("Purchase order must be accepted before creating freight booking")

    po_qty = float(po.get("accepted_quantity_kg", 0.0))
    if po_qty <= 0 or kilograms_to_grams(booking_data.cargo_quantity_kg) != kilograms_to_grams(po_qty):
        raise ValidationError(f"Cargo quantity {booking_data.cargo_quantity_kg}kg must match PO quantity {po_qty}kg")
    if len(booking_data.batch_ids) != 1:
        raise ValidationError("Booking must contain exactly the purchase order batch")

    canonical_batch_ids: list[str] = []
    batch = None
    for raw_batch_id in booking_data.batch_ids:
        batch = await resolve_doc(db.produce_batches, raw_batch_id, "Batch", business_key="batch_id")
        if str(batch["_id"]) != po.get("batch_id"):
            raise ValidationError("Booking batch must match the purchase order batch")
        assert_not_expired(batch)
        batch_expiry = parse_calendar_date(batch.get("estimated_shelf_life_end"))
        if batch_expiry and booking_data.required_delivery_date > batch_expiry:
            raise ValidationError(
                f"Required delivery date ({booking_data.required_delivery_date}) cannot exceed batch estimated shelf-life end ({batch_expiry})"
            )
        profile = PRODUCE_HANDLING_PROFILES.get(batch.get("produce_type"))
        if booking_data.refrigeration_required and profile:
            if booking_data.temperature_min < profile["min_temp_c"] or booking_data.temperature_max > profile["max_temp_c"]:
                raise ValidationError("Booking temperature range must fit the produce handling profile")
        if batch.get("farmer_id") != po["seller_id"] and current_user["role"] != UserRole.ADMIN:
            raise ValidationError(f"Batch {raw_batch_id} does not belong to the purchase order seller")
        canonical_batch_ids.append(str(batch["_id"]))

    booking_id = generate_booking_id()
    while await db.freight_bookings.find_one({"booking_id": booking_id}):
        booking_id = generate_booking_id()

    now = datetime.now(timezone.utc)
    booking_doc = {
        "booking_id": booking_id,
        "purchase_order_id": str(po["_id"]),
        "buyer_id": po["buyer_id"],
        "seller_id": po["seller_id"],
        "batch_ids": canonical_batch_ids,
        "cargo_quantity_kg": booking_data.cargo_quantity_kg,
        "package_count": booking_data.package_count,
        "pickup_city": booking_data.pickup_city,
        "pickup_state": booking_data.pickup_state,
        "destination_city": booking_data.destination_city,
        "destination_state": booking_data.destination_state,
        "requested_pickup_date": booking_data.requested_pickup_date,
        "required_delivery_date": booking_data.required_delivery_date,
        "preferred_vehicle_category": booking_data.preferred_vehicle_category.value if hasattr(booking_data.preferred_vehicle_category, "value") else booking_data.preferred_vehicle_category,
        "refrigeration_required": booking_data.refrigeration_required,
        "temperature_min": booking_data.temperature_min,
        "temperature_max": booking_data.temperature_max,
        "packaging_details": booking_data.packaging_details,
        "status": FreightBookingStatus.REQUESTED.value,
        "accepted_quotation_id": None,
        "created_by": current_user["sub"],
        "created_at": now,
        "updated_at": now,
    }

    async def _transaction(session):
        claim = await db.purchase_orders.update_one(
            {"_id": po["_id"], "status": "ACCEPTED", "accepted_quantity_kg": po_qty},
            {"$set": {"updated_at": now}},
            session=session,
        )
        if claim.matched_count == 0:
            raise ConflictError("Purchase order is no longer accepted")
        if await db.freight_bookings.find_one({"purchase_order_id": str(po["_id"]), "status": {"$ne": "CANCELLED"}}, session=session):
            raise ConflictError("An active freight booking already exists for this order")
        result = await db.freight_bookings.insert_one(to_mongo(booking_doc), session=session)
        booking_doc["_id"] = result.inserted_id
        await append_ledger_block(
            db, event_type=LedgerEventType.FREIGHT_BOOKING_CREATED,
            entity_type="FREIGHT_BOOKING", entity_id=str(result.inserted_id),
            actor_id=current_user["sub"], actor_role=current_user["role"],
            event_summary=f"Freight booking {booking_id} created for PO {po.get('order_id', str(po['_id']))}",
            payload={"booking_id": booking_id, "purchase_order_id": po.get("order_id", str(po["_id"])),
                     "cargo_weight_kg": booking_data.cargo_quantity_kg,
                     "pickup": f"{booking_data.pickup_city}, {booking_data.pickup_state}",
                     "destination": f"{booking_data.destination_city}, {booking_data.destination_state}"},
            session=session,
        )

    await run_in_txn(_transaction)
    booking_doc["order_public_id"] = po.get("order_id")
    if batch:
        booking_doc["batch_public_ids"] = [batch.get("batch_id")] if batch.get("batch_id") else []
        booking_doc["produce_type"] = batch.get("produce_type")
        booking_doc["estimated_shelf_life_end"] = parse_calendar_date(batch.get("estimated_shelf_life_end"))
    return to_response(FreightBookingResponse, booking_doc)


@router.get("", response_model=List[FreightBookingResponse])
async def list_freight_bookings(
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    status: Optional[FreightBookingStatus] = None,
    purchase_order_id: Optional[str] = None,
    current_user: dict = Depends(get_current_user),
    db: AsyncIOMotorDatabase = Depends(get_database),
    q: Optional[str] = None,
    group: Optional[str] = None,
):
    query = {}
    transporter = None
    if current_user["role"] == UserRole.BUYER:
        query["buyer_id"] = current_user["sub"]
    elif current_user["role"] == UserRole.FARMER:
        query["seller_id"] = current_user["sub"]
    elif current_user["role"] == UserRole.TRANSPORTER:
        transporter = await db.transporters.find_one({"user_id": current_user["sub"]})
        if not transporter:
            return []
        if transporter.get("approval_status") != "APPROVED" or not transporter.get("is_active", True):
            t_id = str(transporter["_id"])
            quotes = await db.freight_quotations.find({"transporter_id": t_id, "status": "ACCEPTED"}, {"_id": 1}).to_list(None)
            if not quotes:
                return []
            query["accepted_quotation_id"] = {"$in": [str(qt["_id"]) for qt in quotes]}
        else:
            t_id = str(transporter["_id"])
            quotes = await db.freight_quotations.find({"transporter_id": t_id, "status": "ACCEPTED"}, {"_id": 1}).to_list(None)
            open_statuses = ["REQUESTED", "QUOTATION_PENDING", "QUOTED"]
            query["$or"] = [
                {"status": {"$in": open_statuses}},
                {"accepted_quotation_id": {"$in": [str(qt["_id"]) for qt in quotes]}},
            ]
        if status:
            query["status"] = status.value
    elif current_user["role"] != UserRole.ADMIN:
        raise ForbiddenError("Not authorized to view freight bookings")

    if status and current_user["role"] != UserRole.TRANSPORTER:
        query["status"] = status.value if hasattr(status, "value") else status
    if group:
        groups = {"OPEN": ["REQUESTED", "QUOTATION_PENDING", "QUOTED"], "AWARDED": ["CONFIRMED"], "COMPLETED": ["COMPLETED"]}
        if group not in groups:
            raise ValidationError("Unknown booking status group")
        query.setdefault("$and", []).append({"status": {"$in": groups[group]}})
    if purchase_order_id:
        query["purchase_order_id"] = purchase_order_id
    if q:
        add_text_search(query, q, "booking_id", "pickup_city", "destination_city", "preferred_vehicle_category")

    bookings = await db.freight_bookings.find(query).sort([("created_at", -1), ("_id", -1)]).skip((page - 1) * page_size).limit(page_size).to_list(page_size)
    if current_user["role"] == UserRole.TRANSPORTER:
        for booking in bookings:
            await _shipment_availability(db, booking, transporter)
    enriched = await _enrich_bookings(db, bookings)
    return [to_response(FreightBookingResponse, b) for b in enriched]


@router.get("/{booking_id}", response_model=FreightBookingResponse)
async def get_freight_booking(
    booking_id: str,
    current_user: dict = Depends(get_current_user),
    db: AsyncIOMotorDatabase = Depends(get_database),
):
    booking = await resolve_doc(db.freight_bookings, booking_id, "Freight Booking", business_key="booking_id")
    transporter = None
    if current_user["role"] == UserRole.BUYER and booking.get("buyer_id") != current_user["sub"]:
        raise ForbiddenError("Not authorized to view this booking")
    elif current_user["role"] == UserRole.FARMER and booking.get("seller_id") != current_user["sub"]:
        raise ForbiddenError("Not authorized to view this booking")
    elif current_user["role"] == UserRole.TRANSPORTER:
        transporter = await db.transporters.find_one({"user_id": current_user["sub"]})
        if not transporter:
            raise ForbiddenError("Not authorized to view this booking")
        approved = transporter.get("approval_status") == "APPROVED" and transporter.get("is_active", True)
        if booking.get("status") not in ("REQUESTED", "QUOTATION_PENDING", "QUOTED") or not approved:
            quote = await db.freight_quotations.find_one({
                "_id": ObjectId(booking["accepted_quotation_id"]),
                "transporter_id": str(transporter["_id"]),
                "status": "ACCEPTED",
            }) if ObjectId.is_valid(booking.get("accepted_quotation_id", "")) else None
            if not quote:
                raise ForbiddenError("Not authorized to view this booking")
    elif current_user["role"] not in (UserRole.ADMIN, UserRole.BUYER, UserRole.FARMER):
        raise ForbiddenError("Not authorized to view this booking")

    if current_user["role"] == UserRole.TRANSPORTER:
        await _shipment_availability(db, booking, transporter)
    eligible = current_user["role"] in (UserRole.ADMIN, UserRole.BUYER, UserRole.FARMER) and booking["status"] in ("REQUESTED", "QUOTATION_PENDING", "QUOTED", "CONFIRMED")
    if eligible:
        order = await resolve_doc(db.purchase_orders, booking["purchase_order_id"], "Purchase Order")
        blocking = await db.shipments.find_one({"booking_id": str(booking["_id"]), "$or": [
            {"status": {"$ne": "CANCELLED"}},
            {"actual_dispatch_time": {"$ne": None}, "return_received_at": None},
        ]}, {"_id": 1})
        eligible = order["status"] == "ACCEPTED" and not blocking
    enriched = (await _enrich_bookings(db, [{**booking, "can_cancel": eligible}]))[0]
    return to_response(FreightBookingResponse, enriched)


@router.patch("/{booking_id}", response_model=FreightBookingResponse)
async def update_freight_booking(
    booking_id: str,
    booking_data: FreightBookingUpdate,
    current_user: dict = Depends(get_current_user),
    db: AsyncIOMotorDatabase = Depends(get_database),
):
    booking = await resolve_doc(db.freight_bookings, booking_id, "Freight Booking", business_key="booking_id")

    if current_user["role"] not in [UserRole.ADMIN, UserRole.BUYER, UserRole.FARMER]:
        raise ForbiddenError("Only booking creator or admin can update freight booking")
    if current_user["role"] == UserRole.BUYER and booking.get("buyer_id") != current_user["sub"]:
        raise ForbiddenError("Not authorized to update this booking")
    if current_user["role"] == UserRole.FARMER and booking.get("seller_id") != current_user["sub"]:
        raise ForbiddenError("Not authorized to update this booking")

    allowed_statuses = [
        FreightBookingStatus.REQUESTED.value, FreightBookingStatus.QUOTATION_PENDING.value, FreightBookingStatus.QUOTED.value,
        FreightBookingStatus.REQUESTED, FreightBookingStatus.QUOTATION_PENDING, FreightBookingStatus.QUOTED,
    ]
    if booking.get("status") not in allowed_statuses:
        raise ValidationError(f"Cannot update booking in status {booking.get('status')}")

    update_data = validate_patch_payload(
        booking_data.model_dump(exclude_unset=True),
        required_fields={
            "pickup_city", "pickup_state", "destination_city", "destination_state",
            "requested_pickup_date", "required_delivery_date",
        },
        nullable_fields={"packaging_details"},
        string_fields={
            "pickup_city": (2, 120),
            "pickup_state": (2, 120),
            "destination_city": (2, 120),
            "destination_state": (2, 120),
            "packaging_details": (0, 500),
        },
    )

    now = datetime.now(timezone.utc)

    async def transaction(session):
        current = await db.freight_bookings.find_one({"_id": booking["_id"]}, session=session)
        if not current:
            raise ConflictError("Freight booking no longer exists")
        merged = {**current, **update_data}
        for field in ("pickup_city", "pickup_state", "destination_city", "destination_state"):
            val = merged.get(field)
            if not isinstance(val, str) or not (2 <= len(val.strip()) <= 120):
                raise ValidationError(f"{field} must be between 2 and 120 non-whitespace characters")

        pickup_date = parse_calendar_date(merged.get("requested_pickup_date"))
        delivery_date = parse_calendar_date(merged.get("required_delivery_date"))
        if pickup_date is None or delivery_date is None:
            raise ValidationError("Pickup and required delivery dates cannot be null")
        if "requested_pickup_date" in update_data:
            validate_date_not_past_ist(pickup_date, "requested_pickup_date")
        if "required_delivery_date" in update_data:
            validate_date_not_past_ist(delivery_date, "required_delivery_date")
        validate_date_order(pickup_date, delivery_date, "requested_pickup_date", "required_delivery_date")

        if any(k in update_data for k in ("requested_pickup_date", "required_delivery_date")) and current.get("batch_ids"):
            batch = await resolve_doc(db.produce_batches, current["batch_ids"][0], "Batch", business_key="batch_id", session=session)
            batch_expiry = parse_calendar_date(batch.get("estimated_shelf_life_end"))
            if batch_expiry and delivery_date > batch_expiry:
                raise ValidationError(
                    f"Required delivery date ({delivery_date}) cannot exceed batch estimated shelf-life end ({batch_expiry})"
                )

        update_data["updated_at"] = now
        claim = await db.freight_bookings.update_one(
            {"_id": booking["_id"], "status": {"$in": ["REQUESTED", "QUOTATION_PENDING"]}},
            {"$set": to_mongo(update_data)},
            session=session,
        )
        if not claim.matched_count:
            raise ConflictError("Quoted bookings are locked. Cancel and rebook to change the route or dates.")

        await append_ledger_block(
            db, event_type=LedgerEventType.FREIGHT_BOOKING_UPDATED, entity_type="FREIGHT_BOOKING",
            entity_id=str(booking["_id"]), actor_id=current_user["sub"], actor_role=current_user["role"],
            event_summary="Freight Booking updated", payload={"fields": sorted(update_data.keys() - {"updated_at"})}, session=session,
        )

    await run_in_txn(transaction)
    updated = await db.freight_bookings.find_one({"_id": booking["_id"]})
    return to_response(FreightBookingResponse, (await _enrich_bookings(db, [updated]))[0])


@router.post("/{booking_id}/cancel", response_model=FreightBookingResponse)
async def cancel_freight_booking(
    booking_id: str,
    current_user: dict = Depends(get_current_user),
    db: AsyncIOMotorDatabase = Depends(get_database),
):
    booking = await resolve_doc(db.freight_bookings, booking_id, "Freight Booking", business_key="booking_id")

    if current_user["role"] not in [UserRole.ADMIN, UserRole.BUYER, UserRole.FARMER]:
        raise ForbiddenError("Only booking creator or admin can cancel freight booking")
    if current_user["role"] == UserRole.BUYER and booking.get("buyer_id") != current_user["sub"]:
        raise ForbiddenError("Not authorized to cancel this booking")
    if current_user["role"] == UserRole.FARMER and booking.get("seller_id") != current_user["sub"]:
        raise ForbiddenError("Not authorized to cancel this booking")

    forbidden_cancel = [
        FreightBookingStatus.COMPLETED.value, FreightBookingStatus.CANCELLED.value,
        FreightBookingStatus.COMPLETED, FreightBookingStatus.CANCELLED,
    ]
    if booking.get("status") in forbidden_cancel:
        raise ValidationError(f"Cannot cancel booking with status {booking.get('status')}")

    now = datetime.now(timezone.utc)

    async def _transaction(session):
        order = await resolve_doc(db.purchase_orders, booking["purchase_order_id"], "Purchase Order", session=session)
        order_claim = await db.purchase_orders.update_one(
            {"_id": order["_id"], "status": "ACCEPTED"}, {"$set": {"updated_at": now}}, session=session
        )
        if not order_claim.matched_count:
            raise ConflictError("Purchase order is no longer accepted")
        if await db.shipments.find_one({"booking_id": str(booking["_id"]), "status": {"$ne": "CANCELLED"}}, session=session):
            raise ConflictError("Cancel the active shipment first")
        if await db.shipments.find_one({
            "booking_id": str(booking["_id"]), "status": "CANCELLED",
            "actual_dispatch_time": {"$ne": None}, "return_received_at": None,
        }, session=session):
            raise ConflictError("Reconcile dispatched cargo before cancelling the booking")
        claim = await db.freight_bookings.update_one(
            {"_id": booking["_id"], "status": {"$in": ["REQUESTED", "QUOTATION_PENDING", "QUOTED", "CONFIRMED"]}},
            {"$set": {"status": FreightBookingStatus.CANCELLED.value, "updated_at": now}},
            session=session,
        )
        if not claim.matched_count:
            raise ConflictError("Booking status changed before cancellation")
        await db.freight_quotations.update_many(
            {"booking_id": str(booking["_id"]), "status": {"$in": ["SUBMITTED", "ACCEPTED"]}},
            {"$set": {"status": "REJECTED", "updated_at": now}},
            session=session,
        )
        await append_ledger_block(
            db, event_type=LedgerEventType.FREIGHT_BOOKING_CANCELLED,
            entity_type="FREIGHT_BOOKING", entity_id=str(booking["_id"]),
            actor_id=current_user["sub"], actor_role=current_user["role"],
            event_summary=f"Freight booking {booking['booking_id']} cancelled",
            payload={"booking_id": booking["booking_id"]}, session=session,
        )

    await run_in_txn(_transaction)
    updated = await db.freight_bookings.find_one({"_id": booking["_id"]})
    return to_response(FreightBookingResponse, updated)
