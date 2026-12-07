from decimal import Decimal
import hashlib
import inspect
import uuid
from typing import Annotated, Optional, List
from datetime import datetime, timezone
from fastapi import APIRouter, Depends, Query
from motor.motor_asyncio import AsyncIOMotorDatabase
from pydantic import BaseModel, BeforeValidator, Field, ConfigDict
from bson import ObjectId
from app.db.mongodb import get_database
from app.core.access import shipment_reference_scope
from app.core.permissions import get_current_user
from app.core.exceptions import ConflictError, NotFoundError, ValidationError, ForbiddenError
from app.core.constants import UserRole, DeliveryStatus
from app.db.unit_of_work import run_in_txn
from app.schemas.validators import NonNegativeTradeWeight, clean_schema_str
from app.utils.serialization import to_response
from app.utils.mongo import to_mongo, resolve_doc
from app.core.access import assert_can_view_shipment, get_driver_for_user, get_transporter_for_user
from app.services.shipment_workflow import finalize_shipment
from app.services.ledger_service import canonical_json

router = APIRouter()


class ConfirmDeliveryRequest(BaseModel):
    alerts_reviewed: bool = False
    delivered_quantity_kg: NonNegativeTradeWeight
    damaged_quantity_kg: NonNegativeTradeWeight = 0.0
    missing_quantity_kg: NonNegativeTradeWeight = 0.0
    received_by: Annotated[str, BeforeValidator(lambda v: clean_schema_str(v, "received_by", 1, 200))]
    model_config = ConfigDict(extra="forbid")


class RejectDeliveryRequest(BaseModel):
    reason: Annotated[str, BeforeValidator(lambda v: clean_schema_str(v, "reason", 1, 500))]
    received_by: Annotated[str, BeforeValidator(lambda v: clean_schema_str(v, "received_by", 1, 200))]
    model_config = ConfigDict(extra="forbid")


class DeliveryReportResponse(BaseModel):
    id: str
    report_id: str
    shipment_id: str
    shipment_public_id: Optional[str] = None
    delivered_quantity_kg: float = 0.0
    damaged_quantity_kg: float = 0.0
    rejected_quantity_kg: float = 0.0
    missing_quantity_kg: float = 0.0
    received_by: str
    received_at: datetime
    status: DeliveryStatus
    reason: Optional[str] = None
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None


class DeliveryReportListResponse(BaseModel):
    items: List[DeliveryReportResponse]
    total: int
    page: int
    page_size: int


def _report_response(report):
    if report.get("status") == "REJECTED" and "rejected_quantity_kg" not in report:
        report = {**report, "rejected_quantity_kg": report.get("missing_quantity_kg", 0), "missing_quantity_kg": 0}
    return to_response(DeliveryReportResponse, report)


@router.get("/reports", response_model=DeliveryReportListResponse)
async def list_delivery_reports(
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    status: Optional[DeliveryStatus] = None,
    current_user: dict = Depends(get_current_user),
    db: AsyncIOMotorDatabase = Depends(get_database)
):
    query = await shipment_reference_scope(db, current_user)

    if status:
        query["status"] = status.value if hasattr(status, "value") else str(status)
    
    total = await db.delivery_reports.count_documents(query)
    reports = await db.delivery_reports.find(query).sort([("created_at", -1), ("_id", -1)]).skip((page - 1) * page_size).limit(page_size).to_list(page_size)

    sh_oids = [ObjectId(r["shipment_id"]) for r in reports if ObjectId.is_valid(str(r.get("shipment_id", "")))]
    sh_map: dict[str, str] = {}
    if sh_oids:
        cursor = db.shipments.find({"_id": {"$in": sh_oids}}, {"shipment_id": 1})
        if callable(getattr(cursor, "to_list", None)):
            res = cursor.to_list(None)
            if inspect.isawaitable(res):
                for s in await res:
                    if isinstance(s, dict) and s.get("_id"):
                        sh_map[str(s["_id"])] = s.get("shipment_id")

    items = []
    for r in reports:
        doc = dict(r)
        if not doc.get("shipment_public_id"):
            doc["shipment_public_id"] = sh_map.get(str(doc.get("shipment_id")))
        items.append(_report_response(doc))

    return DeliveryReportListResponse(items=items, total=total, page=page, page_size=page_size)


@router.get("/reports/{report_id}", response_model=DeliveryReportResponse)
async def get_delivery_report_by_id(
    report_id: str,
    current_user: dict = Depends(get_current_user),
    db: AsyncIOMotorDatabase = Depends(get_database)
):
    report = await resolve_doc(db.delivery_reports, report_id, "Delivery Report", business_key="report_id")
    shipment_id = report.get("shipment_id")
    if not shipment_id:
        raise NotFoundError("Shipment for delivery report", report_id)
    shipment = await resolve_doc(db.shipments, shipment_id, "Shipment", business_key="shipment_id")
    await assert_can_view_shipment(db, current_user, shipment)
    report["shipment_public_id"] = shipment.get("shipment_id")
    return _report_response(report)


@router.get("/shipments/{shipment_id}/delivery-report", response_model=DeliveryReportResponse)
async def get_delivery_report(
    shipment_id: str,
    current_user: dict = Depends(get_current_user),
    db: AsyncIOMotorDatabase = Depends(get_database)
):
    shipment = await resolve_doc(db.shipments, shipment_id, "Shipment", business_key="shipment_id")
    await assert_can_view_shipment(db, current_user, shipment)
    
    canonical_id = str(shipment["_id"])
    report = await db.delivery_reports.find_one({"$or": [{"shipment_id": canonical_id}, {"shipment_id": shipment.get("shipment_id")}]})
    if not report:
        raise NotFoundError("Delivery Report for shipment", shipment_id)
    
    report["shipment_public_id"] = shipment.get("shipment_id")
    return _report_response(report)


async def _record_delivery(db, shipment, current_user, status, report_values):
    now = datetime.now(timezone.utc)
    now = now.replace(microsecond=(now.microsecond // 1000) * 1000)
    report = {
        "report_id": f"DR-{uuid.uuid4().hex[:10].upper()}",
        "shipment_id": str(shipment["_id"]),
        "shipment_public_id": shipment.get("shipment_id"),
        "delivered_quantity_kg": report_values.get("delivered_quantity_kg", 0.0),
        "damaged_quantity_kg": report_values.get("damaged_quantity_kg", 0.0),
        "missing_quantity_kg": report_values.get("missing_quantity_kg", 0.0),
        "rejected_quantity_kg": report_values.get("rejected_quantity_kg", 0.0),
        "received_by": report_values["received_by"], "received_at": now,
        "status": status, "created_at": now, "updated_at": now,
    }
    if not report_values["received_by"].strip():
        raise ValidationError("Receiver name is required")
    if "reason" in report_values:
        report["reason"] = report_values["reason"]
    if report_values.get("alerts_reviewed"):
        report["alerts_reviewed"] = True
    digest = hashlib.sha256(canonical_json(report).encode("utf-8")).hexdigest()
    outcome = "DELIVERY_REJECTED" if status == "REJECTED" else ("DELIVERED" if status == "DELIVERED" else "PARTIALLY_DELIVERED")
    async def _transaction(session):
        if status != "REJECTED":
            ship_keys = [k for k in (str(shipment["_id"]), shipment.get("shipment_id")) if k]
            active = await db.sensor_alerts.count_documents({"shipment_id": {"$in": ship_keys}, "status": "ACTIVE"}, session=session)
            if active and not report_values.get("alerts_reviewed"):
                raise ValidationError("Review the unresolved cold-chain alerts before confirming delivery")
        result = await db.delivery_reports.insert_one(to_mongo(report), session=session)
        report["_id"] = result.inserted_id
        await finalize_shipment(
            db, shipment, outcome, current_user["sub"], current_user["role"],
            report["delivered_quantity_kg"], report["damaged_quantity_kg"],
            report["missing_quantity_kg"], digest, session, rejected_qty=report["rejected_quantity_kg"],
        )
    await run_in_txn(_transaction)
    return _report_response(report)


@router.post("/shipments/{shipment_id}/confirm-delivery", response_model=DeliveryReportResponse)
async def confirm_delivery(shipment_id: str, data: ConfirmDeliveryRequest,
                           current_user: dict = Depends(get_current_user),
                           db: AsyncIOMotorDatabase = Depends(get_database)):
    if current_user["role"] != UserRole.BUYER:
        raise ForbiddenError("Only the buyer can confirm delivery")
    shipment = await resolve_doc(db.shipments, shipment_id, "Shipment", business_key="shipment_id")
    if shipment.get("buyer_id") != current_user["sub"]:
        raise ForbiddenError("Not authorized for this shipment")
    if shipment.get("status") != "OUT_FOR_DELIVERY":
        raise ValidationError("Shipment must be OUT_FOR_DELIVERY")
    loaded = shipment.get("loaded_weight_kg")
    from decimal import Decimal
    parts = sum(Decimal(str(value)) for value in (data.delivered_quantity_kg, data.damaged_quantity_kg, data.missing_quantity_kg))
    if loaded is None or parts != Decimal(str(loaded)):
        raise ValidationError("Delivered, damaged, and missing must equal loaded weight")
    status = "DELIVERED" if data.damaged_quantity_kg + data.missing_quantity_kg == 0 else "PARTIAL"
    return await _record_delivery(db, shipment, current_user, status, data.model_dump())


@router.post("/shipments/{shipment_id}/reject-delivery", response_model=DeliveryReportResponse)
async def reject_delivery(shipment_id: str, data: RejectDeliveryRequest,
                          current_user: dict = Depends(get_current_user),
                          db: AsyncIOMotorDatabase = Depends(get_database)):
    if current_user["role"] != UserRole.BUYER:
        raise ForbiddenError("Only the buyer can reject delivery")
    shipment = await resolve_doc(db.shipments, shipment_id, "Shipment", business_key="shipment_id")
    if shipment.get("buyer_id") != current_user["sub"]:
        raise ForbiddenError("Not authorized for this shipment")
    if shipment.get("status") != "OUT_FOR_DELIVERY":
        raise ValidationError("Shipment must be OUT_FOR_DELIVERY")
    if not data.reason.strip() or not data.received_by.strip():
        raise ValidationError("Reason and received_by are required")
    loaded = shipment.get("loaded_weight_kg")
    if loaded is None:
        raise ConflictError("Shipment has no verified loaded weight")
    values = data.model_dump() | {"rejected_quantity_kg": loaded}
    return await _record_delivery(db, shipment, current_user, "REJECTED", values)
