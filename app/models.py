from datetime import datetime
from sqlalchemy import Column, Integer, String, Boolean, DateTime, ForeignKey, Index, UniqueConstraint, Text
from sqlalchemy.orm import relationship
from .database import Base


class PushSubscription(Base):
    __tablename__ = "push_subscriptions"
    endpoint_hash = Column(String(64), primary_key=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    endpoint = Column(Text, nullable=False)
    p256dh = Column(String(120), nullable=False)
    auth = Column(String(40), nullable=False)
    credential_tag = Column(String(64), nullable=False)
    session_hash = Column(String(64), nullable=False)
    updated_at = Column(DateTime, default=datetime.utcnow, nullable=False)


class AccountLink(Base):
    __tablename__ = "account_links"

    token_hash = Column(String(64), primary_key=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    purpose = Column(String(20), nullable=False)
    email = Column(String(120), nullable=False)
    credential_tag = Column(String(64), nullable=False)
    expires_at = Column(DateTime, nullable=False)
    used = Column(Boolean, default=False, nullable=False)


class AccountRateLimit(Base):
    __tablename__ = "account_rate_limits"

    key = Column(String(64), primary_key=True)
    window_start = Column(DateTime, nullable=False)
    attempts = Column(Integer, nullable=False, default=1)


class RegistrationLink(Base):
    __tablename__ = "registration_links"

    token_hash = Column(String(64), primary_key=True)
    registration_id = Column(Integer, ForeignKey("otp_verifications.id"), nullable=False, index=True)
    expires_at = Column(DateTime, nullable=False)
    used = Column(Boolean, default=False, nullable=False)

class User(Base):
    __tablename__ = "users"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String(100), nullable=False)
    phone = Column(String(20), unique=True, index=True, nullable=False)
    email = Column(String(120), unique=True, index=True, nullable=True)
    hashed_password = Column(String(255), nullable=False)
    is_phone_verified = Column(Boolean, default=True)
    created_at = Column(DateTime, default=datetime.utcnow)

    vehicles = relationship("Vehicle", back_populates="owner", cascade="all, delete-orphan")


class Vehicle(Base):
    __tablename__ = "vehicles"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    vehicle_number = Column(String(30), unique=True, index=True, nullable=False)
    contact_phone = Column(String(20), nullable=False)
    notes = Column(String(200), nullable=True)  # Instructions / emergency note
    is_active = Column(Boolean, default=True)
    created_at = Column(DateTime, default=datetime.utcnow)

    owner = relationship("User", back_populates="vehicles")
    search_logs = relationship("SearchLog", back_populates="vehicle", cascade="all, delete-orphan")
    alerts = relationship("VehicleAlert", back_populates="vehicle", cascade="all, delete-orphan", order_by="desc(VehicleAlert.created_at)")
    chats = relationship("VehicleChat", back_populates="vehicle", cascade="all, delete-orphan")


class VehicleChat(Base):
    __tablename__ = "vehicle_chats"
    __table_args__ = (UniqueConstraint("vehicle_id", "visitor_id"),)

    id = Column(Integer, primary_key=True)
    vehicle_id = Column(Integer, ForeignKey("vehicles.id", ondelete="CASCADE"), nullable=False)
    visitor_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    updated_at = Column(DateTime, default=datetime.utcnow, nullable=False)

    vehicle = relationship("Vehicle", back_populates="chats")
    visitor = relationship("User")
    messages = relationship("ChatMessage", cascade="all, delete-orphan")
    unread = relationship("UnreadChat", cascade="all, delete-orphan")


class UnreadChat(Base):
    __tablename__ = "unread_chats"

    recipient_id = Column(Integer, ForeignKey("users.id"), primary_key=True)
    chat_id = Column(Integer, ForeignKey("vehicle_chats.id", ondelete="CASCADE"), primary_key=True, index=True)
    latest_message_id = Column(Integer, nullable=False)


class ChatMessage(Base):
    __tablename__ = "chat_messages"
    __table_args__ = (Index("ix_chat_messages_chat_id_id", "chat_id", "id"),)

    id = Column(Integer, primary_key=True)
    chat_id = Column(Integer, ForeignKey("vehicle_chats.id", ondelete="CASCADE"), nullable=False)
    sender_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    body = Column(String(1000), nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)


class OwnerEmailAttempt(Base):
    __tablename__ = "owner_email_attempts"
    __table_args__ = (
        UniqueConstraint("sender_id", "minute"),
        UniqueConstraint("owner_id", "minute"),
    )

    id = Column(Integer, primary_key=True)
    sender_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    owner_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    minute = Column(DateTime, nullable=False, index=True)


class VehicleAlert(Base):
    __tablename__ = "vehicle_alerts"

    id = Column(Integer, primary_key=True, index=True)
    vehicle_id = Column(Integer, ForeignKey("vehicles.id"), nullable=False)
    sender_id = Column(Integer, ForeignKey("users.id"), nullable=True)
    reason = Column(String(100), nullable=False)
    message = Column(String(500), nullable=True)
    sender_phone = Column(String(30), nullable=True)
    owner_response = Column(String(200), nullable=True)
    is_resolved = Column(Boolean, default=False)
    created_at = Column(DateTime, default=datetime.utcnow)

    vehicle = relationship("Vehicle", back_populates="alerts")
    sender = relationship("User")


class SearchLog(Base):
    __tablename__ = "search_logs"

    id = Column(Integer, primary_key=True, index=True)
    vehicle_id = Column(Integer, ForeignKey("vehicles.id"), nullable=False)
    searched_by_id = Column(Integer, ForeignKey("users.id"), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)

    vehicle = relationship("Vehicle", back_populates="search_logs")
    searcher = relationship("User")


class OTPVerification(Base):
    __tablename__ = "otp_verifications"

    id = Column(Integer, primary_key=True, index=True)
    phone = Column(String(20), index=True, nullable=False)
    email = Column(String(120), index=True, nullable=True)
    otp_code = Column(String(10), nullable=False)
    name = Column(String(100), nullable=False)
    hashed_password = Column(String(255), nullable=False)
    vehicle_number = Column(String(30), nullable=True)
    expires_at = Column(DateTime, nullable=False)
    is_used = Column(Boolean, default=False)
    created_at = Column(DateTime, default=datetime.utcnow)
