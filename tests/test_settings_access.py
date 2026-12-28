from __future__ import annotations

import json
import os
import stat
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import access
import settings


class SettingsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "env"
        self.path.write_text("# keep me\nUNKNOWN=preserve\nDASH_MODELS_URL=https://old.example\nDASH_MODELS_TOKEN=secret\n")
        self.addCleanup(setattr, settings, "_startup_file_values", settings._startup_file_values)
        self.addCleanup(setattr, settings, "_startup_env", settings._startup_env)
        self.old_path = os.environ.get("HOMELAB_ENV_FILE")
        os.environ["HOMELAB_ENV_FILE"] = str(self.path)
        settings._startup_file_values = settings._parse(self.path)[1]
        settings._startup_env = {}

    def tearDown(self):
        if self.old_path is None:
            os.environ.pop("HOMELAB_ENV_FILE", None)
        else:
            os.environ["HOMELAB_ENV_FILE"] = self.old_path
        self.tmp.cleanup()

    def test_save_preserves_unknowns_and_clears_secret_on_endpoint_change(self):
        settings.save({"DASH_MODELS_URL": "https://new.example"})
        text = self.path.read_text()
        self.assertIn("# keep me", text)
        self.assertIn("UNKNOWN=preserve", text)
        self.assertIn("DASH_MODELS_URL=https://new.example", text)
        self.assertNotIn("DASH_MODELS_TOKEN=secret", text)
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o600)

    def test_endpoint_change_cannot_redirect_a_token_fixed_by_environment(self):
        settings._startup_env = {"DASH_MODELS_TOKEN": "example-env-token"}
        before = self.path.read_bytes()

        with self.assertRaisesRegex(PermissionError, "DASH_MODELS_TOKEN is fixed by the environment"):
            settings.save({"DASH_MODELS_URL": "https://new.example"})

        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(settings.get("DASH_MODELS_URL"), "https://old.example")

    def test_unchanged_quoted_endpoint_keeps_its_token(self):
        url = "https://models.example/api?version=1"
        self.path.write_text(f'DASH_MODELS_URL="{url}"\nDASH_MODELS_TOKEN=example-token\n')

        settings.save({"DASH_MODELS_URL": url})

        self.assertEqual(settings.get("DASH_MODELS_TOKEN"), "example-token")

    def test_public_never_returns_secret(self):
        public = settings.public("agents")
        self.assertEqual(public["DASH_MODELS_TOKEN"], {"set": True})
        self.assertNotIn("secret", json.dumps(public))

    def test_control_characters_rejected(self):
        before = self.path.read_bytes()
        for separator in ("\n", "\x85", "\u2028", "\u2029"):
            with self.subTest(separator=repr(separator)), self.assertRaises(ValueError):
                settings.save({"DASH_OWNER_LOGIN": f"person{separator}other"})
        self.assertEqual(self.path.read_bytes(), before)


    def test_deleted_file_value_does_not_fall_back_to_equal_startup_environment(self):
        self.path.write_text("DASH_OWNER_NAME=owner\n")
        settings._startup_file_values = {"DASH_OWNER_NAME": "owner"}
        settings._startup_env = {"DASH_OWNER_NAME": "owner"}
        self.path.write_text("# deleted by the dashboard\n")
        self.assertEqual(settings.get("DASH_OWNER_NAME"), "")

    def test_boolean_values_parse_and_invalid_values_use_default(self):
        settings._startup_file_values = {}
        settings._startup_env = {"OV_ALLOW_ANON": "yes"}
        self.assertIs(settings.get("OV_ALLOW_ANON"), True)
        settings._startup_env = {"OV_ALLOW_ANON": "off"}
        self.assertIs(settings.get("OV_ALLOW_ANON"), False)
        settings._startup_env = {"OV_ALLOW_ANON": "unparseable"}
        self.assertIs(settings.get("OV_ALLOW_ANON"), False)

    def test_quoted_values_round_trip(self):
        self.path.write_text('DASH_OWNER_NAME="owner name"\n')
        settings._startup_file_values = {"DASH_OWNER_NAME": "owner name"}
        settings._startup_env = {}
        self.assertEqual(settings.get("DASH_OWNER_NAME"), "owner name")
        settings.save({"DASH_OWNER_NAME": "new owner"})
        self.assertIn('DASH_OWNER_NAME="new owner"', self.path.read_text())
        self.assertEqual(settings.get("DASH_OWNER_NAME"), "new owner")
        value = "example \\' with \"quotes\""
        settings.save({"DASH_OWNER_NAME": value})
        self.assertEqual(settings.get("DASH_OWNER_NAME"), value)

    def test_readonly_agent_home_can_come_from_file(self):
        self.path.write_text("GH_AGENT_HOME=/tmp/from-file\n")
        self.assertEqual(settings.get("GH_AGENT_HOME"), "/tmp/from-file")
        self.assertTrue(settings.public("agents")["GH_AGENT_HOME__environment"])
        settings._startup_env = {"GH_AGENT_HOME": "/tmp/from-process"}
        self.assertEqual(settings.get("GH_AGENT_HOME"), "/tmp/from-process")
        with self.assertRaises(PermissionError):
            settings.save({"GH_AGENT_HOME": "/tmp/new"})

    def test_environment_value_is_fixed_only_when_it_differs_from_startup_file(self):
        settings._startup_env = {"DASH_OWNER_LOGIN": "from-env"}
        settings._startup_file_values = {"DASH_OWNER_LOGIN": "from-file"}
        self.path.write_text("DASH_OWNER_LOGIN=from-file\n")
        self.assertTrue(settings.is_environment_fixed("DASH_OWNER_LOGIN"))
        with self.assertRaises(PermissionError):
            settings.save({"DASH_OWNER_LOGIN": "new"})


class CredentialTransportTests(unittest.TestCase):
    def test_https_and_loopback_are_allowed_without_the_http_override(self):
        with mock.patch.object(settings, "get", return_value=False):
            for url in ("https://models.example.com", "http://localhost:8791",
                        "http://127.0.0.1:8791", "http://[::1]:8791"):
                with self.subTest(url=url):
                    settings.require_credential_transport(url)
            for url in ("http://localhost.example.com", "http://192.0.2.10", "http://[2001:db8::10]"):
                with self.subTest(url=url), self.assertRaises(settings.InsecureHTTPError):
                    settings.require_credential_transport(url)
        with mock.patch.object(settings, "get", return_value=True):
            settings.require_credential_transport("http://192.0.2.10")


class AccessTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.env = Path(self.tmp.name) / "env"
        self.a = access.Access(env_file=self.env, owner_login="owner@example", allowed_proxy_ips=["192.0.2.10"])

    def tearDown(self):
        self.tmp.cleanup()

    def test_header_requires_loopback_or_allowed_proxy(self):
        with mock.patch.object(settings, "get", return_value=False):
            ident = self.a.identity(client_ip="127.0.0.1", login="owner@example", name="Example")
            self.assertFalse(ident["can_write"])
            self.assertIsNone(ident["login"])
            self.assertIsNone(ident["name"])
        with mock.patch.object(settings, "get", return_value=True):
            self.assertTrue(self.a.header_owner("127.0.0.1", "owner@example"))
            self.assertTrue(self.a.header_owner("192.0.2.10", "owner@example"))
            self.assertFalse(self.a.header_owner("192.0.2.11", "owner@example"))
            self.assertFalse(self.a.header_owner("127.0.0.1", "other@example"))

    def test_admin_token_sign_in_cookie_and_csrf(self):
        path = self.a.ensure_admin_token()
        token = path.read_text().strip()
        result = self.a.sign_in(token)
        cookie = self.a.session_cookie(result["session"])
        sid = self.a.cookie_value(cookie)
        ident = self.a.identity(client_ip="198.51.100.4", cookie=sid)
        self.assertTrue(ident["can_write"])
        self.assertIsNone(self.a.write_gate(identity=ident, csrf=result["csrf"], content_type="application/json", origin="http://example", host="example"))
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)

    def test_audit_records_keys_without_values(self):
        self.a.audit(ip="127.0.0.1", path="/api/settings", keys=["DASH_OWNER_LOGIN"], status=200)
        text = self.a.audit_path.read_text()
        self.assertIn("DASH_OWNER_LOGIN", text)
        self.assertIn('"by":"admin token"', text)
        self.assertNotIn("owner@example", text)


if __name__ == "__main__":
    unittest.main()
