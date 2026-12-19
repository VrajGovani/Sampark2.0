import re
import secrets
import jwt
import urllib.parse
from datetime import datetime, timezone, timedelta
from typing import Optional
import logging
from xml.sax.saxutils import escape, quoteattr
from fastapi import APIRouter, BackgroundTasks, HTTPException, Request, Depends, Query, Form, File, UploadFile, responses, status
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..database import get_db
from ..models import AlertPhoto, GuestAlertClaim, OwnerEmailAttempt, Vehicle, SearchLog, VehicleAlert, VehicleShare, vehicle_alert_access
from ..alert_photos import prepare_photo
from ..auth import PLATE_HELP, get_current_user, clean_vehicle_number, valid_vehicle_number, create_access_token, SECRET_KEY, ALGORITHM
from ..templates_engine import templates
from ..voice import initiate_masked_call
from ..email_service import owner_email_settings, send_owner_message_email
from ..sms import send_vehicle_alert_whatsapp
from ..account_security import public_base_url, form_token, check_form, token_digest, allow_attempt
from ..push_service import queue_notification

router = APIRouter()
logger = logging.getLogger(__name__)

TRACK_HEADERS = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer", "X-Robots-Tag": "noindex, nofollow"}


def tracked_guest_alert(token, db):
    try:
        claims = jwt.decode(token, SECRET_KEY, algorithms=[ALGORITHM])
        if claims.get("purpose") != "guest_alert_tracking" or type(claims.get("alert_id")) is not int:
            raise ValueError()
        alert = db.query(VehicleAlert).filter_by(id=claims["alert_id"], sender_id=None).first()
        if alert:
            return alert
    except (jwt.InvalidTokenError, ValueError, TypeError):
        pass
    raise HTTPException(404, "This tracking link is unavailable or has expired.")


@router.get("/track-alert")
def guest_tracking_page(request: Request, token: str = "", db: Session = Depends(get_db)):
    try:
        alert = tracked_guest_alert(token, db)
    except HTTPException:
        return templates.TemplateResponse("guest_tracking.html", {"request": request, "current_user": None, "alert": None}, status_code=404, headers=TRACK_HEADERS)
    return templates.TemplateResponse("guest_tracking.html", {"request": request, "current_user": None, "alert": alert, "tracking_token": token, "has_photo": db.get(AlertPhoto, alert.id) is not None}, headers=TRACK_HEADERS)


@router.get("/alerts/{alert_id}/photo")
def view_alert_photo(alert_id: int, request: Request, token: str = "", db: Session = Depends(get_db)):
    allowed = False
    if token:
        try:
            claims = jwt.decode(token, SECRET_KEY, algorithms=[ALGORITHM])
            if claims.get("purpose") == "alert_photo":
                allowed = claims.get("alert_id") == alert_id
            else:
                allowed = tracked_guest_alert(token, db).id == alert_id
        except (jwt.InvalidTokenError, TypeError):
            raise HTTPException(404, "Photo unavailable.")
    else:
        user = get_current_user(request, db)
        if user:
            allowed = db.query(VehicleAlert.id).join(VehicleAlert.vehicle).filter(
                VehicleAlert.id == alert_id,
                (VehicleAlert.sender_id == user.id) | vehicle_alert_access(user.id),
            ).first() is not None
    photo = db.get(AlertPhoto, alert_id) if allowed else None
    if not photo:
        raise HTTPException(404, "Photo unavailable.")
    return responses.Response(photo.data, media_type="image/jpeg", headers={**TRACK_HEADERS,
                              "X-Content-Type-Options": "nosniff", "Content-Disposition": 'inline; filename="alert-photo.jpg"'})


@router.get("/api/guest-alert/status")
def guest_tracking_status(token: str = "", db: Session = Depends(get_db)):
    alert = tracked_guest_alert(token, db)
    return responses.JSONResponse({"is_resolved": alert.is_resolved, "owner_response": alert.owner_response or ""}, headers=TRACK_HEADERS)


def lookup_page(request, context):
    csrf, nonce = form_token(request)
    context["guest_csrf"] = csrf
    response = templates.TemplateResponse("search.html", context, headers={"Cache-Control": "no-store"})
    response.set_cookie("sampark_account_form", nonce, httponly=True,
                        secure=request.url.scheme == "https", samesite="lax", max_age=365 * 86400)
    return response

def format_whatsapp_phone(phone: str) -> str:
    """Format phone number for wa.me link: only digits, defaults to 91 for 10 digit numbers."""
    digits = re.sub(r"\D", "", phone or "")
    if len(digits) == 10:
        return "91" + digits
    return digits

def mask_phone_number(phone: str) -> str:
    """
    Heavily masks the phone number with asterisks for maximum on-screen privacy.
    e.g. '9876543210' -> '+91 ********10'
    """
    digits = re.sub(r"\D", "", phone or "")
    if len(digits) >= 10:
        core = digits[-10:]
        return f"+91 ********{core[-2:]}"
    elif len(digits) >= 4:
        return f"{'*' * (len(digits) - 2)}{digits[-2:]}"
    return "**********"

@router.get("/")
def home_search(
    request: Request,
    q: Optional[str] = None,
    db: Session = Depends(get_db)
):
    current_user = get_current_user(request, db)
    error = request.query_params.get("error")
    success = request.query_params.get("success")

    # If user submitted a query to search
    if q and q.strip():
        # Public lookup only exposes the masked contact and public vehicle note.
        normalized_q = clean_vehicle_number(q)
        invalid_plate = not valid_vehicle_number(q)
        vehicle = None if invalid_plate else db.query(Vehicle).filter(
            Vehicle.vehicle_number == normalized_q,
            Vehicle.is_active == True
        ).first()

        clean_wa_phone = ""
        masked_phone = ""
        if vehicle:
            clean_wa_phone = format_whatsapp_phone(vehicle.contact_phone)
            masked_phone = mask_phone_number(vehicle.contact_phone)

            # Log search event if someone else searches the vehicle
            if not current_user or vehicle.user_id != current_user.id:
                try:
                    log_entry = SearchLog(
                        vehicle_id=vehicle.id,
                        searched_by_id=current_user.id if current_user else None
                    )
                    db.add(log_entry)
                    db.commit()
                except Exception:
                    db.rollback()

        return lookup_page(request,
            {
                "request": request,
                "current_user": current_user,
                "query": q,
                "searched": not invalid_plate,
                "vehicle": vehicle,
                "masked_phone": masked_phone,
                "clean_wa_phone": clean_wa_phone,
                "error": PLATE_HELP if invalid_plate else error,
                "success": success
            }
        )

    # Clean home view with search bar
    return lookup_page(request,
        {
            "request": request,
            "current_user": current_user,
            "query": "",
            "searched": False,
            "vehicle": None,
            "masked_phone": "",
            "clean_wa_phone": "",
            "error": error,
            "success": success
        }
    )

@router.get("/search")
def search_redirect(
    request: Request,
    q: Optional[str] = None,
    db: Session = Depends(get_db)
):
    return home_search(request, q, db)

# Short vehicle URL redirect: /v/DL01AB1234
@router.get("/v/{vehicle_number}")
def short_vehicle_url(
    vehicle_number: str
):
    clean_v = clean_vehicle_number(vehicle_number)
    return responses.RedirectResponse(url=f"/search?q={clean_v}", status_code=status.HTTP_303_SEE_OTHER)

# JSON API
@router.get("/api/search")
def api_search(
    request: Request,
    q: str = Query(..., description="Vehicle registration number"),
    db: Session = Depends(get_db)
):
    normalized = clean_vehicle_number(q)
    if not valid_vehicle_number(q):
        return responses.JSONResponse(status_code=400, content={"error": PLATE_HELP})
    vehicle = db.query(Vehicle).filter(
        Vehicle.vehicle_number == normalized,
        Vehicle.is_active == True
    ).first()

    if not vehicle:
        if not valid_vehicle_number(q):
            return responses.JSONResponse(status_code=400, content={"error": PLATE_HELP})
        return {
            "found": False,
            "query": q,
            "normalized": normalized,
            "message": "Vehicle not found"
        }

    return {
        "found": True,
        "vehicle_number": vehicle.vehicle_number,
        "masked_phone": mask_phone_number(vehicle.contact_phone),
        "notes": vehicle.notes
    }

# Masked Calling API Endpoint (Uber-style)
@router.get("/api/voice/twiml")
@router.post("/api/voice/twiml")
def get_twiml_endpoint(
    to: str = Query(...),
    caller_id: str = Query(...),
    vehicle: Optional[str] = Query("")
):
    """
    Public TwiML webhook endpoint for Twilio Voice bridging.
    """
    if (not re.fullmatch(r"\+[0-9]{10,15}", to) or
            not re.fullmatch(r"\+[0-9]{10,15}", caller_id) or
            (vehicle and not valid_vehicle_number(vehicle))):
        raise HTTPException(400, "Invalid call details.")
    plate_text = escape(f"for vehicle {vehicle}" if vehicle else "")
    xml_content = f"""<?xml version="1.0" encoding="UTF-8"?>
<Response>
    <Say voice="Polly.Aditi" language="en-IN">Connecting your masked call to the vehicle owner {plate_text}. Please hold.</Say>
    <Dial callerId={quoteattr(caller_id)} timeout="30">
        <Number>{to}</Number>
    </Dial>
</Response>"""
    return responses.Response(content=xml_content, media_type="application/xml")

@router.post("/api/call/mask")
def api_masked_call(
    request: Request,
    vehicle_number: str = Form(...),
    db: Session = Depends(get_db)
):
    current_user = get_current_user(request, db)
    if not current_user:
        return responses.JSONResponse(
            status_code=401,
            content={"success": False, "error": "Please sign in first to place a masked call."}
        )

    clean_v = clean_vehicle_number(vehicle_number)
    if not valid_vehicle_number(vehicle_number):
        raise HTTPException(400, PLATE_HELP)
    vehicle = db.query(Vehicle).filter(
        Vehicle.vehicle_number == clean_v,
        Vehicle.is_active == True
    ).first()

    if not vehicle:
        return responses.JSONResponse(
            status_code=404,
            content={"success": False, "error": "Vehicle not found or owner has paused contact."}
        )

    # Check if user is trying to call themselves
    if vehicle.user_id == current_user.id:
        return responses.JSONResponse(
            status_code=400,
            content={"success": False, "error": "This is your own registered vehicle! You cannot call yourself."}
        )

    caller_phone = current_user.phone
    owner_phone = vehicle.contact_phone

    if (not allow_attempt(db, f"masked-call-user:{current_user.id}", maximum=3, seconds=300) or
            not allow_attempt(db, f"masked-call-owner:{vehicle.user_id}", maximum=10, seconds=3600)):
        return responses.JSONResponse(status_code=429, content={"success": False, "error": "Call limit reached. Please try again later."})

    # Initiate masked call bridging via Twilio
    result = initiate_masked_call(
        caller_phone=caller_phone,
        owner_phone=owner_phone,
        vehicle_number=clean_v
    )

    # Log search/call event
    try:
        log_entry = SearchLog(
            vehicle_id=vehicle.id,
            searched_by_id=current_user.id
        )
        db.add(log_entry)
        db.commit()
    except Exception:
        db.rollback()

    if result.get("success"):
        return {
            "success": True,
            "message": "📞 Call initiated! Pick up your ringing phone to speak with the vehicle owner.",
        }
    else:
        return responses.JSONResponse(
            status_code=400,
            content={
                "success": False,
                "error": "We couldn't connect the call. Please send an alert or try again later."
            }
        )

def dispatch_owner_email(db: Session, sender_id: int, vehicle: Vehicle, message: str, request: Request,
                         *, reason: str = "", sender_phone: str = "", photo_data: bytes = None, alert_id: int = None) -> str:
    recipient = vehicle.owner.email if vehicle.owner else None
    if not recipient:
        return "no_address"

    api_key, sender = owner_email_settings()
    if not api_key or not sender:
        return "unavailable"

    try:
        dashboard_url = public_base_url(request) + "/dashboard"
    except HTTPException:
        return "unavailable"

    plate = vehicle.vehicle_number
    minute = datetime.now(timezone.utc).replace(second=0, microsecond=0, tzinfo=None)
    if sender_id is None:
        if not allow_attempt(db, f"guest-owner-email:{vehicle.user_id}", maximum=1, seconds=60):
            return "rate_limited"
    else:
        db.add(OwnerEmailAttempt(sender_id=sender_id, owner_id=vehicle.user_id, minute=minute))
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            return "rate_limited"

    return send_owner_message_email(recipient, plate, message, api_key, sender,
                                    reason=reason, sender_phone=sender_phone,
                                    photo_data=photo_data,
                                    dashboard_url=dashboard_url, owner_name=vehicle.owner.name)


@router.post("/search/email-owner")
def email_owner(
    request: Request,
    vehicle_number: str = Form(...),
    message: str = Form(...),
    db: Session = Depends(get_db),
):
    plate = clean_vehicle_number(vehicle_number)
    current_user = get_current_user(request, db)
    if not current_user:
        query = urllib.parse.urlencode({"next": f"/search?q={plate}", "error": "Sign in to email the owner."})
        return responses.RedirectResponse(f"/login?{query}", status_code=303)

    vehicle = db.query(Vehicle).filter(
        Vehicle.vehicle_number == plate, Vehicle.is_active.is_(True)
    ).first()
    message = message.strip()
    feedback = "error"
    if not vehicle or vehicle.user_id == current_user.id or not vehicle.owner or not vehicle.owner.email:
        text = "Email contact is unavailable for this vehicle."
    elif not 1 <= len(message) <= 500:
        text = "Enter a message of 1 to 500 characters."
    else:
        email_status = dispatch_owner_email(db, current_user.id, vehicle, message, request)
        if email_status == "submitted":
            feedback, text = "success", "Your message was submitted for email delivery."
        elif email_status == "rate_limited":
            text = "Please wait a minute before sending another email."
        elif email_status in {"unavailable", "ip_blocked", "provider_authorization"}:
            text = "Owner email is temporarily unavailable."
        else:
            text = "We couldn't send your email. Please try again later."

    query = urllib.parse.urlencode({"q": plate, feedback: text})
    return responses.RedirectResponse(f"/search?{query}", status_code=303)


# Masked Urgent Alert Endpoint (100% Free Notification Bridge)
@router.post("/api/alert/send")
def api_send_alert(
    request: Request,
    background_tasks: BackgroundTasks,
    vehicle_number: str = Form(...),
    reason: str = Form(...),
    message: Optional[str] = Form(None),
    share_contact: Optional[bool] = Form(False),
    phone: str = Form("", max_length=30),
    csrf: str = Form(""),
    photo: Optional[UploadFile] = File(None),
    db: Session = Depends(get_db)
):
    current_user = get_current_user(request, db)
    if not current_user:
        check_form(request, csrf)
    if not valid_vehicle_number(vehicle_number):
        return responses.JSONResponse(status_code=400, content={"success": False, "error": PLATE_HELP})

    clean_v = clean_vehicle_number(vehicle_number)
    vehicle = db.query(Vehicle).filter(
        Vehicle.vehicle_number == clean_v,
        Vehicle.is_active == True
    ).first()

    if not vehicle:
        return responses.JSONResponse(
            status_code=404,
            content={"success": False, "error": "Vehicle not found or owner has paused contact."}
        )

    # Prevent sending alert to your own vehicle
    if current_user and vehicle.user_id == current_user.id:
        return responses.JSONResponse(
            status_code=400,
            content={"success": False, "error": "This is your own registered vehicle!"}
        )

    reason = reason.strip()
    message = (message or "").strip()
    if not 1 <= len(reason) <= 100 or len(message) > 500:
        return responses.JSONResponse(
            status_code=400,
            content={"success": False, "error": "Choose an alert reason and keep the message within 500 characters."},
        )
    if current_user:
        if (not allow_attempt(db, f"alert-user:{current_user.id}", maximum=5, seconds=60) or
                not allow_attempt(db, f"alert-user-hour:{current_user.id}", maximum=30, seconds=3600)):
            return responses.JSONResponse(status_code=429, content={"success": False, "error": "You've sent several alerts. Please wait before sending another."})
    if photo and photo.filename:
        check_form(request, csrf)
    photo_data = prepare_photo(photo)
    if not current_user and reason == "General message" and not message and not photo_data:
        return responses.JSONResponse(status_code=400, content={"success": False, "error": "Add a message or photo, or choose an alert reason."})
    sender_contact_info = current_user.phone if current_user and share_contact else None
    if not current_user:
        digits = re.sub(r"[\s()+-]", "", phone.strip())
        if digits.startswith("91") and len(digits) == 12:
            digits = digits[2:]
        if digits and not re.fullmatch(r"[6-9][0-9]{9}", digits):
            return responses.JSONResponse(status_code=400, content={"success": False, "error": "Enter a valid 10-digit mobile number, or leave it blank."})
        sender_contact_info = digits or None
        guest_key = token_digest(f"guest-alert:{request.cookies.get('sampark_account_form')}:{vehicle.id}")
        if db.get(GuestAlertClaim, guest_key):
            return responses.JSONResponse(status_code=429, content={"success": False, "error": "You have already contacted this vehicle. Sign in to chat with the owner."})
        client_ip = request.client.host if request.client else "unknown"
        if not allow_attempt(db, f"guest-alert-ip:{client_ip}", maximum=10, seconds=86400):
            return responses.JSONResponse(status_code=429, content={"success": False, "error": "Guest contact limit reached. Please sign in to continue."})
        db.add(GuestAlertClaim(key=guest_key))

    # 1. Save alert into DB
    alert = VehicleAlert(
        vehicle_id=vehicle.id,
        sender_id=current_user.id if current_user else None,
        reason=reason.strip(),
        message=message.strip() if message else None,
        sender_phone=sender_contact_info
    )
    db.add(alert)
    if photo_data:
        alert.photo = AlertPhoto(data=photo_data)

    # 2. Add SearchLog
    try:
        log_entry = SearchLog(
            vehicle_id=vehicle.id,
            searched_by_id=current_user.id if current_user else None
        )
        db.add(log_entry)
        db.commit()
        db.refresh(alert)
    except IntegrityError:
        db.rollback()
        return responses.JSONResponse(status_code=429, content={"success": False, "error": "This guest message has already been sent. Sign in to chat with the owner."})
    except Exception:
        db.rollback()
        return responses.JSONResponse(
            status_code=500,
            content={"success": False, "error": "We couldn't save your alert. Please try again."}
        )

    # The saved alert must stay successful if a notification provider is unavailable.
    try:
        queue_notification(background_tasks, db, vehicle.owner, 'alert')
        for share in db.query(VehicleShare).filter_by(vehicle_id=vehicle.id, accepted=True):
            if not current_user or share.user_id != current_user.id:
                queue_notification(background_tasks, db, share.member, 'alert')
    except Exception as error:
        db.rollback()
        logger.warning("Alert push unavailable (%s).", type(error).__name__)
    try:
        email_status = dispatch_owner_email(db, current_user.id if current_user else None, vehicle, message, request,
                                            reason=reason, sender_phone=sender_contact_info or "", photo_data=photo_data, alert_id=alert.id)
    except Exception as error:
        db.rollback()
        email_status = "failed"
        logger.warning("Alert email unavailable (%s).", type(error).__name__)

    # 4. Dispatch WhatsApp Alert if CallMeBot or similar is configured
    if vehicle.contact_phone:
        try:
            send_vehicle_alert_whatsapp(
                phone=vehicle.contact_phone,
                vehicle_number=clean_v,
                reason=reason.strip(),
                custom_message=message.strip() if message else "",
                sender_phone=sender_contact_info or ""
            )
        except Exception as error:
            logger.warning("Alert WhatsApp unavailable (%s).", type(error).__name__)

    tracking_url = None
    if not current_user:
        tracking_token = create_access_token({"purpose": "guest_alert_tracking", "alert_id": alert.id,
                                               "nonce": secrets.token_urlsafe(16)}, timedelta(days=7))
        tracking_url = "/track-alert?" + urllib.parse.urlencode({"token": tracking_token})
    return {
        "success": True,
        "message": f"🚨 Urgent alert successfully dispatched for vehicle {clean_v}! The owner has been notified on their Connectra dashboard.",
        "alert_id": alert.id,
        "email_status": email_status,
        "guest": current_user is None,
        "tracking_url": tracking_url,
        "vehicle_number": clean_v,
        "reason": reason.strip(),
        "custom_message": message.strip() if message else ""
    }


