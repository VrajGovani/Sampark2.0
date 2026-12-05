"""Account flows use an isolated database and mocked email delivery.

Run: python -m unittest discover -s tests -v
"""
import html
import os
import re
import unittest
from datetime import datetime, timedelta
from urllib.parse import parse_qs, urlsplit
from unittest.mock import patch

from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.auth import create_access_token, create_session_token, hash_password, verify_password
from app.database import Base, get_db
from app.main import app
from app.models import AccountLink, ChatMessage, OTPVerification, RegistrationLink, SearchLog, UnreadChat, User, Vehicle, VehicleAlert, VehicleChat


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
        with self.sessions() as db:
            self.assertTrue(verify_password("NewPassword123!", db.get(User, self.user_id).hashed_password))
            self.assertTrue(db.query(AccountLink).one().used)
        self.client.cookies.set("sampark_token", self.old_session)
        self.assertEqual(self.client.get("/account", follow_redirects=False).status_code, 303)
        self.assertEqual(self.client.post("/reset-password", data=data).status_code, 400)
        response = self.client.post("/login", data={"phone": "owner@example.com", "password": "NewPassword123!"}, follow_redirects=False)
        self.assertEqual(response.status_code, 303)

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
        self.assertEqual(self.client.get("/account", follow_redirects=False).status_code, 303)
        self.assertEqual(self.client.post("/account/confirm-email", data={"csrf": csrf, "code": token}).status_code, 400)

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

    def test_signup_uses_branded_email_and_confirm_then_finish(self):
        self.client.cookies.clear()
        response = self.client.post("/register", data={"name": "New User", "phone": "9000000001", "email": "signup@example.com", "password": "SignupPass123!", "vehicle_number": "GJ01AB1234"}, follow_redirects=False)
        self.assertEqual(response.status_code, 303, response.text[:200])
        finish_url = response.headers["location"]
        challenge = parse_qs(urlsplit(finish_url).query)["challenge"][0]
        self.assertEqual(self.sent[-1][2], "verify")
        token = self.token()
        response = self.client.get("/auth/verify-email?token=" + token)
        self.assertEqual(response.status_code, 200)
        self.assertIn('action="/auth/verify-email"', response.text)
        self.assertEqual(self.client.post("/verify-otp", data={"challenge": challenge}).status_code, 400)
        csrf = self.field(response, "csrf")
        response = self.client.post("/auth/verify-email", data={"code": token, "csrf": csrf})
        self.assertEqual(response.status_code, 200)
        self.assertIn("Email verified", response.text)
        self.assertEqual(self.client.post("/auth/verify-email", data={"code": token, "csrf": csrf}).status_code, 400)
        response = self.client.post("/verify-otp", data={"challenge": challenge}, follow_redirects=False)
        self.assertEqual(response.status_code, 303)
        self.assertEqual(self.client.get("/account").status_code, 200)
        with self.sessions() as db:
            user = db.query(User).filter(User.email == "signup@example.com").one()
            self.assertEqual(db.query(Vehicle).filter(Vehicle.user_id == user.id).count(), 1)

    def test_email_provider_failure_has_safe_feedback(self):
        with patch("app.routes.account.send_account_link_email", return_value=False):
            response = self.reset_request()
        self.assertEqual(response.status_code, 200)
        self.assertIn("If an account uses this email", response.text)
        with self.sessions() as db:
            self.assertEqual(db.query(AccountLink).count(), 0)

    def test_failed_signup_email_can_be_retried_without_stale_records(self):
        data = {"name": "New User", "phone": "9000000001", "email": "signup@example.com", "password": "SignupPass123!"}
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
