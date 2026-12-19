"""Alert milestones use isolated records; no email or push delivery is involved."""
import unittest
from datetime import datetime
from unittest.mock import patch

from fastapi.testclient import TestClient

import test_account as fixtures
from app.auth import create_access_token, create_session_token
from app.main import app
from app.models import AlertProgress, User, Vehicle, VehicleAlert, VehicleShare


class AlertTrackingTests(unittest.TestCase):
    def setUp(self):
        self.case = fixtures.AccountTests()
        self.case.setUp()
        self.addCleanup(self.case.tearDown)
        self.case.seed_activity()
        self.owner = self.case.client
        self.sender = TestClient(app)
        self.addCleanup(self.sender.close)
        with self.case.sessions() as db:
            self.alert_id = db.query(VehicleAlert).filter_by(sender_id=self.case.other_id).one().id
            self.vehicle_id = db.get(VehicleAlert, self.alert_id).vehicle_id
            self.sender.cookies.set('sampark_token', create_session_token(db.get(User, self.case.other_id)))

    def state(self, client=None):
        response = (client or self.sender).get(f'/api/alert/status/{self.alert_id}')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers['cache-control'], 'no-store')
        return response.json()

    def times(self, state):
        return {step['key']: step['at'] for step in state['timeline']}

    def seen(self, client=None):
        return (client or self.owner).post(f'/api/alert/{self.alert_id}/seen', json={})

    def test_sent_seen_responded_resolved_and_first_timestamps(self):
        initial = self.state()
        self.assertEqual(initial['status'], 'sent')
        self.assertIsNotNone(self.times(initial)['sent'])
        self.assertTrue(all(self.times(initial)[key] is None for key in ('seen', 'responded', 'resolved')))
        first = self.seen().json()
        self.assertEqual(first['status'], 'seen')
        self.assertEqual(self.times(first)['seen'], self.times(self.seen().json())['seen'])
        for reply in ('On my way.', 'Moving it now.'):
            response = self.owner.post('/api/alert/respond', data={'alert_id': self.alert_id, 'response_text': reply})
            self.assertEqual(response.status_code, 200)
            current = self.state()
            self.assertEqual(current['status'], 'responded')
            if reply == 'On my way.':
                first_reply = self.times(current)['responded']
            else:
                self.assertEqual(self.times(current)['responded'], first_reply)
        self.owner.post('/api/alert/resolve', data={'alert_id': self.alert_id})
        final = self.state()
        self.assertEqual(final['status'], 'resolved')
        self.assertTrue(all(step['complete'] for step in final['timeline']))
        self.assertTrue(all(value and value.endswith('Z') for value in self.times(final).values()))
        self.assertEqual(self.times(final)['seen'], self.times(first)['seen'])
        self.owner.post('/api/alert/resolve', data={'alert_id': self.alert_id})
        self.assertEqual(self.times(final), self.times(self.state()))

    def test_rendering_and_background_polling_never_mark_seen(self):
        for path in ('/dashboard', '/alerts', '/alerts?tab=sent', '/api/alerts/live',
                     f'/api/alert/status/{self.alert_id}', f'/api/alerts/status?ids={self.alert_id}'):
            self.assertEqual(self.owner.get(path).status_code, 200, path)
        with self.case.sessions() as db:
            self.assertEqual(db.query(AlertProgress).count(), 0)
        self.assertEqual(self.state()['status'], 'sent')

    def test_receipts_require_recipient_access_json_and_same_origin(self):
        anonymous = TestClient(app)
        self.addCleanup(anonymous.close)
        self.assertEqual(self.seen(anonymous).status_code, 401)
        self.assertEqual(self.seen(self.sender).status_code, 404)
        self.assertEqual(self.owner.post(f'/api/alert/{self.alert_id}/seen', data={}).status_code, 415)
        self.assertEqual(self.owner.post(f'/api/alert/{self.alert_id}/seen', json={}, headers={'Origin': 'https://unrelated.example'}).status_code, 403)
        with self.case.sessions() as db:
            self.assertEqual(db.query(AlertProgress).count(), 0)
        self.assertEqual(self.seen().status_code, 200)

    def test_shared_access_requires_acceptance_and_cannot_mark_own_sent_alert(self):
        member = TestClient(app)
        self.addCleanup(member.close)
        with self.case.sessions() as db:
            user = User(name='Shared member', phone='9000000011', hashed_password='unused')
            db.add(user); db.flush()
            member_id = user.id
            member.cookies.set('sampark_token', create_session_token(user))
            db.add(VehicleShare(vehicle_id=self.vehicle_id, user_id=member_id, accepted=False))
            db.add(VehicleShare(vehicle_id=self.vehicle_id, user_id=self.case.other_id, accepted=True))
            db.commit()
        self.assertEqual(self.seen(member).status_code, 404)
        self.assertEqual(self.seen(self.sender).status_code, 404)
        with self.case.sessions() as db:
            db.get(VehicleShare, (self.vehicle_id, member_id)).accepted = True
            db.commit()
        self.assertEqual(self.seen(member).status_code, 200)
        seen_at = self.times(self.state())['seen']
        self.seen()
        self.assertEqual(self.times(self.state())['seen'], seen_at)
        with self.case.sessions() as db:
            db.delete(db.get(VehicleShare, (self.vehicle_id, member_id))); db.commit()
        self.assertEqual(self.seen(member).status_code, 404)

    def test_resolve_without_reply_skips_the_response_step(self):
        self.owner.post(f'/dashboard/alert/resolve/{self.alert_id}', follow_redirects=False)
        state = self.state()
        self.assertEqual(state['status'], 'resolved')
        self.assertTrue(state['timeline'][2]['skipped'])
        self.assertFalse(state['timeline'][2]['complete'])
        self.assertIsNone(self.times(state)['responded'])
        self.assertIsNotNone(self.times(state)['seen'])
        self.assertIsNotNone(self.times(state)['resolved'])

    def test_history_quick_reply_and_resolve_record_every_milestone(self):
        self.assertEqual(self.owner.get('/alerts').headers['referrer-policy'], 'strict-origin')
        csrf = self.case.csrf('/alerts')
        for key in ('coming', 'moved'):
            response = self.owner.post(f'/alerts/{self.alert_id}/reply', data={'csrf': csrf, 'quick_reply': key}, follow_redirects=False)
            self.assertEqual(response.status_code, 303)
        state = self.state()
        self.assertEqual(state['status'], 'resolved')
        self.assertTrue(all(self.times(state).values()))

    def test_native_form_origin_is_preserved_without_accepting_opaque_origins(self):
        page = self.owner.get('/alerts')
        csrf = self.case.field(page, 'csrf')
        path = f'/alerts/{self.alert_id}/reply'
        data = {'csrf': csrf, 'quick_reply': 'coming'}
        self.assertEqual(page.headers['referrer-policy'], 'strict-origin')
        self.assertEqual(self.owner.post(path, data=data, headers={'Origin': 'null'}).status_code, 403)
        self.assertEqual(self.owner.post(path, data=data, headers={'Origin': 'http://testserver'}, follow_redirects=False).status_code, 303)

    def test_batch_status_is_private_and_bounded(self):
        with self.case.sessions() as db:
            outsider = User(name='Outsider', phone='9000000012', hashed_password='unused')
            db.add(outsider); db.flush()
            vehicle = Vehicle(user_id=outsider.id, vehicle_number='KA01AB1234', contact_phone=outsider.phone)
            db.add(vehicle); db.flush()
            private = VehicleAlert(vehicle_id=vehicle.id, reason='Private alert')
            db.add(private); db.commit()
            private_id = private.id
        response = self.sender.get(f'/api/alerts/status?ids={self.alert_id},{private_id},2147483647')
        self.assertEqual([row['id'] for row in response.json()['alerts']], [self.alert_id])
        for ids in ('', 'abc', '0', '-1', '2147483648', ','.join(['1'] * 21)):
            self.assertEqual(self.owner.get('/api/alerts/status', params={'ids': ids}).status_code, 400)

    def test_legacy_alerts_keep_unknown_times_instead_of_backfilling(self):
        with self.case.sessions() as db:
            alert = db.get(VehicleAlert, self.alert_id)
            alert.owner_response = 'Old response'
            alert.is_resolved = True
            db.commit()
        state = self.state()
        self.assertEqual(state['status'], 'resolved')
        self.assertTrue(all(step['complete'] for step in state['timeline']))
        self.assertTrue(all(self.times(state)[key] is None for key in ('seen', 'responded', 'resolved')))
        self.assertIn('Time unavailable', self.sender.get('/alerts?tab=sent').text)

    def test_guest_tracking_shows_seen_but_cannot_create_receipts(self):
        with self.case.sessions() as db:
            db.get(VehicleAlert, self.alert_id).sender_id = None
            db.commit()
        guest = TestClient(app)
        self.addCleanup(guest.close)
        token = create_access_token({'purpose': 'guest_alert_tracking', 'alert_id': self.alert_id})
        endpoint = '/api/guest-alert/status?token=' + token
        self.assertEqual(guest.get(endpoint).json()['status'], 'sent')
        self.assertEqual(guest.post(f'/api/alert/{self.alert_id}/seen', json={}, params={'token': token}).status_code, 401)
        self.seen()
        self.assertEqual(guest.get(endpoint).json()['status'], 'seen')
        html = guest.get('/track-alert', params={'token': token}).text
        self.assertIn('Seen by a recipient', html)
        self.assertIn('data-step="responded"', html)

    def test_progress_is_exported_and_deleted_with_the_account(self):
        self.seen()
        csrf = self.case.csrf('/account')
        exported = self.owner.post('/account/export', data={'csrf': csrf}).json()
        self.assertIsNotNone(exported['alerts_received'][0]['timeline'][1]['at'])
        response = self.owner.post('/account/delete', data={'csrf': csrf, 'current_password': 'OriginalPass123!', 'confirmation': 'DELETE'}, follow_redirects=False)
        self.assertEqual(response.status_code, 303)
        with self.case.sessions() as db:
            self.assertEqual(db.query(AlertProgress).count(), 0)

    def test_first_seen_survives_later_recording_times(self):
        first = datetime(2026, 12, 19, 12, 0)
        with patch('app.alert_tracking.datetime') as clock:
            clock.utcnow.return_value = first
            self.seen()
            clock.utcnow.return_value = datetime(2026, 12, 20, 12, 0)
            self.seen()
        self.assertEqual(self.times(self.state())['seen'], '2026-12-19T12:00:00Z')
