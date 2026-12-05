"""Shared protections for account forms and email links."""
import hashlib
import os
import secrets
from datetime import datetime, timedelta
from urllib.parse import urlsplit

import jwt
from fastapi import HTTPException
from sqlalchemy.exc import IntegrityError

from .auth import ALGORITHM, SECRET_KEY, create_access_token, credential_tag
from .models import AccountRateLimit

PRIVATE_HEADERS = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"}


def token_digest(token):
    return hashlib.sha256(token.encode()).hexdigest()


def public_base_url(request):
    configured = os.getenv("APP_BASE_URL", "").strip().rstrip("/")
    hosted = os.getenv("VERCEL") == "1" or os.getenv("RENDER") == "true"
    if not configured and os.getenv("VERCEL") == "1":
        # These values come from the deployment environment, never request headers.
        production = os.getenv("VERCEL_PROJECT_PRODUCTION_URL", "").strip()
        deployment = os.getenv("VERCEL_URL", "").strip()
        domain = (deployment or production) if os.getenv("VERCEL_ENV") == "preview" else (production or deployment)
        if domain:
            configured = "https://" + domain
    if not configured and os.getenv("RENDER") == "true":
        configured = os.getenv("RENDER_EXTERNAL_URL", "").strip().rstrip("/")
    if not configured and request.url.hostname in {"localhost", "127.0.0.1", "testserver"}:
        configured = str(request.base_url).rstrip("/")
    parsed = urlsplit(configured)
    local = parsed.hostname in {"localhost", "127.0.0.1", "testserver"}
    if (hosted and local) or (parsed.scheme != "https" and not (local and parsed.scheme == "http")) or not parsed.netloc or parsed.username or parsed.password or parsed.query or parsed.fragment or parsed.path:
        raise HTTPException(503, "Account email is unavailable. Please contact support.")
    return configured


def form_token(request, user=None):
    nonce = request.cookies.get("sampark_account_form") or secrets.token_urlsafe(24)
    claims = {"purpose": "account_form", "nonce": nonce}
    if user:
        claims.update(user_id=user.id, credential_tag=credential_tag(user))
    return create_access_token(claims, timedelta(hours=1)), nonce


def check_form(request, token, user=None):
    try:
        claims = jwt.decode(token, SECRET_KEY, algorithms=[ALGORITHM])
        nonce = request.cookies.get("sampark_account_form", "")
        valid = claims.get("purpose") == "account_form" and nonce and secrets.compare_digest(claims.get("nonce", ""), nonce)
        if user:
            valid = valid and claims.get("user_id") == user.id and secrets.compare_digest(claims.get("credential_tag", ""), credential_tag(user))
        if valid:
            return
    except (jwt.InvalidTokenError, TypeError):
        pass
    raise HTTPException(403, "This form expired. Reload the page and try again.")


def allow_attempt(db, key, maximum=5, seconds=900):
    """A database-backed limit shared by workers, with atomic increments."""
    digest = token_digest(key)
    now = datetime.utcnow()
    cutoff = now - timedelta(seconds=seconds)
    # Remove old entries so anonymous requests cannot grow this table indefinitely.
    db.query(AccountRateLimit).filter(AccountRateLimit.window_start < now - timedelta(days=1)).delete()
    db.query(AccountRateLimit).filter(AccountRateLimit.key == digest, AccountRateLimit.window_start <= cutoff).delete()
    updated = db.query(AccountRateLimit).filter(
        AccountRateLimit.key == digest, AccountRateLimit.attempts < maximum,
    ).update({AccountRateLimit.attempts: AccountRateLimit.attempts + 1})
    if updated:
        db.commit()
        return True
    if db.get(AccountRateLimit, digest):
        db.commit()
        return False
    db.add(AccountRateLimit(key=digest, window_start=now, attempts=1))
    try:
        db.commit()
        return True
    except IntegrityError:
        db.rollback()
        return False


def valid_email(email):
    import re
    return len(email) <= 120 and bool(re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email))


def password_error(password, confirmation):
    if len(password) < 8:
        return "Use at least 8 characters for your new password."
    if len(password.encode("utf-8")) > 72:
        return "This password is too long. Please choose a shorter one."
    if password != confirmation:
        return "The passwords do not match. Enter the same password in both fields."
    return None
