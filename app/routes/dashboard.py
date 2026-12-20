import io
import re
import secrets
import qrcode
from datetime import datetime, timedelta
from typing import Optional
from fastapi import APIRouter, Request, Depends, File, Form, Query, UploadFile, responses, status, Response, HTTPException
from sqlalchemy.orm import Session, joinedload
from sqlalchemy import func
from sqlalchemy.exc import IntegrityError

from ..database import get_db
from ..models import AlertPhoto, UnreadChat, User, Vehicle, SearchLog, VehicleAlert, VehicleShare, VehicleEmailInvite, vehicle_alert_access
from urllib.parse import urlencode
from ..auth import PLATE_HELP, require_login, clean_vehicle_number, get_current_user, valid_vehicle_number
from ..templates_engine import templates
from ..account_security import allow_attempt, check_form, public_base_url, token_digest, valid_email
from ..alert_tracking import alert_status, record_activity
from ..email_service import send_account_link_email
from .account import page as protected_page
from ..models import VehicleVerification, VehicleReviewDecision, VehicleParkingStatus, InternetCall, InternetCallCandidate
from .parking import parking_state
from ..vehicle_verification import required_proofs

router = APIRouter()


def validated_vehicle_contact(phone, notes):
    raw = phone.strip()
    digits = re.sub(r"\D", "", raw)
    if len(digits) == 12 and digits.startswith("91"):
        digits = digits[2:]
    if not re.fullmatch(r"[0-9 +().-]+", raw) or len(digits) != 10:
        return None, "Enter a valid 10-digit contact phone number."
    if len((notes or "").strip()) > 200:
        return None, "Keep the vehicle note within 200 characters."
    return digits, None

QUICK_REPLIES = {
    "coming": ("Coming in 2 minutes.", False),
    "moving": ("I’m moving the vehicle now.", False),
    "received": ("I’ve seen your alert and will check the vehicle.", False),
    "moved": ("Vehicle moved. Thank you for letting me know.", True),
}

@router.get("/dashboard")
def dashboard_view(
    request: Request,
    db: Session = Depends(get_db)
):
    current_user = require_login(request, db)
    vehicles = db.query(Vehicle).filter(
        Vehicle.user_id == current_user.id
    ).options(joinedload(Vehicle.verification)).order_by(Vehicle.created_at.desc()).all()

    # Fetch recent lookup logs and urgent alerts for all vehicles owned by this user
    vehicle_ids = [v.id for v in vehicles]
    recent_alerts = []

    if vehicle_ids:
        # Search lookups
        recent_alerts = db.query(SearchLog).options(joinedload(SearchLog.vehicle)).filter(
            SearchLog.vehicle_id.in_(vehicle_ids)
        ).order_by(SearchLog.created_at.desc()).limit(10).all()

    active_alerts = db.query(VehicleAlert).options(joinedload(VehicleAlert.vehicle)).join(VehicleAlert.vehicle).filter(
        vehicle_alert_access(current_user.id), VehicleAlert.is_resolved.is_(False)
    ).order_by(VehicleAlert.created_at.desc()).limit(20).all()
    pending_shares = db.query(VehicleShare).filter_by(user_id=current_user.id, accepted=False).count()
    pending_shares += VehicleEmailInvite.pending_for(db, current_user.email).count()

    error = request.query_params.get("error")
    success = request.query_params.get("success")

    return protected_page(request, "dashboard.html", current_user, **{
            "vehicles": vehicles,
            "parking_states": {v.id: parking_state(v) for v in vehicles},
            "recent_alerts": recent_alerts,
            "active_alerts": active_alerts,
            "photo_alert_ids": {row.alert_id for row in db.query(AlertPhoto.alert_id).filter(AlertPhoto.alert_id.in_([a.id for a in active_alerts]))},
            "pending_shares": pending_shares,
            "error": error,
            "success": success
        }
    )

@router.get("/alerts")
def my_alerts(request: Request, tab: str = "received", page: int = Query(1, ge=1, le=100000),
              db: Session = Depends(get_db)):
    current_user = require_login(request, db)
    tab = "sent" if tab == "sent" else "received"
    scope = VehicleAlert.sender_id == current_user.id if tab == "sent" else vehicle_alert_access(current_user.id)
    page_size = 20
    alerts = (db.query(VehicleAlert, Vehicle.vehicle_number).join(VehicleAlert.vehicle)
              .filter(scope).order_by(VehicleAlert.created_at.desc(), VehicleAlert.id.desc())
              .offset((page - 1) * page_size).limit(page_size + 1).all())
    return protected_page(request, "alerts.html", current_user, tab=tab, page=page,
                          alert_states={a.id: alert_status(a) for a, _ in alerts[:page_size]},
                          photo_alert_ids={row.alert_id for row in db.query(AlertPhoto.alert_id).filter(AlertPhoto.alert_id.in_([a.id for a, _ in alerts[:page_size]]))},
                          alerts=alerts[:page_size], has_more=len(alerts) > page_size and page < 100000,
                          success=request.query_params.get("success"))


@router.post("/alerts/{alert_id}/reply")
def reply_from_history(alert_id: int, request: Request, csrf: str = Form(...),
                       reply: str = Form("", max_length=200), resolve: bool = Form(False),
                       quick_reply: str = Form("", max_length=20),
                       db: Session = Depends(get_db)):
    user = require_login(request, db)
    check_form(request, csrf, user)
    alert = db.query(VehicleAlert).join(VehicleAlert.vehicle).filter(
        VehicleAlert.id == alert_id, vehicle_alert_access(user.id)
    ).first()
    if not alert:
        raise HTTPException(404, "Alert not found")
    if quick_reply:
        if quick_reply not in QUICK_REPLIES:
            raise HTTPException(400, "Choose a valid quick reply.")
        reply, resolve = QUICK_REPLIES[quick_reply]
    reply = reply.strip()
    if not reply and not resolve:
        raise HTTPException(400, "Enter a reply or mark the alert resolved.")
    record_activity(db, alert, responded=bool(reply), resolved=resolve)
    if reply:
        alert.owner_response = reply
    if resolve:
        alert.is_resolved = True
    db.commit()
    return responses.RedirectResponse("/alerts?success=" + ("Alert+resolved" if resolve else "Reply+sent"), status_code=303)

@router.post("/dashboard/alert/resolve/{alert_id}")
def resolve_alert(
    alert_id: int,
    request: Request,
    db: Session = Depends(get_db)
):
    current_user = require_login(request, db)
    alert = db.query(VehicleAlert).join(Vehicle).filter(
        VehicleAlert.id == alert_id,
        vehicle_alert_access(current_user.id)
    ).first()

    if alert:
        record_activity(db, alert, resolved=True)
        alert.is_resolved = True
        db.commit()
        return responses.RedirectResponse(
            url="/dashboard?success=Alert+marked+as+resolved!",
            status_code=status.HTTP_303_SEE_OTHER
        )

    return responses.RedirectResponse(
        url="/dashboard?error=Alert+not+found.",
        status_code=status.HTTP_303_SEE_OTHER
    )

@router.get("/api/alerts/live")
def get_live_alerts(
    request: Request,
    db: Session = Depends(get_db)
):
    """
    Real-time polling endpoint for in-app alert popups and mobile push notifications.
    """
    current_user = get_current_user(request, db)
    if not current_user:
        return responses.JSONResponse(
            {"logged_in": False, "alerts": [], "unread_chat_ids": []},
            headers={"Cache-Control": "no-store"},
        )

    unresolved_alerts = (
        db.query(VehicleAlert, Vehicle.vehicle_number)
        .join(VehicleAlert.vehicle)
        .filter(vehicle_alert_access(current_user.id), VehicleAlert.is_resolved.is_(False))
        .order_by(VehicleAlert.created_at.desc())
        .limit(5).all()
    )

    photo_ids = {row.alert_id for row in db.query(AlertPhoto.alert_id).filter(AlertPhoto.alert_id.in_([a.id for a, _ in unresolved_alerts]))}
    alert_list = []
    for a, vehicle_number in unresolved_alerts:
        alert_list.append({
            "id": a.id,
            "vehicle_number": vehicle_number,
            "reason": a.reason,
            "message": a.message or "",
            "sender_phone": a.sender_phone or "",
            "photo_url": f"/alerts/{a.id}/photo" if a.id in photo_ids else None,
            "created_at": a.created_at.strftime("%I:%M %p")
        })

    unread_chat_ids = [row.chat_id for row in db.query(UnreadChat.chat_id).filter_by(recipient_id=current_user.id)]
    decisions = db.query(VehicleReviewDecision.id, VehicleReviewDecision.status, Vehicle.vehicle_number).join(
        Vehicle, Vehicle.id == VehicleReviewDecision.vehicle_id
    ).filter(Vehicle.user_id == current_user.id, VehicleReviewDecision.created_at >= datetime.utcnow() - timedelta(days=7)
    ).order_by(VehicleReviewDecision.id.desc()).limit(5).all()
    return responses.JSONResponse(
        {"logged_in": True, "alerts": alert_list, "unread_chat_ids": unread_chat_ids,
         "vehicle_decisions": [dict(row._mapping) for row in decisions]},
        headers={"Cache-Control": "no-store"},
    )

@router.post("/api/alert/resolve")
def api_resolve_alert(
    request: Request,
    alert_id: int = Form(...),
    db: Session = Depends(get_db)
):
    """
    AJAX endpoint to mark an alert as resolved directly from the in-app popup.
    """
    current_user = get_current_user(request, db)
    if not current_user:
        return responses.JSONResponse(status_code=401, content={"success": False, "error": "Not logged in"})

    alert = db.query(VehicleAlert).join(Vehicle).filter(
        VehicleAlert.id == alert_id,
        vehicle_alert_access(current_user.id)
    ).first()

    if alert:
        record_activity(db, alert, resolved=True)
        alert.is_resolved = True
        db.commit()
        return {"success": True, "message": "Alert marked as resolved"}

    return responses.JSONResponse(status_code=404, content={"success": False, "error": "Alert not found"})

@router.post("/api/alert/respond")
def api_respond_alert(
    request: Request,
    alert_id: int = Form(...),
    response_text: str = Form(..., min_length=1, max_length=200),
    mark_resolved: bool = Form(False),
    db: Session = Depends(get_db)
):
    """
    Owner clicks 'On my way in 2 mins' or 'Moving car now' -> saves response so searcher sees it live.
    """
    current_user = get_current_user(request, db)
    if not current_user:
        return responses.JSONResponse(status_code=401, content={"success": False, "error": "Not logged in"})

    alert = db.query(VehicleAlert).join(Vehicle).filter(
        VehicleAlert.id == alert_id,
        vehicle_alert_access(current_user.id)
    ).first()

    if alert:
        if not response_text.strip():
            raise HTTPException(400, "Enter a reply before sending.")
        record_activity(db, alert, responded=True, resolved=mark_resolved)
        alert.owner_response = response_text.strip()
        if mark_resolved:
            alert.is_resolved = True
        db.commit()
        return {"success": True, "message": "Response recorded", "owner_response": alert.owner_response}

    return responses.JSONResponse(status_code=404, content={"success": False, "error": "Alert not found"})

@router.get("/api/alert/status/{alert_id}")
def api_check_alert_status(
    alert_id: int,
    request: Request,
    db: Session = Depends(get_db)
):
    current_user = get_current_user(request, db)
    alert = None
    if current_user:
        alert = db.query(VehicleAlert).join(VehicleAlert.vehicle).filter(
            VehicleAlert.id == alert_id,
            (VehicleAlert.sender_id == current_user.id) | vehicle_alert_access(current_user.id),
        ).first()
    payload = {
        "found": True,
        **alert_status(alert),
    } if alert else {"found": False}
    return responses.JSONResponse(payload, headers={"Cache-Control": "no-store"})


@router.post("/api/alert/{alert_id}/seen")
def mark_alert_seen(alert_id: int, request: Request, db: Session = Depends(get_db)):
    user = get_current_user(request, db)
    if not user:
        return responses.JSONResponse({"detail": "Sign in to view this alert."}, status_code=401)
    # JSON-only, together with the same-origin middleware, prevents form CSRF.
    if request.headers.get("content-type", "").split(";", 1)[0].strip().lower() != "application/json":
        raise HTTPException(415, "Send alert receipts as JSON.")
    alert = db.query(VehicleAlert).join(VehicleAlert.vehicle).filter(
        VehicleAlert.id == alert_id, vehicle_alert_access(user.id)
    ).first()
    if not alert or alert.sender_id == user.id:
        raise HTTPException(404, "Alert not found.")
    record_activity(db, alert)
    db.commit()
    return responses.JSONResponse(alert_status(alert), headers={"Cache-Control": "no-store"})


@router.get("/api/alerts/status")
def alert_status_batch(request: Request, ids: str = Query(..., max_length=250), db: Session = Depends(get_db)):
    user = get_current_user(request, db)
    if not user:
        return responses.JSONResponse({"detail": "Sign in to track alerts."}, status_code=401)
    parts = ids.split(",")
    if not 1 <= len(parts) <= 20 or any(not re.fullmatch(r"[0-9]{1,10}", part) or not 1 <= int(part) <= 2147483647 for part in parts):
        raise HTTPException(400, "Choose up to 20 valid alerts.")
    alerts = db.query(VehicleAlert).join(VehicleAlert.vehicle).filter(
        VehicleAlert.id.in_([int(part) for part in parts]),
        (VehicleAlert.sender_id == user.id) | vehicle_alert_access(user.id),
    ).all()
    return responses.JSONResponse({"alerts": [alert_status(a) for a in alerts]}, headers={"Cache-Control": "no-store"})

@router.get("/vehicle-sharing")
def vehicle_sharing(request: Request, db: Session = Depends(get_db)):
    user = require_login(request, db)
    owned = db.query(Vehicle).filter_by(user_id=user.id).order_by(Vehicle.vehicle_number).all()
    incoming = db.query(VehicleShare).filter_by(user_id=user.id).all()
    return protected_page(request, "vehicle_sharing.html", user, owned=owned, incoming=incoming,
                          email_invites=VehicleEmailInvite.pending_for(db, user.email).all(), now=datetime.utcnow(),
                          success=request.query_params.get("success"), error=request.query_params.get("error"))


def sharing_redirect(message, field="success"):
    return responses.RedirectResponse("/vehicle-sharing?" + urlencode({field: message}), status_code=303)


@router.post("/vehicle-sharing/{vehicle_id}/invite")
def invite_driver(vehicle_id: int, request: Request, email: str = Form(..., max_length=120),
                  csrf: str = Form(...), db: Session = Depends(get_db)):
    user = require_login(request, db)
    check_form(request, csrf, user)
    vehicle = db.query(Vehicle).filter_by(id=vehicle_id, user_id=user.id).first()
    if not vehicle:
        raise HTTPException(404, "Vehicle not found")
    email = email.strip().lower()
    if not valid_email(email):
        return sharing_redirect("Enter a valid email address.", "error")
    member = db.query(User).filter(func.lower(User.email) == email).first()
    if not member:
        return invite_by_email(request, db, vehicle, email)
    if member.id == user.id:
        return sharing_redirect("Enter someone else’s email address.", "error")
    if VehicleEmailInvite.pending_for(db, email).filter_by(vehicle_id=vehicle.id).first():
        return sharing_redirect("They already have an invitation. They can accept it under Shared with me on the Shared vehicles page.", "error")
    if db.get(VehicleShare, (vehicle.id, member.id)):
        return sharing_redirect("This person already has an invitation or access.", "error")
    db.add(VehicleShare(vehicle_id=vehicle.id, user_id=member.id))
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        return sharing_redirect("The invitation could not be created. Refresh and try again.", "error")
    return sharing_redirect("Invitation ready. Ask them to sign in, open My vehicles → Shared vehicles, and choose Accept invitation under Shared with me.")


def invite_by_email(request, db, vehicle, email):
    if VehicleEmailInvite.pending_for(db, email).filter_by(vehicle_id=vehicle.id).first():
        return sharing_redirect("An invitation was already emailed to this address. Ask them to check their inbox or spam folder.", "error")
    try:
        base_url = public_base_url(request)
    except HTTPException:
        return sharing_redirect("Invitation email is temporarily unavailable. Try again later.", "error")
    vehicle_id, owner_id = vehicle.id, vehicle.user_id
    if not allow_attempt(db, f"vehicle-invite:{owner_id}", maximum=5, seconds=3600):
        return sharing_redirect("You’ve reached the email invitation limit. Try again in an hour.", "error")
    if not allow_attempt(db, f"vehicle-invite-recipient:{email}", maximum=3, seconds=3600):
        return sharing_redirect("Too many invitations were sent to this address. Try again later.", "error")

    token = secrets.token_urlsafe(32)
    invitation = VehicleEmailInvite(vehicle_id=vehicle_id, email=email, token_hash=token_digest(token),
                                    expires_at=datetime.utcnow() + timedelta(days=7))
    db.merge(invitation)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        return sharing_redirect("The invitation changed. Refresh and try again.", "error")
    link = base_url + "/register?" + urlencode({"invite": token})
    if not send_account_link_email(email, link, "vehicle_invite", vehicle.owner.name):
        db.rollback()
        return sharing_redirect("We couldn’t send the invitation email. Try again later.", "error")
    db.commit()
    return sharing_redirect("Invitation emailed. They’ll open the email, create and verify their account, then select View invitation to accept it.")


@router.post("/vehicle-sharing/{vehicle_id}/accept")
def accept_driver_invite(vehicle_id: int, request: Request, csrf: str = Form(...), db: Session = Depends(get_db)):
    user = require_login(request, db)
    check_form(request, csrf, user)
    updated = db.query(VehicleShare).filter_by(vehicle_id=vehicle_id, user_id=user.id).update({"accepted": True})
    pending = VehicleEmailInvite.pending_for(db, user.email).filter_by(vehicle_id=vehicle_id)
    consumed = pending.delete(synchronize_session=False)
    if not updated and not consumed:
        raise HTTPException(404, "Invitation not found")
    if not updated:
        db.add(VehicleShare(vehicle_id=vehicle_id, user_id=user.id, accepted=True))
    db.commit()
    return sharing_redirect("You can now receive and respond to alerts for this vehicle.")


@router.post("/vehicle-sharing/{vehicle_id}/remove/{member_id}")
def remove_driver(vehicle_id: int, member_id: int, request: Request,
                  csrf: str = Form(...), db: Session = Depends(get_db)):
    user = require_login(request, db)
    check_form(request, csrf, user)
    if user.id != member_id and not db.query(Vehicle.id).filter_by(id=vehicle_id, user_id=user.id).first():
        raise HTTPException(404, "Shared vehicle not found")
    db.query(VehicleShare).filter_by(vehicle_id=vehicle_id, user_id=member_id).delete()
    db.commit()
    return sharing_redirect("Invitation or shared access removed.")


@router.post("/vehicle-sharing/{vehicle_id}/cancel-email")
def cancel_email_invite(vehicle_id: int, request: Request, email: str = Form(..., max_length=120),
                        csrf: str = Form(...), db: Session = Depends(get_db)):
    user = require_login(request, db)
    check_form(request, csrf, user)
    if user.email != email and not db.query(Vehicle.id).filter_by(id=vehicle_id, user_id=user.id).first():
        raise HTTPException(404, "Invitation not found")
    db.query(VehicleEmailInvite).filter_by(vehicle_id=vehicle_id, email=email).delete()
    db.commit()
    return sharing_redirect("Invitation removed.")


@router.post("/dashboard/vehicle/add")
def add_vehicle(
    request: Request,
    vehicle_number: str = Form(...),
    contact_phone: str = Form(...),
    notes: Optional[str] = Form(None),
    csrf: str = Form(""),
    rc_document: Optional[UploadFile] = File(None),
    supporting_document: Optional[UploadFile] = File(None),
    db: Session = Depends(get_db)
):
    current_user = require_login(request, db)
    clean_v_num = clean_vehicle_number(vehicle_number)
    phone, error = validated_vehicle_contact(contact_phone, notes)
    if error:
        return responses.RedirectResponse("/dashboard?" + urlencode({"error": error}), status_code=303)

    if not valid_vehicle_number(vehicle_number):
        return responses.RedirectResponse(
            url="/dashboard?" + urlencode({"error": PLATE_HELP}),
            status_code=status.HTTP_303_SEE_OTHER
        )

    # Check if vehicle number already registered
    existing_vehicle = db.query(Vehicle).filter(Vehicle.vehicle_number == clean_v_num).first()
    if existing_vehicle:
        return responses.RedirectResponse(
            url=f"/dashboard?error=Vehicle+{clean_v_num}+is+already+registered.",
            status_code=status.HTTP_303_SEE_OTHER
        )

    try:
        rc, supporting = required_proofs(rc_document, supporting_document)
        check_form(request, csrf, current_user)
    except HTTPException as exc:
        return responses.RedirectResponse("/dashboard?" + urlencode({"error": exc.detail}), status_code=303)

    vehicle = Vehicle(
        user_id=current_user.id,
        vehicle_number=clean_v_num,
        contact_phone=phone,
        notes=notes.strip() if notes else None,
        is_active=False,
    )
    vehicle.verification = VehicleVerification(rc=rc, supporting=supporting)
    db.add(vehicle)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        return responses.RedirectResponse("/dashboard?error=Vehicle+is+already+registered.", status_code=303)

    return responses.RedirectResponse(
        url="/dashboard?" + urlencode({"success": f"Vehicle {clean_v_num} submitted for verification."}),
        status_code=status.HTTP_303_SEE_OTHER
    )

@router.post("/dashboard/vehicle/edit/{vehicle_id}")
def edit_vehicle(
    vehicle_id: int,
    request: Request,
    contact_phone: str = Form(...),
    notes: Optional[str] = Form(None),
    db: Session = Depends(get_db)
):
    current_user = require_login(request, db)

    vehicle = db.query(Vehicle).filter(
        Vehicle.id == vehicle_id,
        Vehicle.user_id == current_user.id
    ).first()

    if not vehicle:
        return responses.RedirectResponse(
            url="/dashboard?error=Vehicle+not+found+or+permission+denied.",
            status_code=status.HTTP_303_SEE_OTHER
        )

    phone, error = validated_vehicle_contact(contact_phone, notes)
    if error:
        return responses.RedirectResponse("/dashboard?" + urlencode({"error": error}), status_code=303)
    vehicle.contact_phone = phone
    vehicle.notes = notes.strip() if notes else None
    db.commit()

    return responses.RedirectResponse(
        url=f"/dashboard?success=Vehicle+{vehicle.vehicle_number}+updated+successfully!",
        status_code=status.HTTP_303_SEE_OTHER
    )

@router.post("/dashboard/vehicle/toggle/{vehicle_id}")
def toggle_vehicle_status(
    vehicle_id: int,
    request: Request,
    db: Session = Depends(get_db)
):
    current_user = require_login(request, db)

    vehicle = db.query(Vehicle).filter(
        Vehicle.id == vehicle_id,
        Vehicle.user_id == current_user.id
    ).with_for_update(of=Vehicle).first()

    if not vehicle:
        return responses.RedirectResponse(
            url="/dashboard?error=Vehicle+not+found.",
            status_code=status.HTTP_303_SEE_OTHER
        )

    if vehicle.verification and vehicle.verification.status != "approved":
        return responses.RedirectResponse("/dashboard?error=Vehicle+verification+is+required+first.", status_code=303)
    vehicle.is_active = not vehicle.is_active
    if not vehicle.is_active:
        db.query(VehicleParkingStatus).filter_by(vehicle_id=vehicle.id).delete()
    db.commit()

    message = (f"{vehicle.vehicle_number} is visible. People can find it and contact you again."
               if vehicle.is_active else
               f"{vehicle.vehicle_number} is hidden. Searches and new messages are stopped until you make it visible again.")
    return responses.RedirectResponse(
        url="/dashboard?" + urlencode({"success": message}),
        status_code=status.HTTP_303_SEE_OTHER
    )

@router.post("/dashboard/vehicle/delete/{vehicle_id}")
def delete_vehicle(
    vehicle_id: int,
    request: Request,
    db: Session = Depends(get_db)
):
    current_user = require_login(request, db)

    vehicle = db.query(Vehicle).filter(
        Vehicle.id == vehicle_id,
        Vehicle.user_id == current_user.id
    ).first()

    if not vehicle:
        return responses.RedirectResponse(
            url="/dashboard?error=Vehicle+not+found+or+permission+denied.",
            status_code=status.HTTP_303_SEE_OTHER
        )

    v_num = vehicle.vehicle_number
    db.query(InternetCallCandidate).filter(InternetCallCandidate.call_id.in_(db.query(InternetCall.id).filter_by(vehicle_id=vehicle.id))).delete(synchronize_session=False)
    db.query(InternetCall).filter_by(vehicle_id=vehicle.id).delete()
    db.query(VehicleReviewDecision).filter_by(vehicle_id=vehicle.id).delete()
    db.delete(vehicle)
    db.commit()

    return responses.RedirectResponse(
        url=f"/dashboard?success=Vehicle+{v_num}+removed+successfully.",
        status_code=status.HTTP_303_SEE_OTHER
    )

# Windshield Sticker Page
def sticker_target(request: Request, vehicle_number: str) -> str:
    return public_base_url(request) + "/search?" + urlencode({"q": vehicle_number})


@router.get("/sticker/{vehicle_number}")
def view_sticker(
    vehicle_number: str,
    request: Request,
    db: Session = Depends(get_db)
):
    clean_v_num = clean_vehicle_number(vehicle_number)
    vehicle = db.query(Vehicle).filter(
        Vehicle.vehicle_number == clean_v_num
    ).first()

    if not vehicle or (vehicle.verification and vehicle.verification.status != "approved"):
        return responses.RedirectResponse(
            url="/dashboard?" + urlencode({"error":"This vehicle is no longer registered. Add it again if you need a new sticker."}),
            status_code=status.HTTP_303_SEE_OTHER,
        )

    return templates.TemplateResponse(
        "sticker.html",
        {
            "request": request,
            "vehicle": vehicle,
            "sticker_url": sticker_target(request, vehicle.vehicle_number),
        }
    )

# High-Res QR Code Image Stream
@router.get("/qr/{vehicle_number}")
def generate_qr(
    vehicle_number: str,
    request: Request,
    db: Session = Depends(get_db)
):
    clean_v_num = clean_vehicle_number(vehicle_number)
    vehicle = db.query(Vehicle).filter(
        Vehicle.vehicle_number == clean_v_num
    ).first()

    if not vehicle or (vehicle.verification and vehicle.verification.status != "approved"):
        raise HTTPException(status_code=404, detail="Vehicle not found")

    target_url = sticker_target(request, clean_v_num)

    qr = qrcode.QRCode(
        version=1,
        error_correction=qrcode.constants.ERROR_CORRECT_M,
        box_size=10,
        border=4,
    )
    qr.add_data(target_url)
    qr.make(fit=True)
    img = qr.make_image(fill_color="#0f172a", back_color="#ffffff")

    buf = io.BytesIO()
    img.save(buf, format="PNG")
    buf.seek(0)

    return Response(content=buf.getvalue(), media_type="image/png")
