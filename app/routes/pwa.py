import base64
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit

from cryptography.hazmat.primitives.asymmetric import ec
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..account_security import PRIVATE_HEADERS, check_form, form_token, token_digest
from ..auth import credential_tag, get_current_user
from ..database import get_db
from ..models import PushSubscription
from ..push_service import push_settings

router = APIRouter()
ASSETS = Path(__file__).resolve().parent.parent / "static" / "pwa"


@router.get('/manifest.webmanifest', include_in_schema=False)
def manifest():
    return JSONResponse({"id":"/", "name":"Connectra", "short_name":"Connectra", "description":"Vehicle owner lookup, alerts and messaging", "start_url":"/", "scope":"/", "display":"standalone", "background_color":"#f4f6fb", "theme_color":"#14213b", "icons":[{"src":f"/static/pwa/icon-{size}.png", "sizes":f"{size}x{size}", "type":"image/png", "purpose":"any"} for size in (192,512)] + [{"src":"/static/pwa/icon-maskable.png", "sizes":"512x512", "type":"image/png", "purpose":"maskable"}]}, media_type='application/manifest+json')


@router.get('/service-worker.js', include_in_schema=False)
def service_worker():
    return FileResponse(ASSETS / 'service-worker.js', media_type='application/javascript', headers={'Cache-Control':'no-cache', 'Service-Worker-Allowed':'/'})


def signed_in(request, db):
    user = get_current_user(request, db)
    if not user:
        raise HTTPException(403, 'Sign in to manage notifications.')
    return user


@router.get('/api/push/config')
def config(request: Request, db: Session = Depends(get_db)):
    user = signed_in(request, db)
    public, private, subject = push_settings()
    csrf, nonce = form_token(request, user)
    response = JSONResponse({'configured':bool(public and private and subject), 'public_key':public, 'csrf':csrf, 'user_id':user.id}, headers=PRIVATE_HEADERS)
    response.set_cookie('sampark_account_form', nonce, httponly=True, secure=request.url.scheme=='https', samesite='lax', max_age=3600)
    return response


class PushKeys(BaseModel):
    p256dh: str = Field(max_length=120)
    auth: str = Field(max_length=40)


class Subscribe(BaseModel):
    endpoint: str = Field(max_length=2048)
    keys: PushKeys
    csrf: str = Field(max_length=2048)


class Unsubscribe(BaseModel):
    endpoint: str = Field(max_length=2048)
    csrf: str = Field(max_length=2048)


def validate_subscription(payload):
    try:
        url = urlsplit(payload.endpoint)
        host = (url.hostname or '').lower()
        allowed = host in {'fcm.googleapis.com','web.push.apple.com'} or host.endswith('.push.services.mozilla.com') or host.endswith('.notify.windows.com')
        if url.scheme != 'https' or not allowed or url.port not in (None,443) or url.username or url.password or url.fragment:
            raise ValueError()
        point = base64.urlsafe_b64decode(payload.keys.p256dh + '===' )
        auth = base64.urlsafe_b64decode(payload.keys.auth + '===')
        if len(point) != 65 or len(auth) != 16:
            raise ValueError()
        ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), point)
    except (ValueError, TypeError):
        raise HTTPException(400, 'Invalid browser push subscription.') from None


@router.post('/api/push/subscribe')
def subscribe(payload: Subscribe, request: Request, db: Session = Depends(get_db)):
    user = signed_in(request, db)
    check_form(request, payload.csrf, user)
    if not all(push_settings()):
        raise HTTPException(503, 'Notifications are not configured yet.')
    validate_subscription(payload)
    digest = token_digest(payload.endpoint)
    row = db.get(PushSubscription, digest)
    if (not row or row.user_id != user.id) and db.query(PushSubscription).filter(PushSubscription.user_id==user.id).count() >= 5:
        raise HTTPException(409, 'Notification limit reached. Disable notifications on another device first.')
    if not row:
        row = PushSubscription(endpoint_hash=digest)
        db.add(row)
    row.user_id, row.endpoint = user.id, payload.endpoint
    row.p256dh, row.auth = payload.keys.p256dh, payload.keys.auth
    row.credential_tag = credential_tag(user)
    row.session_hash = token_digest(request.cookies.get('sampark_token', ''))
    row.updated_at = datetime.utcnow()
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, 'Please try enabling notifications again.') from None
    return JSONResponse({'enabled':True}, headers=PRIVATE_HEADERS)


@router.post('/api/push/unsubscribe')
def unsubscribe(payload: Unsubscribe, request: Request, db: Session = Depends(get_db)):
    user = signed_in(request, db)
    check_form(request, payload.csrf, user)
    db.query(PushSubscription).filter(PushSubscription.user_id==user.id, PushSubscription.endpoint_hash==token_digest(payload.endpoint)).delete()
    db.commit()
    return JSONResponse({'enabled':False}, headers=PRIVATE_HEADERS)
