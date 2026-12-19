import os
import re

from fastapi import HTTPException
from sqlalchemy.exc import IntegrityError

from .alert_photos import prepare_photo
from .models import SignupVehicleProof, Vehicle, VehicleVerification


def founder_access(user):
    email = os.getenv("CONNECTRA_FOUNDER_EMAIL", "").strip().lower()
    return bool(email and user and (user.email or "").lower() == email)


def proof_file(upload):
    if not upload or not upload.filename:
        return None
    header = upload.file.read(8)
    upload.file.seek(0)
    if re.match(rb"%PDF-[12]\.[0-9]", header):
        data = upload.file.read(2_000_001)
        if len(data) > 2_000_000:
            raise HTTPException(413, "Each PDF must be under 2 MB.")
        if b"%%EOF" not in data[-1024:]:
            raise HTTPException(400, "Choose a complete PDF document.")
        return data
    return prepare_photo(upload)


def required_proofs(rc_document, supporting_document):
    if sum((file.size or 0) for file in (rc_document, supporting_document) if file) > 4_000_000:
        raise HTTPException(413, "The documents must total less than 4 MB.")
    rc = proof_file(rc_document)
    if not rc:
        raise HTTPException(400, "Upload the vehicle’s RC document to continue.")
    supporting = proof_file(supporting_document)
    return rc, supporting


def attach_signup_vehicle(db, record, user):
    proof = db.get(SignupVehicleProof, record.id)
    if not record.vehicle_number or not proof:
        return
    if not db.query(Vehicle.id).filter_by(vehicle_number=record.vehicle_number).first():
        vehicle = Vehicle(user_id=user.id, vehicle_number=record.vehicle_number,
                          contact_phone=record.phone, is_active=False)
        vehicle.verification = VehicleVerification(rc=proof.rc, supporting=proof.supporting)
        try:
            with db.begin_nested():
                db.add(vehicle)
                db.flush()
        except IntegrityError:
            # Another applicant may have submitted the same plate during email verification.
            if not db.query(Vehicle.id).filter_by(vehicle_number=record.vehicle_number).first():
                raise
    db.delete(proof)
