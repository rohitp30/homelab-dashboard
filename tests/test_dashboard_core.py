from __future__ import annotations

import json
import subprocess
from types import SimpleNamespace
import tempfile
import unittest
from urllib.error import HTTPError
from pathlib import Path
from stat import S_IMODE
from unittest import mock

import dashboard
import dashboard_limits


class DashboardCoreTests(unittest.TestCase):
    def test_settings_audit_records_setting_names(self):
        self.assertEqual(
            dashboard.request_audit_keys("/api/settings", {"values": {"DASH_OWNER_NAME": "owner"}}),
            ["DASH_OWNER_NAME"],
        )
        self.assertEqual(dashboard.request_audit_keys("/api/notify", {"key": "secret"}), [])

    def test_models_connection_tests_credentials(self):
        with mock.patch.object(dashboard.settings, "get_many", return_value=("https://models.example.com", "fixture-token")), \
             mock.patch.object(dashboard, "_connection_request", return_value=(False, 403)) as request:
            result = dashboard.test_saved_endpoint({"key": "DASH_MODELS_URL"})
        request.assert_called_once_with("https://models.example.com/api/models", {"X-Models-Token": "fixture-token"})
        self.assertFalse(result["ok"])

    def test_remote_model_credentials_are_blocked_before_connecting_over_http(self):
        base = "http://models.example.com:8791"
        token = "fixture-token"
        with mock.patch.object(dashboard.settings, "get_many", return_value=(base, token)), \
             mock.patch.object(dashboard.settings, "get", return_value=False), \
             mock.patch.object(dashboard.foundry.urllib.request, "build_opener") as opener:
            result = dashboard.test_saved_endpoint({"key": "DASH_MODELS_URL"})
            self.assertFalse(result["ok"])
            self.assertIn("require HTTPS", result["next"])
            with self.assertRaisesRegex(dashboard.settings.InsecureHTTPError, "require HTTPS"):
                dashboard.foundry.RemoteModels(base, token).state()
            with self.assertRaisesRegex(dashboard.settings.InsecureHTTPError, "require HTTPS"):
                dashboard.foundry.Models(Path("."), base).aperture_put("example config", None)
            opener.assert_not_called()

    def test_poke_transport_policy_applies_before_delivery(self):
        hooks = dashboard.hooks.Hooks(Path("."), Path("escalate.token"), "fixture-key")
        with mock.patch.object(dashboard.settings, "get", return_value=False), \
             mock.patch.object(hooks.http, "open") as open_request:
            with self.assertRaisesRegex(dashboard.hooks.DeliveryError, "require HTTPS"):
                hooks.post("http://notifications.example.com", b"{}", {"Authorization": "Bearer fixture-key"}, poke=True)
            open_request.assert_not_called()

    def test_remote_models_does_not_follow_redirects_or_return_remote_error_content(self):
        url = "https://models.example.com/api/models"
        http = mock.MagicMock()
        http.open.side_effect = HTTPError(url, 302, "fixture error", {}, None)
        with mock.patch.object(dashboard.foundry.urllib.request, "build_opener", return_value=http) as opener:
            with self.assertRaisesRegex(RuntimeError, r"^Models service answered HTTP 302\.$"):
                dashboard.foundry.RemoteModels("https://models.example.com", "fixture-token").state()
        self.assertIsInstance(opener.call_args.args[0], dashboard.foundry.NoRedirect)
        self.assertIsNone(opener.call_args.args[0].redirect_request(None, None, 302, "", {}, url))

    def test_agent_options_reads_object_shapes_and_fixed_ao_argv(self):
        rows = [
            subprocess.CompletedProcess([], 0, json.dumps({"supported": [], "installed": [{"id": "opencode-v2", "label": "OpenCode"}], "authorized": [{"id": "opencode-v2", "label": "OpenCode"}]}), ""),
            subprocess.CompletedProcess([], 0, json.dumps({"accounts": [{"id": "account-id", "provider": "opencode-v2", "email": "user@example.com", "signedIn": True}]}), ""),
        ]
        with mock.patch.object(dashboard.subprocess, "run", side_effect=rows) as run:
            got = dashboard.agent_options()
        self.assertEqual(got["harnesses"], [{"id": "opencode-v2", "label": "OpenCode", "installed": True, "authorized": True}])
        self.assertEqual(got["accounts"][0]["id"], "account-id")
        self.assertIn("opencode-v2", got["accounts"][0]["harnesses"])
        self.assertEqual(run.call_args_list[0].args[0], ["ao", "agent", "ls", "--json"])
        self.assertEqual(run.call_args_list[1].args[0], ["ao", "account", "ls", "--json"])

    def test_claude_account_is_offered_for_claude_code(self):
        fixture = {"accounts": [
            {"id": "account-claude-example", "provider": "claude", "kind": "subscription",
             "device": True, "email": "you@example.com", "plan": "pro", "default": True,
             "signedIn": True, "loggedIn": True, "orgId": "example-org"},
            {"id": "account-codex-example", "provider": "codex", "kind": "subscription",
             "device": True, "email": "you@example.com", "plan": "plus",
             "signedIn": True, "loggedIn": True},
        ]}
        options = {"accounts": dashboard._account_options(fixture)}

        claude_accounts = dashboard._accounts_for_harness(options, "claude-code")

        self.assertEqual([row["id"] for row in claude_accounts], ["account-claude-example"])
        self.assertNotIn("you@example.com", json.dumps(claude_accounts))

    def test_read_role_requires_exact_loop_harness(self):
        options = {"harnesses": [{"id": "my-opencode-v2", "label": "Other", "installed": True, "authorized": True}], "accounts": [], "models": [], "efforts": [], "error": None}
        with mock.patch.object(dashboard, "agent_options", return_value=options):
            with self.assertRaises(ValueError):
                dashboard.write_agent_roles({"roles": {"read": {"harness": "my-opencode-v2"}}})

    def test_role_write_creates_missing_config(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "new-agent-home"
            config = root / "config.json"
            options = {"harnesses": [{"id": "opencode-v2", "label": "OpenCode", "installed": True, "authorized": True}], "accounts": [], "models": [], "efforts": [], "error": None}
            old_root, old_config = dashboard.ga.ROOT, dashboard.ga.CONFIG
            try:
                dashboard.ga.ROOT, dashboard.ga.CONFIG = root, config
                with mock.patch.object(dashboard, "agent_options", return_value=options):
                    result = dashboard.write_agent_roles({"roles": {"read": {"harness": "opencode-v2"}}})
                self.assertTrue(config.exists())
                self.assertEqual(result["agents"]["read"]["harness"], "opencode-v2")
            finally:
                dashboard.ga.ROOT, dashboard.ga.CONFIG = old_root, old_config



    def test_allowed_peer_and_header_without_owner_cannot_read(self):
        peer = "192.0.2.10"
        access = dashboard.access.Access(owner_login="", allowed_proxy_ips=[peer])
        headers = {"Tailscale-User-Login": "you@example.com", "Tailscale-User-Name": "Example"}
        with mock.patch.object(dashboard, "ACCESS", access), mock.patch.object(
                dashboard.settings, "get", return_value=True):
            for ip in ("127.0.0.1", peer):
                for supplied in ({}, headers):
                    handler = SimpleNamespace(client_address=(ip, 1), headers=supplied)
                    who = dashboard.identity(handler)
                    self.assertFalse(who["can_write"])
                    self.assertIsNone(who["login"])
                    self.assertFalse(dashboard.read_allowed(who))
            access.owner_login = "you@example.com"
            handler = SimpleNamespace(client_address=(peer, 1), headers={})
            self.assertFalse(dashboard.read_allowed(dashboard.identity(handler)))

    def test_sign_in_bootstrap_exposes_only_generic_instructions(self):
        handler = object.__new__(dashboard.Handler)
        handler.path = "/api/sign-in"
        handler.command = "GET"
        handler.client_address = ("127.0.0.1", 1)
        handler.headers = {}
        handler._json = mock.Mock()
        access = dashboard.access.Access(owner_login="you@example.com")
        with mock.patch.object(dashboard, "ACCESS", access):
            handler.do_GET()
        handler._json.assert_called_once_with(200, {
            "message": "Enter the token from the admin token file named in the startup output.",
        })

    def test_usage_limits_is_empty_without_accounts_or_orchestrator(self):
        for unavailable in (None, ConnectionRefusedError()):
            with self.subTest(unavailable=unavailable):
                with mock.patch.object(dashboard_limits, "_expires", 0), \
                     mock.patch.object(dashboard_limits, "_cached", None), \
                     mock.patch.object(dashboard_limits, "_accounts", return_value=[], side_effect=unavailable):
                    self.assertEqual(dashboard_limits.usage_limits(), {"accounts": [], "fetchedAt": None})

    def test_usage_limits_applies_dashboard_read_gate_before_account_lookup(self):
        handler = object.__new__(dashboard.Handler)
        handler.path = "/api/usage-limits"
        handler.command = "GET"
        handler.client_address = ("127.0.0.1", 1)
        handler.headers = {}
        handler._json = mock.Mock()
        payload = {"accounts": [], "fetchedAt": None}
        with mock.patch.object(dashboard, "usage_limits", return_value=payload) as limits:
            handler.do_GET()
            handler._json.assert_called_once_with(401, {"error": "sign-in required"})
            limits.assert_not_called()

            handler.headers = {"Tailscale-User-Login": "reader@example.com"}
            access = dashboard.access.Access(owner_login="you@example.com")
            with mock.patch.object(dashboard, "ACCESS", access), mock.patch.object(
                    dashboard.settings, "get", return_value=True):
                handler.do_GET()
            handler._json.assert_called_with(200, payload)
            limits.assert_called_once_with()

    def test_service_bearer_is_limited_to_status_and_usage_gets(self):
        with tempfile.TemporaryDirectory() as directory:
            access = dashboard.access.Access(env_file=Path(directory) / "env", owner_login="")
            token_path = access.ensure_service_token()
            self.assertEqual(S_IMODE(token_path.stat().st_mode), 0o600)
            self.assertEqual(token_path, Path(directory) / "service.token")
            token = token_path.read_text().strip()
            self.assertEqual(access.ensure_service_token().read_text().strip(), token)
            self.assertFalse(access.service_authorized("Bearer " + access.ensure_admin_token().read_text().strip()))

            handler = object.__new__(dashboard.Handler)
            handler.client_address = ("127.0.0.1", 1)
            handler.command = "GET"
            handler.headers = {"Authorization": "Bearer " + token}
            handler._json = mock.Mock()
            handler._send = mock.Mock()
            with mock.patch.object(dashboard, "ACCESS", access), \
                 mock.patch.object(dashboard, "snapshot", return_value={"repos": ["octocat/hello-world"]}), \
                 mock.patch.object(dashboard, "steer_notes", return_value=[]), \
                 mock.patch.object(dashboard, "usage_limits", return_value={"accounts": []}):
                handler.path = "/api/status"
                handler.do_GET()
                self.assertEqual(handler._send.call_args.args[0], 200)
                handler.path = "/api/usage-limits"
                handler.do_GET()
                handler._json.assert_called_with(200, {"accounts": []})
                for path in ("/api/settings", "/api/settings/schema", "/api/agent-options", "/api/agents", "/api/hooks"):
                    handler.path = path
                    handler.do_GET()
                    handler._json.assert_called_with(401, {"error": "sign-in required"})
                handler.path = "/api/whoami"
                handler.do_GET()
                who = handler._json.call_args.args[1]
                self.assertFalse(who["can_write"])
                self.assertIsNone(who["csrf"])
                handler.path = "/api/settings"
                handler.command = "POST"
                handler.do_POST()
                handler._json.assert_called_with(403, {"error": "owner only"})
                handler.path = "/api/status"
                handler.command = "HEAD"
                handler.do_HEAD()
                handler._json.assert_called_with(401, {"error": "sign-in required"})

    def test_data_dir_prefers_configured_then_existing_repo_data(self):
        with tempfile.TemporaryDirectory() as td:
            root, repo = Path(td) / "home", Path(td) / "repo-data"
            repo.mkdir(); (repo / "hooks.json").write_text("{}")
            self.assertEqual(dashboard.choose_data_dir(root, repo), repo)
            self.assertEqual(dashboard.choose_data_dir(root, repo, str(Path(td) / "custom")), Path(td) / "custom")

    def test_dashboard_imports_the_bundled_loop_only(self):
        bundled = (Path(dashboard.__file__).resolve().parent / "agent" / "gh_agent.py").resolve()
        self.assertEqual(Path(dashboard.ga.__file__).resolve(), bundled)

    def test_unconfigured_models_state_is_not_connected(self):
        models = dashboard.foundry.Models(dashboard.DATA, "")
        state = models.state()
        self.assertFalse(state["connected"])
        self.assertEqual(state["errors"], [])


if __name__ == "__main__":
    unittest.main()
