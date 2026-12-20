from datetime import datetime, timedelta
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse
from sqlalchemy.dialects.postgresql import insert as postgres_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session

from ..account_security import check_form
from ..alert_tracking import utc_time
from ..auth import clean_vehicle_number, require_login, valid_vehicle_number
from ..database import get_db
from ..models import Vehicle, VehicleParkingStatus

router = APIRouter()


def parking_state(vehicle, now=None):
    now = now or datetime.utcnow()
    approved = vehicle and (not vehicle.verification or vehicle.verification.status == 'approved')
    expires = vehicle.parking_status.expires_at if approved and vehicle.is_active and vehicle.parking_status else None
    active = bool(expires and expires > now)
    return {'active': active, 'expires_at': utc_time(expires) if active else None, 'server_now': utc_time(now)}


@router.get('/api/parking-status/{plate}')
def public_parking_status(plate: str, db: Session = Depends(get_db)):
    if not valid_vehicle_number(plate):
        raise HTTPException(400, 'Enter a valid vehicle number.')
    vehicle = db.query(Vehicle).filter_by(vehicle_number=clean_vehicle_number(plate), is_active=True).first()
    return JSONResponse(parking_state(vehicle), headers={'Cache-Control': 'no-store'})


@router.post('/dashboard/vehicle/{vehicle_id}/parking-status')
def set_parking_status(vehicle_id: int, request: Request, minutes: int = Form(...), csrf: str = Form(...), db: Session = Depends(get_db)):
    user = require_login(request, db)
    check_form(request, csrf, user)
    if not 0 <= minutes <= 1500:
        raise HTTPException(400, 'Enter between 1 and 1500 minutes, or clear the status.')
    # Keep ownership/visibility changes and timer updates in the same transaction.
    vehicle = db.query(Vehicle).filter_by(id=vehicle_id, user_id=user.id).with_for_update(of=Vehicle).first()
    if not vehicle:
        raise HTTPException(404, 'Vehicle not found.')
    if minutes:
        if not vehicle.is_active or (vehicle.verification and vehicle.verification.status != 'approved'):
            raise HTTPException(409, 'Your vehicle must be approved and visible before starting a parking status.')
        expires = datetime.utcnow() + timedelta(minutes=minutes)
        insert = postgres_insert if db.get_bind().dialect.name == 'postgresql' else sqlite_insert
        statement = insert(VehicleParkingStatus).values(vehicle_id=vehicle.id, expires_at=expires)
        db.execute(statement.on_conflict_do_update(index_elements=['vehicle_id'], set_={'expires_at': expires}))
        message = f'Parking status set: back in {minutes} minute{"s" if minutes != 1 else ""}.'
    else:
        db.query(VehicleParkingStatus).filter_by(vehicle_id=vehicle.id).delete()
        message = 'Parking status cleared.'
    db.commit()
    return RedirectResponse('/dashboard?' + urlencode({'success': message}) + f'#vehicle-{vehicle.id}', status_code=303)
