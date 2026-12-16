"""Tests for environment-driven production settings in config/settings.py."""

import importlib.util
import os
from pathlib import Path
from unittest.mock import patch

from django.core.exceptions import ImproperlyConfigured
from django.test import SimpleTestCase

SETTINGS_PATH = Path(__file__).resolve().parents[2] / "config" / "settings.py"


def _load_settings_with_env(env_vars: dict[str, str]):
    """Load config/settings.py into an isolated module with controlled env vars."""
    spec = importlib.util.spec_from_file_location("test_settings_isolated", SETTINGS_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    with patch.dict(os.environ, env_vars, clear=True):
        spec.loader.exec_module(module)
    return module


class ProductionSettingsTests(SimpleTestCase):
    """Verify env parsing, CORS/CSRF normalization, and DEBUG=False safety guards."""

    def test_dev_defaults_when_env_unset(self) -> None:
        mod = _load_settings_with_env({})
        self.assertTrue(mod.DEBUG)
        self.assertTrue(mod.SECRET_KEY.startswith("django-insecure-"))
        self.assertEqual(mod.ALLOWED_HOSTS, ["localhost", "127.0.0.1"])
        self.assertEqual(
            mod.CORS_ALLOWED_ORIGINS,
            ["http://localhost:5173", "http://127.0.0.1:5173"],
        )
        self.assertEqual(
            mod.CSRF_TRUSTED_ORIGINS,
            ["http://localhost:5173", "http://127.0.0.1:5173"],
        )
        self.assertFalse(hasattr(mod, "SECURE_PROXY_SSL_HEADER"))

    def test_production_requires_secret_key_when_debug_false(self) -> None:
        with self.assertRaises(ImproperlyConfigured):
            _load_settings_with_env({"DEBUG": "False"})

    def test_production_cors_csrf_hosts_and_proxy_ssl(self) -> None:
        mod = _load_settings_with_env(
            {
                "DEBUG": "false",
                "SECRET_KEY": "prod-secret-value-for-testing",
                "ALLOWED_HOSTS": " .onrender.com , localhost , 127.0.0.1 ",
                "CORS_ALLOWED_ORIGINS": " https://truck-app.vercel.app/ , http://localhost:5173/ ",
                "RENDER_EXTERNAL_HOSTNAME": "truck-api.onrender.com",
            }
        )
        self.assertFalse(mod.DEBUG)
        self.assertEqual(mod.SECRET_KEY, "prod-secret-value-for-testing")
        self.assertEqual(
            mod.ALLOWED_HOSTS,
            [".onrender.com", "localhost", "127.0.0.1", "truck-api.onrender.com"],
        )
        self.assertEqual(
            mod.CORS_ALLOWED_ORIGINS,
            ["https://truck-app.vercel.app", "http://localhost:5173"],
        )
        self.assertIn("https://truck-app.vercel.app", mod.CSRF_TRUSTED_ORIGINS)
        self.assertIn("https://truck-api.onrender.com", mod.CSRF_TRUSTED_ORIGINS)
        self.assertIn("https://*.onrender.com", mod.CSRF_TRUSTED_ORIGINS)
        self.assertEqual(
            mod.SECURE_PROXY_SSL_HEADER,
            ("HTTP_X_FORWARDED_PROTO", "https"),
        )
        self.assertEqual(
            mod.REST_FRAMEWORK["DEFAULT_RENDERER_CLASSES"],
            ["rest_framework.renderers.JSONRenderer"],
        )
