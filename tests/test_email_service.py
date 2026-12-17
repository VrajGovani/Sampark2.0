import os
import base64
import unittest
from unittest.mock import Mock, patch

import httpx

from app.email_service import owner_email_settings, send_account_link_email, send_owner_message_email


class EmailServiceTests(unittest.TestCase):
    def test_alert_photo_is_embedded_and_does_not_need_a_website_request(self):
        with patch('app.email_service.httpx.post') as post:
            post.return_value.is_success = True
            result = send_owner_message_email('owner@example.com', 'GJ06RC3740', 'Blocked exit', 'key', 'sender@example.com',
                reason='Blocked driveway', photo_data=b'normalized-jpeg', photo_url='https://example.com/alerts/1/photo?token=private')
            self.assertEqual(result, 'submitted')
            payload = post.call_args.kwargs['json']
            self.assertIn('PHOTO FROM THE SENDER', payload['htmlContent'])
            self.assertIn('src="cid:connectra-alert-photo.jpg"', payload['htmlContent'])
            self.assertNotIn('https://example.com/alerts/1/photo', payload['htmlContent'])
            self.assertEqual(payload['attachment'][0]['name'], 'connectra-alert-photo.jpg')
            self.assertEqual(base64.b64decode(payload['attachment'][0]['content']), b'normalized-jpeg')
            self.assertNotIn('Image not showing?', payload['htmlContent'])
            self.assertNotIn('private preview link', payload['htmlContent'])
            self.assertNotIn('alert-photo.jpg', payload['textContent'])

    def setUp(self):
        self.environment = patch.dict(os.environ, {"BREVO_API_KEY": "private-test-key", "BREVO_FROM_EMAIL": "sender@example.com"})
        self.environment.start()
        self.addCleanup(self.environment.stop)

    def test_quotes_and_whitespace_in_settings(self):
        with patch.dict(os.environ, {"BREVO_API_KEY": " 'private-test-key' ", "BREVO_FROM_EMAIL": ' "sender@example.com" '}):
            self.assertEqual(owner_email_settings(), ("private-test-key", "sender@example.com"))

    def test_alert_email_has_structured_details_and_safe_html(self):
        with patch('app.email_service.httpx.post') as post:
            post.return_value.is_success = True
            result = send_owner_message_email('owner@example.com', 'GJ06RC3740', '<script>bad</script>\nPlease move your car.', 'test-key', 'sender@example.com',
                                              reason='Blocking my vehicle', sender_phone='9876543210', dashboard_url='https://example.com/dashboard', owner_name='<Owner>')
            self.assertEqual(result, 'submitted')
            payload = post.call_args.kwargs['json']
            self.assertIn('Connectra alert', payload['subject'])
            for value in ('GJ06RC3740', 'Blocking my vehicle', 'View alert in dashboard', 'https://example.com/dashboard', 'tel:9876543210', '&lt;script&gt;', '&lt;Owner&gt;'):
                self.assertIn(value, payload['htmlContent'])
            self.assertNotIn('<script>', payload['htmlContent'])
            self.assertIn('Blocking my vehicle', payload['textContent'])
            self.assertIn('9876543210', payload['textContent'])

    def test_regular_message_email_has_no_urgent_label_or_callback(self):
        with patch('app.email_service.httpx.post') as post:
            post.return_value.is_success = True
            self.assertEqual(send_owner_message_email('owner@example.com', 'GJ06RC3740', 'Hello', 'test-key', 'sender@example.com', dashboard_url='https://example.com/dashboard'), 'submitted')
            content = post.call_args.kwargs['json']['htmlContent']
            self.assertIn('NEW VEHICLE MESSAGE', content)
            self.assertNotIn('REPORTED ISSUE', content)
            self.assertNotIn('CALLBACK NUMBER', content)
            self.assertNotIn('tel:', content)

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
