import os
import uuid
import json
import logging
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request, Query
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy import or_, case
from sqlalchemy.orm import Session

from ..account_security import allow_attempt
from ..auth import get_current_user
from ..database import get_db
from ..models import InternetCall, InternetCallCandidate, User, Vehicle
from ..push_service import queue_notification

router = APIRouter(prefix='/api/calls')
ACTIVE = ('ringing', 'accepted')
logger = logging.getLogger(__name__)


def identity(request, db, mutation=False):
    user = get_current_user(request, db)
    if not user:
        raise HTTPException(403, 'Sign in to use internet calling.')
    if mutation and request.headers.get('content-type', '').split(';')[0].lower() != 'application/json':
        raise HTTPException(415, 'Send call actions as JSON.')
    return user


def finish(row, db, state='ended'):
    row.state, row.offer, row.answer = state, None, None
    db.query(InternetCallCandidate).filter_by(call_id=row.id).delete()


def expire(db, participants):
    now = datetime.utcnow()
    db.query(InternetCall).filter(InternetCall.expires_at < now - timedelta(days=1)).delete()
    db.query(InternetCallCandidate).filter(~InternetCallCandidate.call_id.in_(db.query(InternetCall.id))).delete(synchronize_session=False)
    for row in db.query(InternetCall).filter(InternetCall.state.in_(ACTIVE), or_(InternetCall.caller_id.in_(participants), InternetCall.owner_id.in_(participants))):
        if (row.expires_at <= now or (row.state == 'accepted' and
                min(row.caller_seen, row.owner_seen) < now - timedelta(seconds=90))):
            finish(row, db)
    db.flush()


def data(row, user, db, vehicle=None, peer=None):
    vehicle = vehicle or db.get(Vehicle, row.vehicle_id)
    if row.state in ACTIVE and (not vehicle or not vehicle.is_active):
        finish(row, db)
    peer = peer or db.get(User, row.owner_id if user.id == row.caller_id else row.caller_id)
    return {'id': row.id, 'state': row.state, 'incoming': user.id == row.owner_id,
            'peer': peer.name if peer else 'Connectra user',
            'vehicle': vehicle.vehicle_number if vehicle else '',
            'offer': row.offer if user.id == row.owner_id and row.state == 'accepted' else None,
            'answer': row.answer if user.id == row.caller_id and row.state == 'accepted' else None,
            'candidates': [{'id':c.id,'candidate':json.loads(c.payload)} for c in db.query(InternetCallCandidate).filter(InternetCallCandidate.call_id==row.id,InternetCallCandidate.sender_id!=user.id).order_by(InternetCallCandidate.id)] if row.state == 'accepted' else []}


def reply(payload):
    return JSONResponse(payload, headers={'Cache-Control':'no-store','Referrer-Policy':'no-referrer'})


class Start(BaseModel):
    vehicle_id: int = Field(gt=0, le=2147483647)
    offer: str = Field(default='', max_length=60000)


class Action(BaseModel):
    action: str = Field(max_length=16)
    sdp: str = Field(default='', max_length=60000)
    candidate: str = Field(default='', max_length=4096)
    candidates: list[str] = Field(default_factory=list, max_length=16)


@router.get('/config')
def config(request: Request, db: Session = Depends(get_db)):
    identity(request, db)
    urls = [value.strip() for value in os.getenv('TURN_URLS', '').split(',') if value.strip().startswith(('turn:', 'turns:'))]
    servers = [{'urls':'stun:stun.l.google.com:19302'}]
    if urls and os.getenv('TURN_USERNAME') and os.getenv('TURN_CREDENTIAL'):
        servers.append({'urls':urls,'username':os.environ['TURN_USERNAME'],'credential':os.environ['TURN_CREDENTIAL']})
    return reply({'iceServers':servers,'relay_configured':len(servers)>1})


@router.post('')
def start(payload: Start, request: Request, background_tasks: BackgroundTasks, db: Session = Depends(get_db)):
    user = identity(request, db, True)
    if payload.offer and (not payload.offer.startswith('v=0') or 'm=audio ' not in payload.offer or 'm=video ' in payload.offer):
        raise HTTPException(400, 'Invalid audio call offer.')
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
                       owner_id=vehicle.user_id, offer=payload.offer or None, expires_at=datetime.utcnow()+timedelta(seconds=45))
    db.add(row); db.commit()
    response = reply(data(row, user, db))
    # Delivery happens after the response; push must never slow down call setup.
    try:
        queue_notification(background_tasks, db, db.get(User, row.owner_id), 'call',
                           call={'id':row.id, 'expires_at':int(row.expires_at.replace(tzinfo=timezone.utc).timestamp()*1000)})
    except Exception as error:
        logger.warning('Call push unavailable (%s).', type(error).__name__)
    return response


@router.get('/current')
def current(request: Request, active: str = Query('', max_length=32), db: Session = Depends(get_db)):
    user = identity(request, db)
    # Polling must stay read-mostly: expire just this call and coalesce heartbeats.
    # The periodic cleanup of older sessions happens when a new call is started.
    snapshot = db.query(InternetCall, Vehicle, User).join(Vehicle,Vehicle.id==InternetCall.vehicle_id).join(
        User,User.id==case((InternetCall.caller_id==user.id,InternetCall.owner_id),else_=InternetCall.caller_id)
    ).filter(or_(InternetCall.caller_id==user.id, InternetCall.owner_id==user.id)).order_by(InternetCall.created_at.desc()).first()
    row = snapshot[0] if snapshot else None
    now = datetime.utcnow()
    if row and row.state in ACTIVE and (row.expires_at <= now or (row.state == 'accepted' and min(row.caller_seen,row.owner_seen)<now-timedelta(seconds=90))):
        finish(row, db)
    if row and (row.state == 'ringing' or (row.state == 'accepted' and active == row.id)):
        if user.id == row.caller_id and row.caller_seen < now-timedelta(seconds=8): row.caller_seen = now
        elif user.id == row.owner_id and row.owner_seen < now-timedelta(seconds=8): row.owner_seen = now
    payload = data(row, user, db, snapshot[1], snapshot[2]) if row else None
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
        finish(row, db); db.commit()
        raise HTTPException(409, 'This call has expired.')
    vehicle = db.get(Vehicle, row.vehicle_id)
    if not vehicle or not vehicle.is_active:
        finish(row, db); db.commit()
        raise HTTPException(409, 'Vehicle is no longer available.')
    if payload.action == 'end': finish(row, db)
    elif payload.action == 'decline' and user.id == row.owner_id and row.state == 'ringing': finish(row, db, 'declined')
    elif payload.action == 'accept' and user.id == row.owner_id and row.state == 'ringing':
        row.state = 'accepted'; row.expires_at = now + timedelta(minutes=20)
        row.owner_seen = row.caller_seen = now
    elif payload.action in ('candidate','candidates') and row.state == 'accepted':
        routes = [payload.candidate] if payload.action == 'candidate' else payload.candidates
        if not routes: raise HTTPException(400, 'No call network routes supplied.')
        parsed = []
        for route in routes:
            try:
                if len(route) > 4096: raise ValueError()
                candidate = json.loads(route)
                if not isinstance(candidate, dict) or not isinstance(candidate.get('candidate'), str) or not candidate['candidate'].startswith('candidate:'):
                    raise ValueError()
                if set(candidate) - {'candidate','sdpMid','sdpMLineIndex','usernameFragment'}: raise ValueError()
                parsed.append(candidate)
            except (ValueError, TypeError):
                raise HTTPException(400, 'Invalid call network route.') from None
        if db.query(InternetCallCandidate).filter_by(call_id=row.id,sender_id=user.id).count() + len(parsed) > 128:
            raise HTTPException(429, 'Call route limit reached.')
        db.add_all([InternetCallCandidate(call_id=row.id,sender_id=user.id,payload=json.dumps(candidate)) for candidate in parsed])
    elif payload.action in ('offer','answer') and row.state == 'accepted' and payload.sdp.startswith('v=0') and 'm=audio ' in payload.sdp and 'm=video ' not in payload.sdp:
        if payload.action == 'offer' and user.id == row.caller_id and row.offer is None: row.offer = payload.sdp
        elif payload.action == 'answer' and user.id == row.owner_id and row.offer and row.answer is None: row.answer = payload.sdp
        else: raise HTTPException(409, 'Call negotiation is no longer available.')
    else: raise HTTPException(409, 'This call action is not available.')
    if row.state == 'accepted':
        if user.id == row.caller_id: row.caller_seen = now
        else: row.owner_seen = now
    db.commit()
    return reply(data(row, user, db))
