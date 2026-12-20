"""Opt-in Web Push. Lock-screen payloads intentionally exclude message contents."""
import json
import logging
import os
import re
import time

from pywebpush import WebPushException, webpush

from .auth import credential_tag
from .database import SessionLocal
from .models import PushSubscription

logger = logging.getLogger(__name__)


def push_settings():
    return tuple(os.getenv(key, "").strip() for key in ("VAPID_PUBLIC_KEY", "VAPID_PRIVATE_KEY", "VAPID_SUBJECT"))


def queue_notification(tasks, db, user, kind, *, call=None):
    if not user or not all(push_settings()):
        return
    rows = db.query(PushSubscription).filter(PushSubscription.user_id == user.id).all()
    subscriptions = [{"hash": row.endpoint_hash, "user_id": user.id, "endpoint": row.endpoint,
                      "keys": {"p256dh": row.p256dh, "auth": row.auth}}
                     for row in rows if row.credential_tag == credential_tag(user)]
    if subscriptions:
        tasks.add_task(deliver_notifications, subscriptions, kind, call=call)


def deliver_notifications(subscriptions, kind, *, call=None):
    _, private, subject = push_settings()
    messages = {
        "message": "You have a new message. Open Connectra to read it.",
        "vehicle_approved": "Your vehicle was approved. Open My Vehicles for details.",
        "vehicle_rejected": "Your vehicle verification was rejected. Open My Vehicles to see why.",
    }
    payload = {"title": "Connectra", "body": messages.get(kind, "A vehicle alert needs your attention. Open Connectra to review it."),
               "url": "/messages" if kind == "message" else "/dashboard", "tag": "connectra-" + kind}
    if kind == 'call':
        if not call or not re.fullmatch(r'[a-f0-9]{32}', call.get('id', '')):
            return
        payload.update(title='Incoming Connectra call', body='Someone is calling about your vehicle. Tap to open the call.',
                       kind='call', call_id=call['id'], expires_at=call['expires_at'],
                       url='/dashboard?call='+call['id'], tag='connectra-call-'+call['id'])
    for subscription in subscriptions:
        ttl = min(45, int((call['expires_at'] - time.time()*1000) / 1000)) if kind == 'call' else 300
        if ttl <= 0:
            return
        try:
            webpush(subscription_info={"endpoint": subscription["endpoint"], "keys": subscription["keys"]},
                    data=json.dumps(payload), vapid_private_key=private, vapid_claims={"sub": subject},
                    ttl=ttl, timeout=3, **({'headers':{'Urgency':'high', 'Topic':call['id']}} if kind == 'call' else {}))
        except WebPushException as error:
            status = getattr(getattr(error, "response", None), "status_code", None)
            if status in (404, 410):
                try:
                    with SessionLocal() as db:
                        db.query(PushSubscription).filter(PushSubscription.endpoint_hash == subscription["hash"], PushSubscription.user_id == subscription["user_id"]).delete()
                        db.commit()
                except Exception:
                    logger.warning("Could not prune an expired push subscription.")
            else:
                logger.warning("Push delivery failed (HTTP %s).", status)
        except Exception as error:
            logger.warning("Push delivery unavailable (%s).", type(error).__name__)
