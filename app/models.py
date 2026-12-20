from datetime import datetime
from sqlalchemy import Column, Integer, String, Boolean, DateTime, ForeignKey, Index, UniqueConstraint, Text, LargeBinary
from sqlalchemy.orm import relationship, deferred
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


class GuestAlertClaim(Base):
    __tablename__ = "guest_alert_claims"
    # One successful guest submission per browser and vehicle, shared by workers.
    key = Column(String(64), primary_key=True)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)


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


class SignupVehicleProof(Base):
    __tablename__ = "signup_vehicle_proofs"
    registration_id = Column(Integer, ForeignKey("otp_verifications.id", ondelete="CASCADE"), primary_key=True)
    rc = Column(LargeBinary, nullable=False)
    supporting = Column(LargeBinary)


class Vehicle(Base):
    __tablename__ = "vehicles"
    __table_args__ = (Index("ix_vehicles_user_created", "user_id", "created_at"),)

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    vehicle_number = Column(String(30), unique=True, index=True, nullable=False)
    contact_phone = Column(String(20), nullable=False)
    notes = Column(String(200), nullable=True)  # Instructions / emergency note
    is_active = Column(Boolean, default=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    verification = relationship("VehicleVerification", uselist=False, cascade="all, delete-orphan", back_populates="vehicle")

    owner = relationship("User", back_populates="vehicles")
    search_logs = relationship("SearchLog", back_populates="vehicle", cascade="all, delete-orphan")
    alerts = relationship("VehicleAlert", back_populates="vehicle", cascade="all, delete-orphan", order_by="desc(VehicleAlert.created_at)")
    chats = relationship("VehicleChat", back_populates="vehicle", cascade="all, delete-orphan")
    shares = relationship("VehicleShare", back_populates="vehicle", cascade="all, delete-orphan")
    email_invites = relationship("VehicleEmailInvite", back_populates="vehicle", cascade="all, delete-orphan")
    parking_status = relationship("VehicleParkingStatus", uselist=False, back_populates="vehicle", cascade="all, delete-orphan", lazy="joined")


class VehicleParkingStatus(Base):
    __tablename__ = "vehicle_parking_status"
    vehicle_id = Column(Integer, ForeignKey("vehicles.id", ondelete="CASCADE"), primary_key=True)
    expires_at = Column(DateTime, nullable=False)
    vehicle = relationship("Vehicle", back_populates="parking_status")


class InternetCall(Base):
    __tablename__ = "internet_calls"
    id = Column(String(32), primary_key=True)
    vehicle_id = Column(Integer, ForeignKey("vehicles.id", ondelete="CASCADE"), nullable=False)
    caller_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    owner_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    state = Column(String(16), nullable=False, default="ringing")
    offer = Column(Text)
    answer = Column(Text)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    expires_at = Column(DateTime, nullable=False)
    caller_seen = Column(DateTime, nullable=False, default=datetime.utcnow)
    owner_seen = Column(DateTime, nullable=False, default=datetime.utcnow)


class InternetCallCandidate(Base):
    __tablename__ = "internet_call_candidates"
    id = Column(Integer, primary_key=True)
    call_id = Column(String(32), ForeignKey("internet_calls.id", ondelete="CASCADE"), nullable=False, index=True)
    sender_id = Column(Integer, nullable=False)
    payload = Column(Text, nullable=False)


class VehicleVerification(Base):
    __tablename__ = "vehicle_verifications"
    vehicle_id = Column(Integer, ForeignKey("vehicles.id", ondelete="CASCADE"), primary_key=True)
    status = Column(String(16), nullable=False, default="pending", index=True)
    rc = deferred(Column(LargeBinary))
    supporting = deferred(Column(LargeBinary))
    submitted_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    reason = Column(String(300))
    vehicle = relationship("Vehicle", back_populates="verification")


class VehicleReviewDecision(Base):
    __tablename__ = "vehicle_review_decisions"
    id = Column(Integer, primary_key=True)
    vehicle_id = Column(Integer, ForeignKey("vehicles.id", ondelete="CASCADE"), nullable=False, index=True)
    reviewer_id = Column(Integer, nullable=False)
    status = Column(String(16), nullable=False)
    reason = Column(String(300))
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)


class VehicleShare(Base):
    __tablename__ = "vehicle_shares"

    vehicle_id = Column(Integer, ForeignKey("vehicles.id", ondelete="CASCADE"), primary_key=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), primary_key=True, index=True)
    accepted = Column(Boolean, nullable=False, default=False)
    vehicle = relationship("Vehicle", back_populates="shares")
    member = relationship("User")


class VehicleEmailInvite(Base):
    __tablename__ = "vehicle_email_invites"

    vehicle_id = Column(Integer, ForeignKey("vehicles.id", ondelete="CASCADE"), primary_key=True)
    email = Column(String(120), primary_key=True, index=True)
    token_hash = Column(String(64), unique=True, nullable=False)
    expires_at = Column(DateTime, nullable=False)
    vehicle = relationship("Vehicle", back_populates="email_invites")

    @classmethod
    def pending_for(cls, db, email):
        return db.query(cls).filter(cls.email == (email or "").strip().lower(), cls.expires_at > datetime.utcnow())


def vehicle_alert_access(user_id):
    return (Vehicle.user_id == user_id) | Vehicle.shares.any(
        (VehicleShare.user_id == user_id) & VehicleShare.accepted.is_(True)
    )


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
    __table_args__ = (Index("ix_vehicle_alerts_vehicle_resolved_created", "vehicle_id", "is_resolved", "created_at"),)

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
    photo = relationship("AlertPhoto", uselist=False, cascade="all, delete-orphan", back_populates="alert")
    progress = relationship("AlertProgress", uselist=False, cascade="all, delete-orphan", back_populates="alert", lazy="joined")


class AlertProgress(Base):
    __tablename__ = "alert_progress"
    alert_id = Column(Integer, ForeignKey("vehicle_alerts.id", ondelete="CASCADE"), primary_key=True)
    seen_at = Column(DateTime)
    responded_at = Column(DateTime)
    resolved_at = Column(DateTime)
    alert = relationship("VehicleAlert", back_populates="progress")


class AlertPhoto(Base):
    __tablename__ = "alert_photos"
    alert_id = Column(Integer, ForeignKey("vehicle_alerts.id", ondelete="CASCADE"), primary_key=True)
    data = deferred(Column(LargeBinary, nullable=False))
    alert = relationship("VehicleAlert", back_populates="photo")


class SearchLog(Base):
    __tablename__ = "search_logs"
    __table_args__ = (Index("ix_search_logs_vehicle_created", "vehicle_id", "created_at"),)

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
