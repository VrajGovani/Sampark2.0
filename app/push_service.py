"""Opt-in Web Push. Lock-screen payloads intentionally exclude message contents."""
import json
import logging
import os

from pywebpush import WebPushException, webpush

from .auth import credential_tag
from .database import SessionLocal
from .models import PushSubscription

logger = logging.getLogger(__name__)


def push_settings():
    return tuple(os.getenv(key, "").strip() for key in ("VAPID_PUBLIC_KEY", "VAPID_PRIVATE_KEY", "VAPID_SUBJECT"))


def queue_notification(tasks, db, user, kind):
    if not user or not all(push_settings()):
        return
    rows = db.query(PushSubscription).filter(PushSubscription.user_id == user.id).all()
    subscriptions = [{"hash": row.endpoint_hash, "user_id": user.id, "endpoint": row.endpoint,
                      "keys": {"p256dh": row.p256dh, "auth": row.auth}}
                     for row in rows if row.credential_tag == credential_tag(user)]
    if subscriptions:
        tasks.add_task(deliver_notifications, subscriptions, kind)


def deliver_notifications(subscriptions, kind):
    _, private, subject = push_settings()
    messages = {
        "message": "You have a new message. Open Connectra to read it.",
        "vehicle_approved": "Your vehicle was approved. Open My Vehicles for details.",
        "vehicle_rejected": "Your vehicle verification was rejected. Open My Vehicles to see why.",
    }
    payload = {"title": "Connectra", "body": messages.get(kind, "A vehicle alert needs your attention. Open Connectra to review it."),
               "url": "/messages" if kind == "message" else "/dashboard", "tag": "connectra-" + kind}
    for subscription in subscriptions:
        try:
            webpush(subscription_info={"endpoint": subscription["endpoint"], "keys": subscription["keys"]},
                    data=json.dumps(payload), vapid_private_key=private, vapid_claims={"sub": subject},
                    ttl=300, timeout=3)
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
