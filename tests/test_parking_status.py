import unittest
from datetime import datetime, timedelta

from fastapi.testclient import TestClient

import test_account as fixtures
from app.auth import create_session_token
from app.main import app
from app.models import User, Vehicle, VehicleParkingStatus, VehicleVerification
from app.routes.parking import parking_state


class ParkingStatusTests(unittest.TestCase):
    def setUp(self):
        self.case = fixtures.AccountTests()
        self.case.setUp()
        self.addCleanup(self.case.tearDown)
        self.case.seed_activity()
        self.owner = self.case.client
        self.csrf = self.case.csrf('/dashboard')
        self.guest = TestClient(app)
        self.addCleanup(self.guest.close)
        with self.case.sessions() as db:
            self.vehicle_id = db.query(Vehicle).filter_by(user_id=self.case.user_id).one().id
        self.path = f'/dashboard/vehicle/{self.vehicle_id}/parking-status'

    def set_status(self, minutes, client=None, csrf=None):
        return (client or self.owner).post(self.path, data={'minutes': minutes, 'csrf': csrf or self.csrf}, follow_redirects=False)

    def public(self):
        response = self.guest.get('/api/parking-status/DL01AB1234')
        self.assertEqual(response.headers['cache-control'], 'no-store')
        return response.json()

    def test_set_replace_clear_and_public_search(self):
        self.assertFalse(self.public()['active'])
        for minutes in (5, 10, 15):
            self.assertEqual(self.set_status(minutes).status_code, 303)
            state = self.public()
            self.assertTrue(state['active'])
            remaining = datetime.fromisoformat(state['expires_at'].replace('Z', '+00:00')) - datetime.fromisoformat(state['server_now'].replace('Z', '+00:00'))
            self.assertAlmostEqual(remaining.total_seconds(), minutes * 60, delta=5)
            self.assertEqual(self.guest.get('/api/search?q=DL01AB1234').json()['parking_status']['active'], True)
            self.assertIn('Owner expects to return in', self.guest.get('/search?q=DL01AB1234').text)
        with self.case.sessions() as db:
            self.assertEqual(db.query(VehicleParkingStatus).count(), 1)
        self.assertEqual(self.set_status(0).status_code, 303)
        self.assertFalse(self.public()['active'])

    def test_expiry_is_enforced_without_a_worker_or_browser(self):
        self.set_status(5)
        with self.case.sessions() as db:
            row = db.get(VehicleParkingStatus, self.vehicle_id)
            row.expires_at = datetime.utcnow() - timedelta(seconds=1)
            db.commit()
            self.assertFalse(parking_state(db.get(Vehicle, self.vehicle_id))['active'])
        self.assertFalse(self.public()['active'])
        self.assertIsNone(self.public()['expires_at'])
        self.assertFalse(self.guest.get('/api/search?q=DL01AB1234').json()['parking_status']['active'])

    def test_only_owner_with_csrf_can_change_it(self):
        self.assertEqual(self.set_status(5, client=self.guest).status_code, 303)
        self.assertEqual(self.set_status(5, csrf='bad').status_code, 403)
        other = TestClient(app)
        self.addCleanup(other.close)
        with self.case.sessions() as db:
            other.cookies.set('sampark_token', create_session_token(db.get(User, self.case.other_id)))
        token = self.case.csrf('/dashboard', client=other)
        self.assertEqual(self.set_status(5, client=other, csrf=token).status_code, 404)
        self.assertFalse(self.public()['active'])

    def test_invalid_durations_and_cross_site_requests_are_rejected(self):
        for minutes in (-5, 1501, 999999):
            self.assertEqual(self.set_status(minutes).status_code, 400)
        response = self.owner.post(self.path, data={'minutes':5,'csrf':self.csrf}, headers={'Origin':'https://unrelated.example'})
        self.assertEqual(response.status_code, 403)
        self.assertFalse(self.public()['active'])

    def test_custom_whole_minutes_and_form_bounds(self):
        page = self.owner.get('/dashboard').text
        self.assertIn('Custom time in minutes', page)
        self.assertIn('data-parking-custom-toggle aria-expanded="false"', page)
        self.assertIn('class="parking-custom-time" hidden', page)
        self.assertIn('min="1" max="1500" step="1" required', page)
        self.assertNotIn('Setting a time replaces your current countdown.', page)
        self.assertNotIn('aria-describedby="parking-limit-', page)
        for minutes in (1, 7, 45, 120, 1440, 1500):
            self.assertEqual(self.set_status(minutes).status_code, 303)
            state = self.public()
            duration = datetime.fromisoformat(state['expires_at'].replace('Z', '+00:00')) - datetime.fromisoformat(state['server_now'].replace('Z', '+00:00'))
            self.assertAlmostEqual(duration.total_seconds(), minutes * 60, delta=5)
        for invalid in ('1.5', 'abc', ''):
            self.assertEqual(self.set_status(invalid).status_code, 422)

    def test_hidden_and_pending_vehicles_cannot_start_a_timer(self):
        with self.case.sessions() as db:
            vehicle = db.get(Vehicle, self.vehicle_id)
            vehicle.is_active = False
            db.commit()
        self.assertEqual(self.set_status(5).status_code, 409)
        with self.case.sessions() as db:
            vehicle = db.get(Vehicle, self.vehicle_id)
            vehicle.is_active = True
            vehicle.verification = VehicleVerification(status='pending', rc=b'proof')
            db.commit()
        self.assertEqual(self.set_status(5).status_code, 409)
        self.assertFalse(self.public()['active'])

    def test_hiding_clears_timer_and_does_not_restore_it_when_shown(self):
        self.set_status(5)
        self.owner.post(f'/dashboard/vehicle/toggle/{self.vehicle_id}', follow_redirects=False)
        self.assertFalse(self.public()['active'])
        self.owner.post(f'/dashboard/vehicle/toggle/{self.vehicle_id}', follow_redirects=False)
        self.assertFalse(self.public()['active'])

    def test_qr_redirect_uses_the_same_public_status_and_does_not_expose_contact(self):
        self.set_status(10)
        page = self.guest.get('/v/DL01AB1234')
        self.assertEqual(page.status_code, 200)
        self.assertIn('data-parking-plate="DL01AB1234"', page.text)
        state = self.public()
        self.assertEqual(set(state), {'active', 'expires_at', 'server_now'})
        self.assertNotIn('9876543210', page.text)

    def test_vehicle_deletion_removes_timer_rows(self):
        self.set_status(5)
        with self.case.sessions() as db:
            db.delete(db.get(Vehicle, self.vehicle_id)); db.commit()
            self.assertEqual(db.query(VehicleParkingStatus).count(), 0)
        self.assertFalse(self.public()['active'])
        self.assertFalse(self.guest.get('/api/parking-status/KA01AB1234').json()['active'])

    def test_account_export_and_deletion_include_the_parking_status(self):
        self.set_status(5)
        exported = self.owner.post('/account/export', data={'csrf':self.csrf}).json()
        self.assertTrue(exported['vehicles'][0]['parking_status']['active'])
        response = self.owner.post('/account/delete', data={'csrf':self.csrf,'current_password':'OriginalPass123!','confirmation':'DELETE'}, follow_redirects=False)
        self.assertEqual(response.status_code, 303)
        with self.case.sessions() as db:
            self.assertEqual(db.query(VehicleParkingStatus).count(), 0)
