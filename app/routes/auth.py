import hashlib
import logging
import secrets
import re
import jwt
from urllib.parse import urlencode, unquote
from datetime import datetime, timedelta
from typing import Optional

logger = logging.getLogger(__name__)
from fastapi import APIRouter, HTTPException, Request, Depends, File, Form, Query, UploadFile, responses, status
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..database import get_db
from ..models import User, Vehicle, OTPVerification, RegistrationLink, PushSubscription, VehicleEmailInvite, SignupVehicleProof
from ..vehicle_verification import attach_signup_vehicle, required_proofs
from ..account_security import PRIVATE_HEADERS, allow_attempt, check_form, form_token, public_base_url, token_digest
from ..email_service import send_account_link_email
from ..auth import (
    ALGORITHM,
    SECRET_KEY,
    hash_password,
    verify_password,
    create_access_token,
    create_session_token,
    get_current_user,
    clean_vehicle_number,
    PLATE_HELP,
    valid_vehicle_number,
)
from ..sms import clean_phone_for_sms
from ..firebase_email import (
    FirebaseEmailError,
    is_email_verified,
    send_verification_link,
    apply_email_verification,
)
from ..templates_engine import templates

router = APIRouter()


def email_action_page(request: Request, state: str, code: str = "", status_code: int = 200, action="/auth/email-action", signup_complete=False, has_invitation=False):
    csrf, nonce = form_token(request)
    response = templates.TemplateResponse(
        request=request,
        name="email_action.html",
        context={"state": state, "code": code, "csrf": csrf, "action": action, "signup_complete": signup_complete, "has_invitation": has_invitation},
        status_code=status_code,
        headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"},
    )
    response.set_cookie("sampark_account_form", nonce, httponly=True, secure=request.url.scheme == "https", samesite="lax", max_age=3600)
    return response


@router.get("/auth/email-action", include_in_schema=False)
def email_action(request: Request, mode: str = "", oobCode: str = ""):
    if mode != "verifyEmail" or not 1 <= len(oobCode) <= 2048:
        return email_action_page(request, "invalid", status_code=400)
    return email_action_page(request, "confirm", oobCode)


@router.post("/auth/email-action", include_in_schema=False)
def confirm_email_action(request: Request, code: str = Form(..., min_length=1, max_length=2048), csrf: str = Form(...)):
    check_form(request, csrf)
    try:
        apply_email_verification(code)
    except FirebaseEmailError as error:
        if str(error) in {"INVALID_OOB_CODE", "EXPIRED_OOB_CODE", "USER_DISABLED", "USER_NOT_FOUND"}:
            return email_action_page(request, "invalid", status_code=400)
        return email_action_page(request, "retry", code, status_code=503)
    return email_action_page(request, "verified")


def registration_link_record(db, token):
    if not 20 <= len(token) <= 200:
        return None, None
    link = db.get(RegistrationLink, token_digest(token))
    if not link or link.used or link.expires_at <= datetime.utcnow():
        return None, None
    record = db.get(OTPVerification, link.registration_id)
    if not record or record.is_used or record.expires_at <= datetime.utcnow():
        return None, None
    return link, record


@router.get("/auth/verify-email", include_in_schema=False)
def verify_registration_email(request: Request, token: str = "", db: Session = Depends(get_db)):
    return complete_registration_link(request, token, db)


@router.post("/auth/verify-email", include_in_schema=False)
def confirm_registration_email(request: Request, code: str = Form(..., max_length=200), csrf: str = Form(...), db: Session = Depends(get_db)):
    check_form(request, csrf)
    return complete_registration_link(request, code, db)


def complete_registration_link(request, code, db):
    link, record = registration_link_record(db, code)
    if not link:
        return email_action_page(request, "invalid", status_code=400)
    consumed = db.query(RegistrationLink).filter(RegistrationLink.token_hash == link.token_hash, RegistrationLink.used.is_(False), RegistrationLink.expires_at > datetime.utcnow()).update({RegistrationLink.used: True}, synchronize_session=False)
    if not consumed:
        db.rollback()
        return email_action_page(request, "invalid", status_code=400)
    consumed_registration = db.query(OTPVerification).filter(
        OTPVerification.id == record.id, OTPVerification.is_used.is_(False),
        OTPVerification.expires_at > datetime.utcnow(),
    ).update({OTPVerification.is_used: True, OTPVerification.otp_code: "verified"}, synchronize_session=False)
    if not consumed_registration:
        db.rollback()
        return email_action_page(request, "invalid", status_code=400)
    user = User(name=record.name, phone=record.phone, email=record.email,
                hashed_password=record.hashed_password, is_phone_verified=False)
    db.add(user)
    try:
        db.flush()
        attach_signup_vehicle(db, record, user)
        token = create_session_token(user)
        db.commit()
    except IntegrityError:
        db.rollback()
        return email_action_page(request, "invalid", status_code=400)
    has_invitation = VehicleEmailInvite.pending_for(db, record.email).first() is not None
    response = email_action_page(request, "verified", signup_complete=True, has_invitation=has_invitation)
    response.set_cookie("sampark_token", token, httponly=True, secure=request.url.scheme == "https",
                        max_age=30 * 86400, samesite="lax")
    response.delete_cookie(FIREBASE_TOKEN_COOKIE)
    response.delete_cookie(f"connectra_signup_{record.id}")
    return response

def is_safe_redirect(url: Optional[str]) -> bool:
    """Allow local paths, including after browser URL normalization."""
    if not url or len(url) > 2048:
        return False
    decoded = url
    for _ in range(4):
        if (not decoded.startswith("/") or decoded.startswith("//") or
                "\\" in decoded or any(ord(char) < 32 or ord(char) == 127 for char in decoded)):
            return False
        unquoted = unquote(decoded)
        if unquoted == decoded:
            return True
        decoded = unquoted
    return False

def mask_email_for_display(email: str) -> str:
    cleaned = (email or "").strip().lower()
    if not cleaned or "@" not in cleaned:
        return ""
    user_part, domain_part = cleaned.split("@", 1)
    if len(user_part) <= 2:
        masked_user = user_part[0] + "***"
    else:
        masked_user = user_part[0] + "***" + user_part[-1]
    return f"{masked_user}@{domain_part}"

@router.get("/login")
def login_page(
    request: Request,
    next: Optional[str] = Query(None),
    db: Session = Depends(get_db)
):
    current_user = get_current_user(request, db)
    if current_user:
        target = next if is_safe_redirect(next) else "/dashboard"
        return responses.RedirectResponse(url=target, status_code=status.HTTP_303_SEE_OTHER)

    error = request.query_params.get("error")
    return templates.TemplateResponse(
        "login.html",
        {
            "request": request,
            "current_user": None,
            "next_url": next or "",
            "error": error,
            "success": request.query_params.get("success"),
        }
    )

@router.post("/login")
def login_submit(
    request: Request,
    phone: str = Form(...),  # Accepts phone number OR email
    password: str = Form(...),
    next: Optional[str] = Form(None),
    db: Session = Depends(get_db)
):
    identifier = phone.strip()
    if re.fullmatch(r"[+0-9 ()-]+", identifier):
        identifier = clean_phone_for_sms(identifier)
    client_ip = request.client.host if request.client else "unknown"
    if (not allow_attempt(db, f"login-ip:{client_ip}", maximum=40, seconds=900) or
            not allow_attempt(db, f"login-identity:{identifier.lower()}", maximum=10, seconds=900)):
        return templates.TemplateResponse("login.html", {
            "request": request, "current_user": None, "next_url": next or "",
            "identifier": phone[:120],
            "error": "Too many sign-in attempts. Please wait 15 minutes and try again.",
        }, status_code=429, headers={"Retry-After": "900", "Cache-Control": "no-store"})
    valid_identifier = (bool(re.fullmatch(r"[0-9]{10}", identifier)) or
                        (len(identifier) <= 120 and bool(re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", identifier))))
    
    # Allow logging in with phone or email
    user = db.query(User).filter(
        (User.phone == identifier) | (User.email == identifier.lower())
    ).first() if valid_identifier and len(password.encode('utf-8')) <= 72 else None

    if not user or not verify_password(password, user.hashed_password):
        return templates.TemplateResponse(
            "login.html",
            {
                "request": request,
                "current_user": None,
                "next_url": next or "",
                "error": "Invalid phone number / email or password. Please try again.",
                "identifier": phone[:120],
            },
            status_code=400
        )

    # Issue session token
    token = create_session_token(user)
    target = next if is_safe_redirect(next) else "/dashboard?success=Welcome+back!"
    response = responses.RedirectResponse(
        url=target,
        status_code=status.HTTP_303_SEE_OTHER
    )
    response.set_cookie(
        key="sampark_token",
        value=token,
        httponly=True,
        secure=request.url.scheme == "https",
        max_age=30 * 86400,
        samesite="lax"
    )
    return response

VERIFICATION_LIFETIME = timedelta(minutes=50)
SEND_COOLDOWN = timedelta(minutes=1)
FIREBASE_REGISTRATION_MARKER = "firebase"
FIREBASE_TOKEN_COOKIE = "sampark_pending_email"


def send_registration_email(request, db, record):
    token = secrets.token_urlsafe(32)
    link = public_base_url(request) + "/auth/verify-email?" + urlencode({"token": token})
    verification_link = RegistrationLink(token_hash=token_digest(token), registration_id=record.id,
                            expires_at=min(record.expires_at, datetime.utcnow() + timedelta(minutes=30)))
    db.add(verification_link)
    db.commit()
    if send_account_link_email(record.email, link, "verify", record.name):
        return True
    db.delete(verification_link)
    db.commit()
    return False


def registration_page(request, vehicle="", next_url="", name="", phone="", email="", error=None, status_code=200, invite=""):
    return templates.TemplateResponse(
        request=request,
        name="register.html",
        context={
            "current_user": None,
            "prefill_vehicle": vehicle,
            "next_url": next_url,
            "name": name,
            "phone": phone,
            "email": email,
            "invite": invite,
            "error": error,
        },
        status_code=status_code,
        headers=PRIVATE_HEADERS,
    )


@router.get("/register")
def register_page(
    request: Request,
    vehicle: Optional[str] = Query(None),
    next: Optional[str] = Query(None),
    invite: str = Query("", max_length=100),
    db: Session = Depends(get_db),
):
    user = get_current_user(request, db)
    if invite:
        invitation = registration_invitation(db, invite)
        if not invitation:
            return registration_page(request, error="This invitation expired or was cancelled. Ask for a new one.", status_code=400)
        if user:
            return responses.RedirectResponse("/vehicle-sharing", status_code=303)
        if db.query(User.id).filter(User.email == invitation.email).first():
            return responses.RedirectResponse("/login?next=%2Fvehicle-sharing", status_code=303)
        return registration_page(request, next_url="/vehicle-sharing", email=invitation.email, invite=invite)
    if user:
        target = next if is_safe_redirect(next) else "/dashboard"
        return responses.RedirectResponse(url=target, status_code=303)
    return registration_page(request, vehicle or "", next or "", error=request.query_params.get("error"))


def registration_invitation(db, invite):
    return db.query(VehicleEmailInvite).filter_by(token_hash=token_digest(invite)).filter(
        VehicleEmailInvite.expires_at > datetime.utcnow()
    ).first()


@router.post("/register")
def register_submit(
    request: Request,
    name: str = Form(..., max_length=100),
    phone: str = Form(..., max_length=30),
    password: str = Form(..., max_length=200),
    email: str = Form(..., max_length=120),
    confirm_password: str = Form("", max_length=200),
    vehicle_number: Optional[str] = Form(None),
    next: Optional[str] = Form(None),
    invite: str = Form("", max_length=100),
    rc_document: Optional[UploadFile] = File(None),
    supporting_document: Optional[UploadFile] = File(None),
    db: Session = Depends(get_db),
):
    name = name.strip()
    valid_phone_characters = bool(re.fullmatch(r"[+0-9 ().-]+", phone.strip()))
    phone = clean_phone_for_sms(phone)
    email = email.strip().lower()
    if invite:
        invitation = registration_invitation(db, invite)
        if not invitation:
            return registration_page(request, error="This invitation expired or was cancelled. Ask for a new one.", status_code=400)
        email = invitation.email
        next = "/vehicle-sharing"
        vehicle_number = None
    vehicle = clean_vehicle_number(vehicle_number or "")

    if not name or len(name) > 100 or not valid_phone_characters or not re.fullmatch(r"[0-9]{10}", phone):
        error = "Enter a valid name and 10-digit mobile number."
    elif vehicle_number and vehicle_number.strip() and not valid_vehicle_number(vehicle_number):
        error = PLATE_HELP
    elif len(email) > 120 or not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email):
        error = "Enter a valid email address."
    elif password != confirm_password:
        error = "Passwords do not match. Please enter the same password in both fields."
    elif len(password) < 8:
        error = "Use a password with at least 8 characters."
    elif len(password.encode("utf-8")) > 72:
        error = "This password is too long. Please choose a shorter one."
    elif db.query(User).filter((User.phone == phone) | (User.email == email)).first():
        error = "An account already uses this email or mobile number. Please sign in."
    elif vehicle and db.query(Vehicle).filter(Vehicle.vehicle_number == vehicle).first():
        error = "This vehicle plate is already registered."
    else:
        error = None

    if error:
        return registration_page(request, vehicle_number or "", next or "", name, phone, email, error, 400, invite)

    if vehicle:
        try:
            rc, supporting = required_proofs(rc_document, supporting_document)
        except HTTPException as exc:
            return registration_page(request, vehicle, next or "", name, phone, email, exc.detail, exc.status_code, invite)

    now = datetime.utcnow()
    recent = db.query(OTPVerification).filter(
        OTPVerification.email == email,
        OTPVerification.created_at > now - SEND_COOLDOWN,
    ).first()
    if recent:
        return registration_page(
            request, vehicle, next or "", name, phone, email,
            "A code was requested recently. Wait a minute before trying again.", 429, invite,
        )

    try:
        public_base_url(request)
    except HTTPException as error:
        if error.status_code != 503:
            raise
        return registration_page(request, vehicle, next or "", name, phone, email,
                                 "Verification email is temporarily unavailable. Please try again later.", 503, invite)
    client_ip = request.client.host if request.client else "unknown"
    if not allow_attempt(db, f"registration:{client_ip}", maximum=10):
        return registration_page(request, vehicle, next or "", name, phone, email, "Too many requests. Try again in 15 minutes.", 429, invite)
    firebase_token = secrets.token_urlsafe(32)

    record = OTPVerification(
        email=email,
        phone=phone,
        name=name,
        hashed_password=hash_password(password),
        vehicle_number=vehicle or None,
        otp_code="pending",
        created_at=now,
        expires_at=now + VERIFICATION_LIFETIME,
        is_used=False,
    )
    db.add(record)
    db.flush()
    if vehicle:
        db.query(SignupVehicleProof).filter(SignupVehicleProof.registration_id.in_(
            db.query(OTPVerification.id).filter(OTPVerification.expires_at <= now)
        )).delete(synchronize_session=False)
        db.add(SignupVehicleProof(registration_id=record.id, rc=rc, supporting=supporting))
    if not send_registration_email(request, db, record):
        db.query(SignupVehicleProof).filter_by(registration_id=record.id).delete()
        db.delete(record)
        db.commit()
        return registration_page(request, vehicle, next or "", name, phone, email,
                                 "We couldn't send your verification email. Please try again later.", 503, invite)
    challenge = create_access_token(
        {"email_registration_id": record.id, "firebase_token_hash": firebase_token_hash(firebase_token)},
        VERIFICATION_LIFETIME,
    )
    db.commit()

    query = urlencode({"challenge": challenge, "next": next or ""})
    response = responses.RedirectResponse(url=f"/verify-otp?{query}", status_code=303)
    response.set_cookie(
        FIREBASE_TOKEN_COOKIE, firebase_token, max_age=int(VERIFICATION_LIFETIME.total_seconds()),
        httponly=True, secure=request.url.scheme == "https", samesite="lax",
    )
    response.set_cookie(
        f"connectra_signup_{record.id}", firebase_token,
        max_age=int(VERIFICATION_LIFETIME.total_seconds()),
        httponly=True, secure=request.url.scheme == "https", samesite="lax",
    )
    return response


def firebase_token_hash(token):
    return hashlib.sha256(token.encode()).hexdigest()


def pending_email_registration(request, db, challenge, allow_completed=False):
    try:
        claims = jwt.decode(challenge, SECRET_KEY, algorithms=[ALGORITHM])
    except jwt.InvalidTokenError:
        logger.info("Signup continuation unavailable: invalid or expired challenge.")
        return None
    record_id = claims.get("email_registration_id")
    if type(record_id) is not int:
        return None
    token = request.cookies.get(f"connectra_signup_{record_id}") or request.cookies.get(FIREBASE_TOKEN_COOKIE)
    if not token or not secrets.compare_digest(firebase_token_hash(token), claims.get("firebase_token_hash", "")):
        logger.info("Signup continuation unavailable: original browser cookie missing or replaced.")
        return None
    record = db.get(OTPVerification, record_id)
    if not record or (record.is_used and not allow_completed) or not record.email or record.otp_code not in {FIREBASE_REGISTRATION_MARKER, "pending", "verified"}:
        logger.info("Signup continuation unavailable: registration missing or already consumed.")
        return None
    if record.expires_at <= datetime.utcnow():
        logger.info("Signup continuation unavailable: registration expired.")
        return None
    return record


def continue_completed_registration(request, db, record, next_url):
    user = db.query(User).filter_by(email=record.email, phone=record.phone,
                                    hashed_password=record.hashed_password).first()
    if not user or not record.is_used or record.otp_code != "verified":
        return responses.RedirectResponse("/login?error=Please+sign+in+to+continue.", status_code=303)
    consumed = db.query(OTPVerification).filter(
        OTPVerification.id == record.id, OTPVerification.is_used.is_(True),
        OTPVerification.otp_code == "verified", OTPVerification.expires_at > datetime.utcnow(),
    ).update({OTPVerification.otp_code: "continued"}, synchronize_session=False)
    if not consumed:
        db.rollback()
        return responses.RedirectResponse("/login?error=Please+sign+in+to+continue.", status_code=303)
    token = create_session_token(user)
    db.commit()
    target = next_url if is_safe_redirect(next_url) else "/dashboard?success=Email+verified!"
    response = responses.RedirectResponse(target, status_code=303)
    response.delete_cookie(FIREBASE_TOKEN_COOKIE)
    response.delete_cookie(f"connectra_signup_{record.id}")
    response.set_cookie("sampark_token", token, httponly=True,
                        secure=request.url.scheme == "https", max_age=30 * 86400, samesite="lax")
    return response


def email_verification_page(request, record, challenge, next_url, error=None, success=None, status_code=200):
    return templates.TemplateResponse(
        request=request,
        name="verify_otp.html",
        context={
            "current_user": None,
            "masked_email": mask_email_for_display(record.email),
            "challenge": challenge,
            "next_url": next_url or "",
            "error": error,
            "success": success,
        },
        status_code=status_code,
    )


@router.get("/verify-otp")
def verify_otp_page(
    request: Request,
    challenge: str = Query(""),
    next: Optional[str] = Query(None),
    db: Session = Depends(get_db),
):
    if get_current_user(request, db):
        return responses.RedirectResponse(url="/dashboard", status_code=303)
    record = pending_email_registration(request, db, challenge, allow_completed=True)
    if not record:
        return responses.RedirectResponse(url="/login?error=Your+signup+session+expired.+If+you+verified+your+email,+sign+in+to+your+account.", status_code=303)
    if record.is_used:
        return continue_completed_registration(request, db, record, next)
    return email_verification_page(request, record, challenge, next)


@router.post("/verify-otp")
def verify_otp_submit(
    request: Request,
    challenge: str = Form(...),
    next: Optional[str] = Form(None),
    db: Session = Depends(get_db),
):
    if get_current_user(request, db):
        return responses.RedirectResponse(url="/dashboard", status_code=303)
    record = pending_email_registration(request, db, challenge, allow_completed=True)
    if not record:
        return responses.RedirectResponse(url="/login?error=Your+signup+session+expired.+If+you+verified+your+email,+sign+in+to+your+account.", status_code=303)

    if record.is_used:
        return continue_completed_registration(request, db, record, next)
    verified = record.otp_code == "verified"
    if record.otp_code == FIREBASE_REGISTRATION_MARKER:
        try:
            verified = is_email_verified(request.cookies.get(f"connectra_signup_{record.id}") or request.cookies[FIREBASE_TOKEN_COOKIE], record.email)
        except FirebaseEmailError:
            return email_verification_page(request, record, challenge, next,
                error="We couldn't check your email verification. Try again.", status_code=503)
    if not verified:
        return email_verification_page(
            request, record, challenge, next, error="Open the link in your email first, then try again.",
            status_code=400,
        )

    consumed = db.query(OTPVerification).filter(
        OTPVerification.id == record.id,
        OTPVerification.is_used.is_(False),
        OTPVerification.expires_at > datetime.utcnow(),
    ).update({OTPVerification.is_used: True}, synchronize_session=False)
    if not consumed:
        db.rollback()
        db.refresh(record)
        return continue_completed_registration(request, db, record, next)

    user = User(
        name=record.name,
        phone=record.phone,
        email=record.email,
        hashed_password=record.hashed_password,
        is_phone_verified=False,
    )
    db.add(user)
    try:
        db.flush()
        attach_signup_vehicle(db, record, user)
        token = create_session_token(user)
        db.commit()
    except IntegrityError:
        db.rollback()
        return responses.RedirectResponse(
            url="/register?error=This+email,+phone,+or+vehicle+is+already+registered.",
            status_code=303,
        )

    target = next if is_safe_redirect(next) else "/dashboard?success=Email+verified!"
    response = responses.RedirectResponse(url=target, status_code=303)
    response.delete_cookie(FIREBASE_TOKEN_COOKIE)
    response.delete_cookie(f"connectra_signup_{record.id}")
    response.set_cookie("sampark_token", token, httponly=True, secure=request.url.scheme == "https", max_age=30 * 86400, samesite="lax")
    return response


@router.post("/resend-otp")
def resend_otp(
    request: Request,
    challenge: str = Form(...),
    next: Optional[str] = Form(None),
    db: Session = Depends(get_db),
):
    record = pending_email_registration(request, db, challenge, allow_completed=True)
    if not record:
        return responses.RedirectResponse(url="/login?error=Your+signup+session+expired.+If+you+verified+your+email,+sign+in+to+your+account.", status_code=303)
    if record.is_used:
        return continue_completed_registration(request, db, record, next)

    now = datetime.utcnow()
    updated = db.query(OTPVerification).filter(
        OTPVerification.id == record.id,
        OTPVerification.is_used.is_(False),
        OTPVerification.expires_at > now,
        OTPVerification.created_at <= now - SEND_COOLDOWN,
    ).update({OTPVerification.created_at: now}, synchronize_session=False)
    if not updated:
        return email_verification_page(
            request, record, challenge, next, error="Wait a minute before requesting another email.", status_code=429,
        )
    if record.otp_code == FIREBASE_REGISTRATION_MARKER:
        try:
            send_verification_link(request.cookies[FIREBASE_TOKEN_COOKIE])
        except FirebaseEmailError:
            db.rollback()
            return email_verification_page(request, record, challenge, next, error="We couldn't resend the email. Try again later.", status_code=503)
    elif record.otp_code == "verified":
        return email_verification_page(request, record, challenge, next, success="Your email is already verified. Finish registration below.")
    elif not send_registration_email(request, db, record):
        return email_verification_page(request, record, challenge, next, error="We couldn't resend the email. Try again later.", status_code=503)
    db.commit()
    return email_verification_page(request, record, challenge, next, success="Verification email sent again.")


@router.get("/logout")
def logout(request: Request, db: Session = Depends(get_db)):
    user = get_current_user(request, db)
    if user:
        db.query(PushSubscription).filter(PushSubscription.user_id == user.id,
            PushSubscription.session_hash == token_digest(request.cookies.get('sampark_token', ''))).delete()
        db.commit()
    response = responses.RedirectResponse(url="/?success=Signed+out+successfully.", status_code=status.HTTP_303_SEE_OTHER)
    response.delete_cookie(key="sampark_token")
    return response
