import re
import os
import hashlib
import hmac
import time
import secrets
from datetime import datetime, timedelta
from typing import Optional
import jwt
import bcrypt
from fastapi import Request, Depends, HTTPException, status
from sqlalchemy.orm import Session
from .database import get_db
from .models import User

def session_secret():
    configured = os.getenv("SECRET_KEY", "").strip()
    if configured:
        if len(configured) < 32 or configured in {
            "replace-with-a-long-random-secret",
            "sampark-super-secure-secret-key-change-in-prod-2026",
        }:
            raise RuntimeError("Set SECRET_KEY to a private random value of at least 32 characters.")
        return configured
    if os.getenv("VERCEL") == "1" or os.getenv("RENDER") == "true":
        raise RuntimeError("Set SECRET_KEY before starting the hosted application.")
    # Development without an .env must never use a publicly known signing key.
    return secrets.token_urlsafe(48)


SECRET_KEY = session_secret()
ALGORITHM = "HS256"
ACCESS_TOKEN_EXPIRE_DAYS = 30

def clean_vehicle_number(raw_str: str) -> str:
    """
    Cleans vehicle number: uppercase, removes all whitespace and special characters like hyphens/dots.
    e.g. 'dl-01 ab 1234' -> 'DL01AB1234'
    """
    if not raw_str:
        return ""
    return re.sub(r"[^A-Za-z0-9]", "", raw_str).upper()


PLATE_HELP = "Enter a plate like GJ 01 AB 1234 or 22 BH 1234 AA. The serial number must be 1 to 9999."
PLATE_FORMAT = re.compile(
    r"(?:[A-Z]{2}(?:[0-9]{2}[A-Z]{0,3}|[0-9][A-Z]{1,3})(?!0+$)[0-9]{1,4}"
    r"|[0-9]{2}BH(?!0000)[0-9]{4}[A-Z]{1,2})"
)


def valid_vehicle_number(raw: str) -> bool:
    return bool(
        len(raw) <= 24
        and 5 <= len(clean_vehicle_number(raw)) <= 11
        and re.fullmatch(r"[A-Za-z0-9 .-]+", raw)
        and PLATE_FORMAT.fullmatch(clean_vehicle_number(raw))
    )

def hash_password(password: str) -> str:
    salt = bcrypt.gensalt()
    return bcrypt.hashpw(password.encode("utf-8"), salt).decode("utf-8")

def verify_password(plain_password: str, hashed_password: str) -> bool:
    try:
        return bcrypt.checkpw(plain_password.encode("utf-8"), hashed_password.encode("utf-8"))
    except Exception:
        return False

def create_access_token(data: dict, expires_delta: Optional[timedelta] = None) -> str:
    to_encode = data.copy()
    if expires_delta:
        expire = datetime.utcnow() + expires_delta
    else:
        expire = datetime.utcnow() + timedelta(days=ACCESS_TOKEN_EXPIRE_DAYS)
    to_encode.update({"exp": expire})
    return jwt.encode(to_encode, SECRET_KEY, algorithm=ALGORITHM)


def credential_tag(user: User) -> str:
    identity = f"{user.id}:{user.email or ''}:{user.hashed_password}"
    return hmac.new(SECRET_KEY.encode(), identity.encode(), hashlib.sha256).hexdigest()


def create_session_token(user: User) -> str:
    return create_access_token({"user_id": user.id, "credential_tag": credential_tag(user), "auth_time": int(time.time())})


def recently_authenticated(request: Request, user: User) -> bool:
    token = request.cookies.get("sampark_token", "")
    if not token and request.headers.get("Authorization", "").startswith("Bearer "):
        token = request.headers["Authorization"][7:]
    try:
        claims = jwt.decode(token, SECRET_KEY, algorithms=[ALGORITHM])
        authenticated_at = claims.get("auth_time")
        return (claims.get("user_id") == user.id
                and hmac.compare_digest(claims.get("credential_tag", ""), credential_tag(user))
                and type(authenticated_at) is int and 0 <= time.time() - authenticated_at <= 900)
    except (jwt.InvalidTokenError, TypeError):
        return False

def get_current_user(request: Request, db: Session = Depends(get_db)) -> Optional[User]:
    """
    Retrieves user from cookie or returns None if unauthenticated.
    """
    token = request.cookies.get("sampark_token")
    if not token:
        # Check Authorization header as fallback
        auth_header = request.headers.get("Authorization")
        if auth_header and auth_header.startswith("Bearer "):
            token = auth_header.split(" ")[1]

    if not token:
        return None

    try:
        payload = jwt.decode(token, SECRET_KEY, algorithms=[ALGORITHM])
        user_id: int = payload.get("user_id")
        if user_id is None:
            return None
        user = db.query(User).filter(User.id == user_id).first()
        tag = payload.get("credential_tag")
        if not user or not isinstance(tag, str) or not hmac.compare_digest(tag, credential_tag(user)):
            return None
        return user
    except Exception:
        return None

def require_login(request: Request, db: Session = Depends(get_db)) -> User:
    user = get_current_user(request, db)
    if not user:
        raise HTTPException(
            status_code=status.HTTP_303_SEE_OTHER,
            headers={"Location": "/login?error=Please+login+first"}
        )
    return user

