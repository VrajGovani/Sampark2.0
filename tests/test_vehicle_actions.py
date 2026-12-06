import unittest
from unittest.mock import Mock, patch
from urllib.parse import unquote_plus

import qrcode

import test_account as account_fixtures
from app.models import ChatMessage, SearchLog, UnreadChat, Vehicle, VehicleAlert, VehicleChat


class VehicleActionTests(unittest.TestCase):
    def setUp(self):
        self.case = account_fixtures.AccountTests()
        self.case.setUp()
        self.addCleanup(self.case.tearDown)
        self.case.seed_activity()
        self.client = self.case.client
        with self.case.sessions() as db:
            self.vehicle_id = db.query(Vehicle).filter(Vehicle.user_id == self.case.user_id).one().id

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
        self.assertIn('DL01AB1234', response.text)
        qr = qrcode.QRCode(version=1, error_correction=qrcode.constants.ERROR_CORRECT_M, box_size=10, border=2)
        original = qr.add_data
        qr.add_data = Mock(wraps=original)
        with patch('app.routes.dashboard.qrcode.QRCode', return_value=qr):
            response = self.client.get('/qr/DL01AB1234')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers['content-type'], 'image/png')
        self.assertTrue(response.content.startswith(b'\x89PNG'))
        qr.add_data.assert_called_once_with('http://testserver/search?q=DL01AB1234')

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
        response = self.client.post('/dashboard/vehicle/add', data={'vehicle_number':'GJ06FL3472','contact_phone':'9876543210','notes':'Initial note'}, follow_redirects=False)
        self.assertEqual(response.status_code, 303)
        with self.case.sessions() as db:
            vehicle_id = db.query(Vehicle).filter(Vehicle.vehicle_number=='GJ06FL3472').one().id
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
