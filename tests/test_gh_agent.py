import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from agent import ao, gh_agent


CHECKOUT = Path(__file__).resolve().parents[1]
REPO = "octocat/hello-world"


def notification(reason="mention"):
    return {
        "id": "123",
        "updated_at": "2020-01-01T00:00:00Z",
        "repository": {"full_name": REPO},
        "subject": {
            "title": "Example task",
            "type": "Issue",
            "url": "https://api.github.com/repos/octocat/hello-world/issues/1",
            "latest_comment_url": "https://api.github.com/repos/octocat/hello-world/issues/comments/42",
        },
        "reason": reason,
    }


def config(**values):
    return gh_agent.DEFAULT_CONFIG | {"github_login": "octocat", "model": "example/reviewer"} | values


class AgentTests(unittest.TestCase):
    def test_import_config_and_poll_are_quiet_without_repositories(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "custom data"
            code = """
from unittest.mock import patch
from agent import ao, gh_agent
assert not gh_agent.ROOT.exists()
with patch("subprocess.run", side_effect=AssertionError("subprocess on idle poll")):
    cfg = gh_agent.load_config()
    gh_agent.cmd_poll(cfg)
assert ao.REGISTRY.parent == gh_agent.ROOT
assert cfg["repos"] == cfg["write_repos"] == cfg["post_repos"] == []
assert cfg["mode"] == "draft"
"""
            subprocess.run([sys.executable, "-c", code], cwd=CHECKOUT, check=True,
                           env={**os.environ, "HOME": temp, "GH_AGENT_HOME": str(root)})
            self.assertEqual(root.joinpath("config.json").stat().st_mode & 0o777, 0o600)

    def test_configured_login_wins_and_cli_login_is_cached(self):
        gh_agent._cli_login.cache_clear()
        self.addCleanup(gh_agent._cli_login.cache_clear)
        with patch.object(gh_agent.settings, "get", return_value=""), \
             patch.object(gh_agent, "gh_json", return_value={"login": "octocat"}) as gh:
            self.assertEqual(gh_agent.github_login({"github_login": "example-owner"}), "example-owner")
            gh.assert_not_called()
            self.assertEqual(gh_agent.owner_name({}), "octocat")
            self.assertEqual(gh_agent.trusted_users(REPO, {}), ["octocat"])
            gh.assert_called_once_with(["api", "user"])

    def test_loop_uses_dashboard_identity_as_fallback(self):
        values = {"GITHUB_LOGIN": "octocat", "DASH_OWNER_NAME": "Example Owner"}
        with patch.object(gh_agent.settings, "get", side_effect=values.__getitem__), \
             patch.object(gh_agent, "_cli_login") as cli:
            self.assertEqual(gh_agent.github_login({}), "octocat")
            self.assertEqual(gh_agent.owner_name({}), "Example Owner")
            self.assertEqual(gh_agent.github_login(config(github_login="loop-owner")), "loop-owner")
            self.assertEqual(gh_agent.owner_name(config(owner_name="Loop Owner")), "Loop Owner")
            cli.assert_not_called()

    def test_own_posts_match_current_header_and_legacy_marker(self):
        cfg = config(owner_name="Example Owner", header="**{model} · {owner}'s agent**\n\n",
                     agent_marks=["Prior agent badge"])

        def comment(body, login="OctoCat"):
            return {"body": body, "user": {"login": login}}

        self.assertTrue(gh_agent.is_agent_post(comment(gh_agent.format_header(cfg) + "Response"), cfg))
        self.assertTrue(gh_agent.is_agent_post(comment("**old-model · Example Owner's agent**\n\nResponse"), cfg))
        self.assertTrue(gh_agent.is_agent_post(comment("Prior agent badge\n\nResponse"), cfg))
        self.assertFalse(gh_agent.is_agent_post(comment("Prior agent badge", "another-user"), cfg))
        self.assertFalse(gh_agent.is_agent_post(comment("An ordinary comment"), cfg))

    def test_poll_ignores_older_agent_post_and_recovers_a_missed_mention(self):
        n = notification()
        older = {"body": "Prior agent badge @octocat", "user": {"login": "octocat"}}
        mention_url = "https://api.github.com/repos/octocat/hello-world/issues/comments/41"
        comments = [
            {"url": mention_url, "created_at": "2099-01-01T00:00:00Z",
             "body": "@octocat please review", "user": {"login": "another-user"}},
            older | {"url": n["subject"]["latest_comment_url"], "created_at": "2099-01-02T00:00:00Z"},
        ]
        cfg = config(agent_marks=["Prior agent badge"])
        with patch.object(gh_agent, "gh_json", return_value=older), \
                patch.object(gh_agent, "load_state", return_value={"seen": {}}), \
                patch.object(gh_agent, "run", return_value=json.dumps(comments[1])):
            self.assertIsNone(gh_agent.trigger_key(n, cfg))
        with patch.object(gh_agent, "gh_json", return_value=older), \
                patch.object(gh_agent, "load_state", return_value={"seen": {}}), \
                patch.object(gh_agent, "run", return_value="\n".join(map(json.dumps, comments))):
            self.assertEqual(gh_agent.trigger_key(n, cfg), f"m:{mention_url}")
            self.assertEqual(n["_trigger_comment_url"], mention_url)

    def test_unsupported_read_harness_is_logged_without_checkout(self):
        cfg = config(write_repos=[REPO], agents={"read": {"harness": "codex"}})
        thread = {"repo": REPO, "number": 1, "reason": "mention", "is_pr": False,
                  "meta": {"state": "OPEN"}, "trigger_comment": {"author": "another-user"}}
        with patch.object(gh_agent, "fetch_thread", return_value=thread), \
                patch.object(gh_agent, "prepare_checkout") as checkout, patch.object(gh_agent, "log") as log:
            gh_agent.handle(notification(), cfg)
        checkout.assert_not_called()
        self.assertIn("unsupported harness 'codex'", log.call_args.args[0])

    def test_write_requires_allowed_repository_and_trusted_requester(self):
        cfg = config(write_repos=[REPO], agents={"write": {"harness": "codex", "effort": "medium"}})
        thread = {"repo": REPO, "number": 1, "reason": "mention", "trigger_comment": {"author": "Octocat"}}
        self.assertEqual(gh_agent.checked_role(thread, cfg),
                         ("write", {"harness": "codex", "model": "example/reviewer", "effort": "medium"}))
        self.assertEqual(gh_agent.checked_role(thread | {"repo": "octocat/other"}, cfg)[0], "read")
        self.assertEqual(gh_agent.checked_role(thread, cfg | {"trusted_users": []})[0], "read")

    def test_write_override_routes_to_orchestrator_from_direct_runner(self):
        cfg = config(write_repos=[REPO], agents={"write": {"harness": "codex", "account": "account-id"}})
        thread = {"repo": REPO, "number": 1, "reason": "mention", "is_pr": False,
                  "meta": {"state": "OPEN"}, "trigger_comment": {"author": "octocat"}}
        with patch.object(gh_agent, "fetch_thread", return_value=thread), \
                patch.object(gh_agent, "prepare_checkout", return_value=(Path("checkout"), "sha")) as checkout, \
                patch.object(gh_agent, "pin_checkout"), patch.object(gh_agent, "_work"), \
                patch.object(ao, "session_of", return_value="session"):
            gh_agent.handle(notification(), cfg)
        session = checkout.call_args.args[2]
        self.assertEqual(session["role"], "write")
        self.assertEqual(ao.role_options(session["cfg"], "write")["account"], "account-id")

    def test_review_request_uses_actual_actor(self):
        cfg = config(write_repos=[REPO])
        n = notification("review_requested")
        n["subject"]["type"] = "PullRequest"
        meta = {"author": {"login": "octocat"}}
        event = {"event": "review_requested", "requester": "another-user", "reviewer": "octocat"}
        with patch.object(gh_agent, "gh_json", return_value=meta), \
                patch.object(gh_agent, "run", side_effect=["diff", json.dumps(event)]):
            thread = gh_agent.fetch_thread(n, cfg)
        self.assertEqual(gh_agent.requester(thread), "another-user")
        self.assertFalse(gh_agent.can_write(thread, cfg))
        self.assertTrue(gh_agent.can_write(thread | {"review_requester": "octocat"}, cfg))

    def test_dispatch_uses_repository_script_and_data_home(self):
        n = notification()
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            tasks = root / "tasks"
            with patch.object(gh_agent, "ROOT", root), patch.object(gh_agent, "TASKS", tasks), \
                    patch.object(gh_agent, "log") as log, \
                    patch.object(gh_agent.subprocess, "run", return_value=subprocess.CompletedProcess([], 0)) as run:
                self.assertTrue(gh_agent.dispatch(n))
            command = run.call_args.args[0]
            self.assertIn(f"--setenv=GH_AGENT_HOME={root}", command)
            self.assertIn("--unit=gh-agent-task-octocat-hello-world-1", command)
            self.assertEqual(command[-4:-1], [sys.executable, str(CHECKOUT / "agent/gh_agent.py"), "task"])
            self.assertEqual(json.loads(Path(command[-1]).read_text()), n)
            self.assertEqual(log.call_args.args[0], "started gh-agent-task-octocat-hello-world-1: Example task (mention)")

    def test_existing_draft_and_state_are_read_without_migration(self):
        with tempfile.TemporaryDirectory() as temp:
            state = Path(temp) / "state.json"
            draft = Path(temp) / "legacy.md"
            state.write_text('{"seen": {"123@old": 42}}')
            draft.write_text('<!-- gh-agent {"action": "comment", "number": 1} -->\nLegacy body\n')
            with patch.object(gh_agent, "STATE", state):
                self.assertEqual(gh_agent.load_state(), {"seen": {"123@old": 42}})
            self.assertEqual(gh_agent.read_draft(draft), ({"action": "comment", "number": 1}, "Legacy body"))

    def test_context_rejects_checkout_provided_path(self):
        with tempfile.TemporaryDirectory() as temp:
            checkout = Path(temp) / "checkout"
            checkout.mkdir()
            destination = Path(temp) / "elsewhere"
            destination.mkdir()
            (checkout / ".gh-agent").symlink_to(destination, target_is_directory=True)
            with self.assertRaises(FileExistsError):
                gh_agent.write_context({}, checkout)
            self.assertEqual(list(destination.iterdir()), [])


class OrchestratorTests(unittest.TestCase):
    def test_default_options_keep_existing_model(self):
        self.assertEqual(ao.role_options(config(), "write"), {"harness": "opencode-v2", "model": "example/reviewer"})

    def test_session_sends_overrides_with_default_approval(self):
        cfg = config(agents={"write": {"harness": "codex", "model": "example/model",
                                       "account": "account-id", "effort": "high",
                                       "approvalMode": "bypass-permissions"}})
        options = ao.role_options(cfg, "write")
        with tempfile.TemporaryDirectory() as temp:
            worktrees = Path(temp)
            checkout = worktrees / "project/session"
            checkout.mkdir(parents=True)
            (checkout / ".git").touch()
            with patch.object(ao, "WORKTREES", worktrees), patch.object(ao, "remember") as remember, \
                    patch.object(ao, "call", return_value={"session": {"id": "session", "mode": "chat"}}) as call:
                self.assertEqual(ao.open_session("project", "Title", cfg["model"], {"number": 1},
                                                 role="write", options=options), ("session", checkout))
        self.assertEqual(call.call_args.args[:2], ("POST", "/sessions"))
        self.assertEqual(call.call_args.args[2], {
            "projectId": "project", "harness": "codex", "mode": "chat", "approvalMode": "default",
            "displayName": "Title", "displayNameExplicit": True, "terminateOnPrMerge": False,
            "model": "example/model", "accountId": "account-id", "effort": "high",
        })
        self.assertEqual(remember.call_args.kwargs["labels"], {"number": "1"})

    def test_swarm_inherits_saved_role_overrides_for_existing_callers(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            root.joinpath("config.json").write_text(json.dumps(
                config(agents={"swarm": {"harness": "codex", "model": "example/swarm", "effort": "low"}})))
            checkout = root / "project/session"
            checkout.mkdir(parents=True)
            (checkout / ".git").touch()
            with patch.object(ao, "ROOT", root), patch.object(ao, "WORKTREES", root), patch.object(ao, "remember"), \
                    patch.object(ao, "call", return_value={"session": {"id": "session", "mode": "chat"}}) as call:
                ao.open_session("project", "Swarm", "legacy/model", {"kind": "swarm"})
        payload = call.call_args.args[2]
        self.assertEqual((payload["harness"], payload["model"], payload["effort"]),
                         ("codex", "example/swarm", "low"))

    def test_read_profile_with_shell_permission_is_refused(self):
        deny = {"action": "*", "resource": "*", "effect": "deny"}
        allow_shell = {"action": "shell", "resource": "*", "effect": "allow"}
        subprocess_result = subprocess.CompletedProcess(
            [], 0, json.dumps([{"id": "example-read", "permissions": [deny, allow_shell]}]))
        with patch.object(ao.subprocess, "run", return_value=subprocess_result):
            with self.assertRaisesRegex(ao.Unavailable, "outside its read-only role"):
                ao.profile("example-read", readonly=True)

    def test_older_opencode_drops_permissions_superseded_by_blanket_deny(self):
        old_allow = {"action": "shell", "resource": "*", "effect": "allow"}
        deny = {"action": "*", "resource": "*", "effect": "deny"}
        read = {"action": "read", "resource": "*", "effect": "allow"}
        result = subprocess.CompletedProcess(
            [], 0, json.dumps([{"id": "example-read", "permissions": [old_allow, deny, read]}]))
        with patch.object(ao.subprocess, "run", return_value=result):
            profile = ao.profile("example-read", readonly=True)
        self.assertEqual(ao.opencode_config("opencode", profile["rules"]),
                         {"agent": {"build": {"permission": {"*": {"*": "deny"}, "read": {"*": "allow"}}}}})

    def test_read_harness_is_also_refused_by_adapter(self):
        with patch.object(ao, "call") as call:
            with self.assertRaises(ao.Unavailable):
                ao.open_session("project", "Read", "", {}, role="read", options={"harness": "codex"})
        call.assert_not_called()
