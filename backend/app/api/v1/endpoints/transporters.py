from datetime import datetime, timezone
from typing import Optional, List
from bson import ObjectId
from fastapi import APIRouter, Depends, Query
from motor.motor_asyncio import AsyncIOMotorDatabase
from pydantic import BaseModel, EmailStr, Field, ConfigDict, field_validator

from app.core.access import claim_operational_user
from app.core.constants import LedgerEventType, UserRole
from app.core.exceptions import ConflictError, ForbiddenError, ValidationError
from app.core.permissions import get_current_admin_user, get_current_user
from app.db.mongodb import get_database
from app.db.unit_of_work import run_in_txn
from app.schemas.validators import (
    GSTIN_REGEX,
    IFSC_REGEX,
    clean_optional_schema_str,
    clean_schema_str,
    normalize_email,
    normalize_identifier,
    normalize_phone,
    normalize_pincode,
    validate_patch_payload,
)
from app.services.ledger_service import append_ledger_block
from app.utils.mongo import add_text_search, resolve_doc, to_mongo
from app.utils.serialization import to_response

router = APIRouter()


class TransporterCreate(BaseModel):
    company_name: str = Field(...)
    contact_person: str = Field(...)
    email: EmailStr
    phone: str = Field(...)
    address: str = Field(...)
    city: str = Field(...)
    state: str = Field(...)
    pincode: str = Field(...)
    gst_number: Optional[str] = Field(None)
    license_number: Optional[str] = Field(None)
    bank_account: Optional[str] = Field(None)
    ifsc_code: Optional[str] = Field(None)
    model_config = ConfigDict(extra="forbid")

    @field_validator("company_name", "contact_person", mode="before")
    @classmethod
    def _clean_names(cls, v, info):
        return clean_schema_str(v, info.field_name, min_length=2, max_length=200)

    @field_validator("address", mode="before")
    @classmethod
    def _clean_addr(cls, v):
        return clean_schema_str(v, "address", min_length=3, max_length=400)

    @field_validator("city", "state", mode="before")
    @classmethod
    def _clean_geo(cls, v, info):
        return clean_schema_str(v, info.field_name, min_length=2, max_length=120)

    @field_validator("phone", mode="before")
    @classmethod
    def _clean_phone(cls, v):
        return normalize_phone(v, required=True, schema_mode=True)

    @field_validator("pincode", mode="before")
    @classmethod
    def _clean_pin(cls, v):
        return normalize_pincode(v, schema_mode=True)

    @field_validator("gst_number", "license_number", "bank_account", "ifsc_code", mode="before")
    @classmethod
    def _clean_opt(cls, v, info):
        return clean_optional_schema_str(v, info.field_name, max_length=60)


class TransporterUpdate(BaseModel):
    company_name: Optional[str] = Field(None)
    contact_person: Optional[str] = Field(None)
    email: Optional[EmailStr] = None
    phone: Optional[str] = Field(None)
    address: Optional[str] = Field(None)
    city: Optional[str] = Field(None)
    state: Optional[str] = Field(None)
    pincode: Optional[str] = Field(None)
    gst_number: Optional[str] = Field(None)
    license_number: Optional[str] = Field(None)
    bank_account: Optional[str] = Field(None)
    ifsc_code: Optional[str] = Field(None)
    model_config = ConfigDict(extra="forbid")


class TransporterResponse(BaseModel):
    id: str
    transporter_id: str
    user_id: Optional[str] = None
    company_name: str
    contact_person: str
    email: str
    phone: str
    address: str
    city: str
    state: str
    pincode: str
    gst_number: Optional[str] = None
    license_number: Optional[str] = None
    bank_account: Optional[str] = None
    ifsc_code: Optional[str] = None
    approval_status: str
    is_active: bool
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None


def generate_transporter_id() -> str:
    import uuid
    return f"TRN-{uuid.uuid4().hex[:8].upper()}"


def _validate_optional_kyc(doc: dict) -> None:
    if doc.get("gst_number"):
        gst = normalize_identifier(doc["gst_number"])
        if not GSTIN_REGEX.match(gst):
            raise ValidationError("Invalid GSTIN format")
        doc["gst_number"] = gst
    if doc.get("ifsc_code"):
        ifsc = normalize_identifier(doc["ifsc_code"])
        if not IFSC_REGEX.match(ifsc):
            raise ValidationError("Invalid IFSC code format")
        doc["ifsc_code"] = ifsc


def _validate_merged_transporter(merged: dict) -> None:
    for field, (mn, mx) in (
        ("company_name", (2, 200)),
        ("contact_person", (2, 200)),
        ("address", (3, 400)),
        ("city", (2, 120)),
        ("state", (2, 120)),
    ):
        val = merged.get(field)
        if not isinstance(val, str) or not (mn <= len(val.strip()) <= mx):
            raise ValidationError(f"{field} must be between {mn} and {mx} non-whitespace characters")
    normalize_email(merged.get("email"))
    normalize_phone(merged.get("phone"), required=True, schema_mode=False)
    normalize_pincode(merged.get("pincode"), schema_mode=False)
    _validate_optional_kyc(merged)


@router.post("", response_model=TransporterResponse)
async def create_transporter(
    transporter_data: TransporterCreate,
    current_user: dict = Depends(get_current_user),
    db: AsyncIOMotorDatabase = Depends(get_database),
):
    if current_user["role"] not in [UserRole.TRANSPORTER, UserRole.ADMIN]:
        raise ForbiddenError("Only transporters or admins can create transporter profiles")

    clean_email = normalize_email(str(transporter_data.email))
    existing = await db.transporters.find_one({"email": clean_email})
    if existing:
        raise ConflictError("A transporter profile with this email already exists")

    clean_company = transporter_data.company_name
    existing_company = await db.transporters.find_one({"company_name": clean_company})
    if existing_company:
        raise ConflictError(f"A transporter company with name '{clean_company}' already exists")

    user_id = current_user["sub"] if current_user["role"] == UserRole.TRANSPORTER else None
    if user_id:
        existing_user_profile = await db.transporters.find_one({"user_id": user_id})
        if existing_user_profile:
            raise ConflictError("This user already has a registered transporter profile")

    transporter_id = generate_transporter_id()
    while await db.transporters.find_one({"transporter_id": transporter_id}):
        transporter_id = generate_transporter_id()

    now = datetime.now(timezone.utc)
    transporter_doc = {
        "transporter_id": transporter_id,
        "user_id": user_id,
        **transporter_data.model_dump(),
        "company_name": clean_company,
        "email": clean_email,
        "gst_number": normalize_identifier(transporter_data.gst_number),
        "license_number": normalize_identifier(transporter_data.license_number),
        "ifsc_code": normalize_identifier(transporter_data.ifsc_code),
        "approval_status": "PENDING" if current_user["role"] == UserRole.TRANSPORTER else "APPROVED",
        "is_active": True,
        "created_at": now,
        "updated_at": now,
    }
    _validate_optional_kyc(transporter_doc)

    async def transaction(session):
        if user_id:
            await claim_operational_user(db, user_id, ["TRANSPORTER"], session)
            if await db.transporters.find_one({"user_id": user_id}, session=session):
                raise ConflictError("This user already has a registered transporter profile")
        if await db.transporters.find_one({"$or": [{"email": clean_email}, {"company_name": clean_company}]}, session=session):
            raise ConflictError("A transporter profile with this company name or email already exists")
        return await db.transporters.insert_one(to_mongo(transporter_doc), session=session)

    result = await run_in_txn(transaction)
    transporter_doc["_id"] = result.inserted_id
    return to_response(TransporterResponse, transporter_doc)


@router.get("", response_model=List[TransporterResponse])
async def list_transporters(
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    approval_status: Optional[str] = None,
    is_active: Optional[bool] = None,
    current_user: dict = Depends(get_current_user),
    db: AsyncIOMotorDatabase = Depends(get_database),
    q: Optional[str] = None,
):
    if current_user["role"] not in (UserRole.ADMIN, UserRole.TRANSPORTER):
        raise ForbiddenError("Not authorized to view transporter profiles")
    query = {}
    if current_user["role"] == UserRole.TRANSPORTER:
        query["user_id"] = current_user["sub"]
    if approval_status and current_user["role"] == UserRole.ADMIN:
        query["approval_status"] = approval_status
    if is_active is not None and current_user["role"] == UserRole.ADMIN:
        query["is_active"] = is_active
    if q:
        add_text_search(query, q, "company_name", "city", "contact_person", "transporter_id")

    transporters = await db.transporters.find(query).sort([("created_at", -1), ("_id", -1)]).skip((page - 1) * page_size).limit(page_size).to_list(page_size)
    return [to_response(TransporterResponse, t) for t in transporters]


@router.get("/{transporter_id}", response_model=TransporterResponse)
async def get_transporter(
    transporter_id: str,
    current_user: dict = Depends(get_current_user),
    db: AsyncIOMotorDatabase = Depends(get_database),
):
    if current_user["role"] not in (UserRole.ADMIN, UserRole.TRANSPORTER):
        raise ForbiddenError("Not authorized to view transporter profiles")
    transporter = await resolve_doc(db.transporters, transporter_id, "Transporter", business_key="transporter_id")
    if current_user["role"] == UserRole.TRANSPORTER and transporter.get("user_id") != current_user["sub"]:
        raise ForbiddenError("Not authorized to view this transporter profile")
    return to_response(TransporterResponse, transporter)


@router.patch("/{transporter_id}", response_model=TransporterResponse)
async def update_transporter(
    transporter_id: str,
    transporter_data: TransporterUpdate,
    current_user: dict = Depends(get_current_user),
    db: AsyncIOMotorDatabase = Depends(get_database),
):
    if current_user["role"] not in [UserRole.TRANSPORTER, UserRole.ADMIN]:
        raise ForbiddenError("Only transporters or admins can update transporter profiles")

    transporter = await resolve_doc(db.transporters, transporter_id, "Transporter", business_key="transporter_id")
    if current_user["role"] == UserRole.TRANSPORTER and transporter.get("user_id") != current_user["sub"]:
        raise ForbiddenError("Not authorized to update this transporter profile")

    update_data = validate_patch_payload(
        transporter_data.model_dump(exclude_unset=True),
        required_fields={"company_name", "contact_person", "email", "phone", "address", "city", "state", "pincode"},
        nullable_fields={"gst_number", "license_number", "bank_account", "ifsc_code"},
        string_fields={
            "company_name": (2, 200),
            "contact_person": (2, 200),
            "address": (3, 400),
            "city": (2, 120),
            "state": (2, 120),
            "pincode": (6, 6),
            "gst_number": (0, 60),
            "license_number": (0, 60),
            "bank_account": (0, 60),
            "ifsc_code": (0, 60),
        },
    )
    if "email" in update_data:
        update_data["email"] = normalize_email(str(update_data["email"]))
    if "phone" in update_data:
        update_data["phone"] = normalize_phone(update_data["phone"], required=True, schema_mode=False)
    if "pincode" in update_data:
        update_data["pincode"] = normalize_pincode(update_data["pincode"], schema_mode=False)
    for key in ("gst_number", "ifsc_code", "license_number"):
        if key in update_data and update_data[key] is not None:
            update_data[key] = normalize_identifier(update_data[key])

    async def transaction(session):
        current = await db.transporters.find_one({"_id": transporter["_id"]}, session=session)
        if not current:
            raise ConflictError("Transporter no longer exists")
        merged = {**current, **update_data}
        _validate_merged_transporter(merged)
        if "email" in update_data:
            dup_email = await db.transporters.find_one(
                {"email": update_data["email"], "_id": {"$ne": current["_id"]}}, session=session
            )
            if dup_email:
                raise ConflictError("A transporter profile with this email already exists")
        if "company_name" in update_data:
            dup_co = await db.transporters.find_one(
                {"company_name": update_data["company_name"], "_id": {"$ne": current["_id"]}}, session=session
            )
            if dup_co:
                raise ConflictError(f"A transporter company with name '{update_data['company_name']}' already exists")
        update_data["updated_at"] = datetime.now(timezone.utc)
        await db.transporters.update_one({"_id": current["_id"]}, {"$set": to_mongo(update_data)}, session=session)
        return await db.transporters.find_one({"_id": current["_id"]}, session=session)

    updated = await run_in_txn(transaction)
    return to_response(TransporterResponse, updated)


@router.post("/{transporter_id}/approve")
async def approve_transporter(
    transporter_id: str,
    current_user: dict = Depends(get_current_admin_user),
    db: AsyncIOMotorDatabase = Depends(get_database),
):
    transporter = await resolve_doc(db.transporters, transporter_id, "Transporter", business_key="transporter_id")
    now = datetime.now(timezone.utc)

    async def approve_transaction(session):
        result = await db.transporters.update_one(
            {"_id": transporter["_id"], "approval_status": {"$ne": "APPROVED"}},
            {"$set": {"approval_status": "APPROVED", "is_active": True, "updated_at": now}},
            session=session,
        )
        if result.matched_count == 0:
            raise ConflictError("Transporter is already approved")
        if transporter.get("user_id"):
            user_id = transporter["user_id"]
            await db.users.update_one(
                {"_id": ObjectId(user_id)},
                {"$set": {"is_approved": True, "updated_at": now}},
                session=session,
            )
            await append_ledger_block(
                db, event_type=LedgerEventType.USER_APPROVED,
                entity_type="USER", entity_id=user_id,
                actor_id=current_user["sub"], actor_role=current_user["role"],
                event_summary="Transporter user approved",
                payload={"user_id": user_id, "transporter_id": str(transporter["_id"])},
                session=session,
            )

    await run_in_txn(approve_transaction)
    return {"message": "Transporter approved successfully"}


@router.post("/{transporter_id}/reject")
async def reject_transporter(
    transporter_id: str,
    current_user: dict = Depends(get_current_admin_user),
    db: AsyncIOMotorDatabase = Depends(get_database),
):
    transporter = await resolve_doc(db.transporters, transporter_id, "Transporter", business_key="transporter_id")
    now = datetime.now(timezone.utc)

    async def reject_transaction(session):
        await db.transporters.update_one(
            {"_id": transporter["_id"]},
            {"$set": {"approval_status": "REJECTED", "is_active": False, "updated_at": now},
             "$inc": {"assignment_version": 1}},
            session=session,
        )

    await run_in_txn(reject_transaction)
    return {"message": "Transporter rejected successfully"}


@router.post("/{transporter_id}/suspend")
async def suspend_transporter(
    transporter_id: str,
    current_user: dict = Depends(get_current_admin_user),
    db: AsyncIOMotorDatabase = Depends(get_database),
):
    transporter = await resolve_doc(db.transporters, transporter_id, "Transporter", business_key="transporter_id")
    now = datetime.now(timezone.utc)

    async def suspend_transaction(session):
        await db.transporters.update_one(
            {"_id": transporter["_id"]},
            {"$set": {"approval_status": "SUSPENDED", "is_active": False, "updated_at": now},
             "$inc": {"assignment_version": 1}},
            session=session,
        )

    await run_in_txn(suspend_transaction)
    return {"message": "Transporter suspended successfully"}
