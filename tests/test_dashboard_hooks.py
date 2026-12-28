from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

import dashboard
import dashboard_hooks as hooks


class NotificationTests(unittest.TestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.hooks = hooks.Hooks(self.directory, self.directory / "escalate.token", "fixture-key")
        self.addCleanup(self.hooks.deliveries.shutdown)
        self.submit = self.enterContext(patch.object(self.hooks, "submit"))

    def test_key_and_fresh_runtime_state_do_not_enable_notifications(self):
        self.hooks.poll({})
        urgent = hooks.event("attention.urgent", "now", "Needs attention", "Example alert")
        self.hooks.poll({"attention:example": urgent})
        escalation = self.hooks.escalate("Blocked", "Example blocker", None, None)

        self.assertFalse(self.hooks.notification_settings()["poke"]["enabled"])
        self.assertEqual([item["key"] for item in self.hooks.escalations(time.time())], [escalation["key"]])
        self.assertTrue(all(call.args == ([],) for call in self.submit.call_args_list))
        with self.assertRaisesRegex(ValueError, "Turn on Poke forwarding"):
            self.hooks.poke_test()

    def test_escalation_toggle_controls_poke_even_with_a_poke_target(self):
        self.hooks.create_outbound({"name": "Escalations", "kind": "poke", "events": ["escalation"]})
        self.hooks.set_notifications({"enabled": True})
        self.hooks.escalate("First blocker", "Example blocker", None, None)
        self.submit.assert_called_with([])

        self.hooks.set_notifications({"escalation": True})
        self.hooks.escalate("Second blocker", "Example blocker", None, None)
        jobs = self.submit.call_args.args[0]
        self.assertEqual(len(jobs), 1)
        self.assertEqual(jobs[0][:2], (self.hooks.send_poke, "escalation"))

        self.hooks.set_notifications({"enabled": False})
        self.hooks.escalate("Third blocker", "Example blocker", None, None)
        self.submit.assert_called_with([])

    def test_legacy_settings_keep_saved_switches_and_previous_defaults(self):
        self.hooks.save("notify.json", {"urgent": False, "digest": True})
        self.assertEqual(self.hooks.notification_settings()["poke"], {
            "configured": True, "enabled": True, "urgent": False,
            "digest": True, "escalation": True, "last_sent": None,
        })
        self.hooks.escalate("Blocked", "Example blocker", None, None)
        self.assertEqual(self.submit.call_args.args[0][0][1], "escalation")
        self.assertFalse(self.hooks.notification_settings()["poke"]["urgent"])
        self.hooks.save("notify.json", {})
        self.assertTrue(self.hooks.notification_settings()["poke"]["urgent"])
        self.assertFalse(self.hooks.notification_settings()["poke"]["digest"])


class SpecialWriteHTTPTests(unittest.TestCase):
    def test_webhook_and_escalation_acknowledge_and_audit_the_request_path(self):
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        store = hooks.Hooks(directory, directory / "escalate.token", "")
        self.addCleanup(store.deliveries.shutdown)
        store.init_token()
        access = dashboard.access.Access(env_file=directory / "env", data_dir=directory)
        created = store.create_hook({"name": "Example hook", "action": "swarm", "prompt": "{{body}}"}, [])
        hook_path = "/hooks/" + created["hook"]["id"]
        launch = self.enterContext(patch.object(dashboard, "launch_hook",
                                                return_value={"ok": True, "agent_id": "example-agent"}))
        self.enterContext(patch.object(dashboard, "ACCESS", access))
        self.enterContext(patch.object(dashboard, "HOOKS", store))

        server = self.enterContext(ThreadingHTTPServer(("127.0.0.1", 18891), dashboard.Handler))
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05})
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)

        def post(path, body, headers):
            connection = HTTPConnection(*server.server_address, timeout=3)
            try:
                connection.request("POST", path, body, headers)
                response = connection.getresponse()
                return response.status, json.loads(response.read())
            finally:
                connection.close()

        hook_body = b"example hook payload"
        status, reply = post(hook_path + "?source=test", hook_body, {"X-Hook-Secret": created["secret"]})
        self.assertEqual((status, reply), (200, {"ok": True, "agent_id": "example-agent"}))
        launch.assert_called_once()
        self.assertEqual(launch.call_args.args[1], hook_body)

        message = "example escalation payload"
        status, reply = post("/api/escalate", json.dumps({"title": "Blocked", "text": message}),
                             {"Content-Type": "application/json",
                              "X-Escalate-Token": store.token_file.read_text().strip()})
        self.assertEqual(status, 200)
        self.assertIs(reply["ok"], True)
        self.assertEqual(store.escalations(time.time())[0]["key"], reply["key"])

        audit = access.audit_path.read_text()
        entries = [json.loads(line) for line in audit.splitlines()]
        self.assertEqual([(row["path"], row["source"], row["status"], row["keys"]) for row in entries],
                         [(hook_path, "hook", 200, []), ("/api/escalate", "local", 200, [])])
        self.assertNotIn(hook_body.decode(), audit)
        self.assertNotIn(message, audit)
