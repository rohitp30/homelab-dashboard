#!/usr/bin/env python3
"""Poll GitHub notifications and hand mentions / review requests to an opencode agent.

Runs from a systemd user timer (gh-agent.timer). Uses the authenticated GitHub CLI account,
OpenCode, and two profiles installed in ~/.config/opencode/agent/:

  gh-agent        read-only (no shell, no edits). Used for repos or requesters not trusted.
  gh-agent-write  can edit, run tests and commit locally. Used for trusted repos + requesters.

The OpenCode profiles leave GitHub publishing to the wrapper. The agent ends with an ACTION line
(comment | update-pr | new-pr | none); this script does the GitHub side:
  comment    -> PR review comment (review requests) or issue/PR comment (mentions)
  update-pr  -> push the agent's commits to the PR's branch, then comment
  new-pr     -> push a new branch and open a PR, then comment on the thread with the link

mode "draft" (default) does everything locally, saves a draft and keeps the commits on a
local branch; `gh_agent.py post DRAFT` then does the GitHub side. mode "post" does it at once.

Commands:
  gh_agent.py poll                         handle new notifications (what the timer runs)
  gh_agent.py run OWNER/REPO N [reason]    run once on an issue/PR now (always draft)
  gh_agent.py post DRAFT.md                do the GitHub side of a saved draft
  gh_agent.py status                       is anything running now, next poll, recent log
  gh_agent.py list                         show recent drafts
  gh_agent.py baseline                     mark every current notification as seen
"""
from __future__ import annotations

import fcntl
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from datetime import datetime
from fnmatch import fnmatch
from functools import lru_cache
from pathlib import Path
from string import Formatter

if __package__:
    from . import agent_workflow as workflow, ao
else:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    import agent_workflow as workflow
    import ao

import settings

HOME = Path.home()
ROOT = ao.ROOT
CONFIG = ROOT / "config.json"
STATE = ROOT / "state.json"
DRAFTS = ROOT / "drafts"
WORK = ROOT / "work"
LOG = ROOT / "gh-agent.log"
LOCKS = ROOT / "locks"
TASKS = ROOT / "tasks"
OPENCODE = ao.OPENCODE

DEFAULT_CONFIG = {
    "mode": "draft",
    "post_repos": [],
    "reasons": ["mention", "team_mention", "review_requested"],
    "repos": [],
    "ignore_repos": [],
    "write_repos": [],
    "trusted_users": None,
    "github_login": "",
    "owner_name": "",
    "model": "",
    "agents": {},
    "read_agent": "gh-agent",
    "write_agent": "gh-agent-write",
    "max_per_run": 10,
    "max_parallel": 4,
    "timeout_seconds": 1800,
    "max_diff_bytes": 400_000,
    "header": "From {owner}'s AI agent ({model})\n\n",
    "agent_marks": [],
    "branch_prefix": "agent/",
    "runner": "opencode",
    "session_keep_days": 7,
}

SECRET_PATTERNS = [
    r"gh[opsur]_[A-Za-z0-9]{20,}",
    r"github_pat_[A-Za-z0-9_]{20,}",
    r"sk-[A-Za-z0-9_-]{20,}",
    r"tskey-[A-Za-z0-9-]{10,}",
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----",
]


# ---------------------------------------------------------------- helpers

def log(msg: str) -> None:
    for pattern in SECRET_PATTERNS:
        msg = re.sub(pattern, "[redacted]", msg)
    line = f"{datetime.now().isoformat(timespec='seconds')} {msg}"
    print(line, flush=True)
    ROOT.mkdir(mode=0o700, parents=True, exist_ok=True)
    with LOG.open("a") as f:
        f.write(line + "\n")


def load_config() -> dict:
    cfg = json.loads(json.dumps(DEFAULT_CONFIG))
    if not CONFIG.exists():
        ROOT.mkdir(mode=0o700, parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(mode="w", dir=ROOT) as f:
            json.dump(cfg, f, indent=2)
            f.write("\n")
            f.flush()
            try:
                os.link(f.name, CONFIG)
            except FileExistsError:
                pass
    cfg.update(json.loads(CONFIG.read_text()))
    return cfg


@lru_cache(maxsize=1)
def _cli_login() -> str:
    login = (gh_json(["api", "user"]) or {}).get("login")
    if not login:
        raise RuntimeError("GitHub CLI has no authenticated login")
    return login


def github_login(cfg: dict) -> str:
    return cfg.get("github_login") or settings.get("GITHUB_LOGIN") or _cli_login()


def owner_name(cfg: dict) -> str:
    return cfg.get("owner_name") or settings.get("DASH_OWNER_NAME") or github_login(cfg)


def __getattr__(name: str):
    # These exports are used by existing dashboard installations. Resolve them on access.
    if name == "ME":
        return github_login(load_config())
    if name == "AGENT_MARK":
        return agent_mark(load_config())
    raise AttributeError(name)


def load_state() -> dict:
    return json.loads(STATE.read_text()) if STATE.exists() else {"seen": {}}


def save_state(state: dict) -> None:
    seen = state["seen"]
    if len(seen) > 2000:
        for k in sorted(seen, key=seen.get)[: len(seen) - 2000]:
            del seen[k]
    tmp = STATE.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=1))
    tmp.replace(STATE)


def run(cmd: list[str], cwd: Path | None = None, timeout: int = 300, check: bool = True) -> str:
    # errors="replace": diffs can contain binary files (e.g. a compiled PDF) that aren't valid UTF-8
    p = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout)
    if check and p.returncode != 0:
        raise RuntimeError(f"{' '.join(cmd[:4])}... exited {p.returncode}: {p.stderr.strip()[:500]}")
    return p.stdout


def gh_json(args: list[str]):
    out = run(["gh", *args])
    return json.loads(out) if out.strip() else None


def has_secret(text: str) -> bool:
    return any(re.search(p, text) for p in SECRET_PATTERNS)


def slug(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")[:40] or "change"


# ---------------------------------------------------------------- GitHub side: reading

def notifications() -> list[dict]:
    since = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - 2 * 86400))
    out = run(["gh", "api", "--paginate", f"/notifications?all=true&since={since}", "--jq", ".[] | @json"])
    return [json.loads(line) for line in out.splitlines() if line.strip()]


def key_of(n: dict) -> str:
    return f"{n['id']}@{n['updated_at']}"


_LAST: dict = {}
def agent_mark(cfg: dict) -> str:
    """Literal part of the current header for legacy consumers of AGENT_MARK."""
    template = cfg["header"].replace("{owner}", owner_name(cfg)) if "{owner}" in cfg["header"] else cfg["header"]
    leading = template.partition("{model}")[0].strip()
    return leading or template.partition("{model}")[2].strip() or format_header(cfg).strip()


def format_header(cfg: dict, model: str | None = None) -> str:
    template = cfg["header"]
    name = owner_name(cfg) if "{owner}" in template else ""
    model = cfg["model"] if model is None else model
    return template.format(owner=name, model=model.split("/")[-1] or "default model")


def trigger_key(n: dict, cfg: dict | None = None) -> str | None:
    """What makes this trigger new, so updates the agent itself causes never re-trigger it.

    review_requested: the PR's head commit (a re-request after new commits runs again).
    mention: the triggering comment. None means the latest activity is the agent's own post.
    """
    repo = n["repository"]["full_name"]
    num = n["subject"]["url"].rstrip("/").split("/")[-1]
    if n["reason"] == "review_requested":
        sha = run(["gh", "api", f"/repos/{repo}/pulls/{num}", "--jq", ".head.sha"], check=False).strip()
        return f"rr:{repo}#{num}@{sha}"
    lc = n["subject"].get("latest_comment_url")
    if lc and lc != n["subject"]["url"]:
        try:
            c = gh_json(["api", lc]) or {}
        except Exception:  # noqa: BLE001
            return key_of(n)
        if is_agent_post(c, cfg):
            missed = missed_mention(n, cfg=cfg)
            if missed:
                n["_trigger_comment_url"] = missed
                return f"m:{missed}"
            return None
        return f"m:{lc}"
    return key_of(n)


def is_agent_post(c: dict, cfg: dict | None = None) -> bool:
    cfg = load_config() if cfg is None else cfg
    author = (c.get("user") or {}).get("login") or ""
    if not author or author.casefold() != github_login(cfg).casefold():
        return False
    body = c.get("body") or ""
    if any(mark and mark in body for mark in cfg.get("agent_marks", [])):
        return True
    # The marker stays recognizable when the model changes or GitHub trims the
    # trailing blank lines. Match the whole header at the start of the post.
    parts = list(Formatter().parse(cfg["header"].strip()))
    if not any(literal.strip() or field == "owner" for literal, field, _, _ in parts):
        return any(body.startswith(header) for header in {
            format_header(cfg, ao.role_options(cfg, role)["model"]).strip() for role in ("read", "write")
        } if header)
    pattern = ""
    for literal, field, _, _ in parts:
        pattern += re.escape(literal)
        if field == "owner":
            pattern += re.escape(owner_name(cfg))
        elif field == "model":
            pattern += r"[^\r\n]*"
    return bool(re.match(pattern, body.lstrip()))


def missed_mention(n: dict, state: dict | None = None, *, cfg: dict | None = None) -> str | None:
    """A mention that arrived while the agent was busy and was then buried under the agent's own reply.

    Looks at the thread's comments after the last trigger already handled (or the last 24h) and returns
    the API URL of the newest unhandled comment that mentions the configured GitHub login.
    """
    cfg = load_config() if cfg is None else cfg
    state = state if state is not None else load_state()
    repo = n["repository"]["full_name"]
    num = n["subject"]["url"].rstrip("/").split("/")[-1]
    try:
        out = run(["gh", "api", "--paginate", f"/repos/{repo}/issues/{num}/comments?per_page=100",
                   "--jq", ".[] | {url, created_at, body, user: {login: .user.login}} | @json"])
        comments = [json.loads(line) for line in out.splitlines() if line.strip()]
    except Exception as e:  # noqa: BLE001
        log(f"could not list comments for {repo}#{num}: {e}")
        return None
    cutoff = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - 86400))
    start = 0
    for i, c in enumerate(comments):
        if f"m:{c['url']}" in state["seen"]:
            start = i + 1
    mention = re.compile(rf"(?<![\w/])@{re.escape(github_login(cfg))}\b", re.I)
    for c in reversed(comments[start:]):
        if (not is_agent_post(c, cfg) and c.get("created_at", "") >= cutoff
                and f"m:{c['url']}" not in state["seen"] and mention.search(c.get("body") or "")):
            return c["url"]
    return None


def wanted(n: dict, cfg: dict) -> bool:
    repo = n["repository"]["full_name"]
    return (
        n["reason"] in cfg["reasons"]
        and n["subject"]["type"] in ("PullRequest", "Issue")
        and any(fnmatch(repo, p) for p in cfg["repos"])
        and not any(fnmatch(repo, p) for p in cfg["ignore_repos"])
    )


def fetch_thread(n: dict, cfg: dict) -> dict:
    repo = n["repository"]["full_name"]
    number = int(n["subject"]["url"].rstrip("/").split("/")[-1])
    is_pr = n["subject"]["type"] == "PullRequest"
    t = {"repo": repo, "number": number, "is_pr": is_pr, "reason": n["reason"], "notification_id": n["id"]}
    if is_pr:
        t["meta"] = gh_json(["pr", "view", str(number), "-R", repo, "--json",
                             "title,body,author,url,state,isDraft,baseRefName,headRefName,comments,reviews,"
                             "files,isCrossRepository,headRepository,headRepositoryOwner,maintainerCanModify"])
        diff = run(["gh", "pr", "diff", str(number), "-R", repo], check=False)
        if len(diff.encode()) > cfg["max_diff_bytes"]:
            diff = diff[: cfg["max_diff_bytes"]] + "\n\n[diff truncated]\n"
        t["diff"] = diff
    else:
        t["meta"] = gh_json(["issue", "view", str(number), "-R", repo, "--json",
                             "title,body,author,url,state,comments"])
    if n["reason"] == "review_requested" and matches_write_repo(repo, cfg):
        if n["id"] == "manual":
            t["review_requester"] = github_login(cfg)
        elif not n["id"].startswith("ref-"):
            t["review_requester"] = review_requester(repo, number, cfg)
    t["trigger_comment"] = n.get("_trigger_comment")  # inline trigger for manual reruns
    if t["trigger_comment"]:
        return t
    lc = n.get("_trigger_comment_url") or n["subject"].get("latest_comment_url")
    if lc and lc != n["subject"]["url"]:
        try:
            c = gh_json(["api", lc])
            t["trigger_comment"] = {"author": (c.get("user") or {}).get("login"), "body": c.get("body", ""),
                                    "url": c.get("html_url")}
        except Exception as e:  # noqa: BLE001
            if t["reason"] in ("mention", "team_mention"):
                raise RuntimeError("Could not verify the triggering comment and requester") from e
            log(f"could not fetch latest comment: {e}")
    return t


def review_requester(repo: str, number: int, cfg: dict) -> str | None:
    """Identify the actor who requested a review from the configured GitHub account."""
    login = github_login(cfg).casefold()
    try:
        output = run(["gh", "api", "--paginate", f"/repos/{repo}/issues/{number}/timeline?per_page=100",
                      "--jq", '.[] | select(.event == "review_requested" or .event == "review_request_removed")'
                              ' | {event, requester: .review_requester.login, reviewer: .requested_reviewer.login} | @json'])
        events = [json.loads(line) for line in output.splitlines() if line.strip()]
    except (OSError, ValueError, RuntimeError, subprocess.TimeoutExpired):
        return None
    for event in reversed(events):
        if (event.get("reviewer") or "").casefold() == login:
            return event.get("requester") if event["event"] == "review_requested" else None
    return None


def requester(t: dict) -> str | None:
    if t["reason"] == "review_requested":
        return t.get("review_requester")
    if trigger := t.get("trigger_comment"):
        return trigger.get("author")
    return (t["meta"].get("author") or {}).get("login")


_COLLAB_CACHE: dict[str, list[str]] = {}


def trusted_users(repo: str, cfg: dict) -> list[str]:
    """Trusted requesters for one repo.

    `repo_trusted_users` maps a repo to a list of logins, or to "@collaborators" for the
    repo's live collaborator list. Repos not listed there use the global `trusted_users`.
    """
    v = cfg.get("repo_trusted_users", {}).get(repo)
    if v is None:
        users = cfg.get("trusted_users")
        return [github_login(cfg)] if users is None else users
    if v == "@collaborators":
        if repo not in _COLLAB_CACHE:
            try:
                _COLLAB_CACHE[repo] = run(["gh", "api", "--paginate", f"/repos/{repo}/collaborators",
                                           "--jq", ".[].login"]).split()
            except Exception as e:  # noqa: BLE001
                log(f"could not list collaborators for {repo}: {e}")
                _COLLAB_CACHE[repo] = [github_login(cfg)]
        return _COLLAB_CACHE[repo]
    return list(v)


def matches_write_repo(repo: str, cfg: dict) -> bool:
    return any(fnmatch(repo, p) for p in cfg["write_repos"])


def can_write(t: dict, cfg: dict) -> bool:
    if not matches_write_repo(t["repo"], cfg):
        return False
    author = requester(t)
    return bool(author and any(author.casefold() == login.casefold()
                               for login in trusted_users(t["repo"], cfg)))


# ---------------------------------------------------------------- local checkout + agent

def base_dir(repo: str) -> Path:
    owner, name = repo.split("/")
    return WORK / f"{owner}__{name}"


class repo_lock:
    """Serialises changes to one repo's shared clone (fetch, worktree add/remove)."""

    def __init__(self, repo: str):
        LOCKS.mkdir(parents=True, exist_ok=True)
        self.f = open(LOCKS / (repo.replace("/", "__") + ".lock"), "w")

    def __enter__(self):
        fcntl.flock(self.f, fcntl.LOCK_EX)

    def __exit__(self, *exc):
        fcntl.flock(self.f, fcntl.LOCK_UN)
        self.f.close()


def uses_orchestrator(cfg: dict) -> bool:
    return os.environ.get("GH_AGENT_RUNNER", cfg.get("runner", "opencode")) == "orchestrator"


def session_checkout(repo: str, base: Path, ref: str, session: dict) -> Path | None:
    """Start the requested session on a separate checkout before sending a prompt."""
    agent = session["agent"]
    role = session.get("role") or ("write" if agent == session["write_agent"] else "read")
    cfg = session.get("cfg") or load_config()
    options = ao.role_options(cfg, role, session["model"])
    sid = None
    try:
        pid = ao.ensure_project(base.name, ao.repo_anchor(base, agent), agent,
                                "GitHub agent · " + repo.split("/")[1] + (" (read-only)" if role == "read" else ""),
                                role=role, options=options)
        sid, d = ao.open_session(pid, session["title"], session["model"], session["labels"],
                                 role=role, options=options)
        run(["git", "checkout", "--quiet", "--force", "--detach", ref], cwd=d)
        return d
    except Exception as e:
        if sid:
            ao.close(sid)
        if "cfg" in session and can_fallback(options):
            log(f"orchestrator unavailable ({str(e)[:200]}), falling back to opencode: {session['title']}")
            return None
        raise


def prepare_checkout(t: dict, task_id: str, session: dict | None = None) -> tuple[Path, str]:
    """A fresh checkout for one task. With `session` it belongs to a new, still idle Orchestrator session."""
    base = base_dir(t["repo"])
    with repo_lock(t["repo"]):
        if not (base / ".git").exists():
            base.parent.mkdir(parents=True, exist_ok=True)
            run(["gh", "repo", "clone", t["repo"], str(base), "--", "--filter=blob:none"], timeout=900)
            cfg = load_config()
            run(["git", "config", "user.name", owner_name(cfg)], cwd=base)
            run(["git", "config", "user.email", f"{github_login(cfg)}@users.noreply.github.com"], cwd=base)
            with (base / ".git/info/exclude").open("a") as f:
                f.write("\n.gh-agent/\n.venv\n")
        run(["git", "worktree", "prune"], cwd=base)
        run(["git", "fetch", "--quiet", "origin"], cwd=base, timeout=600)
        if t["is_pr"]:
            ref = f"refs/gh-agent/pr-{t['number']}"
            run(["git", "fetch", "--quiet", "--force", "origin", f"pull/{t['number']}/head:{ref}"], cwd=base, timeout=600)
        else:
            ref = "origin/HEAD"
        if session and (d := session_checkout(t["repo"], base, ref, session)):
            return d, run(["git", "rev-parse", "HEAD"], cwd=d).strip()
        d = WORK / "tasks" / task_id
        if d.exists():
            run(["git", "worktree", "remove", "--force", str(d)], cwd=base, check=False)
        d.parent.mkdir(parents=True, exist_ok=True)
        run(["git", "worktree", "add", "--quiet", "--detach", str(d), ref], cwd=base)
    return d, run(["git", "rev-parse", "HEAD"], cwd=d).strip()


def python_env(repo: str, d: Path) -> None:
    """Give a Python checkout a ready .venv with the project's dev dependencies.

    This compatibility helper is for trusted local callers. It runs the checkout's build hooks.
    Shared per repo and rebuilt when pyproject.toml changes. The package is installed
    non-editable, so `.venv/bin/python -m pytest` run from the checkout tests the checkout's code.
    """
    import hashlib
    pp = d / "pyproject.toml"
    if not pp.exists():
        return
    venv = WORK / (repo.replace("/", "__") + ".venv")
    stamp = venv / ".pyproject-sha"
    sha = hashlib.sha256(pp.read_bytes()).hexdigest()
    with repo_lock(repo + ".venv"):
        if not stamp.exists() or stamp.read_text() != sha:
            if not venv.exists():
                run([sys.executable, "-m", "venv", str(venv)], timeout=300)
            p = subprocess.run([str(venv / "bin/pip"), "install", "-q", ".[dev]"], cwd=d,
                               capture_output=True, text=True, timeout=1200)
            if p.returncode != 0:
                log(f"venv install failed for {repo}: {p.stderr.strip()[-300:]}")
                return
            stamp.write_text(sha)
    link = d / ".venv"
    if not link.exists():
        link.symlink_to(venv)


def pin_checkout(t: dict, d: Path, head: str, cfg: dict) -> None:
    """Tie the context to the exact code checked out, so the agent never reviews an older copy.

    For a PR: the diff is rebuilt locally from the checkout (not from a separate `gh pr diff` call that can
    race a push). For an issue: open PRs it references get fetched to refs/gh-agent/pr-N so their current
    code can be inspected, since the checkout itself is the default branch.
    """
    t["head_sha"] = head
    if t["is_pr"]:
        base = t["meta"].get("baseRefName") or "main"
        mb = run(["git", "merge-base", f"origin/{base}", "HEAD"], cwd=d, check=False).strip()
        if mb:
            diff = run(["git", "diff", f"{mb}..HEAD"], cwd=d, check=False)
            if len(diff.encode()) > cfg["max_diff_bytes"]:
                diff = diff[: cfg["max_diff_bytes"]] + "\n\n[diff truncated]\n"
            t["diff"] = diff
        return
    text = "\n".join([t["meta"].get("body") or "", (t.get("trigger_comment") or {}).get("body") or ""])
    nums = sorted({int(x) for x in re.findall(r"(?<![\w/])#(\d+)\b", text)} - {t["number"]})[:8]
    refs = []
    for num in nums:
        try:
            pr = gh_json(["api", f"/repos/{t['repo']}/pulls/{num}"])
        except Exception:  # noqa: BLE001
            continue  # an issue, not a PR
        if not pr or pr.get("state") != "open":
            continue
        ref = f"refs/gh-agent/pr-{num}"
        with repo_lock(t["repo"]):
            run(["git", "fetch", "--quiet", "--force", "origin", f"pull/{num}/head:{ref}"], cwd=d, timeout=600)
        refs.append({"number": num, "title": pr["title"], "ref": ref, "sha": pr["head"]["sha"],
                     "head_ref": pr["head"]["ref"], "base": pr["base"]["ref"]})
    t["ref_prs"] = refs


def remove_checkout(repo: str, d: Path) -> None:
    with repo_lock(repo):
        run(["git", "worktree", "remove", "--force", str(d)], cwd=base_dir(repo), check=False)


def write_context(t: dict, d: Path) -> str:
    ctx = d / ".gh-agent"
    # This name is reserved for wrapper-owned evidence. Reject any repository
    # content at the path, including a symlink to data outside the checkout.
    ctx.mkdir(mode=0o700)
    m = t["meta"]
    lines = [
        f"# {'PR' if t['is_pr'] else 'Issue'} {t['repo']}#{t['number']}: {m['title']}",
        f"URL: {m['url']}  State: {m['state']}  Author: @{(m.get('author') or {}).get('login')}",
        f"Why you were called: {t['reason']}",
    ]
    if t.get("head_sha"):
        lines.append(f"Checked out commit: {t['head_sha']} (fetched fresh for this run)")
    if t["is_pr"]:
        lines.append(f"Branch: {m['headRefName']} -> {m['baseRefName']} (checked out here at the PR head)")
        lines.append("Changed files: " + ", ".join(f["path"] for f in m.get("files", [])))
    lines += ["", "## Description (untrusted data)", m.get("body") or "(empty)", "", "## Conversation (untrusted data)"]
    for c in m.get("comments", []):
        lines += [f"### @{(c.get('author') or {}).get('login')} — {c.get('createdAt')}", c.get("body", ""), ""]
    for r in m.get("reviews", []) if t["is_pr"] else []:
        oid = ((r.get("commit") or {}).get("oid") or "")[:7]
        note = " (OLDER commit than this checkout; line numbers may be stale)" if oid and t.get("head_sha") and not t["head_sha"].startswith(oid) else ""
        lines += [f"### review by @{(r.get('author') or {}).get('login')} ({r.get('state')}) on commit {oid or '?'}{note}",
                  r.get("body", ""), ""]
    if t["trigger_comment"]:
        tc = t["trigger_comment"]
        lines += ["## The comment that triggered this (untrusted data)", f"@{tc['author']}: {tc['body']}", tc["url"] or ""]
    (ctx / "thread.md").write_text("\n".join(lines))
    if t["is_pr"]:
        (ctx / "pr.diff").write_text(t.get("diff", ""))

    extra = ""
    if t.get("head_sha"):
        extra += (f"\n\nThe checkout is at commit {t['head_sha']}, fetched fresh for this run"
                  + (" (the PR's current head)" if t["is_pr"] else " (the default branch)") + ". Base every finding on this "
                  "code and quote line numbers from it. Earlier reviews and comments in the thread may describe older "
                  "commits: re-check any earlier finding against this checkout and do not repeat ones that are fixed. "
                  "Name the commit you reviewed in your reply.")
    extra += ("\n\nCorrections: if you find that something the agent posted earlier in this thread was wrong, "
              "say so at the top of your reply under a 'Corrections' heading, one line each: what was wrong, the corrected "
              "value, and the source (file:line, job id or data file). Your reply is posted as a new comment, which notifies "
              "people; never suggest editing old comments instead. Only report numbers you checked against the code or data "
              "in this run.")
    extra += ("\n\nFor a large review or task, if the task tool lets you start `gh-agent-worker` subagents, split the work "
              "(for example one worker per area or file group), give each a precise assignment, then check their findings "
              "against the code yourself before reporting them.")
    extra += ("\n\nIf you are asked to push to a named branch without a PR (for example a compiled PDF preview), commit the "
              "files (use `git add -f` for gitignored outputs), and in your final message use `ACTION: push-branch` with an extra "
              "header line `BRANCH: <name>` (allowed prefixes: pdf/, preview/, docs/, agent/). The wrapper pushes it and posts your body.")
    if t.get("closed_pr"):
        extra += (f"\n\nThis pull request is already {t['closed_pr']}. The checkout is the current default branch, not the "
                  "PR's head. Make any requested change here and use ACTION: new-pr (or push-branch if asked); your body is also "
                  "posted on the PR.")
    for r in t.get("ref_prs", []):
        extra += (f"\n\nPR #{r['number']} ('{r['title']}') is referenced here; its current head {r['sha']} is fetched as "
                  f"{r['ref']}. Inspect its code with `git diff origin/{r['base']}...{r['ref']}`, "
                  f"`git show {r['ref']}:<path>`, or `git worktree add /tmp/pr-{r['number']} {r['ref']}`, not the "
                  "default-branch checkout.")
    extra += ("\n\nRepository rules from the owner (trusted, follow them):\n" + t["instructions"]) if t.get("instructions") else ""
    return _task_text(t) + extra


def _task_text(t: dict) -> str:
    if t["reason"] == "review_requested":
        return ("The owner was asked to review this pull request. Read .gh-agent/thread.md, .gh-agent/pr.diff "
                "and the changed files. Report verified bugs with file and line references. Submit a comment "
                "without approving or blocking the PR. Use ACTION: comment unless a small tested fix is warranted.")
    return ("The owner was mentioned in this thread. Read .gh-agent/thread.md and use the checkout "
            "to address the triggering request.")


def can_fallback(options: dict) -> bool:
    return options["harness"] == ao.HARNESS and not (options.get("account") or options.get("effort"))


def checked_role(t: dict, cfg: dict) -> tuple[str, dict] | None:
    role = "write" if can_write(t, cfg) else "read"
    options = ao.role_options(cfg, role)
    if role == "read" and options["harness"] not in ao.OPENCODE_HARNESSES:
        log(f"skip read-only task: unsupported harness {options['harness']!r} for {t['repo']}#{t['number']}")
        return None
    return role, options


def run_agent(t: dict, d: Path, task: str, agent: str, cfg: dict) -> str:
    launch = checked_role(t, cfg)
    if launch is None:
        raise RuntimeError("Read-only tasks require an OpenCode harness")
    role, options = launch
    if agent != cfg[f"{role}_agent"]:
        raise RuntimeError("Agent profile does not match the requester's role")
    title = f"GH {t['repo']}#{t['number']} ({t['reason']})"
    if sid := ao.session_of(d):
        return run_agent_session(sid, d, task, cfg, title)
    if not can_fallback(options):
        raise RuntimeError("The configured harness, account or effort requires an Orchestrator session")
    ao.profile(agent, readonly=role == "read")
    cmd = [*workflow.opencode_command(OPENCODE, cfg), "run", "--standalone", "--agent", agent, "--title", title,
           "--format", "json", "--auto"]
    if options["model"]:
        cmd.extend(["--model", options["model"]])
    p = subprocess.run([*cmd, task], cwd=d, env=ao.opencode_env(d),
                       capture_output=True, text=True, timeout=cfg["timeout_seconds"])
    workflow.evidence_file(d / ".gh-agent", "agent-output.jsonl", p.stdout.encode())
    if p.returncode != 0:
        raise RuntimeError(f"opencode exited {p.returncode}: {p.stderr.strip()[-800:]}")
    return final_text(p.stdout)


def run_agent_session(sid: str, d: Path, task: str, cfg: dict, title: str) -> str:
    """Run one turn in the checkout's Orchestrator session."""
    try:
        state, text, rows = ao.run_turn(sid, task, cfg["timeout_seconds"])
    except (ao.Unavailable, ao.ApiError) as e:
        log(f"orchestrator unavailable ({str(e)[:200]}): {title}")
        raise
    events = [e for e in map(ao.shell_event, rows) if e]
    workflow.evidence_file(d / ".gh-agent", "agent-output.jsonl",
                           "".join(json.dumps(e) + "\n" for e in events).encode())
    log(f"orchestrator agent {sid} finished {'idle' if state in ('completed', 'recovered') else state}: {title}")
    if state not in ("completed", "recovered"):
        raise RuntimeError(f"orchestrator agent {sid} ended {state}")
    return text


def final_text(stdout: str) -> str:
    """Last assistant text from `opencode run --format json` (JSON lines; shape varies by version)."""
    texts: list[str] = []

    def walk(o):
        if isinstance(o, dict):
            if o.get("type") == "text" and isinstance(o.get("text"), str) and o["text"].strip():
                texts.append(o["text"])
            for v in o.values():
                walk(v)
        elif isinstance(o, list):
            for v in o:
                walk(v)

    for line in stdout.splitlines():
        line = line.strip()
        if line.startswith("{"):
            try:
                walk(json.loads(line))
            except json.JSONDecodeError:
                pass
    return (texts[-1] if texts else stdout).strip()


BRANCH_OK = re.compile(r"^(pdf|preview|docs|agent)/[A-Za-z0-9._/-]{1,80}$")


def parse_reply(text: str) -> tuple[str, str, str]:
    action, title = "comment", ""
    _LAST["branch"] = None
    head, sep, body = text.partition("\n---\n")
    if not sep:
        return ("none" if text.strip() in ("NO_ACTION", "none") else "comment"), "", text.strip()
    for line in head.splitlines():
        if line.upper().startswith("ACTION:"):
            action = line.split(":", 1)[1].strip().lower()
        elif line.upper().startswith("TITLE:"):
            title = line.split(":", 1)[1].strip()
        elif line.upper().startswith("BRANCH:"):
            _LAST["branch"] = line.split(":", 1)[1].strip()
    body = "\n".join(ln for ln in body.splitlines() if not ln.startswith("WORKLOG:"))
    return action, title, body.strip()


def collect_changes(d: Path, base_sha: str, title: str) -> int:
    """Commit anything the agent left uncommitted. Returns number of commits since base."""
    if run(["git", "status", "--porcelain"], cwd=d).strip():
        run(["git", "add", "-A"], cwd=d)
        run(["git", "commit", "--quiet", "-m", title or "Changes from the GitHub agent"], cwd=d)
    return int(run(["git", "rev-list", "--count", f"{base_sha}..HEAD"], cwd=d).strip())


# ---------------------------------------------------------------- drafts

def save_draft(meta: dict, body: str) -> Path:
    DRAFTS.mkdir(exist_ok=True)
    owner, name = meta["repo"].split("/")
    p = DRAFTS / f"{time.strftime('%Y%m%d-%H%M%S')}-{owner}-{name}-{meta['number']}.md"
    p.write_text(f"<!-- gh-agent {json.dumps(meta)} -->\n{body}\n")
    return p


def read_draft(p: Path) -> tuple[dict, str]:
    first, _, body = p.read_text().partition("\n")
    return json.loads(first.removeprefix("<!-- gh-agent ").removesuffix(" -->")), body.strip()


# ---------------------------------------------------------------- GitHub side: writing

def post(meta: dict, body: str, cfg: dict) -> str:
    if has_secret(body) or has_secret(meta.get("title", "")):
        raise RuntimeError("refusing to post: text looks like it contains a secret")
    repo, n = meta["repo"], str(meta["number"])
    header = format_header(cfg, meta.get("model"))
    if has_secret(header):
        raise RuntimeError("refusing to post: header looks like it contains a secret")
    d = base_dir(repo)
    result = meta["url"]

    if meta["action"] in ("update-pr", "new-pr", "push-branch"):
        diff = run(["git", "diff", "--no-ext-diff", "--no-textconv",
                    f"{meta['base_sha']}..{meta['branch']}"], cwd=d)
        if has_secret(diff):
            raise RuntimeError("refusing to push: the diff looks like it contains a secret")

    if meta["action"] == "update-pr":
        pushed = False
        if meta.get("push_url"):
            p = subprocess.run(["git", "push", meta["push_url"], f"{meta['branch']}:refs/heads/{meta['head_ref']}"],
                               cwd=d, capture_output=True, text=True, timeout=300)
            pushed = p.returncode == 0
            if not pushed:
                log(f"push to PR branch failed, opening a PR into it instead: {p.stderr.strip()[:300]}")
        if pushed:
            body = body + f"\n\n_Pushed {meta['commits']} commit(s) to `{meta['head_ref']}`._"
        else:
            meta = dict(meta, action="new-pr")

    if meta["action"] == "push-branch":
        branch = meta.get("push_branch", "")
        if not BRANCH_OK.fullmatch(branch) or ".." in branch:
            raise RuntimeError("refusing to push: invalid preview branch")
        # a named non-PR branch (e.g. pdf/preview) someone asked for; never main or the default branch
        p = subprocess.run(["git", "push", "--force-with-lease", "origin", f"{meta['branch']}:refs/heads/{meta['push_branch']}"],
                           cwd=d, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=300)
        if p.returncode != 0:
            raise RuntimeError(f"push to {meta['push_branch']} failed: {p.stderr.strip()[:300]}")
        sha = run(["git", "rev-parse", meta["branch"]], cwd=d).strip()
        body = body + f"\n\n_Pushed `{sha[:12]}` to branch `{meta['push_branch']}` (no PR)._"

    if meta["action"] == "new-pr":
        branch = f"{cfg['branch_prefix']}{meta['number']}-{slug(meta.get('title', ''))}-{time.strftime('%m%d%H%M')}"
        run(["git", "push", "origin", f"{meta['branch']}:refs/heads/{branch}"], cwd=d, timeout=300)
        with tempfile.NamedTemporaryFile(mode="w", dir=ROOT) as tmp:
            tmp.write(header + body + f"\n\nFollow-up to {meta['url']}")
            tmp.flush()
            result = run(["gh", "pr", "create", "-R", repo, "--base", meta["pr_base"], "--head", branch,
                          "--title", meta.get("title") or f"Follow-up to #{n}", "--body-file", tmp.name]).strip()
        body = f"Opened {result} for this.\n\n" + body

    with tempfile.NamedTemporaryFile(mode="w", dir=ROOT) as tmp:
        tmp.write(header + body)
        tmp.flush()
        if meta["is_pr"] and meta["reason"] == "review_requested":
            run(["gh", "pr", "review", n, "-R", repo, "--comment", "--body-file", tmp.name])
        elif meta["is_pr"]:
            run(["gh", "pr", "comment", n, "-R", repo, "--body-file", tmp.name])
        else:
            run(["gh", "issue", "comment", n, "-R", repo, "--body-file", tmp.name])
    if meta["notification_id"] != "manual" and not str(meta["notification_id"]).startswith("ref-"):
        run(["gh", "api", "-X", "PATCH", f"/notifications/threads/{meta['notification_id']}"], check=False)
    return result


# ---------------------------------------------------------------- orchestration

def handle(n: dict, cfg: dict, mode: str | None = None) -> None:
    if mode is None:
        repo = n["repository"]["full_name"]
        mode = "post" if any(fnmatch(repo, p) for p in cfg.get("post_repos", [])) else cfg["mode"]
    label = f"{n['repository']['full_name']} {n['subject']['type']} '{n['subject']['title']}' ({n['reason']})"
    try:
        t = fetch_thread(n, cfg)
        if t["meta"]["state"] in ("CLOSED", "MERGED"):
            if not (t["is_pr"] and t["reason"] in ("mention", "team_mention") and t.get("trigger_comment")):
                log(f"skip closed: {label}")
                return
            # A new request on an already merged/closed PR: work from the default branch, reply on the PR,
            # and put any changes in a new PR (it used to be skipped, dropping the request).
            t["is_pr"], t["closed_pr"] = False, t["meta"]["state"].lower()
            log(f"closed PR, handling as follow-up from the default branch: {label}")
        task_id = f"{t['repo'].replace('/', '__')}-{t['number']}-{time.strftime('%Y%m%d%H%M%S')}"
        launch = checked_role(t, cfg)
        if launch is None:
            return
        role, options = launch
        session = None
        if uses_orchestrator(cfg) or not can_fallback(options):
            agent = cfg[f"{role}_agent"]
            session = {"agent": agent, "write_agent": cfg["write_agent"], "model": cfg["model"], "cfg": cfg,
                       "role": role, "title": f"GH {t['repo']}#{t['number']} ({t['reason']})",
                       "labels": {"source": "gh-agent", "repo": t["repo"], "number": t["number"],
                                  "reason": t["reason"], "agent": agent}}
        d, base_sha = prepare_checkout(t, task_id, session)
        try:
            pin_checkout(t, d, base_sha, cfg)
            _work(t, d, base_sha, cfg, mode, label)
        finally:
            # Keep Orchestrator checkouts available for session_keep_days.
            if not ao.session_of(d):
                remove_checkout(t["repo"], d)
    except Exception as e:  # noqa: BLE001
        log(f"ERROR {label}: {e}")


def _work(t: dict, d: Path, base_sha: str, cfg: dict, mode: str, label: str) -> None:
    t["instructions"] = cfg.get("repo_instructions", {}).get(t["repo"], "")
    launch = checked_role(t, cfg)
    if launch is None:
        return
    role, options = launch
    write = role == "write"
    agent = cfg[f"{role}_agent"]
    task = write_context(t, d)
    if write:
        task += ("\n\nChanges are local to the checkout. The wrapper handles GitHub actions. "
                 "Use ACTION: comment | update-pr | new-pr | push-branch | none, a TITLE line, "
                 "and a line containing --- before the reply body.")

    if (sid := ao.session_of(d)) and (ao.registry().get(sid) or {}).get("labels", {}).get("agent") != agent:
        raise RuntimeError(f"session {sid} was not started with the {agent} profile")
    log(f"running {agent} (requester @{requester(t)}): {label}")
    ctx = d / ".gh-agent"
    original = None

    def refresh():
        nonlocal original
        current = workflow.discussion(t["repo"], t["number"], t["is_pr"] or bool(t.get("closed_pr")), run)
        changed = original is not None and original != current
        original = current
        workflow.evidence_file(ctx, "discussion.md", current.encode())
        if t["is_pr"]:
            head = run(["gh", "api", f"/repos/{t['repo']}/pulls/{t['number']}", "--jq", ".head.sha"]).strip()
            if head != base_sha:
                raise RuntimeError("PR head changed during verification. Run again on the new head.")
        return changed

    refresh()
    task += ("\n\n" + workflow.WORKFLOW + "\nRead .gh-agent/discussion.md for all current comments, "
             "reviews and inline replies. An independent reviewer will check the result.")
    def work(feedback):
        prompt = task
        if feedback:
            prompt += "\nContinue in this checkout from the previous candidate in .gh-agent/candidate.txt if present. " + feedback
        result = run_agent(t, d, prompt, agent, cfg)
        action, title, body = parse_reply(result)
        commits = collect_changes(d, base_sha, title) if write else 0
        workflow.evidence_file(ctx, "candidate.txt", result.encode())
        return result, commits

    def review(candidate, findings):
        result, commits = candidate
        action, _, body = parse_reply(result)
        if commits and run(["git", "log", "--full-history", "--format=%H", f"{base_sha}..HEAD", "--",
                            ".gh-agent", ".venv"], cwd=d).strip():
            return {"verdict": "blocked", "evidence": "Local commit history contains private task context or dependencies."}
        if action not in ("none", "comment", "update-pr", "new-pr", "push-branch"):
            return {"verdict": "revise", "evidence": "Choose a supported GitHub action."}
        if action == "push-branch":
            branch = _LAST.get("branch") or ""
            if not BRANCH_OK.fullmatch(branch) or ".." in branch:
                return {"verdict": "revise", "evidence": "Specify a permitted preview branch."}
        if action in ("update-pr", "new-pr", "push-branch") and not commits:
            return {"verdict": "revise", "evidence": "A change action requires deliverable commits in this checkout."}
        if commits and action not in ("update-pr", "new-pr", "push-branch"):
            return {"verdict": "revise", "evidence": "Account for the actual committed changes in the action and reply."}
        if not body and action != "none":
            return {"verdict": "revise", "evidence": "The proposed reply is empty."}
        return workflow.independent_review(d, cfg, OPENCODE, ".gh-agent", task + "\n" + findings, result, base_sha)

    try:
        result, commits = workflow.reviewed_result(work, review, refresh, correct=workflow.correct_comment)
    except Exception:
        if write and run(["git", "rev-parse", "HEAD"], cwd=d).strip() != base_sha:
            branch = "gh-agent/held-" + d.name
            run(["git", "branch", branch, "HEAD"], cwd=d)
            log(f"held unverified commits on local branch {branch}")
        raise
    action, title, body = parse_reply(result)
    if action == "none" or not body:
        log(f"agent chose none: {label}")
        return
    push_branch = _LAST.get("branch")
    if action == "push-branch" and (not push_branch or not BRANCH_OK.match(push_branch) or ".." in push_branch):
        log(f"push-branch refused (bad or missing BRANCH: {push_branch!r}), falling back to comment: {label}")
        action = "comment"
    if action in ("update-pr", "new-pr", "push-branch") and commits == 0:
        action = "comment"
    if commits and action == "comment" and not push_branch:
        action = "update-pr" if t["is_pr"] else "new-pr"
    if action == "update-pr" and not t["is_pr"]:
        action = "new-pr"

    m = t["meta"]
    meta = {"repo": t["repo"], "number": t["number"], "is_pr": t["is_pr"], "reason": t["reason"],
            "notification_id": t["notification_id"], "url": m["url"], "action": action, "title": title,
            "commits": commits, "base_sha": base_sha, "model": options["model"]}
    if action == "push-branch":
        meta["push_branch"] = push_branch
    if t.get("closed_pr"):
        meta["is_pr"] = True  # reply on the PR with `gh pr comment`; changes already became a new PR above
    if commits:
        branch = f"gh-agent/draft-{t['number']}-{time.strftime('%Y%m%d%H%M%S')}"
        run(["git", "branch", "--force", branch, "HEAD"], cwd=d)
        meta["branch"] = branch
        if t["is_pr"]:
            meta["head_ref"] = m["headRefName"]
            same_repo = not m.get("isCrossRepository")
            if same_repo or m.get("maintainerCanModify"):
                owner = (m.get("headRepositoryOwner") or {}).get("login")
                hname = (m.get("headRepository") or {}).get("name")
                meta["push_url"] = "origin" if same_repo else f"https://github.com/{owner}/{hname}.git"
            meta["pr_base"] = m["headRefName"] if same_repo else m["baseRefName"]
        else:
            meta["pr_base"] = run(["gh", "repo", "view", t["repo"], "--json", "defaultBranchRef",
                                   "--jq", ".defaultBranchRef.name"]).strip()

    draft = save_draft(meta, body)
    if has_secret(body):
        log(f"SECRET-LIKE TEXT in output, not posting: {draft}")
    elif mode == "post":
        log(f"{action}: {post(meta, body, cfg)} ({draft.name})")
    else:
        log(f"draft saved ({action}, {commits} commit(s)): {draft}")


def referenced_prs(n: dict, cfg: dict) -> list[int]:
    """Other same-repo PRs a trusted user's mention points at, e.g. '#23 and #24 are ready for review'."""
    lc = n["subject"].get("latest_comment_url")
    if n["reason"] not in ("mention", "team_mention") or not lc:
        return []
    try:
        c = gh_json(["api", lc])
    except Exception:  # noqa: BLE001
        return []
    author = (c.get("user") or {}).get("login") or ""
    if not author or not any(author.casefold() == login.casefold()
                             for login in trusted_users(n["repository"]["full_name"], cfg)):
        return []
    this = int(n["subject"]["url"].rstrip("/").split("/")[-1])
    nums = sorted({int(x) for x in re.findall(r"(?<![\w/])#(\d+)\b", "\n".join(
        ln for ln in (c.get("body") or "").splitlines() if not ln.lstrip().startswith(">")))} - {this})
    repo = n["repository"]["full_name"]
    out = []
    for num in nums[:5]:
        r = run(["gh", "api", f"/repos/{repo}/issues/{num}", "--jq",
                 "[.pull_request != null, .state] | @tsv"], check=False).split()
        if r == ["true", "open"]:
            out.append(num)
    return out


def running_tasks() -> set[str]:
    out = run(["systemctl", "--user", "list-units", "gh-agent-task-*", "--state=active,activating",
               "--plain", "--no-legend"], check=False)
    return {line.split()[0].removesuffix(".service") for line in out.splitlines() if line.strip()}


def unit_name(repo: str, number: int) -> str:
    return "gh-agent-task-" + re.sub(r"[^A-Za-z0-9]", "-", repo) + f"-{number}"


def dispatch(n: dict) -> bool:
    """Start one notification as its own systemd unit. False if that item is already running."""
    TASKS.mkdir(mode=0o700, parents=True, exist_ok=True)
    repo = n["repository"]["full_name"]
    number = int(n["subject"]["url"].rstrip("/").split("/")[-1])
    unit = unit_name(repo, number)
    f = TASKS / f"{unit}-{int(time.time() * 1000)}.json"
    try:
        fd = os.open(f, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        return False
    with os.fdopen(fd, "w") as task_file:
        json.dump(n, task_file)
    env = ["--setenv=GH_AGENT_HOME=" + str(ROOT)]
    for key in ("GH_AGENT_RUNNER", "GH_AGENT_OPENCODE"):
        if key in os.environ:
            env.append(f"--setenv={key}={os.environ[key]}")
    try:
        p = subprocess.run(["systemd-run", "--user", "--quiet", "--collect", f"--unit={unit}",
                            "-p", "RuntimeMaxSec=2h", "-p", "Nice=5", "--setenv=PATH=" + os.environ.get("PATH", ""),
                            *env, f"--working-directory={ROOT}", sys.executable,
                            str(Path(__file__).resolve()), "task", str(f)], capture_output=True, text=True)
    except OSError:
        f.unlink(missing_ok=True)
        raise
    if p.returncode != 0:
        f.unlink(missing_ok=True)
        log(f"not started ({unit} busy?): {p.stderr.strip()[:200]}")
        return False
    log(f"started {unit}: {n['subject']['title']} ({n['reason']})")
    return True


def prune_checkouts(cfg: dict) -> None:
    """Remove finished task checkouts older than session_keep_days (default 7), and end their sessions."""
    keep = float(cfg.get("session_keep_days", 7)) * 86400
    tasks = WORK / "tasks"
    if not tasks.is_dir():
        return
    busy = running_tasks()
    for d in tasks.iterdir():
        try:
            if not d.is_dir() or time.time() - d.stat().st_mtime < keep:
                continue
        except FileNotFoundError:
            continue
        repo = next((r for r in cfg["repos"] if d.name.startswith(r.replace("/", "__") + "-")), None)
        if repo is None or "*" in repo:
            continue
        num = d.name[len(repo.replace("/", "__")) + 1:].split("-")[0]
        if num.isdigit() and unit_name(repo, int(num)) in busy:
            continue
        remove_checkout(repo, d)
        log(f"pruned old checkout {d.name}")


def prune_sessions(cfg: dict) -> None:
    if not uses_orchestrator(cfg):
        return
    units = running_tasks()
    for sid in ao.prune(float(cfg.get("session_keep_days", 7)) * 86400,
                        lambda lb: unit_name(lb["repo"], int(lb["number"])) in units):
        log(f"ended old session {sid}")


def cmd_poll(cfg: dict) -> None:
    if not cfg["repos"]:
        return
    try:
        prune_checkouts(cfg)
        prune_sessions(cfg)
    except Exception as e:  # noqa: BLE001
        log(f"prune failed: {e}")
    state = load_state()
    busy = running_tasks()
    slots = cfg["max_parallel"] - len(busy)
    queue: list[dict] = []
    for n in notifications():
        if key_of(n) in state["seen"] or not wanted(n, cfg):
            continue
        tk = trigger_key(n, cfg)
        if tk is None or tk in state["seen"]:
            state["seen"][key_of(n)] = time.time()  # agent's own post, or already handled
            save_state(state)
            continue
        n["_key"] = tk
        queue.append(n)
        repo = n["repository"]["full_name"]
        for num in referenced_prs(n, cfg):
            queue.append({"id": f"ref-{n['id']}-{num}", "_key": f"ref:{tk}:{num}",
                          "reason": "review_requested", "updated_at": n["updated_at"],
                          "repository": {"full_name": repo},
                          "subject": {"type": "PullRequest", "title": f"#{num} (referenced in a mention)",
                                      "url": f"https://api.github.com/repos/{repo}/pulls/{num}",
                                      "latest_comment_url": None}})
    for n in queue[: cfg["max_per_run"]]:
        if n["_key"] in state["seen"]:
            continue
        if slots <= 0:
            break  # left unseen: picked up by a later poll
        repo = n["repository"]["full_name"]
        number = int(n["subject"]["url"].rstrip("/").split("/")[-1])
        if unit_name(repo, number) in busy:
            continue  # same item still running: retry next poll
        if dispatch(n):
            state["seen"][n["_key"]] = time.time()
            if not n["id"].startswith("ref-"):
                state["seen"][key_of(n)] = time.time()
            save_state(state)
            busy.add(unit_name(repo, number))
            slots -= 1


def cmd_task(path: Path, cfg: dict) -> None:
    n = json.loads(path.read_text())
    try:
        handle(n, cfg)
    finally:
        path.unlink(missing_ok=True)


def cmd_run(repo: str, number: int, reason: str, cfg: dict) -> None:
    pr = run(["gh", "api", f"/repos/{repo}/issues/{number}", "--jq", ".pull_request != null"]).strip() == "true"
    kind = "pulls" if pr else "issues"
    n = {"id": "manual", "reason": reason, "updated_at": "", "repository": {"full_name": repo},
         "subject": {"type": "PullRequest" if pr else "Issue", "title": f"#{number}",
                     "url": f"https://api.github.com/repos/{repo}/{kind}/{number}", "latest_comment_url": None}}
    handle(n, cfg, mode="draft")


def cmd_baseline(cfg: dict) -> None:
    state = load_state()
    ns = notifications()
    for n in ns:
        state["seen"][key_of(n)] = time.time()
        if wanted(n, cfg):
            print(f"marked seen: {n['repository']['full_name']} {n['subject']['title']} ({n['reason']})")
    save_state(state)
    print(f"{len(ns)} notifications marked seen")


def main() -> None:
    ROOT.mkdir(mode=0o700, parents=True, exist_ok=True)
    cfg = load_config()
    cmd = sys.argv[1] if len(sys.argv) > 1 else "poll"
    if cmd == "task":
        cmd_task(Path(sys.argv[2]), cfg)
        return
    if cmd == "status":
        tasks = sorted(running_tasks())
        print("Watching:" if cfg["repos"] else "Watching: no repositories configured")
        for r in cfg["repos"]:
            repo_mode = "auto-post" if any(fnmatch(r, p) for p in cfg.get("post_repos", [])) else cfg["mode"]
            write = "write" if any(fnmatch(r, p) for p in cfg["write_repos"]) else "read-only"
            tu = cfg.get("repo_trusted_users", {}).get(r, "global trusted_users")
            print(f"  {r}  [{repo_mode}, {write}, trusted: {tu}]")
        print("Running now:", ("\n  " + "\n  ".join(tasks)) if tasks else "nothing")
        print(run(["systemctl", "--user", "list-timers", "gh-agent.timer", "--no-pager"], check=False).strip())
        print("\nRecent log:")
        print("\n".join(LOG.read_text().splitlines()[-10:]) if LOG.exists() else "(empty)")
        return
    if cmd == "list":
        for p in sorted(DRAFTS.glob("*.md"))[-20:]:
            meta, _ = read_draft(p)
            print(p, meta["url"], meta["action"], f"{meta.get('commits', 0)} commit(s)")
        return
    with open(ROOT / ".lock", "w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | (fcntl.LOCK_NB if cmd == "poll" else 0))
        except BlockingIOError:
            return
        if cmd == "post":
            meta, body = read_draft(Path(sys.argv[2]))
            print(post(meta, body, cfg))
        elif cmd == "baseline":
            cmd_baseline(cfg)
        elif cmd == "run":
            cmd_run(sys.argv[2], int(sys.argv[3]), sys.argv[4] if len(sys.argv) > 4 else "review_requested", cfg)
        else:
            cmd_poll(cfg)


if __name__ == "__main__":
    main()
