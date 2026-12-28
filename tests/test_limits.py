"""Account labels for the usage limits dashboard."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import settings
from dashboard_limits import _sanitize


@patch.dict(settings._startup_env, {"DASH_ACCOUNT_ALIASES": "{}"})
class AccountLabelsTest(unittest.TestCase):
    def test_aliases_are_case_insensitive_and_disambiguated_within_provider(self):
        accounts = [
            {"provider": "codex", "plan": "plus", "email": "JDoe@example.com"},
            {"provider": "codex", "plan": "team", "email": "jdoe-work@example.org"},
            {"provider": "codex", "plan": "pro", "email": "alex@example.net"},
        ]
        aliases = json.dumps({"jdoe": "jane.personal", "JDOE-WORK": "jane.personal", "alex": 42})

        with patch.dict(settings._startup_env, {"DASH_ACCOUNT_ALIASES": aliases}):
            data = _sanitize(accounts)

        self.assertEqual(
            [account["label"] for account in data["accounts"]],
            ["alex", "jane.personal (Plus)", "jane.personal (Team)"],
        )

    def test_invalid_alias_configuration_uses_email_label(self):
        accounts = [{"provider": "codex", "plan": "plus", "email": "jdoe@example.com"}]
        for aliases in ("{", '["jane.personal"]'):
            with self.subTest(aliases=aliases):
                with patch.dict(settings._startup_env, {"DASH_ACCOUNT_ALIASES": aliases}):
                    data = _sanitize(accounts)
                self.assertEqual(data["accounts"][0]["label"], "jdoe")

    def test_email_labels_are_sorted_and_disambiguated_within_provider(self):
        accounts = [
            {"id": "secret-1", "provider": "codex", "plan": "team", "email": "shared@example.com"},
            {"id": "secret-2", "provider": "codex", "plan": "pro", "email": "zulu@example.com"},
            {"id": "secret-3", "provider": "codex", "plan": "plus", "email": "shared@example.org"},
            {"id": "secret-4", "provider": "claude", "plan": "team", "email": "shared@example.com"},
            {"id": "secret-5", "provider": "codex", "plan": "team", "email": "Alpha@example.com"},
            {"id": "secret-6", "provider": "claude", "plan": "pro", "email": "bravo@example.com"},
        ]

        data = _sanitize(accounts)
        self.assertEqual(data, _sanitize(list(reversed(accounts))))
        self.assertEqual(
            [(account["provider"], account["label"]) for account in data["accounts"]],
            [
                ("claude", "bravo"),
                ("claude", "shared"),
                ("codex", "Alpha"),
                ("codex", "shared (Plus)"),
                ("codex", "shared (Team)"),
                ("codex", "zulu"),
            ],
        )
        serialized = json.dumps(data)
        for private_value in ("@", "example.com", "example.org", "secret-"):
            self.assertNotIn(private_value, serialized)

    def test_reads_aliases_from_settings_file(self):
        accounts = [{"provider": "codex", "plan": "plus", "email": "demo-builder@example.com"}]
        with TemporaryDirectory() as directory:
            env_file = Path(directory) / "env"
            with patch.object(settings, "env_path", return_value=env_file), \
                 patch.object(settings, "_startup_env", {}):
                settings.save({"DASH_ACCOUNT_ALIASES": '{"demo-builder":"Build account"}'})
                self.assertEqual(_sanitize(accounts)["accounts"][0]["label"], "Build account")

    def test_missing_email_keeps_existing_plan_labels(self):
        accounts = [
            {"id": "2", "provider": "codex", "plan": "team"},
            {"id": "3", "provider": "codex", "plan": "pro", "email": ""},
            {"id": "1", "provider": "codex", "plan": "team", "signedIn": True},
            {"id": "4", "provider": "codex", "plan": "plus", "email": None},
        ]

        data = _sanitize(accounts)
        self.assertEqual(
            [(account["label"], account["signedIn"]) for account in data["accounts"]],
            [("Plus", False), ("Pro", False), ("Team 1", True), ("Team 2", False)],
        )
