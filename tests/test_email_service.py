import os
import unittest
from unittest.mock import Mock, patch

import httpx

from app.email_service import owner_email_settings, send_account_link_email


class EmailServiceTests(unittest.TestCase):
    def setUp(self):
        self.environment = patch.dict(os.environ, {"BREVO_API_KEY": "private-test-key", "BREVO_FROM_EMAIL": "sender@example.com"})
        self.environment.start()
        self.addCleanup(self.environment.stop)

    def test_quotes_and_whitespace_in_settings(self):
        with patch.dict(os.environ, {"BREVO_API_KEY": " 'private-test-key' ", "BREVO_FROM_EMAIL": ' "sender@example.com" '}):
            self.assertEqual(owner_email_settings(), ("private-test-key", "sender@example.com"))

    def test_missing_settings_do_not_send(self):
        with patch.dict(os.environ, {"BREVO_API_KEY": ""}), patch("app.email_service.httpx.post") as post:
            with self.assertLogs("app.email_service", level="ERROR") as logs:
                self.assertFalse(send_account_link_email("recipient@example.com", "https://example.com/verify", "verify"))
            post.assert_not_called()
            self.assertIn("BREVO_API_KEY", " ".join(logs.output))

    def test_provider_errors_have_safe_actionable_logs(self):
        cases = [
            (401, "Key not found", "invalid_api_key"),
            (401, "Unrecognised IP address", "ip_blocked"),
            (400, "sender is not verified", "sender_rejected"),
            (400, "Not enough email credits", "quota_exceeded"),
            (429, "Too many requests", "rate_limited"),
            (403, "Sending is disabled", "sending_not_authorized"),
            (500, "Unavailable", "provider_error"),
        ]
        for status, message, category in cases:
            with self.subTest(category=category):
                response = Mock(status_code=status, is_success=False)
                response.json.return_value = {"message": message + " private-test-key recipient@example.com"}
                with patch("app.email_service.httpx.post", return_value=response), self.assertLogs("app.email_service", level="ERROR") as logs:
                    self.assertFalse(send_account_link_email("recipient@example.com", "https://example.com/verify?token=secret-token", "verify"))
                output = " ".join(logs.output)
                self.assertIn(category, output)
                for secret in ("private-test-key", "recipient@example.com", "secret-token"):
                    self.assertNotIn(secret, output)

    def test_non_json_error_is_handled(self):
        response = Mock(status_code=502, is_success=False)
        response.json.side_effect = ValueError("bad response")
        with patch("app.email_service.httpx.post", return_value=response), self.assertLogs("app.email_service", level="ERROR"):
            self.assertFalse(send_account_link_email("recipient@example.com", "https://example.com/verify", "verify"))

    def test_network_error_is_handled(self):
        with patch("app.email_service.httpx.post", side_effect=httpx.ConnectTimeout("private detail")), self.assertLogs("app.email_service", level="ERROR") as logs:
            self.assertFalse(send_account_link_email("recipient@example.com", "https://example.com/verify", "verify"))
        self.assertIn("ConnectTimeout", " ".join(logs.output))
        self.assertNotIn("private detail", " ".join(logs.output))


if __name__ == "__main__":
    unittest.main()
