import os
import uuid
from datetime import datetime, timedelta

from fastapi import APIRouter, Depends, HTTPException, Request, Query
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy import or_
from sqlalchemy.orm import Session

from ..account_security import allow_attempt
from ..auth import get_current_user
from ..database import get_db
from ..models import InternetCall, User, Vehicle

router = APIRouter(prefix='/api/calls')
ACTIVE = ('ringing', 'accepted')


def identity(request, db, mutation=False):
    user = get_current_user(request, db)
    if not user:
        raise HTTPException(403, 'Sign in to use internet calling.')
    if mutation and request.headers.get('content-type', '').split(';')[0].lower() != 'application/json':
        raise HTTPException(415, 'Send call actions as JSON.')
    return user


def finish(row, state='ended'):
    row.state, row.offer, row.answer = state, None, None


def expire(db, participants):
    now = datetime.utcnow()
    db.query(InternetCall).filter(InternetCall.expires_at < now - timedelta(days=1)).delete()
    for row in db.query(InternetCall).filter(InternetCall.state.in_(ACTIVE), or_(InternetCall.caller_id.in_(participants), InternetCall.owner_id.in_(participants))):
        if (row.expires_at <= now or (row.state == 'accepted' and
                min(row.caller_seen, row.owner_seen) < now - timedelta(seconds=40))):
            finish(row)
    db.flush()


def data(row, user, db):
    vehicle = db.get(Vehicle, row.vehicle_id)
    if row.state in ACTIVE and (not vehicle or not vehicle.is_active):
        finish(row)
    peer = db.get(User, row.owner_id if user.id == row.caller_id else row.caller_id)
    return {'id': row.id, 'state': row.state, 'incoming': user.id == row.owner_id,
            'peer': peer.name if peer else 'Connectra user',
            'vehicle': vehicle.vehicle_number if vehicle else '',
            'offer': row.offer if user.id == row.owner_id and row.state == 'accepted' else None,
            'answer': row.answer if user.id == row.caller_id and row.state == 'accepted' else None}


def reply(payload):
    return JSONResponse(payload, headers={'Cache-Control':'no-store','Referrer-Policy':'no-referrer'})


class Start(BaseModel):
    vehicle_id: int = Field(gt=0, le=2147483647)


class Action(BaseModel):
    action: str = Field(max_length=16)
    sdp: str = Field(default='', max_length=60000)


@router.get('/config')
def config(request: Request, db: Session = Depends(get_db)):
    identity(request, db)
    urls = [value.strip() for value in os.getenv('TURN_URLS', '').split(',') if value.strip().startswith(('turn:', 'turns:'))]
    servers = [{'urls':'stun:stun.l.google.com:19302'}]
    if urls and os.getenv('TURN_USERNAME') and os.getenv('TURN_CREDENTIAL'):
        servers.append({'urls':urls,'username':os.environ['TURN_USERNAME'],'credential':os.environ['TURN_CREDENTIAL']})
    return reply({'iceServers':servers,'relay_configured':len(servers)>1})


@router.post('')
def start(payload: Start, request: Request, db: Session = Depends(get_db)):
    user = identity(request, db, True)
    if not allow_attempt(db, f'internet-call:{user.id}', maximum=3, seconds=300):
        raise HTTPException(429, 'Please wait before requesting another call.')
    vehicle = db.get(Vehicle, payload.vehicle_id)
    if not vehicle or not vehicle.is_active or (vehicle.verification and vehicle.verification.status != 'approved'):
        raise HTTPException(404, 'Vehicle unavailable.')
    if vehicle.user_id == user.id:
        raise HTTPException(400, 'You cannot call your own vehicle.')
    participants = sorted([user.id, vehicle.user_id])
    expire(db, participants)
    db.query(User).filter(User.id.in_(participants)).order_by(User.id).with_for_update().all()
    if db.query(InternetCall.id).filter(InternetCall.state.in_(ACTIVE), or_(InternetCall.caller_id.in_(participants), InternetCall.owner_id.in_(participants))).first():
        raise HTTPException(409, 'One of you is already handling a call. Try again shortly.')
    row = InternetCall(id=uuid.uuid4().hex, vehicle_id=vehicle.id, caller_id=user.id,
                       owner_id=vehicle.user_id, expires_at=datetime.utcnow()+timedelta(seconds=45))
    db.add(row); db.commit()
    return reply(data(row, user, db))


@router.get('/current')
def current(request: Request, active: str = Query('', max_length=32), db: Session = Depends(get_db)):
    user = identity(request, db)
    expire(db, [user.id])
    row = db.query(InternetCall).filter(or_(InternetCall.caller_id==user.id, InternetCall.owner_id==user.id)).order_by(InternetCall.created_at.desc()).first()
    if row and (row.state == 'ringing' or (row.state == 'accepted' and active == row.id)):
        if user.id == row.caller_id: row.caller_seen = datetime.utcnow()
        else: row.owner_seen = datetime.utcnow()
    payload = data(row, user, db) if row else None
    db.commit()
    return reply({'call':payload})


@router.post('/{call_id}')
def action(call_id: str, payload: Action, request: Request, db: Session = Depends(get_db)):
    user = identity(request, db, True)
    row = db.query(InternetCall).filter_by(id=call_id).with_for_update().first()
    if not row or user.id not in (row.caller_id, row.owner_id):
        raise HTTPException(404, 'Call unavailable.')
    now = datetime.utcnow()
    if row.expires_at <= now:
        finish(row); db.commit()
        raise HTTPException(409, 'This call has expired.')
    vehicle = db.get(Vehicle, row.vehicle_id)
    if not vehicle or not vehicle.is_active:
        finish(row); db.commit()
        raise HTTPException(409, 'Vehicle is no longer available.')
    if payload.action == 'end': finish(row)
    elif payload.action == 'decline' and user.id == row.owner_id and row.state == 'ringing': finish(row, 'declined')
    elif payload.action == 'accept' and user.id == row.owner_id and row.state == 'ringing':
        row.state = 'accepted'; row.expires_at = now + timedelta(minutes=20)
        row.owner_seen = row.caller_seen = now
    elif payload.action in ('offer','answer') and row.state == 'accepted' and payload.sdp.startswith('v=0') and 'm=audio ' in payload.sdp and 'm=video ' not in payload.sdp:
        if payload.action == 'offer' and user.id == row.caller_id and row.offer is None: row.offer = payload.sdp
        elif payload.action == 'answer' and user.id == row.owner_id and row.offer and row.answer is None: row.answer = payload.sdp
        else: raise HTTPException(409, 'Call negotiation is no longer available.')
    else: raise HTTPException(409, 'This call action is not available.')
    db.commit()
    return reply(data(row, user, db))
