from datetime import datetime
from urllib.parse import urlencode

from fastapi import APIRouter, BackgroundTasks, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import RedirectResponse, Response
from sqlalchemy.orm import Session, joinedload

from ..account_security import PRIVATE_HEADERS, check_form
from ..auth import require_login
from ..database import get_db
from ..models import Vehicle, VehicleReviewDecision, VehicleVerification
from ..push_service import queue_notification
from ..vehicle_verification import founder_access, required_proofs
from .account import page

router = APIRouter()


def require_founder(request, db):
    user = require_login(request, db)
    if not founder_access(user):
        raise HTTPException(403, "Founder access is required.")
    return user


@router.get("/founder")
def founder_dashboard(request: Request, db: Session = Depends(get_db)):
    founder = require_founder(request, db)
    pending = db.query(VehicleVerification).options(
        joinedload(VehicleVerification.vehicle).joinedload(Vehicle.owner)
    ).filter_by(status="pending").order_by(VehicleVerification.submitted_at).all()
    history = db.query(VehicleReviewDecision, Vehicle.vehicle_number).join(
        Vehicle, Vehicle.id == VehicleReviewDecision.vehicle_id
    ).order_by(VehicleReviewDecision.id.desc()).limit(50).all()
    supporting_ids = {row.vehicle_id for row in db.query(VehicleVerification.vehicle_id).filter(
        VehicleVerification.status == "pending", VehicleVerification.supporting.is_not(None)
    )}
    return page(request, "founder.html", founder, pending=pending, history=history,
                supporting_ids=supporting_ids, success=request.query_params.get("success"))


@router.get("/vehicle-verification/{vehicle_id}/document/{kind}")
def view_document(vehicle_id: int, kind: str, request: Request, db: Session = Depends(get_db)):
    user = require_login(request, db)
    review = db.get(VehicleVerification, vehicle_id)
    if kind not in {"rc", "supporting"} or not review or not (founder_access(user) or review.vehicle.user_id == user.id):
        raise HTTPException(404, "Document unavailable.")
    data = review.rc if kind == "rc" else review.supporting
    if not data:
        raise HTTPException(404, "Document unavailable.")
    pdf = data.startswith(b"%PDF-")
    headers = {**PRIVATE_HEADERS, "X-Content-Type-Options": "nosniff",
               "Content-Disposition": 'attachment; filename="vehicle-proof.pdf"' if pdf else 'inline; filename="vehicle-proof.jpg"'}
    return Response(data, media_type="application/pdf" if pdf else "image/jpeg", headers=headers)


@router.post("/founder/{vehicle_id}/decision")
def decide(vehicle_id: int, request: Request, tasks: BackgroundTasks, csrf: str = Form(...),
           decision: str = Form(...), reason: str = Form("", max_length=300),
           submitted_at: str = Form(..., max_length=32), db: Session = Depends(get_db)):
    founder = require_founder(request, db)
    check_form(request, csrf, founder)
    reason = reason.strip()
    if decision not in {"approved", "rejected"} or (decision == "rejected" and not reason):
        raise HTTPException(400, "Choose a decision and provide a reason when rejecting.")
    try:
        submitted = datetime.fromisoformat(submitted_at)
    except ValueError:
        raise HTTPException(400, "Reload the review and try again.")
    changed = db.query(VehicleVerification).filter_by(vehicle_id=vehicle_id, status="pending", submitted_at=submitted).update(
        {"status": decision, "reason": reason or None, "rc": None, "supporting": None}
    )
    if not changed:
        raise HTTPException(409, "This request is no longer pending.")
    vehicle = db.get(Vehicle, vehicle_id)
    vehicle.is_active = decision == "approved"
    db.add(VehicleReviewDecision(vehicle_id=vehicle_id, reviewer_id=founder.id,
                                 status=decision, reason=reason or None))
    db.commit()
    queue_notification(tasks, db, vehicle.owner, "vehicle_" + decision)
    return RedirectResponse("/founder?" + urlencode({"success": f"{vehicle.vehicle_number} {decision}."}), status_code=303)


@router.post("/vehicle-verification/{vehicle_id}/resubmit")
def resubmit(vehicle_id: int, request: Request, csrf: str = Form(...),
             rc_document: UploadFile = File(...), supporting_document: UploadFile = File(None),
             db: Session = Depends(get_db)):
    user = require_login(request, db)
    check_form(request, csrf, user)
    review = db.get(VehicleVerification, vehicle_id)
    if not review or review.vehicle.user_id != user.id:
        raise HTTPException(404, "Request unavailable.")
    try:
        rc, supporting = required_proofs(rc_document, supporting_document)
    except HTTPException as exc:
        return RedirectResponse("/dashboard?" + urlencode({"error": exc.detail}), status_code=303)
    changed = db.query(VehicleVerification).filter_by(vehicle_id=vehicle_id, status="rejected").update(
        {"status": "pending", "reason": None, "rc": rc, "supporting": supporting, "submitted_at": datetime.utcnow()}
    )
    if not changed:
        raise HTTPException(409, "Only rejected requests can be resubmitted.")
    db.commit()
    return RedirectResponse("/dashboard?success=Documents+resubmitted+for+verification.", status_code=303)
