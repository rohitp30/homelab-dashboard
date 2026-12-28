"""Orchestrator (`ao`) client shared by gh_agent.py and the agents dashboard.

Talks to the local daemon's HTTP API (loopback only, no browser Origin header). Each opencode agent profile in
~/.config/opencode/agent runs through its own Orchestrator project: the project's environment carries the
profile's resolved permission rules for OpenCode's "build" agent, which is the one Orchestrator always starts.
Orchestrator has no labels, so session labels are kept in ao-sessions.json under GH_AGENT_HOME.
"""
from __future__ import annotations

import fcntl
import json
import os
import re
import shutil
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path

ROOT = Path(os.environ.get("GH_AGENT_HOME") or Path.home() / "gh-agent").expanduser().resolve()
RUNFILE = Path.home() / ".ao/running.json"
WORKTREES = Path.home() / ".ao/data/worktrees"
REGISTRY = ROOT / "ao-sessions.json"
ANCHORS = ROOT / "work" / "anchors"
OPENCODE = (os.environ.get("GH_AGENT_OPENCODE") or shutil.which("opencode")
            or str(Path.home() / ".opencode/bin/opencode"))
AO = shutil.which("ao") or str(Path.home() / ".local/bin/ao")
HARNESS = "opencode-v2"
OPENCODE_HARNESSES = {"opencode", HARNESS}
# Orchestrator's own CLI and port would let one run start or steer other agents, so gh-agent runs never get them.
NO_AO = [{"action": "shell", "resource": r, "effect": "deny"} for r in
         ("ao", "ao *", "*/ao", "*/ao *", "*; ao *", "*&& ao *", "*| ao *", "*$(ao *", "* ao *", "*\"ao *", "*'ao *", "*:3001*", "*.ao/running.json*")]
NO_AO_NOTE = ("\n\nYou run inside Orchestrator, but its `ao` command and its reporting, review and pull request steps are "
              "switched off for you. Ignore instructions to use them; your final message is the whole result.")
TERMINAL = ("completed", "recovered", "interrupted", "failed", "cancelled")


class Unavailable(RuntimeError):
    """Orchestrator could not be reached, or refused before any work started."""


class ApiError(RuntimeError):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(f"{message} ({code or status})")
        self.status, self.code = status, code


def call(method: str, path: str, body: dict | None = None, timeout: int = 60):
    try:
        port = int(json.loads(RUNFILE.read_text()).get("port") or 3001)
    except (OSError, ValueError):
        port = 3001
    req = urllib.request.Request(f"http://127.0.0.1:{port}/api/v1{path}", method=method,
                                 data=None if body is None else json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    client = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with client.open(req, timeout=timeout) as r:
            raw = r.read()
    except urllib.error.HTTPError as e:
        try:
            j = json.loads(e.read())
        except ValueError:
            j = {}
        raise ApiError(e.code, str(j.get("code") or ""), str(j.get("message") or j.get("error") or e.reason)) from None
    except (OSError, urllib.error.URLError) as e:
        raise Unavailable(f"Orchestrator is not answering: {getattr(e, 'reason', e)}") from None
    return json.loads(raw) if raw else {}


def sess(sid: str) -> str:
    return "/sessions/" + urllib.parse.quote(sid, safe="")


# ---------------------------------------------------------------- registry (labels)

def registry() -> dict:
    try:
        return json.loads(REGISTRY.read_text())
    except (OSError, ValueError):
        return {}


def remember(sid: str, **fields) -> None:
    ROOT.mkdir(mode=0o700, parents=True, exist_ok=True)
    with open(ROOT / "ao-sessions.lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        reg = registry()
        reg[sid] = reg.get(sid, {}) | fields
        tmp = REGISTRY.with_suffix(".tmp")
        tmp.write_text(json.dumps(reg, indent=1))
        os.chmod(tmp, 0o600)
        tmp.replace(REGISTRY)


def session_of(d: Path) -> str | None:
    """The session that owns checkout d."""
    try:
        rel = Path(d).resolve().relative_to(WORKTREES.resolve())
    except ValueError:
        return None
    return rel.parts[1] if len(rel.parts) == 2 else None


# ---------------------------------------------------------------- profiles and projects

def role_options(cfg: dict, role: str, model: str | None = None) -> dict:
    """Resolve configured session options against the original model setting."""
    role_cfg = cfg.get("agents", {}).get(role, {})
    options = {"harness": HARNESS, "model": cfg.get("model", "") if model is None else model}
    for key in ("harness", "model", "account", "effort"):
        if role_cfg.get(key):
            if not isinstance(role_cfg[key], str):
                raise ValueError(f"agents.{role}.{key} must be a string")
            options[key] = role_cfg[key]
    return options


def saved_options(role: str, model: str | None = None) -> dict:
    try:
        cfg = json.loads((ROOT / "config.json").read_text())
    except FileNotFoundError:
        cfg = {}
    return role_options(cfg, role, model)


def opencode_env(cwd: Path) -> dict:
    env = {key: value for key, value in os.environ.items()
           if key not in ("GH_TOKEN", "GITHUB_TOKEN", "GH_ENTERPRISE_TOKEN", "GITHUB_ENTERPRISE_TOKEN", "POKE_API_KEY")}
    return env | {"PWD": str(cwd.resolve()), "OPENCODE_DISABLE_PROJECT_CONFIG": "true"}


def profile(name: str, *, readonly: bool = False) -> dict:
    """Use OpenCode's resolved rules so its home-directory expansion is applied."""
    cwd = Path(__file__).resolve().parent
    p = subprocess.run([OPENCODE, "debug", "agents", "--standalone"], env=opencode_env(cwd),
                       capture_output=True, text=True, timeout=60, cwd=cwd)
    try:
        agents = {a["id"]: a for a in json.loads(p.stdout)} if not p.returncode else {}
    except (ValueError, KeyError, TypeError):
        raise Unavailable("could not read the OpenCode agent profiles") from None
    agent = agents.get(name) or {}
    rules = agent.get("permissions") or []
    deny = {"action": "*", "resource": "*", "effect": "deny"}
    if deny not in rules:
        raise Unavailable(f"opencode profile {name} is missing or is not deny-by-default")
    if readonly:
        verify_readonly(name, rules, deny)
        # OpenCode resolves subagent permissions independently of the parent.
        if name != "gh-agent-reviewer" and any(rule["action"] == "subagent" and rule["effect"] == "allow"
                                               for rule in rules):
            reviewer = agents.get("gh-agent-reviewer") or {}
            verify_readonly("gh-agent-reviewer", reviewer.get("permissions") or [], deny)
    # Rules before the final blanket deny are superseded. Drop them before
    # converting to v1 permission maps, which group rules by action.
    cutoff = max(index for index, rule in enumerate(rules) if rule == deny)
    return {"rules": rules[cutoff:], "system": agent.get("system") or ""}


def verify_readonly(name: str, rules: list[dict], deny: dict) -> None:
    if deny not in rules:
        raise Unavailable(f"opencode profile {name} is missing or is not deny-by-default")
    base = max(i for i, rule in enumerate(rules) if rule == deny)
    safe = {"read", "glob", "grep", "list", "todowrite", "webfetch", "websearch"}
    for rule in rules[base + 1:]:
        if rule["effect"] == "deny" or rule["action"] in safe:
            continue
        if (name != "gh-agent-reviewer" and rule["action"] == "subagent"
                and rule["resource"] == "gh-agent-reviewer" and rule["effect"] == "allow"):
            continue
        raise Unavailable(f"opencode profile {name} grants tools outside its read-only role")


def opencode_config(harness: str, rules: list[dict]) -> dict:
    if harness == HARNESS:
        return {"agents": {"build": {"permissions": rules}}}
    # The older OpenCode harness consumes v1's ordered permission maps.
    permissions = {}
    for rule in rules:
        if "*" in rule["action"] and rule != {"action": "*", "resource": "*", "effect": "deny"}:
            raise Unavailable("this OpenCode profile requires v2 wildcard permission rules")
        action = {"shell": "bash", "subagent": "task"}.get(rule["action"], rule["action"])
        resources = permissions.setdefault(action, {})
        resources.pop(rule["resource"], None)
        resources[rule["resource"]] = rule["effect"]
    return {"agent": {"build": {"permission": permissions}}}


def ensure_project(key: str, path: Path, agent: str, name: str, allow_ao: bool = False,
                   *, role: str | None = None, options: dict | None = None) -> str:
    """Create or refresh the project that runs the chosen harness."""
    role = role or ("swarm" if allow_ao else "write")
    options = saved_options(role) if options is None else options
    harness = options["harness"]
    if role == "read" and harness not in OPENCODE_HARNESSES:
        raise Unavailable("Read-only tasks require an OpenCode harness")
    pid = re.sub(r"[^a-z0-9]+", "-", f"{key}-{agent}".lower()).strip("-")
    env, system = {}, ""
    if harness in OPENCODE_HARNESSES:
        prof = profile(agent, readonly=role == "read")
        rules, system = prof["rules"], prof["system"]
        if role == "swarm":
            old = str(Path.home() / "gh-agent")
            rules = [r | {"resource": str(ROOT) + r["resource"][len(old):]}
                     if r["action"] in ("read", "edit", "external_directory")
                     and (r["resource"] == old or r["resource"].startswith(old + "/")) else r for r in rules]
            system += f"\nThe agent data directory is {ROOT}."
        if not allow_ao:
            rules = [*rules, *NO_AO]
        env = {"OPENCODE_CONFIG_CONTENT": json.dumps(opencode_config(harness, rules)),
               "OPENCODE_DISABLE_PROJECT_CONFIG": "true"}
    if not allow_ao:
        system += NO_AO_NOTE
    config = {"defaultBranch": "auto", "env": env, "agentRules": system,
              "worker": {"agent": harness},
              "autoReview": False, "autoInjectCI": False, "autoInjectReview": False, "terminateOnPrMerge": False,
              "attribution": {"disableCommitTrailer": True, "disablePRFooter": True}}
    if not run_git(["remote"], path).strip():
        config["defaultBranch"] = run_git(["rev-parse", "--abbrev-ref", "HEAD"], path).strip()
    try:
        call("GET", f"/projects/{pid}")
    except ApiError as e:
        if e.status != 404:
            raise
        call("POST", "/projects", {"path": str(path), "projectId": pid, "name": name})
    call("PUT", f"/projects/{pid}", {"displayName": name, "config": config})
    if harness in OPENCODE_HARNESSES:
        got = call("GET", f"/projects/{pid}")
        if ((got.get("project") or {}).get("config") or {}).get("env") != env:
            raise Unavailable(f"project {pid} did not keep the {agent} permission rules")
    return pid


def run_git(args: list[str], cwd: Path) -> str:
    p = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, timeout=300)
    if p.returncode:
        raise RuntimeError(f"git {args[0]} failed: {p.stderr.strip()[:300]}")
    return p.stdout


def repo_anchor(base: Path, agent: str) -> Path:
    """One folder per repo and profile, because Orchestrator allows one project per path. Shares base's git data."""
    d = ANCHORS / f"{base.name}--{agent}"
    if not (d / ".git").exists():
        d.parent.mkdir(parents=True, exist_ok=True)
        run_git(["worktree", "add", "--quiet", "--detach", "--no-checkout", str(d), "origin/HEAD"], base)
    return d


def scratch_anchor(name: str) -> Path:
    """An empty local repository for agents that do not work on a checkout (the Swarm chat)."""
    d = ANCHORS / name
    if not (d / ".git").exists():
        d.mkdir(parents=True, exist_ok=True)
        run_git(["init", "-q", "-b", "main"], d)
        run_git(["-c", "commit.gpgsign=false", "-c", "user.name=gh-agent", "-c", "user.email=gh-agent@localhost",
                 "commit", "-q", "--allow-empty", "-m", "Empty workspace"], d)
    return d


# ---------------------------------------------------------------- sessions

def open_session(pid: str, title: str, model: str, labels: dict, *,
                 role: str | None = None, options: dict | None = None) -> tuple[str, Path]:
    """Start an idle session. The caller prepares the checkout before send()."""
    role = role or ("swarm" if labels.get("kind") == "swarm" else "write")
    options = saved_options(role, model) if options is None else options
    harness = options["harness"]
    if role == "read" and harness not in OPENCODE_HARNESSES:
        raise Unavailable("Read-only tasks require an OpenCode harness")
    payload = {"projectId": pid, "harness": harness, "mode": "chat", "approvalMode": "default",
               "displayName": title[:100], "displayNameExplicit": True, "terminateOnPrMerge": False}
    for key, field in (("model", "model"), ("account", "accountId"), ("effort", "effort")):
        if options.get(key):
            payload[field] = options[key]
    r = call("POST", "/sessions", payload, timeout=180)
    session = r["session"]
    sid = session["id"]
    d = WORKTREES / pid / sid
    if (session.get("harness", harness) != harness or session.get("mode") != "chat"
            or not (d / ".git").exists()):
        close(sid)
        raise Unavailable(f"session {sid} did not start as a chat with its own checkout")
    remember(sid, title=title, labels={k: str(v) for k, v in labels.items()}, created=time.time())
    return sid, d


def send(sid: str, text: str) -> str:
    """Queue a message as its own turn; returns the turn id."""
    return call("POST", f"{sess(sid)}/conversation/messages", {"text": text}, timeout=120)["turnId"]


def conversation(sid: str, whole: bool = False) -> dict:
    """The newest 200 rows, or every row with whole=True."""
    conv = page = call("GET", f"{sess(sid)}/conversation")
    while whole and page.get("hasMoreBefore") and page.get("oldestSequence"):
        page = call("GET", f"{sess(sid)}/conversation?beforeSequence={page['oldestSequence']}")
        for k in ("messages", "activities"):
            conv[k] = (page.get(k) or []) + (conv.get(k) or [])
    return conv


def rows(conv: dict) -> list[dict]:
    return sorted((conv.get("messages") or []) + (conv.get("activities") or []), key=lambda x: x.get("sequence") or 0)


def busy(conv: dict) -> bool:
    return any(t.get("state") == "running" for t in conv.get("turns") or [])


def interrupt(sid: str) -> None:
    call("POST", f"{sess(sid)}/conversation/interrupt", {})


def steer(sid: str, text: str, behavior: str) -> str:
    """steer: into the running turn; queue: after it; interrupt: stop it first. Idle agents just get the message."""
    conv = conversation(sid)
    if busy(conv) and behavior == "steer":
        try:
            call("POST", f"{sess(sid)}/conversation/steer", {"text": text})
        except ApiError as e:
            if e.code == "CHAT_STEER_UNCERTAIN":
                raise RuntimeError("The agent may not have seen that message. If it is waiting on a permission, "
                                   "answer that first; otherwise send it as Next turn.") from None
            raise
        return "running"
    if busy(conv) and behavior == "interrupt":
        interrupt(sid)
        for _ in range(20):
            if not busy(conversation(sid)):
                break
            time.sleep(0.5)
    send(sid, text)
    return "running"


def pending(conv: dict) -> list[dict]:
    return [a for a in conv.get("activities") or [] if a.get("activityKind") == "approval" and a.get("status") == "pending"]


def answer(sid: str, allow: bool, request_id: str | None = None) -> int:
    """Allow once or deny one pending request, or every one when request_id is empty."""
    asks = [a for a in pending(conversation(sid)) if not request_id or a.get("requestId") == request_id]
    if not asks:
        raise LookupError("that request is no longer waiting")
    for a in asks:
        want = "allow_once" if allow else "reject_once"
        choice = next((d["id"] for d in (a.get("detail") or {}).get("decisions") or [] if d.get("kind") == want), None)
        if choice is None:
            raise RuntimeError(f"this request offers no {want.replace('_', ' ')} answer")
        call("POST", f"{sess(sid)}/conversation/approvals/{urllib.parse.quote(a['requestId'], safe='')}/resolve",
             {"decisionId": choice})
    return len(asks)


def close(sid: str) -> None:
    subprocess.run([AO, "session", "kill", sid], capture_output=True, text=True, timeout=120)


def run_turn(sid: str, text: str, timeout: float) -> tuple[str, str, list[dict]]:
    """Send text and wait for that turn. Returns (state, last assistant text, the turn's rows)."""
    turn = send(sid, text)
    deadline, misses = time.time() + timeout, 0
    while True:
        time.sleep(3)
        try:
            conv = conversation(sid)
            misses = 0
        except (Unavailable, ApiError):  # e.g. the daemon restarting; the agent itself keeps running
            misses += 1
            if misses > 40:
                raise RuntimeError(f"lost contact with Orchestrator while {sid} was running") from None
            continue
        state = next((t["state"] for t in conv.get("turns") or [] if t["id"] == turn), "queued")
        if state in TERMINAL:
            mine = [r for r in rows(conversation(sid, whole=True)) if r.get("turnId") == turn]
            said = [r["text"] for r in mine if r.get("role") == "assistant" and (r.get("text") or "").strip()]
            return state, (said[-1].strip() if said else ""), mine
        if time.time() > deadline:
            try:
                interrupt(sid)
            except (Unavailable, ApiError):
                pass
            return "timed_out", "", []


def shell_event(row: dict) -> dict | None:
    """A command row in the shape `opencode run --format json` prints, which agent_workflow already reads."""
    if row.get("activityKind") != "command":
        return None
    d = row.get("detail") or {}
    out = "".join(str((c.get("content") or {}).get("text") or "") for c in d.get("content") or [] if isinstance(c, dict))
    return {"part": {"tool": "bash", "state": {"status": row.get("status"), "input": {"command": d.get("command")},
                                                "metadata": {"exit": d.get("exitCode", row.get("status"))},
                                                "output": out or str(d.get("output") or "")}}}


def agents() -> list[dict]:
    """Every session, live or ended, with the labels gh-agent and the dashboard gave it."""
    reg, out = registry(), []
    for s in call("GET", "/sessions").get("sessions") or []:
        mine = reg.get(s["id"], {})
        state = (s.get("activity") or {}).get("state")
        if s.get("isTerminated"):
            status = "closed"
        elif s.get("status") in ("failed", "error"):
            status = "error"
        elif state in ("active", "working", "busy", "running", "waiting_input", "blocked"):
            status = "running"
        else:
            status = "idle"
        out.append({"id": s["id"], "shortId": s["id"], "name": mine.get("title") or s.get("displayName"),
                    "status": status, "waiting": state in ("waiting_input", "blocked") and not s.get("isTerminated"),
                    "labels": mine.get("labels") or {}, "createdAt": s.get("createdAt"),
                    "updatedAt": s.get("lastEventAt") or s.get("updatedAt"),
                    "provider": s.get("model") or s.get("harness"), "harness": s.get("harness"),
                    "lastUserMessageAt": s.get("lastUserMessageAt"), "archivedAt": None})
    return out


def prune(keep_seconds: float, is_busy=lambda labels: False) -> list[str]:
    """End gh-agent's own sessions untouched for keep_seconds. Dashboard chats and other sessions are left alone."""
    gone = []
    for a in agents():
        lb = a["labels"]
        if lb.get("source") != "gh-agent" or a["status"] != "idle" or is_busy(lb):
            continue
        last = datetime.fromisoformat(re.sub(r"(\.\d{6})\d+", r"\1", a["updatedAt"].replace("Z", "+00:00"))).timestamp()
        if time.time() - last > keep_seconds:
            close(a["id"])
            gone.append(a["id"])
    return gone
