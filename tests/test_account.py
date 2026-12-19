"""Account flows use an isolated database and mocked email delivery.

Run: python -m unittest discover -s tests -v
"""
import html
import io
import os
import re
import unittest
from datetime import datetime, timedelta
from urllib.parse import parse_qs, urlsplit
from unittest.mock import patch

from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.auth import credential_tag, create_access_token, create_session_token, hash_password, verify_password
from app.database import Base, get_db
from app.main import app
from app.models import AccountLink, ChatMessage, OTPVerification, RegistrationLink, SearchLog, UnreadChat, User, Vehicle, VehicleAlert, VehicleChat


def rc_upload():
    output = io.BytesIO()
    Image.new("RGB", (64, 64), "white").save(output, "PNG")
    return {"rc_document": ("rc.png", output.getvalue(), "image/png")}


class AccountTests(unittest.TestCase):
    def setUp(self):
        self.env = patch.dict(os.environ, {"APP_BASE_URL": "http://testserver", "BREVO_API_KEY": "test-key", "BREVO_FROM_EMAIL": "sender@example.com"})
        self.env.start()
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        @event.listens_for(self.engine, "connect")
        def foreign_keys(connection, _):
            connection.execute("PRAGMA foreign_keys=ON")
        Base.metadata.create_all(self.engine)
        self.sessions = sessionmaker(bind=self.engine)
        def database():
            with self.sessions() as db:
                yield db
        app.dependency_overrides[get_db] = database
        self.client = TestClient(app)
        self.sent = []
        def email(recipient, link, purpose, name=""):
            self.sent.append((recipient, link, purpose, name))
            return True
        self.mail = patch("app.routes.account.send_account_link_email", side_effect=email)
        self.registration_mail = patch("app.routes.auth.send_account_link_email", side_effect=email)
        self.mail.start()
        self.registration_mail.start()
        with self.sessions() as db:
            user = User(name="Test Owner", phone="9876543210", email="owner@example.com", hashed_password=hash_password("OriginalPass123!"))
            other = User(name="Other Owner", phone="9123456780", email="other@example.com", hashed_password=hash_password("OtherPass123!"))
            db.add_all([user, other])
            db.commit()
            self.user_id, self.other_id = user.id, other.id
            self.old_session = create_session_token(user)
        self.client.cookies.set("sampark_token", self.old_session)

    def tearDown(self):
        self.client.close()
        app.dependency_overrides.clear()
        self.mail.stop()
        self.registration_mail.stop()
        self.env.stop()
        self.engine.dispose()

    def field(self, response, name):
        match = re.search(r'name="' + name + r'" value="([^"]*)"', response.text)
        self.assertIsNotNone(match, (name, response.status_code, response.text[:200]))
        return html.unescape(match.group(1))

    def csrf(self, path="/account", client=None):
        return self.field((client or self.client).get(path), "csrf")

    def token(self):
        return parse_qs(urlsplit(self.sent[-1][1]).query)["token"][0]

    def reset_request(self, email="owner@example.com"):
        csrf = self.csrf("/forgot-password")
        return self.client.post("/forgot-password", data={"email": email, "csrf": csrf})

    def test_authentication_and_csrf_required(self):
        anonymous = TestClient(app)
        self.assertEqual(anonymous.get("/account", follow_redirects=False).status_code, 303)
        self.assertEqual(self.client.post("/account/profile", data={"name": "New", "phone": "9876543210", "current_password": "OriginalPass123!", "csrf": "wrong"}).status_code, 403)
        anonymous.close()
        self.client.cookies.set("sampark_token", create_access_token({"user_id": self.user_id}))
        self.assertEqual(self.client.get("/account", follow_redirects=False).status_code, 303)

    def test_password_reset_and_single_use(self):
        self.assertEqual(self.reset_request().status_code, 200)
        token = self.token()
        path = "/reset-password?token=" + token
        csrf = self.csrf(path)
        with self.sessions() as db:
            self.assertFalse(db.query(AccountLink).one().used, "Opening a link must not consume it")
            self.assertNotEqual(db.query(AccountLink).one().token_hash, token)
        data = {"token": token, "password": "NewPassword123!", "confirmation": "wrong", "csrf": csrf}
        self.assertEqual(self.client.post("/reset-password", data=data).status_code, 400)
        data["confirmation"] = "NewPassword123!"
        self.assertIn("back in control", self.client.post("/reset-password", data=data).text)
        self.assertEqual(self.client.get('/account', follow_redirects=False).status_code, 200)
        with self.sessions() as db:
            self.assertTrue(verify_password("NewPassword123!", db.get(User, self.user_id).hashed_password))
            self.assertTrue(db.query(AccountLink).one().used)
        old_device = TestClient(app)
        old_device.cookies.set("sampark_token", self.old_session)
        self.assertEqual(old_device.get("/account", follow_redirects=False).status_code, 303)
        old_device.close()
        self.assertEqual(self.client.post("/reset-password", data=data).status_code, 400)
        response = self.client.post("/login", data={"phone": "owner@example.com", "password": "NewPassword123!"}, follow_redirects=False)
        self.assertEqual(response.status_code, 303)

    def test_forgot_email_by_phone_sends_to_saved_address(self):
        self.client.cookies.clear()
        csrf = self.csrf('/forgot-email')
        response = self.client.post('/forgot-email', data={'identifier': '+91 98765 43210', 'csrf': csrf})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.sent[0][0], 'owner@example.com')
        self.assertEqual(self.sent[0][2], 'reset')
        self.assertNotIn('owner@example.com', response.text)
        self.assertEqual(self.client.get('/reset-password?token=' + self.token()).status_code, 200)

    def test_forgot_email_by_plate_uses_owner_account_email(self):
        self.seed_activity()
        with self.sessions() as db:
            vehicle = db.query(Vehicle).filter(Vehicle.vehicle_number == 'DL01AB1234').one()
            vehicle.contact_phone = '9000000099'
            vehicle.is_active = False
            db.commit()
        csrf = self.csrf('/forgot-email')
        response = self.client.post('/forgot-email', data={'identifier': 'dl-01 ab 1234', 'csrf': csrf})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.sent[0][0], 'owner@example.com')
        self.assertNotIn('owner@example.com', response.text)
        self.assertNotIn('9876543210', response.text)

    def test_forgot_email_unknown_and_missing_email_do_not_disclose_accounts(self):
        csrf = self.csrf('/forgot-email')
        with self.sessions() as db:
            db.get(User, self.user_id).email = None
            db.commit()
        for identifier in ('9000000099', 'GJ01AB9999', '9876543210'):
            response = self.client.post('/forgot-email', data={'identifier': identifier, 'csrf': csrf})
            self.assertEqual(response.status_code, 200)
            self.assertIn('If we found an account', response.text)
        self.assertEqual(self.sent, [])

    def test_forgot_email_validates_and_shares_email_cooldown(self):
        self.seed_activity()
        csrf = self.csrf('/forgot-email')
        self.assertEqual(self.client.post('/forgot-email', data={'identifier': 'invalid', 'csrf': csrf}).status_code, 400)
        self.assertEqual(self.client.post('/forgot-email', data={'identifier': '9876543210', 'csrf': 'wrong'}).status_code, 403)
        for identifier in ('9876543210', 'DL01AB1234', '+91 9876543210'):
            self.assertEqual(self.client.post('/forgot-email', data={'identifier': identifier, 'csrf': csrf}).status_code, 200)
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(self.reset_request().status_code, 200)
        self.assertEqual(len(self.sent), 1)

    def test_unknown_email_and_cooldown(self):
        known = self.reset_request()
        self.assertEqual(len(self.sent), 1)
        repeated = self.reset_request()
        unknown = self.reset_request("missing@example.com")
        self.assertEqual(len(self.sent), 1)
        notice = "If an account uses this email"
        for response in (known, repeated, unknown):
            self.assertEqual(response.status_code, 200)
            self.assertIn(notice, response.text)
            self.assertEqual(response.headers["cache-control"], "no-store")

    def test_expired_and_invalid_reset_links(self):
        self.reset_request()
        token = self.token()
        with self.sessions() as db:
            db.query(AccountLink).update({AccountLink.expires_at: datetime.utcnow() - timedelta(seconds=1)})
            db.commit()
        self.assertEqual(self.client.get("/reset-password?token=" + token).status_code, 400)
        self.assertEqual(self.client.get("/reset-password?token=invalid").status_code, 400)

    def test_profile_validation_and_duplicate_number(self):
        csrf = self.csrf()
        data = {"csrf": csrf, "name": "Updated Name", "phone": "9000000000", "current_password": "wrong"}
        self.assertEqual(self.client.post("/account/profile", data=data).status_code, 400)
        data["current_password"] = "OriginalPass123!"
        data["phone"] = "9123456780"
        response = self.client.post("/account/profile", data=data)
        self.assertEqual(response.status_code, 400)
        self.assertIn('value="Updated Name"', response.text)
        data["phone"] = "9000000000"
        self.assertEqual(self.client.post("/account/profile", data=data, follow_redirects=False).status_code, 303)
        with self.sessions() as db:
            user = db.get(User, self.user_id)
            self.assertEqual(user.name, "Updated Name")
            self.assertEqual(user.phone, "9000000000")
            self.assertFalse(user.is_phone_verified)

    def test_change_password_revokes_other_sessions(self):
        csrf = self.csrf()
        response = self.client.post("/account/password", data={"csrf": csrf, "current_password": "OriginalPass123!", "password": "ChangedPass123!", "confirmation": "ChangedPass123!"}, follow_redirects=False)
        self.assertEqual(response.status_code, 303)
        self.assertEqual(self.client.get("/account").status_code, 200)
        other = TestClient(app)
        other.cookies.set("sampark_token", self.old_session)
        self.assertEqual(other.get("/account", follow_redirects=False).status_code, 303)
        other.close()

    def test_email_change_requires_confirmation_and_revokes_sessions(self):
        csrf = self.csrf()
        response = self.client.post("/account/email", data={"csrf": csrf, "email": "new@example.com", "current_password": "OriginalPass123!"}, follow_redirects=False)
        self.assertEqual(response.status_code, 303)
        with self.sessions() as db:
            self.assertEqual(db.get(User, self.user_id).email, "owner@example.com")
        token = self.token()
        csrf = self.csrf("/account/confirm-email?token=" + token)
        response = self.client.post("/account/confirm-email", data={"csrf": csrf, "code": token})
        self.assertEqual(response.status_code, 200)
        self.assertIn("New email confirmed", response.text)
        with self.sessions() as db:
            self.assertEqual(db.get(User, self.user_id).email, "new@example.com")
        self.assertEqual(self.client.get("/account", follow_redirects=False).status_code, 200)
        self.assertEqual(self.client.get('/dashboard', follow_redirects=False).status_code, 200)
        stale = TestClient(app)
        stale.cookies.set('sampark_token', self.old_session)
        self.assertEqual(stale.get('/account', follow_redirects=False).status_code, 303)
        stale.close()
        self.assertEqual(self.client.post("/account/confirm-email", data={"csrf": csrf, "code": token}).status_code, 400)

    def test_recent_sign_in_avoids_repeated_account_password_prompts(self):
        response = self.client.get('/account')
        self.assertNotIn('id="security-password"', response.text)
        self.assertNotIn('id="email-password"', response.text)
        csrf = self.field(response, 'csrf')
        response = self.client.post('/account/password', data={'csrf': csrf, 'password': 'ChangedPass123!', 'confirmation': 'ChangedPass123!'}, follow_redirects=False)
        self.assertEqual(response.status_code, 303)
        self.assertEqual(self.client.get('/account', follow_redirects=False).status_code, 200)

    def test_old_session_reauthenticates_once_for_sensitive_changes(self):
        import time
        with self.sessions() as db:
            user = db.get(User, self.user_id)
            token = create_access_token({'user_id': user.id, 'credential_tag': credential_tag(user), 'auth_time': int(time.time()) - 901})
        self.client.cookies.set('sampark_token', token)
        response = self.client.get('/account')
        self.assertIn('id="security-password"', response.text)
        data = {'csrf': self.field(response, 'csrf'), 'password': 'ChangedPass123!', 'confirmation': 'ChangedPass123!'}
        self.assertEqual(self.client.post('/account/password', data=data).status_code, 400)
        data['current_password'] = 'OriginalPass123!'
        self.assertEqual(self.client.post('/account/password', data=data, follow_redirects=False).status_code, 303)
        self.assertNotIn('id="email-password"', self.client.get('/account').text)

    def test_name_edit_does_not_require_password_or_extend_old_auth(self):
        import time
        with self.sessions() as db:
            user = db.get(User, self.user_id)
            token = create_access_token({'user_id': user.id, 'credential_tag': credential_tag(user), 'auth_time': int(time.time()) - 901})
        self.client.cookies.set('sampark_token', token)
        csrf = self.csrf()
        response = self.client.post('/account/profile', data={'csrf': csrf, 'name': 'Updated', 'phone': '9876543210'}, follow_redirects=False)
        self.assertEqual(response.status_code, 303)
        self.assertNotIn('sampark_token', response.cookies)
        self.assertIn('id="security-password"', self.client.get('/account').text)

    def test_sign_out_everywhere(self):
        csrf = self.csrf()
        response = self.client.post("/account/sign-out-all", data={"csrf": csrf, "current_password": "OriginalPass123!"}, follow_redirects=False)
        self.assertEqual(response.status_code, 303)
        self.client.cookies.set("sampark_token", self.old_session)
        self.assertEqual(self.client.get("/account", follow_redirects=False).status_code, 303)
        with self.sessions() as db:
            self.assertTrue(verify_password("OriginalPass123!", db.get(User, self.user_id).hashed_password))

    def seed_activity(self):
        with self.sessions() as db:
            mine = Vehicle(user_id=self.user_id, vehicle_number="DL01AB1234", contact_phone="9876543210")
            theirs = Vehicle(user_id=self.other_id, vehicle_number="MH12AB1234", contact_phone="9123456780")
            db.add_all([mine, theirs])
            db.flush()
            chat = VehicleChat(vehicle_id=theirs.id, visitor_id=self.user_id)
            db.add(chat)
            db.flush()
            msg = ChatMessage(chat_id=chat.id, sender_id=self.user_id, body="Please move your vehicle")
            db.add(msg)
            db.flush()
            db.add_all([UnreadChat(recipient_id=self.other_id, chat_id=chat.id, latest_message_id=msg.id),
                        VehicleAlert(vehicle_id=theirs.id, sender_id=self.user_id, reason="Parking"),
                        VehicleAlert(vehicle_id=mine.id, sender_id=self.other_id, reason="Lights on"),
                        SearchLog(vehicle_id=theirs.id, searched_by_id=self.user_id)])
            db.commit()

    def test_export_excludes_secrets_and_other_profiles(self):
        self.seed_activity()
        csrf = self.csrf()
        response = self.client.post("/account/export", data={"csrf": csrf, "current_password": "OriginalPass123!"})
        self.assertEqual(response.status_code, 200)
        self.assertIn("attachment", response.headers["content-disposition"])
        data = response.json()
        self.assertEqual(data["profile"]["email"], "owner@example.com")
        self.assertEqual(len(data["vehicles"]), 1)
        self.assertEqual(len(data["messages"]), 1)
        self.assertNotIn("hashed_password", response.text)
        self.assertNotIn("other@example.com", response.text)

    def test_vehicle_alert_email_preserves_contact_sharing_consent(self):
        self.seed_activity()
        with patch('app.routes.search.send_owner_message_email', return_value='submitted') as email, patch('app.routes.search.send_vehicle_alert_whatsapp'):
            response = self.client.post('/api/alert/send', data={'vehicle_number':'MH12AB1234', 'reason':'Blocking my vehicle', 'message':'Please move your car.', 'share_contact':'false'})
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json()['email_status'], 'submitted')
            self.assertEqual(email.call_args.args[0], 'other@example.com')
            self.assertEqual(email.call_args.args[2], 'Please move your car.')
            self.assertEqual(email.call_args.kwargs['reason'], 'Blocking my vehicle')
            self.assertEqual(email.call_args.kwargs['sender_phone'], '')
            self.assertEqual(email.call_args.kwargs['dashboard_url'], 'http://testserver/dashboard')

    def test_delete_requires_confirmation_and_keeps_other_account(self):
        self.seed_activity()
        csrf = self.csrf()
        data = {"csrf": csrf, "current_password": "OriginalPass123!", "confirmation": "no"}
        self.assertEqual(self.client.post("/account/delete", data=data).status_code, 400)
        data["confirmation"] = "DELETE"
        self.assertEqual(self.client.post("/account/delete", data=data, follow_redirects=False).status_code, 303)
        with self.sessions() as db:
            self.assertIsNone(db.get(User, self.user_id))
            self.assertIsNotNone(db.get(User, self.other_id))
            self.assertEqual(db.query(Vehicle).count(), 1)
            self.assertEqual(db.query(VehicleChat).count(), 0)
            self.assertEqual(db.query(ChatMessage).count(), 0)
            self.assertEqual(db.query(UnreadChat).count(), 0)
            self.assertEqual(db.query(VehicleAlert).count(), 0)

    def test_signup_email_link_verifies_and_signs_in_directly(self):
        self.client.cookies.clear()
        data = {"name": "New User", "phone": "9000000001", "email": "signup@example.com", "password": "SignupPass123!", "confirm_password": "SignupPass123!", "vehicle_number": "GJ01AB1234"}
        self.assertEqual(self.client.post("/register", data=data).status_code, 400)
        response = self.client.post("/register", data=data, files=rc_upload(), follow_redirects=False)
        self.assertEqual(response.status_code, 303, response.text[:200])
        finish_url = response.headers["location"]
        challenge = parse_qs(urlsplit(finish_url).query)["challenge"][0]
        self.assertEqual(self.sent[-1][2], "verify")
        token = self.token()
        self.assertEqual(self.client.post("/verify-otp", data={"challenge": challenge}).status_code, 400)
        response = self.client.get("/auth/verify-email?token=" + token)
        self.assertEqual(response.status_code, 200)
        self.assertIn("Email verified", response.text)
        self.assertIn('href="/dashboard">Go to dashboard', response.text)
        self.assertNotIn('Verify my email', response.text)
        self.assertNotIn('Finish registration', response.text)
        self.assertIn('sampark_token', response.cookies)
        self.assertIn("Pending verification", self.client.get('/dashboard').text)
        anonymous = TestClient(app)
        replay = anonymous.get('/auth/verify-email?token=' + token)
        self.assertEqual(replay.status_code, 400)
        self.assertNotIn('sampark_token', replay.cookies)
        anonymous.close()

        response = self.client.post("/verify-otp", data={"challenge": challenge}, follow_redirects=False)
        self.assertEqual(response.status_code, 303)
        self.assertEqual(self.client.get("/account").status_code, 200)
        with self.sessions() as db:
            user = db.query(User).filter(User.email == "signup@example.com").one()
            self.assertEqual(db.query(Vehicle).filter(Vehicle.user_id == user.id).count(), 1)
            self.assertTrue(db.query(RegistrationLink).one().used)
            self.assertTrue(db.query(OTPVerification).one().is_used)

    def test_signup_verified_on_phone_can_continue_on_original_laptop(self):
        for index, method in enumerate(('post', 'get')):
            laptop = TestClient(app)
            phone = TestClient(app)
            stranger = TestClient(app)
            self.addCleanup(laptop.close)
            self.addCleanup(phone.close)
            self.addCleanup(stranger.close)
            signup = laptop.post('/register', data={
                'name': 'Cross Device', 'phone': f'900000000{index + 2}',
                'email': f'cross{index}@example.com', 'password': 'CrossDevice123!',
                'confirm_password': 'CrossDevice123!',
            }, follow_redirects=False)
            self.assertEqual(signup.status_code, 303)
            challenge = parse_qs(urlsplit(signup.headers['location']).query)['challenge'][0]
            pending_cookie = laptop.cookies.get('sampark_pending_email')
            verification_url = self.sent[-1][1]
            # Starting another signup tab must not break the first browser handoff.
            another = laptop.post('/register', data={
                'name': 'Another Tab', 'phone': f'900000001{index}',
                'email': f'another{index}@example.com', 'password': 'CrossDevice123!',
                'confirm_password': 'CrossDevice123!',
            }, follow_redirects=False)
            self.assertEqual(another.status_code, 303)
            verified = phone.get(verification_url)
            self.assertEqual(verified.status_code, 200)
            self.assertIn('sampark_token', phone.cookies)
            # The challenge URL alone must not sign in another browser.
            blocked = stranger.post('/verify-otp', data={'challenge': challenge}, follow_redirects=False)
            self.assertNotIn('sampark_token', blocked.cookies)
            if method == 'post':
                result = laptop.post('/verify-otp', data={'challenge': challenge}, follow_redirects=False)
            else:
                result = laptop.get('/verify-otp', params={'challenge': challenge}, follow_redirects=False)
            self.assertEqual(result.status_code, 303)
            self.assertTrue(result.headers['location'].startswith('/dashboard'))
            self.assertIn('sampark_token', result.cookies)
            self.assertIsNone(laptop.cookies.get('sampark_pending_email'))
            # Restoring the old browser cookie cannot reuse the completed handoff.
            laptop.cookies.clear()
            laptop.cookies.set('sampark_pending_email', pending_cookie)
            replay = laptop.post('/verify-otp', data={'challenge': challenge}, follow_redirects=False)
            self.assertNotIn('sampark_token', replay.cookies)
    def test_signup_link_works_on_another_device_and_rejects_expired_links(self):
        data = {"name": "New User", "phone": "9000000001", "email": "signup@example.com", "password": "SignupPass123!", "confirm_password": "SignupPass123!"}
        self.assertEqual(self.client.post('/register', data=data, follow_redirects=False).status_code, 303)
        token = self.token()
        other_device = TestClient(app)
        response = other_device.get('/auth/verify-email?token=' + token)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(other_device.get('/account').status_code, 200)
        other_device.close()
        with self.sessions() as db:
            record = OTPVerification(email='expired@example.com', phone='9000000002', name='Expired', hashed_password=hash_password('Password123!'), otp_code='pending', expires_at=datetime.utcnow() - timedelta(minutes=1))
            db.add(record)
            db.flush()
            from app.account_security import token_digest
            db.add(RegistrationLink(token_hash=token_digest('expired-token-long-enough'), registration_id=record.id, expires_at=record.expires_at))
            db.commit()
        self.assertEqual(self.client.get('/auth/verify-email?token=expired-token-long-enough').status_code, 400)
        with self.sessions() as db:
            self.assertIsNone(db.query(User).filter(User.email == 'expired@example.com').first())

    def test_email_provider_failure_has_safe_feedback(self):
        with patch("app.routes.account.send_account_link_email", return_value=False):
            response = self.reset_request()
        self.assertEqual(response.status_code, 200)
        self.assertIn("If an account uses this email", response.text)
        with self.sessions() as db:
            self.assertEqual(db.query(AccountLink).count(), 0)

    def test_failed_signup_email_can_be_retried_without_stale_records(self):
        data = {"name": "New User", "phone": "9000000001", "email": "signup@example.com", "password": "SignupPass123!", "confirm_password": "SignupPass123!"}
        with patch("app.routes.auth.send_account_link_email", return_value=False):
            response = self.client.post("/register", data=data, follow_redirects=False)
        self.assertEqual(response.status_code, 503)
        self.assertIn("couldn&#39;t send", response.text)
        with self.sessions() as db:
            self.assertEqual(db.query(RegistrationLink).count(), 0)
            self.assertEqual(db.query(OTPVerification).count(), 0)
            self.assertIsNone(db.query(User).filter(User.email == data["email"]).first())
        response = self.client.post("/register", data=data, follow_redirects=False)
        self.assertEqual(response.status_code, 303)

    def test_signup_requires_matching_password_confirmation(self):
        data = {"name": "New User", "phone": "9000000001", "email": "signup@example.com", "password": "SignupPass123!"}
        for confirmation in (None, "DifferentPass123!"):
            payload = dict(data)
            if confirmation is not None:
                payload["confirm_password"] = confirmation
            response = self.client.post("/register", data=payload, follow_redirects=False)
            self.assertEqual(response.status_code, 400)
            self.assertIn("Passwords do not match", response.text)
            self.assertNotIn("72 bytes", response.text)
        self.assertEqual(self.sent, [])
        with self.sessions() as db:
            self.assertEqual(db.query(OTPVerification).count(), 0)

    def test_account_email_has_branded_html_and_escapes_names(self):
        from app.email_service import send_account_link_email
        with patch("app.email_service.httpx.post") as post:
            post.return_value.is_success = True
            self.assertTrue(send_account_link_email("owner@example.com", "https://example.com/verify?token=sample", "verify", "<script>alert(1)</script>"))
            payload = post.call_args.kwargs["json"]
            self.assertIn("Verify my email", payload["htmlContent"])
            self.assertIn("30 minutes", payload["htmlContent"])
            self.assertIn("&lt;script&gt;", payload["htmlContent"])
            self.assertNotIn("<script>", payload["htmlContent"])
            self.assertIn("https://example.com/verify?token=sample", payload["textContent"])

    def test_reset_request_limits_and_rejects_untrusted_link_origin(self):
        for _ in range(10):
            self.assertEqual(self.reset_request("missing@example.com").status_code, 200)
        self.assertEqual(self.reset_request("missing@example.com").status_code, 429)
        with patch.dict(os.environ, {"APP_BASE_URL": ""}):
            other = TestClient(app, base_url="http://untrusted.invalid")
            csrf = self.csrf("/forgot-password", client=other)
            response = other.post("/forgot-password", data={"csrf": csrf, "email": "owner@example.com"})
            self.assertEqual(response.status_code, 503)
            other.close()
        self.assertEqual(self.sent, [])


if __name__ == "__main__":
    unittest.main()
