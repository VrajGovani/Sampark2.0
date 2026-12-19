"""First recorded alert milestones; polling never creates a read receipt."""
from datetime import datetime, timezone

from sqlalchemy import func
from sqlalchemy.dialects.postgresql import insert as postgres_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from .models import AlertProgress


def record_activity(db, alert, *, responded=False, resolved=False):
    now = datetime.utcnow()
    values = {"seen_at": now}
    if responded:
        values["responded_at"] = now
    if resolved:
        values["resolved_at"] = now
    if alert.progress and all(getattr(alert.progress, key) is not None for key in values):
        return
    insert = postgres_insert if db.get_bind().dialect.name == "postgresql" else sqlite_insert
    db.execute(insert(AlertProgress).values(alert_id=alert.id, **values).on_conflict_do_nothing(index_elements=["alert_id"]))
    # Preserve the first committed milestone even when multiple recipients act.
    db.query(AlertProgress).filter_by(alert_id=alert.id).update({
        key: func.coalesce(getattr(AlertProgress, key), value) for key, value in values.items()
    }, synchronize_session=False)
    db.expire(alert, ["progress"])


def utc_time(value):
    if not value:
        return None
    return value.replace(tzinfo=value.tzinfo or timezone.utc).astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def alert_status(alert):
    progress = alert.progress
    seen = bool(progress and progress.seen_at) or bool(alert.owner_response) or bool(alert.is_resolved)
    responded = bool(alert.owner_response) or bool(progress and progress.responded_at)
    resolved = bool(alert.is_resolved)
    status = "resolved" if resolved else "responded" if responded else "seen" if seen else "sent"
    milestones = [
        ("sent", "Sent", True, alert.created_at),
        ("seen", "Seen", seen, progress.seen_at if progress else None),
        ("responded", "Responded", responded, progress.responded_at if progress else None),
        ("resolved", "Resolved", resolved, progress.resolved_at if progress else None),
    ]
    return {
        "id": alert.id, "status": status, "label": status.capitalize(),
        "is_resolved": resolved, "owner_response": alert.owner_response or "",
        "timeline": [
            {"key": key, "label": label, "complete": complete, "at": utc_time(at),
             "skipped": key == "responded" and resolved and not responded}
            for key, label, complete, at in milestones
        ],
    }
