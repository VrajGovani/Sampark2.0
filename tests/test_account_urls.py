import os
import unittest
from unittest.mock import patch

from fastapi import HTTPException
from starlette.requests import Request

from app.account_security import public_base_url


class AccountURLTests(unittest.TestCase):
    def request(self, host="spoofed.invalid"):
        return Request({"type": "http", "scheme": "https", "server": (host, 443),
                        "path": "/register", "headers": [(b"host", host.encode())]})

    def resolve(self, values, host="spoofed.invalid"):
        with patch.dict(os.environ, values, clear=True):
            return public_base_url(self.request(host))

    def test_explicit_origin_wins(self):
        self.assertEqual(self.resolve({"APP_BASE_URL": "https://connectra.example/", "VERCEL": "1", "VERCEL_PROJECT_PRODUCTION_URL": "other.vercel.app"}), "https://connectra.example")

    def test_vercel_production_uses_trusted_domain(self):
        self.assertEqual(self.resolve({"VERCEL": "1", "VERCEL_PROJECT_PRODUCTION_URL": "connectra-seven.vercel.app", "VERCEL_URL": "deployment.vercel.app"}), "https://connectra-seven.vercel.app")

    def test_vercel_preview_uses_its_own_database_origin(self):
        self.assertEqual(self.resolve({"VERCEL": "1", "VERCEL_ENV": "preview", "VERCEL_PROJECT_PRODUCTION_URL": "connectra-seven.vercel.app", "VERCEL_URL": "preview.vercel.app"}), "https://preview.vercel.app")

    def test_vercel_requires_a_configured_or_platform_public_origin(self):
        for host in ("localhost", "spoofed.invalid"):
            with self.subTest(host=host), self.assertRaises(HTTPException):
                self.resolve({"VERCEL": "1"}, host=host)

    def test_missing_or_unsafe_configuration_rejected(self):
        for config in ({}, {"APP_BASE_URL": "http://example.com"}, {"APP_BASE_URL": "https://example.com/register"}, {"VERCEL": "1", "APP_BASE_URL": "http://localhost:8000"}):
            with self.subTest(config=config), self.assertRaises(HTTPException):
                self.resolve(config)

    def test_local_development_still_supported(self):
        self.assertEqual(self.resolve({"APP_BASE_URL": "http://localhost:8000"}), "http://localhost:8000")


if __name__ == "__main__":
    unittest.main()
