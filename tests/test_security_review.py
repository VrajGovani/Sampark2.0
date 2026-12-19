"""Regression coverage for request boundaries; all integration data is temporary."""
import asyncio
import contextlib
import io
import os
import unittest
from unittest.mock import patch

from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

import test_account as account_fixtures
from app.auth import create_session_token, session_secret
from app.main import app, global_exception_handler
from app.models import GuestAlertClaim, User, Vehicle, VehicleAlert, VehicleVerification
from app.request_security import RequestSecurityMiddleware
from app.routes.auth import is_safe_redirect


class RequestBoundaryTests(unittest.TestCase):
    def setUp(self):
        isolated = FastAPI()
        isolated.add_middleware(RequestSecurityMiddleware)

        @isolated.post('/echo')
        async def echo(request: Request):
            return {'body': (await request.body()).decode()}

        self.client = TestClient(isolated)
        self.addCleanup(self.client.close)

    def test_only_local_return_urls_are_allowed(self):
        for value in ('/dashboard', '/search?q=GJ01AB1234&tab=sent', '/messages/1/2#latest'):
            self.assertTrue(is_safe_redirect(value), value)
        for value in (None, '', 'https://example.com', '//example.com', '/\\example.com',
                      '/%5cexample.com', '/%2fexample.com', '/%252fexample.com',
                      '/\t/example.com', '/%0d%0aLocation:https://example.com', '/' + 'x' * 2048):
            self.assertFalse(is_safe_redirect(value), repr(value))

    def test_cross_origin_actions_are_rejected(self):
        for origin in ('https://unrelated.example', 'http://testserver:8001', 'null', 'http://testserver@evil.example'):
            self.assertEqual(self.client.post('/echo', content='hello', headers={'Origin': origin}).status_code, 403)
        self.assertEqual(self.client.post('/echo', content='hello', headers={'Sec-Fetch-Site': 'cross-site'}).status_code, 403)

    def test_same_origin_actions_and_non_browser_clients_work(self):
        for headers in ({}, {'Origin': 'http://testserver'}, {'Origin': 'http://testserver:80'}):
            response = self.client.post('/echo', content='hello', headers=headers)
            self.assertEqual(response.json(), {'body': 'hello'})
            self.assertEqual(response.headers['x-content-type-options'], 'nosniff')
            self.assertEqual(response.headers['x-frame-options'], 'DENY')
            self.assertEqual(response.headers['cache-control'], 'no-store')

    def test_body_limit_checks_declared_and_actual_sizes(self):
        with patch('app.request_security.MAX_REQUEST_BYTES', 64):
            self.assertEqual(self.client.post('/echo', content='small', headers={'Content-Length': '1000'}).status_code, 413)
            self.assertEqual(self.client.post('/echo', content='x' * 65, headers={'Content-Length': '1'}).status_code, 413)
            self.assertEqual(self.client.post('/echo', content='x' * 64).status_code, 200)

    def test_hosted_sessions_require_a_private_configured_secret(self):
        for env in ({'VERCEL': '1'}, {'RENDER': 'true'}, {'SECRET_KEY': 'replace-with-a-long-random-secret'}, {'SECRET_KEY': 'short'}):
            with self.subTest(env=env), patch.dict(os.environ, env, clear=True), self.assertRaises(RuntimeError):
                session_secret()
        with patch.dict(os.environ, {}, clear=True):
            self.assertNotEqual(session_secret(), session_secret())

    def test_error_details_are_private_and_debug_html_is_escaped(self):
        request = Request({'type': 'http', 'method': 'GET', 'path': '/', 'headers': []})
        error = RuntimeError('<script>internal-detail</script>')
        with contextlib.redirect_stderr(io.StringIO()), patch.dict(os.environ, {'CONNECTRA_DEBUG': '0'}, clear=True):
            response = asyncio.run(global_exception_handler(request, error))
            self.assertEqual(response.status_code, 500)
            self.assertNotIn(b'internal-detail', response.body)
        with contextlib.redirect_stderr(io.StringIO()), patch.dict(os.environ, {'CONNECTRA_DEBUG': '1'}, clear=True):
            response = asyncio.run(global_exception_handler(request, error))
            self.assertIn(b'&lt;script&gt;', response.body)
            self.assertNotIn(b'<script>', response.body)

    def test_voice_instructions_reject_untrusted_xml(self):
        client = TestClient(app)
        self.addCleanup(client.close)
        response = client.get('/api/voice/twiml', params={'to': '</Number><Say>bad</Say>', 'caller_id': '+919000000000'})
        self.assertEqual(response.status_code, 400)


class SecurityFlowTests(unittest.TestCase):
    def setUp(self):
        self.case = account_fixtures.AccountTests()
        self.case.setUp()
        self.addCleanup(self.case.tearDown)
        self.client = self.case.client
        self.case.seed_activity()

    def test_cross_site_vehicle_removal_cannot_change_data(self):
        with self.case.sessions() as db:
            vehicle_id = db.query(Vehicle).filter_by(user_id=self.case.user_id).one().id
        response = self.client.post(f'/dashboard/vehicle/delete/{vehicle_id}', headers={'Origin': 'https://unrelated.example'})
        self.assertEqual(response.status_code, 403)
        with self.case.sessions() as db:
            self.assertIsNotNone(db.get(Vehicle, vehicle_id))

    def test_invalid_phone_characters_are_not_silently_saved(self):
        csrf = self.case.csrf('/account')
        response = self.client.post('/account/profile', data={
            'csrf': csrf, 'name': 'Changed Name', 'phone': 'abc9876543210',
        })
        self.assertEqual(response.status_code, 400)
        with self.case.sessions() as db:
            self.assertEqual(db.get(User, self.case.user_id).name, 'Test Owner')
        response = self.client.post('/register', data={
            'name': 'New Owner', 'phone': 'abc9000000009', 'email': 'new@example.com',
            'password': 'ValidPassword123!', 'confirm_password': 'ValidPassword123!',
        })
        self.assertEqual(response.status_code, 400)
        self.assertEqual(self.case.sent, [])

    def test_health_reports_database_failure_without_internal_details(self):
        self.assertEqual(self.client.get('/health').status_code, 200)

        def failing_database():
            from unittest.mock import Mock
            database = Mock()
            database.execute.side_effect = RuntimeError('private connection details')
            yield database

        from app.database import get_db
        previous = app.dependency_overrides[get_db]
        app.dependency_overrides[get_db] = failing_database
        try:
            response = self.client.get('/health')
            self.assertEqual(response.status_code, 503)
            self.assertNotIn('private connection details', response.text)
        finally:
            app.dependency_overrides[get_db] = previous

    def test_repeated_login_attempts_are_limited(self):
        with patch('app.routes.auth.verify_password', return_value=False):
            for _ in range(10):
                response = self.client.post('/login', data={'phone': 'owner@example.com', 'password': 'WrongPassword'})
                self.assertEqual(response.status_code, 400)
            response = self.client.post('/login', data={'phone': 'owner@example.com', 'password': 'WrongPassword'})
        self.assertEqual(response.status_code, 429)
        self.assertEqual(response.headers['Retry-After'], '900')
        self.assertIn('Please wait 15 minutes', response.text)

    def test_https_login_cookie_and_unsafe_return_url(self):
        client = TestClient(app, base_url='https://testserver')
        self.addCleanup(client.close)
        response = client.post('/login', data={'phone': 'owner@example.com', 'password': 'OriginalPass123!',
                                              'next': '/\\unrelated.example'}, follow_redirects=False)
        self.assertEqual(response.status_code, 303)
        self.assertTrue(response.headers['location'].startswith('/dashboard'))
        self.assertIn('Secure', response.headers['set-cookie'])
        self.assertIn('HttpOnly', response.headers['set-cookie'])

    def test_provider_failures_do_not_lose_saved_guest_alert(self):
        client = TestClient(app)
        self.addCleanup(client.close)
        csrf = self.case.csrf('/search?q=DL01AB1234', client=client)
        with patch('app.routes.search.dispatch_owner_email', side_effect=RuntimeError('provider down')), \
             patch('app.routes.search.queue_notification', side_effect=RuntimeError('push down')), \
             patch('app.routes.search.send_vehicle_alert_whatsapp', side_effect=RuntimeError('network down')):
            response = client.post('/api/alert/send', data={'csrf': csrf, 'vehicle_number': 'DL01AB1234', 'reason': 'Parking issue'})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertTrue(response.json()['success'])
        self.assertEqual(response.json()['email_status'], 'failed')
        self.assertEqual(client.get(response.json()['tracking_url']).status_code, 200)
        with self.case.sessions() as db:
            self.assertIsNotNone(db.get(VehicleAlert, response.json()['alert_id']))
            self.assertEqual(db.query(GuestAlertClaim).count(), 1)

    def test_signed_in_alert_spam_is_limited(self):
        with patch('app.routes.search.dispatch_owner_email', return_value='submitted'), \
             patch('app.routes.search.send_vehicle_alert_whatsapp'), patch('app.routes.search.queue_notification'):
            for _ in range(5):
                response = self.client.post('/api/alert/send', data={'vehicle_number': 'MH12AB1234', 'reason': 'Parking issue'})
                self.assertEqual(response.status_code, 200, response.text)
            response = self.client.post('/api/alert/send', data={'vehicle_number': 'MH12AB1234', 'reason': 'Parking issue'})
        self.assertEqual(response.status_code, 429)

    def test_vehicle_proofs_and_founder_actions_reject_other_accounts(self):
        with self.case.sessions() as db:
            vehicle = db.query(Vehicle).filter_by(user_id=self.case.user_id).one()
            vehicle.is_active = False
            vehicle.verification = VehicleVerification(rc=b'private proof')
            vehicle_id = vehicle.id
            db.commit()
            other_token = create_session_token(db.get(User, self.case.other_id))
        other = TestClient(app)
        self.addCleanup(other.close)
        other.cookies.set('sampark_token', other_token)
        self.assertEqual(other.get(f'/vehicle-verification/{vehicle_id}/document/rc').status_code, 404)
        csrf = self.case.csrf('/account', client=other)
        response = other.post(f'/founder/{vehicle_id}/decision', data={'csrf': csrf, 'decision': 'approved', 'submitted_at': '2026-12-19'})
        self.assertEqual(response.status_code, 403)
        with self.case.sessions() as db:
            self.assertFalse(db.get(Vehicle, vehicle_id).is_active)
            self.assertEqual(db.get(VehicleVerification, vehicle_id).status, 'pending')
