"""Public lookup, one-time guest contact, and chat authentication boundaries."""
import html
import io
import re
import unittest
from datetime import timedelta
from urllib.parse import urlsplit, parse_qs
from unittest.mock import patch

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.database import Base, get_db
from app.main import app
from app.models import AlertPhoto, User, Vehicle, VehicleAlert, GuestAlertClaim, VehicleShare
from PIL import Image
from app.auth import create_access_token, create_session_token


class GuestContactTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine('sqlite://', connect_args={'check_same_thread': False}, poolclass=StaticPool)
        Base.metadata.create_all(self.engine)
        self.sessions = sessionmaker(bind=self.engine)
        def database():
            with self.sessions() as db:
                yield db
        app.dependency_overrides[get_db] = database
        self.client = TestClient(app)
        with self.sessions() as db:
            owner = User(name='Owner', phone='9876543210', email='private@example.com', hashed_password='unused')
            db.add(owner)
            db.flush()
            db.add(Vehicle(user_id=owner.id, vehicle_number='MH12AB1234', contact_phone=owner.phone, notes='Parking level 2'))
            db.commit()
        self.email = patch('app.routes.search.dispatch_owner_email', return_value='submitted')
        self.push = patch('app.routes.search.queue_notification')
        self.whatsapp = patch('app.routes.search.send_vehicle_alert_whatsapp')
        self.email.start()
        self.push.start()
        self.whatsapp.start()

    def tearDown(self):
        self.email.stop()
        self.push.stop()
        self.whatsapp.stop()
        self.client.close()
        app.dependency_overrides.clear()
        self.engine.dispose()

    def token(self):
        page = self.client.get('/search?q=MH12AB1234')
        self.assertEqual(page.status_code, 200)
        self.assertIn('Parking level 2', page.text)
        self.assertNotIn('9876543210', page.text)
        self.assertNotIn('private@example.com', page.text)
        self.assertIn('Sign in to chat with owner', page.text)
        return html.unescape(re.search(r'name="csrf" value="([^"]+)"', page.text).group(1))

    def send(self, files=None, **values):
        data = {'vehicle_number': 'MH12AB1234', 'reason': 'General message', 'message': 'Please move your car.', 'csrf': self.token()}
        data.update(values)
        return self.client.post('/api/alert/send', data=data, files=files)

    def photo(self):
        output = io.BytesIO()
        image = Image.new('RGB', (1800, 900), 'blue')
        exif = Image.Exif()
        exif[315] = 'Private image metadata'
        image.save(output, format='JPEG', exif=exif)
        return output.getvalue()

    def test_photo_is_private_resized_and_metadata_removed(self):
        sent = self.send(files={'photo': ('parking.jpg', self.photo(), 'image/jpeg')}).json()
        self.assertTrue(sent['success'])
        path = f"/alerts/{sent['alert_id']}/photo"
        token = parse_qs(urlsplit(sent['tracking_url']).query)['token'][0]
        self.assertEqual(self.client.get(path).status_code, 404)
        self.assertEqual(self.client.get(path, params={'token': 'bad'}).status_code, 404)
        response = self.client.get(path, params={'token': token})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers['content-type'], 'image/jpeg')
        self.assertEqual(response.headers['cache-control'], 'no-store')
        image = Image.open(io.BytesIO(response.content))
        self.assertLessEqual(max(image.size), 1400)
        self.assertFalse(image.getexif())
        self.assertIn('Your attached photo', self.client.get(sent['tracking_url']).text)
        with self.sessions() as db:
            self.client.cookies.set('sampark_token', create_session_token(db.query(User).first()))
        self.assertEqual(self.client.get(path).status_code, 200)
        self.assertIn('Open photo', self.client.get('/alerts').text)
        self.assertIn('Photo attached', self.client.get('/alerts').text)
        live = self.client.get('/api/alerts/live').json()
        self.assertEqual(live['alerts'][0]['photo_url'], path)
        photo_token = create_access_token({'purpose': 'alert_photo', 'alert_id': sent['alert_id']})
        stranger = TestClient(app)
        self.assertEqual(stranger.get(path, params={'token': photo_token}).status_code, 200)
        self.assertEqual(stranger.get('/track-alert', params={'token': photo_token}).status_code, 404)
        self.assertEqual(stranger.get(path, params={'token': photo_token + 'invalid'}).status_code, 404)
        stranger.close()
        with self.sessions() as db:
            member = User(name='Member', phone='9345678901', hashed_password='unused')
            db.add(member)
            db.commit()
            member_id = member.id
            member_session = create_session_token(member)
        self.client.cookies.set('sampark_token', member_session)
        self.assertEqual(self.client.get(path).status_code, 404)
        with self.sessions() as db:
            # Accepted shared access grants the same photo permissions as alerts.
            db.add(VehicleShare(vehicle_id=1, user_id=member_id, accepted=True))
            db.commit()
        self.assertEqual(self.client.get(path).status_code, 200)
        # Deleting the vehicle removes its alert and photo together.
        with self.sessions() as db:
            db.delete(db.query(Vehicle).first())
            db.commit()
            self.assertEqual(db.query(AlertPhoto).count(), 0)

    def test_rejected_photo_does_not_consume_guest_submission(self):
        bad = self.send(files={'photo': ('fake.jpg', b'<svg onload="alert(1)">', 'image/jpeg')})
        self.assertEqual(bad.status_code, 400)
        oversized = self.send(files={'photo': ('large.jpg', b'x' * (3 * 1024 * 1024 + 1), 'image/jpeg')})
        self.assertEqual(oversized.status_code, 413)
        self.assertEqual(self.send(files={'photo': ('ok.jpg', self.photo(), 'image/jpeg')}).status_code, 200)

    def test_signed_in_sender_can_attach_and_reopen_photo(self):
        with self.sessions() as db:
            sender = User(name='Sender', phone='9456789012', hashed_password='unused')
            db.add(sender)
            db.commit()
            self.client.cookies.set('sampark_token', create_session_token(sender))
        page = self.client.get('/search?q=MH12AB1234')
        csrf = html.unescape(re.search(r'name="csrf" value="([^"]+)"', page.text).group(1))
        data = {'vehicle_number': 'MH12AB1234', 'reason': 'Parking issue', 'csrf': csrf}
        response = self.client.post('/api/alert/send', data=data, files={'photo': ('parking.jpg', self.photo(), 'image/jpeg')})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(self.client.get(f"/alerts/{response.json()['alert_id']}/photo").status_code, 200)

    def test_public_lookup_and_chat_still_protected(self):
        self.token()
        result = self.client.get('/api/search?q=MH12AB1234').json()
        self.assertTrue(result['found'])
        self.assertNotIn('9876543210', str(result))
        response = self.client.get('/messages/1/1', follow_redirects=False)
        self.assertEqual(response.status_code, 303)
        self.assertIn('/login?', response.headers['location'])

    def test_lookup_rejects_malformed_matching_plate(self):
        for value in ['MH12AB1234<script>', 'MH12AB1234' + '0' * 25, 'A1', 'MH12AB0000']:
            response = self.client.get('/api/search', params={'q': value})
            self.assertEqual(response.status_code, 400)
            page = self.client.get('/search', params={'q': value})
            self.assertNotIn('id="btnOpenAlertModal"', page.text)
            self.assertEqual(self.send(vehicle_number=value).status_code, 400)
        self.assertTrue(self.client.get('/api/search', params={'q': 'mh 12 ab 1234'}).json()['found'])

    def test_guest_can_send_photo_without_optional_message(self):
        response = self.send(message='', files={'photo': ('parking.jpg', self.photo(), 'image/jpeg')})
        self.assertEqual(response.status_code, 200, response.text)

    def test_one_guest_submission_persists_across_reload(self):
        response = self.send(phone='9123456780')
        self.assertEqual(response.status_code, 200, response.text)
        self.assertTrue(response.json()['guest'])
        self.assertNotIn('clean_wa_phone', response.json())
        self.assertEqual(self.send().status_code, 429)
        with self.sessions() as db:
            self.assertEqual(db.query(VehicleAlert).count(), 1)
            alert = db.query(VehicleAlert).one()
            self.assertIsNone(alert.sender_id)
            self.assertEqual(alert.sender_phone, '9123456780')
            self.assertEqual(db.query(GuestAlertClaim).count(), 1)

    def test_invalid_guest_requests_do_not_consume_submission(self):
        self.assertEqual(self.send(phone='abc').status_code, 400)
        self.assertEqual(self.send(message='').status_code, 400)
        self.assertEqual(self.send(csrf='invalid').status_code, 403)
        self.assertEqual(self.send().status_code, 200)
        with self.sessions() as db:
            self.assertIsNone(db.query(VehicleAlert).one().sender_phone)

    def test_hidden_vehicle_is_not_public(self):
        with self.sessions() as db:
            db.query(Vehicle).update({'is_active': False})
            db.commit()
        self.assertFalse(self.client.get('/api/search?q=MH12AB1234').json()['found'])
        self.assertNotIn('Parking level 2', self.client.get('/search?q=MH12AB1234').text)

    def test_guest_can_track_quick_replies_without_login(self):
        sent = self.send(phone='9123456780').json()
        link = sent['tracking_url']
        token = parse_qs(urlsplit(link).query)['token'][0]
        endpoint = '/api/guest-alert/status?token=' + token
        initial = self.client.get(endpoint).json()
        self.assertFalse(initial['is_resolved'])
        self.assertEqual(initial['owner_response'], '')
        self.assertEqual(initial['status'], 'sent')
        self.assertEqual([step['key'] for step in initial['timeline']], ['sent', 'seen', 'responded', 'resolved'])
        page = self.client.get(link)
        self.assertEqual(page.status_code, 200)
        self.assertEqual(page.headers['cache-control'], 'no-store')
        self.assertEqual(page.headers['referrer-policy'], 'no-referrer')
        self.assertNotIn('9123456780', page.text)
        self.assertNotIn('9876543210', page.text)
        owner = TestClient(app)
        with self.sessions() as db:
            owner.cookies.set('sampark_token', create_session_token(db.query(User).first()))
        history = owner.get('/alerts')
        self.assertIn('Coming in 2 minutes', history.text)
        csrf = html.unescape(re.search(r'name="csrf" value="([^"]+)"', history.text).group(1))
        for key, expected, resolved in [('coming', 'Coming in 2 minutes.', False), ('moved', 'Vehicle moved. Thank you for letting me know.', True)]:
            response = owner.post(f"/alerts/{sent['alert_id']}/reply", data={'csrf': csrf, 'quick_reply': key}, follow_redirects=False)
            self.assertEqual(response.status_code, 303)
            tracked = self.client.get(endpoint).json()
            self.assertEqual(tracked['is_resolved'], resolved)
            self.assertEqual(tracked['owner_response'], expected)
            self.assertEqual(tracked['status'], 'resolved' if resolved else 'responded')
        # Tracking works in a fresh browser using only the private link.
        fresh = TestClient(app)
        self.assertEqual(fresh.get(link).status_code, 200)
        fresh.close()
        owner.close()

    def test_tracking_rejects_expired_forged_and_wrong_purpose_tokens(self):
        sent = self.send().json()
        tokens = ['invalid', create_access_token({'purpose': 'guest_alert_tracking', 'alert_id': sent['alert_id']}, timedelta(seconds=-1)),
                  create_access_token({'purpose': 'account_form', 'alert_id': sent['alert_id']}),
                  create_access_token({'purpose': 'guest_alert_tracking', 'alert_id': 999999})]
        for token in tokens:
            self.assertEqual(self.client.get('/track-alert', params={'token': token}).status_code, 404)
            self.assertEqual(self.client.get('/api/guest-alert/status', params={'token': token}).status_code, 404)
        self.assertEqual(self.client.get(f"/api/alert/status/{sent['alert_id']}").json(), {'found': False})

    def test_quick_replies_require_owner_permission_and_csrf(self):
        sent = self.send().json()
        path = f"/alerts/{sent['alert_id']}/reply"
        self.assertEqual(self.client.post(path, data={'csrf': 'bad', 'quick_reply': 'moved'}, follow_redirects=False).status_code, 303)
        with self.sessions() as db:
            other = User(name='Unrelated', phone='9234567890', hashed_password='unused')
            db.add(other)
            db.commit()
            self.client.cookies.set('sampark_token', create_session_token(other))
        page = self.client.get('/account')
        csrf = html.unescape(re.search(r'name="csrf" value="([^"]+)"', page.text).group(1))
        self.assertEqual(self.client.post(path, data={'csrf': csrf, 'quick_reply': 'moved'}).status_code, 404)
        with self.sessions() as db:
            self.assertFalse(db.query(VehicleAlert).one().is_resolved)
