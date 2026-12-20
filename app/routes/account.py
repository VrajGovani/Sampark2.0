import secrets
import re
from datetime import datetime, timedelta
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse
from sqlalchemy import or_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..account_security import (
    PRIVATE_HEADERS, allow_attempt, check_form, form_token, password_error,
    public_base_url, token_digest, valid_email,
)
from ..auth import clean_vehicle_number, credential_tag, create_session_token, hash_password, recently_authenticated, require_login, valid_vehicle_number, verify_password
from ..database import get_db
from ..email_service import owner_email_settings, send_account_link_email
from ..models import (
    AlertPhoto, AlertProgress, AccountLink, ChatMessage, OTPVerification, OwnerEmailAttempt, RegistrationLink,
    SignupVehicleProof, VehicleVerification, VehicleReviewDecision,
    SearchLog, UnreadChat, User, Vehicle, VehicleAlert, VehicleChat, PushSubscription, VehicleShare, VehicleEmailInvite,
)
from ..sms import clean_phone_for_sms
from ..alert_tracking import alert_status
from ..models import VehicleParkingStatus
from ..models import InternetCall, InternetCallCandidate
from .parking import parking_state
from ..templates_engine import templates

router = APIRouter()
RESET_NOTICE = "If an account uses this email, a password reset link will arrive shortly. Check your spam folder too."
RECOVERY_NOTICE = "If we found an account with a saved email address, we have sent a password recovery link there. Check the email inboxes you use for Connectra, including spam folders."


def page(request, template, user=None, status_code=200, **context):
    csrf, nonce = form_token(request, user)
    response = templates.TemplateResponse(
        request=request, name=template,
        context={"current_user": user, "csrf": csrf, **context},
        # Keep paths/tokens out of referrers while preserving Origin on native forms.
        status_code=status_code, headers={**PRIVATE_HEADERS, "Referrer-Policy": "strict-origin"},
    )
    response.set_cookie("sampark_account_form", nonce, httponly=True, secure=request.url.scheme == "https", samesite="lax", max_age=3600)
    return response


def settings_page(request, user, **context):
    return page(request, "account.html", user, recent_auth=recently_authenticated(request, user), **context)


def redirect_settings(message):
    return RedirectResponse("/account?" + urlencode({"success": message}), status_code=303, headers=PRIVATE_HEADERS)


def session_cookie(response, request, user):
    response.set_cookie("sampark_token", create_session_token(user), httponly=True,
                        secure=request.url.scheme == "https", samesite="lax", max_age=30 * 86400)


def sensitive_action(request, db, user, csrf, password, allow_recent=True):
    check_form(request, csrf, user)
    if not allow_attempt(db, f"account-sensitive:{user.id}", maximum=15):
        raise HTTPException(429, "Too many attempts. Please wait 15 minutes and try again.")
    if password:
        return verify_password(password, user.hashed_password)
    return allow_recent and recently_authenticated(request, user)


def issue_link(request, db, user, purpose, email):
    raw = secrets.token_urlsafe(32)
    path = "/reset-password" if purpose == "reset" else "/account/confirm-email"
    link = public_base_url(request) + path + "?" + urlencode({"token": raw})
    record = AccountLink(token_hash=token_digest(raw), user_id=user.id, purpose=purpose,
                         email=email, credential_tag=credential_tag(user),
                         expires_at=datetime.utcnow() + timedelta(minutes=30))
    db.query(AccountLink).filter(AccountLink.expires_at < datetime.utcnow()).delete(synchronize_session=False)
    db.add(record)
    db.commit()
    if send_account_link_email(email, link, purpose, user.name):
        return True
    db.delete(record)
    db.commit()
    return False


def find_link(db, token, purpose):
    if not 20 <= len(token) <= 200:
        return None, None
    record = db.get(AccountLink, token_digest(token))
    if not record or record.purpose != purpose or record.used or record.expires_at <= datetime.utcnow():
        return None, None
    user = db.get(User, record.user_id)
    if not user or not secrets.compare_digest(record.credential_tag, credential_tag(user)):
        return None, None
    if purpose == "reset" and record.email != user.email:
        return None, None
    return record, user


def consume_link(db, record):
    return db.query(AccountLink).filter(
        AccountLink.token_hash == record.token_hash, AccountLink.used.is_(False),
        AccountLink.expires_at > datetime.utcnow(),
    ).update({AccountLink.used: True}, synchronize_session=False)


@router.get("/forgot-password")
def forgot_password_page(request: Request):
    return page(request, "password_recovery.html", state="request")


@router.post("/forgot-password")
def forgot_password(request: Request, email: str = Form(..., max_length=120), csrf: str = Form(...), db: Session = Depends(get_db)):
    check_form(request, csrf)
    email = email.strip().lower()
    if not valid_email(email):
        return page(request, "password_recovery.html", state="request", email=email, error="Enter a valid email address.", status_code=400)
    api_key, sender = owner_email_settings()
    if not api_key or not sender:
        return page(request, "password_recovery.html", state="request", email=email, error="Password recovery is temporarily unavailable. Please try again later.", status_code=503)
    # Validate the configured origin before looking up an account.
    public_base_url(request)
    client_ip = request.client.host if request.client else "unknown"
    if not allow_attempt(db, f"reset-ip:{client_ip}", maximum=10):
        return page(request, "password_recovery.html", state="request", email=email, error="Too many requests. Please wait 15 minutes before trying again.", status_code=429)
    if allow_attempt(db, "reset-email:" + email, maximum=1, seconds=60):
        user = db.query(User).filter(User.email == email).first()
        if user:
            issue_link(request, db, user, "reset", email)
    # Identical response for unknown addresses, cooldowns, and provider rejection.
    return page(request, "password_recovery.html", state="sent", email=email, notice=RESET_NOTICE)


@router.get("/forgot-email")
def forgot_email_page(request: Request):
    return page(request, "password_recovery.html", state="identify")


@router.post("/forgot-email")
def forgot_email(request: Request, identifier: str = Form(..., max_length=30), csrf: str = Form(...), db: Session = Depends(get_db)):
    check_form(request, csrf)
    identifier = identifier.strip()
    phone = clean_phone_for_sms(identifier)
    is_phone = bool(re.fullmatch(r"[+0-9 ()-]+", identifier)) and len(phone) == 10
    is_plate = not is_phone and valid_vehicle_number(identifier)
    if not is_phone and not is_plate:
        return page(request, "password_recovery.html", state="identify", identifier=identifier,
                    error="Enter a registered 10-digit mobile number or a valid vehicle plate.", status_code=400)
    api_key, sender = owner_email_settings()
    if not api_key or not sender:
        return page(request, "password_recovery.html", state="identify", identifier=identifier,
                    error="Account recovery is temporarily unavailable. Please try again later.", status_code=503)
    try:
        public_base_url(request)
    except HTTPException as error:
        if error.status_code != 503:
            raise
        return page(request, "password_recovery.html", state="identify", identifier=identifier,
                    error="Account recovery is temporarily unavailable. Please try again later.", status_code=503)
    client_ip = request.client.host if request.client else "unknown"
    if not allow_attempt(db, f"reset-ip:{client_ip}", maximum=10):
        return page(request, "password_recovery.html", state="identify", identifier=identifier,
                    error="Too many requests. Please wait 15 minutes before trying again.", status_code=429)
    normalized = phone if is_phone else clean_vehicle_number(identifier)
    if allow_attempt(db, "recovery-identifier:" + normalized, maximum=1, seconds=60):
        if is_phone:
            user = db.query(User).filter(User.phone == phone).first()
        else:
            user = db.query(User).join(Vehicle, Vehicle.user_id == User.id).filter(Vehicle.vehicle_number == normalized).first()
        if user and user.email and allow_attempt(db, "reset-email:" + user.email, maximum=1, seconds=60):
            issue_link(request, db, user, "reset", user.email)
    # Never disclose an address or whether a number or plate belongs to an account.
    return page(request, "password_recovery.html", state="identified", notice=RECOVERY_NOTICE)


@router.get("/reset-password")
def reset_password_page(request: Request, token: str = "", db: Session = Depends(get_db)):
    record, _ = find_link(db, token, "reset")
    return page(request, "password_recovery.html", state="reset" if record else "invalid", token=token if record else "", status_code=200 if record else 400)


@router.post("/reset-password")
def reset_password(request: Request, token: str = Form(..., max_length=200), password: str = Form(..., max_length=200),
                   confirmation: str = Form(..., max_length=200), csrf: str = Form(...), db: Session = Depends(get_db)):
    check_form(request, csrf)
    record, user = find_link(db, token, "reset")
    if not record:
        return page(request, "password_recovery.html", state="invalid", status_code=400)
    error = password_error(password, confirmation)
    if error:
        return page(request, "password_recovery.html", state="reset", token=token, error=error, status_code=400)
    new_hash = hash_password(password)
    if not consume_link(db, record):
        db.rollback()
        return page(request, "password_recovery.html", state="invalid", status_code=400)
    changed = db.query(User).filter(User.id == user.id, User.hashed_password == user.hashed_password, User.email == record.email).update({User.hashed_password: new_hash}, synchronize_session=False)
    if not changed:
        db.rollback()
        return page(request, "password_recovery.html", state="invalid", status_code=400)
    db.query(AccountLink).filter(AccountLink.user_id == user.id).update({AccountLink.used: True})
    db.commit()
    db.refresh(user)
    response = page(request, "password_recovery.html", user=user, state="complete")
    session_cookie(response, request, user)
    return response


@router.get("/account")
def account_page(request: Request, user: User = Depends(require_login)):
    return settings_page(request, user, success=request.query_params.get("success"))


@router.post("/account/profile")
def update_profile(request: Request, name: str = Form(..., max_length=100), phone: str = Form(..., max_length=30),
                   current_password: str = Form("", max_length=200), csrf: str = Form(...),
                   user: User = Depends(require_login), db: Session = Depends(get_db)):
    values = {"name": name.strip(), "phone": clean_phone_for_sms(phone)}
    error = None
    check_form(request, csrf, user)
    if values["phone"] != user.phone and not sensitive_action(request, db, user, csrf, current_password):
        error = "Confirm your current password to change your mobile number."
    elif (not values["name"] or not re.fullmatch(r"[+0-9 ().-]+", phone.strip()) or
          not re.fullmatch(r"[0-9]{10}", values["phone"])):
        error = "Enter your name and a valid 10-digit mobile number."
    if error:
        return settings_page(request, user, profile=values, error=error, status_code=400)
    user.name = values["name"]
    if user.phone != values["phone"]:
        user.phone = values["phone"]
        user.is_phone_verified = False
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        return settings_page(request, user, profile=values, error="This mobile number is already used by another account.", status_code=400)
    response = redirect_settings("Profile updated. Vehicle contact numbers can be changed in My vehicles.")
    if current_password and verify_password(current_password, user.hashed_password):
        session_cookie(response, request, user)
    return response


@router.post("/account/password")
def change_password(request: Request, current_password: str = Form("", max_length=200), password: str = Form(..., max_length=200),
                    confirmation: str = Form(..., max_length=200), csrf: str = Form(...),
                    user: User = Depends(require_login), db: Session = Depends(get_db)):
    valid = sensitive_action(request, db, user, csrf, current_password)
    error = password_error(password, confirmation) if valid else "Confirm your current password to continue."
    if not error and verify_password(password, user.hashed_password):
        error = "Choose a different password from your current password."
    if error:
        return settings_page(request, user, error=error, status_code=400)
    user.hashed_password = hash_password(password)
    db.query(AccountLink).filter(AccountLink.user_id == user.id).update({AccountLink.used: True})
    db.commit()
    response = redirect_settings("Password updated. Your other sessions have been signed out.")
    session_cookie(response, request, user)
    return response


@router.post("/account/email")
def change_email(request: Request, email: str = Form(..., max_length=120), current_password: str = Form("", max_length=200),
                 csrf: str = Form(...), user: User = Depends(require_login), db: Session = Depends(get_db)):
    email = email.strip().lower()
    error = None
    if not sensitive_action(request, db, user, csrf, current_password):
        error = "Confirm your current password to continue."
    elif not valid_email(email):
        error = "Enter a valid email address."
    elif email == user.email:
        error = "Enter a different email address."
    elif db.query(User).filter(User.email == email).first():
        error = "This email address is unavailable. Use a different address."
    if error:
        return settings_page(request, user, new_email=email, error=error, status_code=400)
    if not allow_attempt(db, f"email-change:{user.id}", maximum=1, seconds=60):
        return settings_page(request, user, new_email=email, error="Wait a minute before requesting another verification email.", status_code=429)
    if not issue_link(request, db, user, "email", email):
        return settings_page(request, user, new_email=email, error="We couldn't send the verification email. Please try again later.", status_code=503)
    response = redirect_settings("Check your new email address for a confirmation link. Your current email stays active until you confirm.")
    if current_password:
        session_cookie(response, request, user)
    return response


@router.get("/account/confirm-email")
def confirm_email_page(request: Request, token: str = "", db: Session = Depends(get_db)):
    record, _ = find_link(db, token, "email")
    return page(request, "email_action.html", state="confirm" if record else "invalid", code=token if record else "",
                action="/account/confirm-email", email_change=True, status_code=200 if record else 400)


@router.post("/account/confirm-email")
def confirm_email(request: Request, code: str = Form(..., max_length=200), csrf: str = Form(...), db: Session = Depends(get_db)):
    check_form(request, csrf)
    record, user = find_link(db, code, "email")
    if not record or not consume_link(db, record):
        db.rollback()
        return page(request, "email_action.html", state="invalid", email_change=True, status_code=400)
    changed = db.query(User).filter(
        User.id == user.id, User.email == user.email, User.hashed_password == user.hashed_password,
    ).update({User.email: record.email}, synchronize_session=False)
    if not changed:
        db.rollback()
        return page(request, "email_action.html", state="invalid", email_change=True, status_code=400)
    # The session fingerprint includes the email, so changing it revokes sessions.
    db.query(AccountLink).filter(AccountLink.user_id == user.id).update({AccountLink.used: True})
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        return page(request, "email_action.html", state="invalid", email_change=True, status_code=400)
    db.refresh(user)
    response = page(request, "email_action.html", state="verified", email_change=True, signup_complete=True)
    session_cookie(response, request, user)
    return response


@router.post("/account/sign-out-all")
def sign_out_all(request: Request, current_password: str = Form(..., max_length=200), csrf: str = Form(...),
                 user: User = Depends(require_login), db: Session = Depends(get_db)):
    if not sensitive_action(request, db, user, csrf, current_password, allow_recent=False):
        return settings_page(request, user, error="Your current password is incorrect.", status_code=400)
    # A fresh bcrypt salt changes the session fingerprint without changing the password.
    user.hashed_password = hash_password(current_password)
    db.commit()
    response = RedirectResponse("/login?success=You+have+been+signed+out+everywhere.", status_code=303, headers=PRIVATE_HEADERS)
    response.delete_cookie("sampark_token")
    return response


@router.post("/account/export")
def export_account(request: Request, current_password: str = Form("", max_length=200), csrf: str = Form(...),
                   user: User = Depends(require_login), db: Session = Depends(get_db)):
    if not sensitive_action(request, db, user, csrf, current_password):
        return settings_page(request, user, error="Confirm your current password to continue.", status_code=400)
    vehicles = db.query(Vehicle).filter(Vehicle.user_id == user.id).all()
    threads = db.query(VehicleChat).join(Vehicle).filter(or_(Vehicle.user_id == user.id, VehicleChat.visitor_id == user.id)).all()
    thread_ids = [thread.id for thread in threads]
    def serialize(row, fields):
        return {field: getattr(row, field).isoformat() if isinstance(getattr(row, field), datetime) else getattr(row, field) for field in fields}
    data = {
        "exported_at": datetime.utcnow().isoformat() + "Z",
        "profile": serialize(user, ["id", "name", "phone", "email", "created_at"]),
        "vehicles": [{**serialize(v, ["id", "vehicle_number", "contact_phone", "notes", "is_active", "created_at"]), "parking_status": parking_state(v)} for v in vehicles],
        "messages": [serialize(m, ["id", "chat_id", "sender_id", "body", "created_at"]) for m in db.query(ChatMessage).filter(ChatMessage.chat_id.in_(thread_ids)).order_by(ChatMessage.id)],
        "alerts_sent": [{**serialize(a, ["id", "vehicle_id", "reason", "message", "sender_phone", "owner_response", "is_resolved", "created_at"]), "timeline": alert_status(a)["timeline"]} for a in db.query(VehicleAlert).filter(VehicleAlert.sender_id == user.id)],
        "alerts_received": [{**serialize(a, ["id", "vehicle_id", "reason", "message", "sender_phone", "owner_response", "is_resolved", "created_at"]), "timeline": alert_status(a)["timeline"]} for a in db.query(VehicleAlert).filter(VehicleAlert.vehicle_id.in_([v.id for v in vehicles]))],
        "search_activity": [serialize(s, ["vehicle_id", "created_at"]) for s in db.query(SearchLog).filter(SearchLog.searched_by_id == user.id)],
    }
    response = JSONResponse(data, headers={**PRIVATE_HEADERS, "Content-Disposition": 'attachment; filename="connectra-account.json"'})
    if current_password:
        session_cookie(response, request, user)
    return response


@router.post("/account/delete")
def delete_account(request: Request, current_password: str = Form(..., max_length=200), confirmation: str = Form(...),
                   csrf: str = Form(...), user: User = Depends(require_login), db: Session = Depends(get_db)):
    if not sensitive_action(request, db, user, csrf, current_password, allow_recent=False) or confirmation != "DELETE":
        return settings_page(request, user, error="Enter your current password and type DELETE to confirm account deletion.", status_code=400)
    # Explicit ordering also works with PostgreSQL's enforced foreign keys.
    owned_ids = [v.id for v in db.query(Vehicle).filter(Vehicle.user_id == user.id)]
    call_ids = db.query(InternetCall.id).filter(or_(InternetCall.caller_id == user.id, InternetCall.owner_id == user.id, InternetCall.vehicle_id.in_(owned_ids)))
    db.query(InternetCallCandidate).filter(InternetCallCandidate.call_id.in_(call_ids)).delete(synchronize_session=False)
    db.query(InternetCall).filter(or_(InternetCall.caller_id == user.id, InternetCall.owner_id == user.id, InternetCall.vehicle_id.in_(owned_ids))).delete(synchronize_session=False)
    thread_ids = [c.id for c in db.query(VehicleChat).filter(or_(VehicleChat.visitor_id == user.id, VehicleChat.vehicle_id.in_(owned_ids))) ]
    db.query(UnreadChat).filter(or_(UnreadChat.chat_id.in_(thread_ids), UnreadChat.recipient_id == user.id)).delete(synchronize_session=False)
    db.query(ChatMessage).filter(or_(ChatMessage.chat_id.in_(thread_ids), ChatMessage.sender_id == user.id)).delete(synchronize_session=False)
    db.query(VehicleChat).filter(VehicleChat.id.in_(thread_ids)).delete(synchronize_session=False)
    deleted_alert_ids = db.query(VehicleAlert.id).filter(or_(VehicleAlert.vehicle_id.in_(owned_ids), VehicleAlert.sender_id == user.id))
    db.query(AlertPhoto).filter(AlertPhoto.alert_id.in_(deleted_alert_ids)).delete(synchronize_session=False)
    db.query(AlertProgress).filter(AlertProgress.alert_id.in_(deleted_alert_ids)).delete(synchronize_session=False)
    db.query(VehicleAlert).filter(or_(VehicleAlert.vehicle_id.in_(owned_ids), VehicleAlert.sender_id == user.id)).delete(synchronize_session=False)
    db.query(SearchLog).filter(or_(SearchLog.vehicle_id.in_(owned_ids), SearchLog.searched_by_id == user.id)).delete(synchronize_session=False)
    db.query(OwnerEmailAttempt).filter(or_(OwnerEmailAttempt.sender_id == user.id, OwnerEmailAttempt.owner_id == user.id)).delete(synchronize_session=False)
    pending_filter = OTPVerification.phone == user.phone
    if user.email:
        pending_filter = or_(pending_filter, OTPVerification.email == user.email)
    pending_ids = [r.id for r in db.query(OTPVerification).filter(pending_filter)]
    db.query(RegistrationLink).filter(RegistrationLink.registration_id.in_(pending_ids)).delete(synchronize_session=False)
    db.query(SignupVehicleProof).filter(SignupVehicleProof.registration_id.in_(pending_ids)).delete(synchronize_session=False)
    db.query(OTPVerification).filter(OTPVerification.id.in_(pending_ids)).delete(synchronize_session=False)
    db.query(AccountLink).filter(AccountLink.user_id == user.id).delete(synchronize_session=False)
    db.query(PushSubscription).filter(PushSubscription.user_id == user.id).delete(synchronize_session=False)
    db.query(VehicleShare).filter(or_(VehicleShare.vehicle_id.in_(owned_ids), VehicleShare.user_id == user.id)).delete(synchronize_session=False)
    db.query(VehicleEmailInvite).filter(VehicleEmailInvite.vehicle_id.in_(owned_ids)).delete(synchronize_session=False)
    db.query(VehicleReviewDecision).filter(VehicleReviewDecision.vehicle_id.in_(owned_ids)).delete(synchronize_session=False)
    db.query(VehicleVerification).filter(VehicleVerification.vehicle_id.in_(owned_ids)).delete(synchronize_session=False)
    db.query(VehicleParkingStatus).filter(VehicleParkingStatus.vehicle_id.in_(owned_ids)).delete(synchronize_session=False)
    db.query(Vehicle).filter(Vehicle.id.in_(owned_ids)).delete(synchronize_session=False)
    db.query(User).filter(User.id == user.id).delete(synchronize_session=False)
    db.commit()
    response = RedirectResponse("/login?success=Your+Connectra+account+has+been+deleted.", status_code=303, headers=PRIVATE_HEADERS)
    for cookie in ("sampark_token", "sampark_pending_email", "sampark_account_form"):
        response.delete_cookie(cookie)
    return response
