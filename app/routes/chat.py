from datetime import datetime, timezone
from urllib.parse import urlencode

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request, Response
from fastapi.responses import JSONResponse, RedirectResponse
from pydantic import BaseModel
from sqlalchemy import and_, or_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, joinedload

from ..auth import get_current_user
from ..account_security import allow_attempt
from ..database import get_db
from ..models import ChatMessage, UnreadChat, User, Vehicle, VehicleChat
from ..templates_engine import templates
from ..push_service import queue_notification

router = APIRouter(prefix="/messages")
PAGE_SIZE = 50
PRIVATE_HEADERS = {"Cache-Control": "no-store"}


class MessageInput(BaseModel):
    message: str


class ReadReceipt(BaseModel):
    message_id: int


def login_url(request: Request):
    return "/login?" + urlencode({"next": request.url.path})


def get_thread(db: Session, vehicle_id: int, visitor_id: int, user: User):
    thread = (
        db.query(Vehicle, VehicleChat)
        .outerjoin(VehicleChat, and_(VehicleChat.vehicle_id == Vehicle.id, VehicleChat.visitor_id == visitor_id))
        .filter(Vehicle.id == vehicle_id).first()
    )
    if thread is None:
        raise HTTPException(404, "Chat not found.")
    vehicle, chat = thread
    if visitor_id == vehicle.user_id or user.id not in (vehicle.user_id, visitor_id):
        raise HTTPException(404, "Chat not found.")

    if not chat and (user.id != visitor_id or not vehicle.is_active):
        raise HTTPException(404, "Chat not found.")
    return vehicle, chat


def message_data(message: ChatMessage, user_id: int):
    return {
        "id": message.id,
        "body": message.body,
        "mine": message.sender_id == user_id,
        "sent_at": message.created_at.replace(tzinfo=timezone.utc).isoformat(),
    }


def render_page(request: Request, user: User, **context):
    return templates.TemplateResponse(
        "chat.html", {"request": request, "current_user": user, **context}, headers=PRIVATE_HEADERS
    )


@router.get("")
def inbox(request: Request, db: Session = Depends(get_db)):
    user = get_current_user(request, db)
    if not user:
        return RedirectResponse(login_url(request), status_code=303)

    chats = (
        db.query(VehicleChat)
        .join(VehicleChat.vehicle)
        .options(joinedload(VehicleChat.vehicle), joinedload(VehicleChat.visitor))
        .filter(or_(Vehicle.user_id == user.id, VehicleChat.visitor_id == user.id))
        .order_by(VehicleChat.updated_at.desc(), VehicleChat.id.desc())
        .all()
    )
    unread_ids = {row.chat_id for row in db.query(UnreadChat.chat_id).filter_by(recipient_id=user.id)}
    return render_page(request, user, chats=chats, unread_ids=unread_ids)


@router.get("/{vehicle_id}/{visitor_id}")
def thread(
    vehicle_id: int, visitor_id: int, request: Request, before: int | None = None,
    db: Session = Depends(get_db),
):
    user = get_current_user(request, db)
    if not user:
        return RedirectResponse(login_url(request), status_code=303)

    vehicle, chat = get_thread(db, vehicle_id, visitor_id, user)
    messages = []
    if chat:
        query = db.query(ChatMessage).filter_by(chat_id=chat.id)
        if before is not None:
            query = query.filter(ChatMessage.id < before)
        messages = query.order_by(ChatMessage.id.desc()).limit(PAGE_SIZE + 1).all()

    return render_page(
        request, user, vehicle=vehicle, visitor_id=visitor_id,
        participant=chat.visitor.name if user.id == vehicle.user_id else "Vehicle owner",
        messages=[message_data(message, user.id) for message in reversed(messages[:PAGE_SIZE])],
        older_cursor=messages[PAGE_SIZE - 1].id if len(messages) > PAGE_SIZE else None,
        archive=before is not None,
    )


@router.get("/{vehicle_id}/{visitor_id}/updates")
def updates(
    vehicle_id: int, visitor_id: int, request: Request, after: int = 0,
    db: Session = Depends(get_db),
):
    user = get_current_user(request, db)
    if not user:
        return JSONResponse({"detail": "Sign in to continue chatting."}, status_code=401, headers=PRIVATE_HEADERS)

    vehicle, chat = get_thread(db, vehicle_id, visitor_id, user)
    messages = []
    if chat:
        messages = (
            db.query(ChatMessage).filter(ChatMessage.chat_id == chat.id, ChatMessage.id > after)
            .order_by(ChatMessage.id).limit(PAGE_SIZE).all()
        )
    return JSONResponse(
        {"active": vehicle.is_active, "messages": [message_data(message, user.id) for message in messages]},
        headers=PRIVATE_HEADERS,
    )


@router.post("/{vehicle_id}/{visitor_id}/read", status_code=204)
def acknowledge_messages(
    vehicle_id: int, visitor_id: int, payload: ReadReceipt, request: Request,
    db: Session = Depends(get_db),
):
    user = get_current_user(request, db)
    if not user:
        return JSONResponse({"detail": "Sign in to continue chatting."}, status_code=401, headers=PRIVATE_HEADERS)
    if request.headers.get("content-type", "").split(";", 1)[0].strip().lower() != "application/json":
        raise HTTPException(415, "Send read receipts as JSON.")

    _, chat = get_thread(db, vehicle_id, visitor_id, user)
    if chat:
        db.query(UnreadChat).filter(
            UnreadChat.recipient_id == user.id,
            UnreadChat.chat_id == chat.id,
            UnreadChat.latest_message_id <= payload.message_id,
        ).delete()
        db.commit()
    return Response(status_code=204, headers=PRIVATE_HEADERS)


@router.post("/{vehicle_id}/{visitor_id}", status_code=201)
def send_message(
    vehicle_id: int, visitor_id: int, payload: MessageInput, request: Request,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
):
    user = get_current_user(request, db)
    if not user:
        return JSONResponse({"detail": "Sign in to continue chatting."}, status_code=401, headers=PRIVATE_HEADERS)
    if request.headers.get("content-type", "").split(";", 1)[0].strip().lower() != "application/json":
        raise HTTPException(415, "Send messages as JSON.")

    vehicle, chat = get_thread(db, vehicle_id, visitor_id, user)
    body = payload.message.strip()
    if not 1 <= len(body) <= 1000 or "\x00" in body:
        raise HTTPException(400, "Enter a message of 1 to 1,000 characters.")
    if not vehicle.is_active:
        raise HTTPException(409, "Vehicle lookup is paused. You can still read this conversation.")
    if not allow_attempt(db, f"chat-send:{user.id}", maximum=30, seconds=60):
        raise HTTPException(429, "You're sending messages too quickly. Please wait a minute.")

    if chat is None:
        chat = VehicleChat(vehicle_id=vehicle_id, visitor_id=visitor_id)
        db.add(chat)
        try:
            db.flush()
        except IntegrityError:
            # Another request may have opened this conversation first.
            db.rollback()
            vehicle, chat = get_thread(db, vehicle_id, visitor_id, user)
            if chat is None:
                raise

    # Serialize sends in each thread so polling sees message IDs in commit order.
    chat.updated_at = datetime.now(timezone.utc).replace(tzinfo=None)
    db.flush()
    message = ChatMessage(chat_id=chat.id, sender_id=user.id, body=body)
    db.add(message)
    db.flush()

    recipient_id = vehicle.user_id if user.id == visitor_id else visitor_id
    unread = db.query(UnreadChat).filter_by(recipient_id=recipient_id, chat_id=chat.id)
    # Update atomically so a concurrent receipt can clear only messages it saw.
    if not unread.update({UnreadChat.latest_message_id: message.id}):
        db.add(UnreadChat(recipient_id=recipient_id, chat_id=chat.id, latest_message_id=message.id))
    db.commit()
    queue_notification(background_tasks, db, db.get(User, recipient_id), 'message')
    return Response(status_code=201, headers=PRIVATE_HEADERS)
