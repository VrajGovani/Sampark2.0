import unittest
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, unquote_plus, urlsplit

import qrcode
from fastapi.testclient import TestClient

import test_account as account_fixtures
from app.auth import create_session_token
from app.main import app
from app.models import ChatMessage, SearchLog, UnreadChat, User, Vehicle, VehicleAlert, VehicleChat


class VehicleActionTests(unittest.TestCase):
    def test_vehicle_contacts_and_notes_are_validated_before_saving(self):
        with self.case.sessions() as db:
            before = db.get(Vehicle, self.vehicle_id).contact_phone
            count = db.query(Vehicle).count()
        for phone, note in [('123', ''), ('abc9876543210', ''), ('9876543210', 'x' * 201)]:
            self.client.post('/dashboard/vehicle/add', data={'vehicle_number':'GJ06FL3472','contact_phone':phone,'notes':note})
            self.client.post(f'/dashboard/vehicle/edit/{self.vehicle_id}', data={'contact_phone':phone,'notes':note})
        with self.case.sessions() as db:
            self.assertEqual(db.query(Vehicle).count(), count)
            self.assertEqual(db.get(Vehicle, self.vehicle_id).contact_phone, before)
        self.client.post(f'/dashboard/vehicle/edit/{self.vehicle_id}', data={'contact_phone':'+91 90000 00000','notes':'Valid'})
        with self.case.sessions() as db:
            self.assertEqual(db.get(Vehicle, self.vehicle_id).contact_phone, '9000000000')

    def setUp(self):
        self.case = account_fixtures.AccountTests()
        self.case.setUp()
        self.addCleanup(self.case.tearDown)
        self.case.seed_activity()
        self.client = self.case.client
        with self.case.sessions() as db:
            self.vehicle_id = db.query(Vehicle).filter(Vehicle.user_id == self.case.user_id).one().id

    def test_emailed_invitation_prefills_signup_and_requires_acceptance(self):
        signup = TestClient(app)
        self.addCleanup(signup.close)
        token = self.case.csrf('/vehicle-sharing')
        with patch('app.routes.dashboard.send_account_link_email', return_value=True) as mail:
            response = self.client.post(f'/vehicle-sharing/{self.vehicle_id}/invite',
                                        data={'email': 'guest@example.com', 'csrf': token}, follow_redirects=False)
        self.assertEqual(response.status_code, 303)
        recipient, link, purpose, _ = mail.call_args.args
        self.assertEqual((recipient, purpose), ('guest@example.com', 'vehicle_invite'))
        invite = parse_qs(urlsplit(link).query)['invite'][0]
        form = signup.get(link)
        self.assertIn('value="guest@example.com"', form.text)
        self.assertIn('name="phone"', form.text)
        signup_data = {'name': 'Guest', 'phone': '9000000009', 'password': 'GuestPass123!',
                       'confirm_password': 'GuestPass123!', 'email': 'changed@example.com', 'invite': invite}
        response = signup.post('/register', data=signup_data, follow_redirects=False)
        self.assertEqual(response.status_code, 303)
        self.assertEqual(self.case.sent[-1][0], 'guest@example.com')
        verified = signup.get(self.case.sent[-1][1])
        self.assertIn('View invitation', verified.text)
        self.assertNotIn('Lights on', signup.get('/alerts').text)
        token = self.case.csrf('/vehicle-sharing', client=signup)
        signup.post(f'/vehicle-sharing/{self.vehicle_id}/accept', data={'csrf': token}, follow_redirects=False)
        self.assertIn('Lights on', signup.get('/alerts').text)

    def test_shared_vehicle_access_requires_acceptance_and_ends_on_removal(self):
        member = TestClient(app)
        self.addCleanup(member.close)
        with self.case.sessions() as db:
            member.cookies.set('sampark_token', create_session_token(db.get(User, self.case.other_id)))
            alert = VehicleAlert(vehicle_id=self.vehicle_id, reason='Shared driveway alert')
            db.add(alert)
            db.commit()
            alert_id = alert.id

        path = f'/vehicle-sharing/{self.vehicle_id}'
        owner_token = self.case.csrf('/vehicle-sharing')
        response = self.client.post(path + '/invite', data={'csrf': owner_token, 'email': 'other@example.com'}, follow_redirects=False)
        self.assertEqual(response.status_code, 303)
        self.assertIn('Accept invitation', member.get('/vehicle-sharing').text)
        self.assertNotIn('Shared driveway alert', member.get('/alerts').text)
        token = self.case.csrf('/vehicle-sharing', client=member)
        self.assertEqual(member.post(path + '/accept', data={'csrf': token}, follow_redirects=False).status_code, 303)
        self.assertIn('Shared driveway alert', member.get('/alerts').text)
        self.assertIn(alert_id, [alert['id'] for alert in member.get('/api/alerts/live').json()['alerts']])
        token = self.case.csrf('/alerts', client=member)
        response = member.post(f'/alerts/{alert_id}/reply', data={'csrf': token, 'reply': 'Moving the car now'}, follow_redirects=False)
        self.assertEqual(response.status_code, 303)
        self.assertIn('Moving the car now', self.client.get('/alerts').text)

        self.client.post(path + f'/remove/{self.case.other_id}', data={'csrf': owner_token}, follow_redirects=False)
        self.assertNotIn('Shared driveway alert', member.get('/alerts').text)
        token = self.case.csrf('/alerts', client=member)
        self.assertEqual(member.post(f'/alerts/{alert_id}/reply', data={'csrf': token, 'resolve': 'true'}).status_code, 404)

    def test_dashboard_renders_and_hide_show_persists(self):
        response = self.client.get('/dashboard')
        self.assertEqual(response.status_code, 200)
        self.assertIn('More vehicle options', response.text)
        response = self.client.post(f'/dashboard/vehicle/toggle/{self.vehicle_id}', follow_redirects=False)
        self.assertEqual(response.status_code, 303)
        self.assertIn('is hidden', unquote_plus(response.headers['location']))
        self.assertEqual(self.client.get(response.headers['location']).status_code, 200)
        self.assertIn('Make vehicle visible', self.client.get('/dashboard').text)
        self.assertIn('No matching vehicle', self.client.get('/search?q=DL01AB1234').text)
        with self.case.sessions() as db:
            self.assertFalse(db.get(Vehicle, self.vehicle_id).is_active)
        response = self.client.post(f'/dashboard/vehicle/toggle/{self.vehicle_id}', follow_redirects=False)
        self.assertIn('is visible', unquote_plus(response.headers['location']))
        with self.case.sessions() as db:
            self.assertTrue(db.get(Vehicle, self.vehicle_id).is_active)

    def test_sticker_and_download_render_and_qr_uses_public_url(self):
        response = self.client.get('/sticker/DL01AB1234')
        self.assertEqual(response.status_code, 200)
        self.assertIn('Print Sticker', response.text)
        self.assertIn('href="http://testserver/search?q=DL01AB1234"', response.text)
        self.assertIn('DL01AB1234', response.text)
        qr = qrcode.QRCode(version=1, error_correction=qrcode.constants.ERROR_CORRECT_M, box_size=10, border=4)
        original = qr.add_data
        qr.add_data = Mock(wraps=original)
        with patch('app.routes.dashboard.qrcode.QRCode', return_value=qr) as make_qr:
            response = self.client.get('/qr/DL01AB1234')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers['content-type'], 'image/png')
        self.assertTrue(response.content.startswith(b'\x89PNG'))
        qr.add_data.assert_called_once_with('http://testserver/search?q=DL01AB1234')
        self.assertEqual(make_qr.call_args.kwargs['border'], 4)

    def test_alert_history_and_status_are_scoped_to_sender_and_owner(self):
        with self.case.sessions() as db:
            sent = db.query(VehicleAlert).filter_by(sender_id=self.case.user_id).one()
            sent.owner_response = 'I will move the car now.'
            received = db.query(VehicleAlert).filter_by(vehicle_id=self.vehicle_id).one()
            received.is_resolved = True
            unrelated = VehicleAlert(vehicle_id=sent.vehicle_id, reason='Private third-party alert')
            db.add(unrelated)
            db.commit()
            sent_id, unrelated_id = sent.id, unrelated.id
            other_session = create_session_token(db.get(User, self.case.other_id))

        sent_page = self.client.get('/alerts?tab=sent')
        self.assertEqual(sent_page.headers['cache-control'], 'no-store')
        self.assertIn('data-status="responded"', sent_page.text)
        self.assertIn('I will move the car now.', sent_page.text)
        self.assertNotIn('Lights on', sent_page.text)
        self.assertNotIn('Private third-party alert', sent_page.text)
        received_page = self.client.get('/alerts')
        self.assertIn('Lights on', received_page.text)
        self.assertIn('Resolved', received_page.text)
        self.assertNotIn('I will move the car now.', received_page.text)
        self.assertEqual(self.client.get(f'/api/alert/status/{unrelated_id}').json(), {'found': False})
        self.assertTrue(self.client.get(f'/api/alert/status/{sent_id}').json()['found'])

        anonymous = TestClient(app)
        self.addCleanup(anonymous.close)
        self.assertEqual(anonymous.get('/alerts', follow_redirects=False).status_code, 303)
        self.assertEqual(anonymous.get(f'/api/alert/status/{sent_id}').json(), {'found': False})
        anonymous.cookies.set('sampark_token', other_session)
        self.assertTrue(anonymous.get(f'/api/alert/status/{sent_id}').json()['found'])

    def test_remove_vehicle_cleans_related_records_and_redirects(self):
        with self.case.sessions() as db:
            chat = VehicleChat(vehicle_id=self.vehicle_id, visitor_id=self.case.other_id)
            db.add(chat)
            db.flush()
            message = ChatMessage(chat_id=chat.id, sender_id=self.case.other_id, body='Test')
            db.add(message)
            db.flush()
            db.add(UnreadChat(recipient_id=self.case.user_id, chat_id=chat.id, latest_message_id=message.id))
            db.add(SearchLog(vehicle_id=self.vehicle_id, searched_by_id=self.case.other_id))
            db.commit()
            chat_id = chat.id
        response = self.client.post(f'/dashboard/vehicle/delete/{self.vehicle_id}', follow_redirects=False)
        self.assertEqual(response.status_code, 303)
        self.assertEqual(self.client.get(response.headers['location']).status_code, 200)
        with self.case.sessions() as db:
            self.assertIsNone(db.get(Vehicle, self.vehicle_id))
            self.assertIsNone(db.get(VehicleChat, chat_id))
            self.assertEqual(db.query(ChatMessage).filter(ChatMessage.chat_id == chat_id).count(), 0)
            self.assertEqual(db.query(UnreadChat).filter(UnreadChat.chat_id == chat_id).count(), 0)
            self.assertEqual(db.query(VehicleAlert).filter(VehicleAlert.vehicle_id == self.vehicle_id).count(), 0)
        missing = self.client.get('/sticker/DL01AB1234', follow_redirects=False)
        self.assertEqual(missing.status_code, 303)
        self.assertIn('no longer registered', unquote_plus(missing.headers['location']))

    def test_other_owners_vehicle_cannot_be_changed(self):
        with self.case.sessions() as db:
            other_id = db.query(Vehicle).filter(Vehicle.user_id == self.case.other_id).one().id
        self.client.post(f'/dashboard/vehicle/delete/{other_id}')
        self.client.post(f'/dashboard/vehicle/toggle/{other_id}')
        self.client.post(f'/dashboard/vehicle/edit/{other_id}', data={'contact_phone':'9000000000','notes':'not allowed'})
        with self.case.sessions() as db:
            self.assertTrue(db.get(Vehicle, other_id).is_active)
            self.assertEqual(db.get(Vehicle, other_id).contact_phone, '9123456780')

    def test_add_and_edit_vehicle_and_account_page(self):
        data = {'vehicle_number':'GJ06FL3472','contact_phone':'9876543210','notes':'Initial note','csrf':self.case.csrf('/dashboard')}
        self.assertIn('Upload the vehicle', self.client.post('/dashboard/vehicle/add', data=data).text)
        response = self.client.post('/dashboard/vehicle/add', data=data, files=account_fixtures.rc_upload(), follow_redirects=False)
        self.assertEqual(response.status_code, 303)
        dashboard = self.client.get(response.headers['location'])
        self.assertIn('Pending verification', dashboard.text)
        self.assertNotIn('href="/sticker/GJ06FL3472"', dashboard.text)
        with self.case.sessions() as db:
            vehicle_id = db.query(Vehicle).filter(Vehicle.vehicle_number=='GJ06FL3472').one().id
        self.client.post(f'/dashboard/vehicle/toggle/{vehicle_id}')
        self.assertFalse(self.client.get('/api/search?q=GJ06FL3472').json()['found'])
        self.assertEqual(self.client.get('/qr/GJ06FL3472').status_code, 404)
        self.assertEqual(self.client.get('/founder').status_code, 403)
        with patch.dict('os.environ', {'CONNECTRA_FOUNDER_EMAIL': 'owner@example.com'}):
            for path in ['/search', '/dashboard', '/account', '/messages', '/founder']:
                rendered = self.client.get(path)
                self.assertEqual(rendered.status_code, 200, path)
                self.assertEqual(rendered.text.count('class="app-nav-link app-founder-link"'), 1, path)
            founder_page = self.client.get('/founder')
            self.assertIn('GJ06FL3472', founder_page.text)
            self.assertEqual(self.client.get(f'/vehicle-verification/{vehicle_id}/document/rc').status_code, 200)
            with self.case.sessions() as db:
                revision = db.get(Vehicle, vehicle_id).verification.submitted_at.isoformat()
            decision = {'csrf': self.case.field(founder_page, 'csrf'), 'submitted_at': revision}
            self.assertEqual(self.client.post(f'/founder/{vehicle_id}/decision', data={**decision, 'decision':'rejected'}).status_code, 400)
            self.assertEqual(self.client.post(f'/founder/{vehicle_id}/decision', data={**decision, 'decision':'rejected', 'reason':'Unclear RC'}, follow_redirects=False).status_code, 303)
            self.assertIn('Unclear RC', self.client.get('/dashboard').text)
            self.client.post(f'/vehicle-verification/{vehicle_id}/resubmit', data={'csrf':self.case.csrf('/dashboard')}, files=account_fixtures.rc_upload())
            self.assertEqual(self.client.post(f'/founder/{vehicle_id}/decision', data={**decision, 'decision':'approved'}).status_code, 409)
            with self.case.sessions() as db:
                decision['submitted_at'] = db.get(Vehicle, vehicle_id).verification.submitted_at.isoformat()
            self.assertEqual(self.client.post(f'/founder/{vehicle_id}/decision', data={**decision, 'decision':'approved'}, follow_redirects=False).status_code, 303)
        self.assertTrue(self.client.get('/api/search?q=GJ06FL3472').json()['found'])
        self.assertIn('approved', [item['status'] for item in self.client.get('/api/alerts/live').json()['vehicle_decisions']])
        response = self.client.post(f'/dashboard/vehicle/edit/{vehicle_id}', data={'contact_phone':'9000000000','notes':'Updated note'}, follow_redirects=False)
        self.assertEqual(response.status_code, 303)
        with self.case.sessions() as db:
            vehicle = db.get(Vehicle, vehicle_id)
            self.assertEqual(vehicle.contact_phone, '9000000000')
            self.assertEqual(vehicle.notes, 'Updated note')
        self.assertEqual(self.client.get('/dashboard').status_code, 200)
        response = self.client.get('/account')
        self.assertEqual(response.status_code, 200)
        self.assertIn('Enable notifications', response.text)
