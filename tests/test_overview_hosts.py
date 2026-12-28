from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from overview import overview


class HostValidationTests(unittest.TestCase):
    def test_validates_probe_shape_without_network(self):
        rows = overview.validate_hosts([{"id": "node-1", "label": "Node", "probes": ["192.0.2.10:443"], "vmid": "101"}])
        self.assertEqual(rows[0]["vmid"], 101)
        with self.assertRaises(ValueError):
            overview.validate_hosts([{"id": "node", "label": "Node", "probes": ["host:nope"]}])
        with self.assertRaises(ValueError):
            overview.validate_hosts([{"id": "node", "label": "Node", "probes": ["host:443\n"]}])

    def test_save_hosts_keeps_one_backup(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(overview, "TOPOLOGY", Path(directory) / "topology.json"):
            overview.TOPOLOGY.write_text(json.dumps({"hosts": [{"id": "old", "label": "Old"}], "edges": []}))
            overview.save_hosts([{"id": "new", "label": "New", "probes": []}])
            self.assertEqual(json.loads(overview.TOPOLOGY.read_text())["hosts"][0]["id"], "new")
            self.assertEqual(json.loads(overview.TOPOLOGY.with_name("topology.json.bak").read_text())["hosts"][0]["id"], "old")


class SourceTests(unittest.TestCase):
    def test_empty_sources_make_no_requests(self):
        with patch.object(overview, "cfg", return_value=""), patch.object(overview, "fetch_json") as fetch:
            self.assertFalse(overview.status()["configured"])
            self.assertFalse(overview.agents()["configured"])
            self.assertFalse(overview.usage("7d")["configured"])
            self.assertFalse(overview.pve_vms()["configured"])
            fetch.assert_not_called()

    def test_proxmox_resources_supply_cpu_and_memory(self):
        values = {"OV_PVE_URL": "https://proxmox.example.com:8006", "OV_PVE_TOKEN": "token", "OV_PVE_ALLOW_SELF_SIGNED": False}
        with patch.dict(overview.settings._startup_env, {key: str(value) for key, value in values.items()}), patch.object(
            overview, "fetch_json", return_value={"data": [{"type": "node", "node": "node-1", "cpu": 0.25, "maxcpu": 4, "mem": 512, "maxmem": 1024}, {"type": "qemu", "vmid": 101, "name": "guest", "cpu": 1, "maxcpu": 2, "mem": 256, "maxmem": 512}]}
        ) as fetch:
            result = overview.pve_vms()
        self.assertEqual(result["resources"][0]["cpu_pct"], 25.0)
        self.assertEqual(result["resources"][1]["mem_pct"], 50.0)
        self.assertIn("cluster/resources", fetch.call_args.args[0])


class AccessIntegrationTests(unittest.TestCase):
    def setUp(self):
        import os
        from contextlib import ExitStack

        self.context = self.enterContext(ExitStack())
        self.directory = Path(self.context.enter_context(tempfile.TemporaryDirectory()))
        self.context.enter_context(patch.dict(os.environ, {"HOMELAB_ENV_FILE": str(self.directory / "env")}))
        self.context.enter_context(patch.object(overview.settings, "_startup_env", {}))
        self.context.enter_context(patch.object(overview.settings, "_startup_file_values", {}))
        self.context.enter_context(patch.object(overview, "ACCESS", overview.OverviewAccess()))
        self.context.enter_context(patch.object(overview, "TOPOLOGY", self.directory / "topology.json"))
        self.origin = "http://localhost:18790"

    def request(self, path, *, data=None, headers=None, ip="127.0.0.1"):
        from email.message import Message
        from io import BytesIO

        handler = object.__new__(overview.Handler)
        handler.path = path
        handler.command = "GET" if data is None else "POST"
        handler.headers = Message()
        handler.client_address = (ip, 0)
        handler.connection = None
        handler.headers["Host"] = "localhost:18790"
        for key, value in (headers or {}).items():
            handler.headers[key] = value
        if data is not None:
            body = json.dumps(data).encode()
            handler.headers["Content-Length"] = str(len(body))
            handler.rfile = BytesIO(body)
        with patch.object(handler, "_send") as send:
            (handler.do_GET if data is None else handler.do_POST)()
        code, body, content_type = send.call_args.args
        return code, json.loads(body) if content_type == "application/json" else body, send.call_args.kwargs

    def test_auth_guards_both_write_routes_and_audits_key_names(self):
        for path in ("/api/settings", "/api/hosts"):
            self.assertEqual(self.request(path)[0], 403)
            self.assertEqual(self.request(path, data={})[0], 403)
        token = overview.ACCESS.ensure_admin_token().read_text().strip()
        headers = {"Content-Type": "application/json", "Origin": self.origin}
        code, session, response = self.request("/api/sign-in", data={"token": token}, headers=headers)
        self.assertEqual(code, 200)
        self.assertIn("HttpOnly", response["cookie"])
        headers["Cookie"] = response["cookie"].split(";", 1)[0]
        self.assertEqual(self.request("/api/settings", headers=headers)[0], 200)
        self.assertEqual(self.request("/api/acl", headers=headers)[0], 403)
        settings = {"settings": {"OV_STATUS_URL": "https://example.invalid"}}
        hosts = {"hosts": [{"id": "node", "label": "Example node"}]}
        for path, data in (("/api/settings", settings), ("/api/hosts", hosts)):
            self.assertEqual(self.request(path, data=data, headers=headers)[0], 403)
            signed = {**headers, "X-CSRF-Token": session["csrf"]}
            self.assertEqual(self.request(path, data=data, headers={**signed, "Origin": "https://localhost:18790"})[0], 403)
            self.assertEqual(self.request(path, data=data, headers={**signed, "Content-Type": "text/plain"})[0], 415)
            self.assertEqual(self.request(path, data=data, headers=signed)[0], 200)
        audit = [json.loads(line) for line in overview.ACCESS.audit_path.read_text().splitlines()]
        self.assertEqual([row["keys"] for row in audit], [["OV_STATUS_URL"], ["hosts"]])
        self.assertNotIn("example.invalid", overview.ACCESS.audit_path.read_text())
        self.assertNotIn("Example node", overview.ACCESS.audit_path.read_text())

    def test_browser_can_keep_both_app_sessions_for_one_host(self):
        dashboard_access = overview.access.Access(env_file=overview.ACCESS.env_file)
        token = dashboard_access.ensure_admin_token().read_text().strip()
        dashboard_session = dashboard_access.sign_in(token)["session"]
        overview_session = overview.ACCESS.sign_in(token)["session"]
        dashboard_cookie = dashboard_access.session_cookie(dashboard_session).split(";", 1)[0]
        overview_cookie = overview.ACCESS.session_cookie(overview_session).split(";", 1)[0]
        self.assertIsNone(dashboard_access.cookie_value(overview_cookie))
        self.assertIsNone(overview.ACCESS.cookie_value(dashboard_cookie))
        cookies = dashboard_cookie + "; " + overview_cookie
        self.assertEqual(dashboard_access.cookie_value(cookies), dashboard_session)
        self.assertEqual(overview.ACCESS.cookie_value(cookies), overview_session)

    def test_owner_header_is_explicit_and_trusted(self):
        headers = {"Tailscale-User-Login": "you@example.com"}
        self.assertTrue(self.request("/api/whoami", headers=headers)[1]["identity_headers_ignored"])
        overview.settings.save({"OV_OWNER_LOGINS": ["you@example.com"]})
        self.assertEqual(self.request("/api/settings", headers=headers)[0], 403)
        token = overview.ACCESS.ensure_admin_token().read_text().strip()
        form_headers = {"Content-Type": "application/json", "Origin": self.origin}
        code, session, response = self.request("/api/sign-in", data={"token": token}, headers=form_headers)
        self.assertEqual(code, 200)
        cookie = response["cookie"].split(";", 1)[0]
        update = {"settings": {"OV_OWNER_LOGINS": [], "DASH_TRUST_TAILSCALE_HEADERS": True}}
        code, saved, _ = self.request("/api/settings", data=update, headers={
            **form_headers, "Cookie": cookie, "X-CSRF-Token": session["csrf"],
        })
        self.assertEqual(code, 200)
        self.assertTrue(saved["settings"]["DASH_TRUST_TAILSCALE_HEADERS"])
        self.assertEqual(self.request("/api/network", headers=headers)[0], 403)
        overview.settings.save({"OV_OWNER_LOGINS": ["you@example.com"]})
        self.assertEqual(self.request("/api/settings", headers=headers, ip="192.0.2.20")[0], 403)
        overview.settings.save({"DASH_ALLOW_IPS": ["192.0.2.20"]})
        self.assertEqual(self.request("/api/settings", ip="192.0.2.20")[0], 403)
        self.assertEqual(self.request("/api/settings", headers=headers, ip="192.0.2.20")[0], 200)
        self.assertEqual(self.request("/api/acl", headers=headers)[1], {"configured": False})
        self.assertEqual(self.request("/api/settings", headers={"Cookie": cookie})[0], 200)

    def test_anonymous_overview_requires_environment_opt_in(self):
        overview.ACCESS.env_file.write_text("OV_ALLOW_ANON=true\n")
        self.assertFalse(self.request("/api/whoami")[1]["can_read"])
        with patch.dict(overview.settings._startup_env, {"OV_ALLOW_ANON": "true"}):
            self.assertTrue(self.request("/api/whoami")[1]["can_read"])
            self.assertFalse(self.request("/api/whoami", ip="192.0.2.20")[1]["can_read"])
            self.assertEqual(self.request("/api/settings")[0], 403)

    def test_tailscale_write_is_audited_as_the_verified_login(self):
        overview.settings.save({"OV_OWNER_LOGINS": ["you@example.com"], "DASH_TRUST_TAILSCALE_HEADERS": True})
        headers = {"Tailscale-User-Login": "you@example.com", "Content-Type": "application/json", "Origin": self.origin}
        who = self.request("/api/whoami", headers=headers)[1]
        headers["X-CSRF-Token"] = who["csrf"]
        status, _, _ = self.request("/api/hosts", data={"hosts": []}, headers=headers)
        self.assertEqual(status, 200)
        event = json.loads(overview.ACCESS.audit_path.read_text())
        self.assertEqual(event["by"], "you@example.com")
        self.assertEqual(event["source"], "tailscale")

    def test_agents_use_local_service_token_only_for_loopback_fallback(self):
        path = overview.ACCESS.ensure_service_token()
        local_auth = "Bearer " + path.read_text().strip()
        for base in ("http://127.0.0.1:8790", "http://localhost:8790", "http://[::1]:8790",
                     "https://agents.example.com", "https://localhost.example.com"):
            with self.subTest(base=base):
                overview.settings.save({"OV_AGENTS_URL": base})
                _, headers = overview.agents_connection()
                if base.startswith(("http://127.", "http://localhost:", "http://[")):
                    self.assertEqual(headers, {"Authorization": local_auth})
                else:
                    self.assertEqual(headers, {})
        base = "https://agents.example.com"
        overview.settings.save({"OV_AGENTS_URL": base, "OV_AGENTS_TOKEN": "example-token"})
        explicit = {"Authorization": "Bearer example-token"}
        with patch.object(overview, "CACHE", overview.Cache()), patch.object(
                overview, "fetch_json", return_value={}) as fetch, patch.object(overview, "request") as request:
            overview.agents()
            overview.limits()
            overview.probe_connection({"key": "OV_AGENTS_URL"})
            self.assertEqual([call.args[0] for call in fetch.call_args_list],
                             [base + "/api/status", base + "/api/usage-limits"])
            self.assertTrue(all(call.kwargs["headers"] == explicit for call in fetch.call_args_list))
            self.assertEqual(request.call_args.kwargs["headers"], explicit)
        overview.settings.save({"OV_AGENTS_URL": "https://other.example.com"})
        self.assertEqual(overview.agents_connection()[1], {})
        self.assertEqual(overview.settings_payload()["settings"]["OV_AGENTS_TOKEN"], {"set": False})

    def test_remote_credential_sources_and_probes_enforce_transport_policy(self):
        values = {
            "OV_AGENTS_URL": "http://agents.example.com", "OV_AGENTS_TOKEN": "example-token",
            "OV_APERTURE_URL": "http://usage.example.com", "OV_APERTURE_TOKEN": "example-token",
            "OV_PVE_URL": "http://pve.example.com", "OV_PVE_TOKEN": "example-token",
            "OV_CMK_URL": "http://monitor.example.com", "OV_CMK_USER": "example-reader",
            "OV_CMK_SECRET": "example-token",
        }
        overview.settings.save(values)
        with patch.object(overview, "CACHE", overview.Cache()), patch.object(
                overview.urllib.request, "build_opener") as opener:
            for fetch in (overview.agents, overview.limits, overview.checkmk_data):
                with self.subTest(fetch=fetch.__name__):
                    self.assertIn("require HTTPS", fetch()["error"])
            for fetch in (lambda: overview.ap("/api/adoption-dashboard"), overview.pve_vms):
                with self.assertRaisesRegex(overview.settings.InsecureHTTPError, "require HTTPS"):
                    fetch()
            for key in ("OV_AGENTS_URL", "OV_APERTURE_URL", "OV_PVE_URL", "OV_CMK_URL"):
                with self.subTest(key=key):
                    probe = overview.probe_connection({"key": key})
                    self.assertFalse(probe["ok"])
                    self.assertIn("require HTTPS", probe["detail"])
            opener.assert_not_called()
            overview.save_settings({"settings": {"DASH_ALLOW_INSECURE_HTTP": True}})
            self.assertTrue(overview.probe_connection({"key": "OV_AGENTS_URL"})["ok"])
            self.assertEqual(opener.return_value.open.call_args.args[0].get_header("Authorization"),
                             "Bearer example-token")

    def test_empty_network_and_connection_tests_make_no_calls(self):
        with patch.object(overview, "CACHE", overview.Cache()), patch.object(overview.subprocess, "run") as run, \
                patch.object(overview, "request") as request, patch.object(overview.socket, "create_connection") as tcp:
            self.assertFalse(overview.network()["tailscale"]["configured"])
            for key in ("OV_TAILSCALE_ENABLED", "OV_PVE_URL", "OV_AZ_SUBSCRIPTION", "OV_CMK_URL",
                        "OV_AGENTS_URL", "OV_STATUS_URL", "OV_APERTURE_URL", "OV_ACCESS_POLICY_REPO"):
                self.assertEqual(overview.probe_connection({"key": key})["status"], "Not connected")
            run.assert_not_called()
            request.assert_not_called()
            tcp.assert_not_called()


class DiagramLayoutTest(unittest.TestCase):
    def test_explicit_position_does_not_overlap_auto_layout(self):
        import shutil
        import subprocess

        node = shutil.which("node")
        if not node:
            self.skipTest("Node.js is needed to exercise the browser's diagram renderer")
        root = Path(__file__).resolve().parents[1]
        script = """
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const script = fs.readFileSync("overview/ui/diagram.js", "utf8");
const test = `
const fixtures = Array.from({length: 13}, (_, i) => ({id: "host-" + i, label: "Host " + i}));
fixtures[4].pos = [28, 24];
fixtures[8].pos = [28, 24];
const nodes = new Map(fixtures.map(host => [host.id, host]));
NetworkDiagram.render([{from: "host-4", to: "host-7"}], nodes, () => "na", null);
`;
const html = vm.runInNewContext(script + test, {
  U: {esc: String}, K: {icon: () => ""}, nodeStateLabel: {na: "Unknown"}
});
const boxes = [...html.matchAll(/style="left:([0-9.]+)%;top:([0-9.]+)px;width:([0-9.]+)%"/g)]
  .map(([, x, y, w]) => [Number(x), Number(y), Number(w)]);
assert.equal(boxes.length, 13);
assert.ok(html.includes('data-from="host-4"'));
assert.ok(boxes.some(([x, y]) => y === 24 && Math.abs(x - 2800 / 1110) < .001));
for (const [i, [x, y, w]] of boxes.entries()) {
  for (const [otherX, otherY, otherW] of boxes.slice(i + 1)) {
    assert.ok(x + w <= otherX || otherX + otherW <= x || y + 60 <= otherY || otherY + 60 <= y);
  }
}
"""
        subprocess.run([node, "-e", script], cwd=root, check=True, timeout=5)


if __name__ == "__main__":
    unittest.main()
