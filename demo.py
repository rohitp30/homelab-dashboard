#!/usr/bin/env python3
"""Run both dashboards with synthetic data and no external services."""

from datetime import datetime, timedelta, timezone
from functools import partial
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import runpy
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
from urllib.error import URLError
from urllib.parse import parse_qs, urlsplit
from urllib.request import build_opener, ProxyHandler


SOURCE = Path(__file__).resolve().parent
HOST = "127.0.0.1"
AGENTS_PORT = 18895
OVERVIEW_PORT = 18896
FIXTURE_PORT = 18897
FIXTURE = f"http://{HOST}:{FIXTURE_PORT}"
REPO = "octocat/hello-world"
MODEL = "demo-model"
ACTIVE_SESSION = "demo-run-24"
ACTIVE_UNIT = "gh-agent-task-octocat-hello-world-24"
GUESTS = (
    (101, "dns", "DNS resolver", "Networking", "lxc", 0.08, 0.6, 2),
    (102, "worker", "Build worker", "CI runner", "qemu", 0.46, 3.2, 6),
    (103, "backup", "Backup relay", "Storage", "lxc", 0.19, 1.4, 3),
)
SERVICES = (
    ("DNS resolver", "container", True), ("Backup scheduler", "system unit", True),
    ("Build worker", "container", True), ("Metrics collector", "container", True),
    ("Artifact storage", "http", True), ("Agent dashboard", "http", True),
    ("Offsite sync", "system unit", False),
)


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value), encoding="utf-8")


def usage_session(session_id, started, ended, cost, requests, client="opencode/demo"):
    return {
        "session_id": session_id, "user_agent": client, "login_name": "you@example.com",
        "oldest_timestamp": started.isoformat(), "latest_timestamp": ended.isoformat(),
        "models": [MODEL], "request_count": requests, "cost_data_count": requests,
        "total_estimated_cost_dollars": cost, "total_input_tokens": 400 * requests,
        "total_output_tokens": 90 * requests, "total_cached_tokens": 175 * requests,
    }


def prepare(root):
    loop = root / "loop"
    write_json(loop / "config.json", {
        "repos": [REPO], "model": f"demo/{MODEL}", "runner": "orchestrator", "max_parallel": 2,
    })
    write_json(loop / "ao-sessions.json", {ACTIVE_SESSION: {
        "labels": {"source": "gh-agent", "repo": REPO, "number": "24"},
        "title": "Check recovery steps for a failed backup",
    }})
    write_json(root / ".ao/running.json", {"port": FIXTURE_PORT})
    config = root / "config"
    config.mkdir()
    env_file = config / "env"
    env_file.touch(mode=0o600)
    aliases = {"demo-builder": "Build account", "demo-reviewer": "Review account"}
    env_file.write_text(
        f"DASH_ACCOUNT_ALIASES='{json.dumps(aliases)}'\n",
        encoding="utf-8",
    )
    write_json(config / "topology.json", {
        "hosts": [
            {"id": "demo-gateway", "label": "Gateway", "kind": "host",
             "role": "Network and services", "ts": "demo-gateway", "featured": ["services"]},
            {"id": "demo-compute", "label": "Compute", "kind": "host",
             "role": "Proxmox and agent runner", "ts": "demo-compute", "pve_node": "demo-compute",
             "featured": ["agents"]},
            {"id": "demo-workstation", "label": "Workstation", "kind": "device",
             "role": "Development", "ts": "demo-workstation"},
            *({"id": f"demo-{name}", "label": label, "kind": kind, "role": role,
               "vmid": vmid, "guest": kind, "parent": "demo-compute"}
              for vmid, name, label, role, kind, *_ in GUESTS),
        ],
        "edges": [
            {"from": "demo-workstation", "to": "demo-gateway", "label": "Private access", "via": "Tailscale"},
            {"from": "demo-gateway", "to": "demo-compute", "label": "Service traffic", "via": "LAN"},
            {"from": "demo-compute", "to": "demo-dns", "label": "Name resolution", "via": "Proxmox bridge"},
            {"from": "demo-compute", "to": "demo-worker", "label": "Build jobs", "via": "Proxmox bridge"},
            {"from": "demo-compute", "to": "demo-backup", "label": "Snapshots", "via": "Proxmox bridge"},
        ],
        "exclude_peers": [],
    })
    now = datetime.now(timezone.utc)
    pressure = root / "pressure"
    pressure.mkdir()
    for resource, (short, medium, long) in {
        "cpu": (0.64, 0.42, 0.31), "memory": (0.08, 0.05, 0.03), "io": (0.16, 0.13, 0.09),
    }.items():
        (pressure / resource).write_text(f"some avg10={short} avg60={medium} avg300={long}\n", encoding="utf-8")
    escalation = {
        "id": "demo-backup-check", "at": (now - timedelta(minutes=3)).isoformat(),
        "repo": REPO, "number": 26, "message": "Confirm the offsite backup is reachable before retrying.",
    }
    (root / "dashboard").mkdir()
    (root / "dashboard/escalations.jsonl").write_text(json.dumps(escalation) + "\n", encoding="utf-8")
    # Keep the run history and Aperture sessions aligned for cost attribution.
    lines = []
    midday = now.replace(hour=12, minute=0, second=0, microsecond=0)
    sessions = [
        usage_session(f"demo-day-{days}", midday - timedelta(days=days),
                      midday - timedelta(days=days) + timedelta(minutes=12),
                      round(0.38 + (days * 13 % 21) * 0.11, 2),
                      10 + days * 7 % 23, "demo/console")
        for days in range(29, 0, -1)
    ]
    github = f"https://github.com/{REPO}"
    for number, title, minutes_ago, duration, cost, kind, profile, result in (
        (21, "Review backup retention settings", 16, 51, 0.18, "PullRequest", "reviewer",
         f"comment: {github}/pull/21#issuecomment-1"),
        (22, "Add a smoke test for the build worker", 10, 126, 0.34, "Issue", "worker",
         f"new-pr: {github}/pull/28"),
        (23, "Review dashboard keyboard navigation", 4, 72, 0.53, "PullRequest", "reviewer", None),
        (24, "Check recovery steps for a failed backup", 2, None, 0.12, "PullRequest", "reviewer", None),
    ):
        started = now - timedelta(minutes=minutes_ago)
        ended = started + timedelta(seconds=duration) if duration else now
        reason = "review_requested" if kind == "PullRequest" else "mention"
        label = f"{REPO} {kind} '{title}' ({reason})"
        lines.extend([
            f"{started:%Y-%m-%dT%H:%M:%S} started gh-agent-task-octocat-hello-world-{number}: {title} ({reason})",
            f"{started:%Y-%m-%dT%H:%M:%S} running {profile} (requester @octocat): {label}",
        ])
        if duration:
            draft = f"{ended:%Y%m%d-%H%M%S}-octocat-hello-world-{number}.md"
            outcome = f"{result} ({draft})" if result else f"draft saved (comment, 0 commit(s)): {draft}"
            lines.append(f"{ended:%Y-%m-%dT%H:%M:%S} {outcome}")
        sessions.append(usage_session(f"demo-usage-{number}", started, ended, cost, 8))
    (loop / "gh-agent.log").write_text("\n".join(lines) + "\n", encoding="utf-8")

    bin_dir = root / "bin"
    bin_dir.mkdir()
    for command in ("ao", "date", "gh", "systemctl", "tailscale"):
        stub = bin_dir / command
        stub.write_text(f"#!{sys.executable}\n"
                        "import runpy, sys\n"
                        f"sys.argv[1:1] = ['--stub', {command!r}]\n"
                        f"runpy.run_path({str(Path(__file__).resolve())!r}, run_name='__main__')\n",
                        encoding="utf-8")
        stub.chmod(0o700)
    return sessions


def stub(command, args):
    if command == "systemctl":
        if "list-units" in args:
            print(f"{ACTIVE_UNIT}.service loaded active running")
        elif f"{ACTIVE_UNIT}.service" in args:
            print(f"Id={ACTIVE_UNIT}.service\nActiveState=active\nSubState=running")
        elif "gh-agent.timer" in args:
            poll = datetime.now(timezone.utc) - timedelta(seconds=38)
            print(f"ActiveState=active\nLastTriggerUSec={poll.isoformat(timespec='seconds')}")
    elif command == "date" and len(args) == 3 and args[0] == "-d":
        print(datetime.fromisoformat(args[1]).isoformat(timespec="seconds"))
    elif command == "tailscale" and args == ["status", "--json"]:
        peers = {
            name: {"DNSName": f"{name}.example-tailnet.ts.net.", "HostName": name,
                   "OS": "linux", "Online": online, "TailscaleIPs": [f"192.0.2.{index}"]}
            for index, (name, online) in enumerate(
                (("demo-gateway", True), ("demo-compute", True), ("demo-workstation", True)), 20)
        }
        print(json.dumps({"Self": peers.pop("demo-gateway"), "Peer": peers}))
    elif command == "ao":
        print("[]")
    elif command == "gh" and len(args) >= 3 and args[:2] == ["api", "--paginate"] and args[2].startswith("/notifications?"):
        updated = datetime.now(timezone.utc) - timedelta(minutes=1)
        print(json.dumps({
            "id": "demo-notification", "updated_at": updated.isoformat(), "reason": "mention",
            "repository": {"full_name": REPO},
            "subject": {"title": "Document the offsite backup checks", "type": "Issue",
                        "url": f"https://api.github.com/repos/{REPO}/issues/25"},
        }))
    elif command != "gh" or args[:2] not in (["auth", "token"], ["api", "--paginate"]):
        return 1
    return 0


def checkmk_services():
    return {"value": [
        {"extensions": {"host_name": host, "description": name, "perf_data": data, "state": 0}}
        for host, cpu, memory, disk, incoming, outgoing in (
            ("demo-gateway", 16, 38, 41, 4600000, 2300000),
            ("demo-compute", 29, 61, 57, 3200000, 1700000),
        )
        for name, data in (
            ("CPU utilization", f"util={cpu}%"), ("Memory", f"mem_used_percent={memory}%"),
            ("Filesystem /", f"fs_used_percent={disk}%"), ("Interface eth0", f"in={incoming} out={outgoing}"),
        )
    ]}


def azure_query(body):
    if body["dataset"]["granularity"] == "None":
        return [
            {"ServiceName": "Foundry Models", "Meter": "Input tokens", "Cost": 31.46},
            {"ServiceName": "Foundry Models", "Meter": "Output tokens", "Cost": 20.18},
        ]
    today = datetime.now(timezone.utc).date()
    return [
        {"UsageDate": (today - timedelta(days=days)).isoformat(), "Currency": "USD",
         "ServiceName": service, "Cost": round(base + swing * (days * 11 % 17) / 16, 2)}
        for days in range(2, 32)
        for service, base, swing in (
            ("Foundry Models", 0.42, 2.75), ("Storage", 0.36, 0.12),
            ("Virtual Machines", 0.9, 0.24), ("Bandwidth", 0.08, 0.24),
        )
    ]


class FixtureHandler(BaseHTTPRequestHandler):
    def __init__(self, *args, sessions, **kwargs):
        self.sessions = sessions
        super().__init__(*args, **kwargs)

    def log_message(self, *_args):
        pass

    def do_GET(self):
        url = urlsplit(self.path)
        path = url.path
        query = parse_qs(url.query)
        now = datetime.now(timezone.utc)
        selected = self.sessions
        if hours := {"24h": 24, "7d": 168, "30d": 720}.get(query.get("timestamp_range", [""])[0]):
            first = now - timedelta(hours=hours)
            selected = [s for s in selected if datetime.fromisoformat(s["oldest_timestamp"]) >= first]
        if start := query.get("timestamp_from"):
            first = datetime.fromisoformat(start[0].replace("Z", "+00:00"))
            selected = [s for s in selected if datetime.fromisoformat(s["oldest_timestamp"]) >= first]
        if end := query.get("timestamp_to"):
            last = datetime.fromisoformat(end[0].replace("Z", "+00:00"))
            selected = [s for s in selected if datetime.fromisoformat(s["oldest_timestamp"]) < last]
        usage = {
            "login_name": "you@example.com", "total_requests": sum(s["request_count"] for s in selected),
            "total_estimated_cost_dollars": sum(s["total_estimated_cost_dollars"] for s in selected),
            **{key: sum(s[key] for s in selected)
               for key in ("total_input_tokens", "total_output_tokens", "total_cached_tokens")},
        }
        resources = [{
            "name": name, "type": kind, "node": "demo-compute", "vmid": vmid,
            "status": "online" if vmid is None else "running",
            "cpu": cpu, "maxcpu": 8 if vmid is None else 2,
            "mem": int(used * 2**30), "maxmem": capacity * 2**30,
        } for name, kind, vmid, cpu, used, capacity in (
            ("demo-compute", "node", None, 0.29, 14.64, 24),
            *((f"demo-{name}", kind, vmid, cpu, used, capacity)
              for vmid, name, _, _, kind, cpu, used, capacity in GUESTS),
        )]
        group = {"model": MODEL} if query.get("dimension") == ["model"] else {"key": "Demo console"}
        routes = {
            "/api/sessions": {"sessions": list(reversed(self.sessions))},
            "/api/adoption-dashboard": {"entries": [usage] if selected else []},
            "/api/adoption-dashboard/by-dimension": {"entries": [usage | group] if selected else []},
            "/api/filter-options": {"identities": [
                {"login_name": "you@example.com", "display_name": "Demo operator"},
            ]},
            "/services": {"host": {"uptime": 12 * 86400 + 4 * 3600}, "cols": 4,
                          "services": [
                {"idx": i, "dot": i + 1, "name": name, "kind": kind, "up": up,
                 "state": "Passing" if up else "Failed",
                 "since": int((now - timedelta(minutes=22 if not up else 140 + 27 * i)).timestamp())}
                for i, (name, kind, up) in enumerate(SERVICES)
            ]},
            "/check_mk/api/1.0/domain-types/service/collections/all": checkmk_services(),
            "/api2/json/cluster/resources": {"data": resources},
            "/api/v1/sessions": {"sessions": [{
                "id": ACTIVE_SESSION, "activity": {"state": "working"}, "model": MODEL,
                "createdAt": self.sessions[-1]["oldest_timestamp"],
                "updatedAt": self.sessions[-1]["latest_timestamp"],
            }]},
            "/api/v1/agents/accounts": {"accounts": [
                {"id": account, "email": f"{account}@example.com", "provider": provider,
                 "plan": plan, "signedIn": True,
                 "limits": {"fetchedAt": now.isoformat(), "windows": [
                     {"label": label, "usedPercent": used + offset, "durationMinutes": minutes,
                      "resetsAt": (now + timedelta(minutes=minutes)).isoformat()}
                     for label, offset, minutes in (("Session (5h)", 0, 300), ("Weekly", 9, 10080))
                 ]}}
                for account, provider, plan, used in (
                    ("demo-builder", "codex", "pro", 28),
                    ("demo-reviewer", "codex", "team", 43),
                    ("demo-operator", "claude", "pro", 17),
                )
            ]},
        }
        if path == "/logs" and (index := query.get("idx", [""])[0]) in map(str, range(len(SERVICES))):
            name, _, up = SERVICES[int(index)]
            state = "passed" if up else "failed: remote backup was unavailable"
            body = f"Demo service check: {name} {state}.\n".encode()
            content_type = "text/plain"
        elif path in routes:
            body = json.dumps(routes[path]).encode()
            content_type = "application/json"
        else:
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def run_app(app):
    signal.signal(signal.SIGTERM, signal.SIG_DFL)
    root = Path(os.environ["HOME"])
    bin_dir = root / "bin"
    allowed_commands = {str(bin_dir / name) for name in ("ao", "date", "gh", "systemctl", "tailscale")}

    def isolate(event, args):
        if event == "socket.connect" and args[1] not in (
            (HOST, FIXTURE_PORT), (HOST, AGENTS_PORT), (HOST, OVERVIEW_PORT)
        ):
            raise OSError("Demo connections are restricted to the demo servers")
        if event in ("socket.getaddrinfo", "socket.gethostbyname", "socket.gethostbyaddr") and args[0] != HOST:
            raise OSError("Demo name resolution is restricted to loopback")
        if event == "subprocess.Popen":
            executable = os.fsdecode(args[0])
            if executable not in allowed_commands and str(bin_dir / executable) not in allowed_commands:
                raise OSError("Only demo commands are available")

    sys.addaudithook(isolate)
    socket.gethostname = lambda: "demo-lab"
    if app == "agents":
        import dashboard

        host_pressure = dashboard.host_pressure
        dashboard.host_pressure = partial(host_pressure, root / "pressure")
        dashboard.refresh_external()
        dashboard.main()
    else:
        sys.argv = [str(SOURCE / "overview/overview.py")]
        sys.path.insert(0, str(SOURCE / "overview"))
        import sources

        sources._az_query = azure_query
        runpy.run_path(sys.argv[0], run_name="__main__")


def wait_ready(children):
    opener = build_opener(ProxyHandler({}))
    for child, port in zip(children, (AGENTS_PORT, OVERVIEW_PORT)):
        deadline = time.monotonic() + 10
        while child.poll() is None and time.monotonic() < deadline:
            try:
                with opener.open(f"http://{HOST}:{port}/healthz", timeout=0.4):
                    break
            except (OSError, URLError):
                time.sleep(0.1)
        else:
            raise RuntimeError(f"Demo server on port {port} did not start")


def demo():
    with tempfile.TemporaryDirectory(prefix="homelab-demo-") as directory:
        root = Path(directory)
        sessions = prepare(root)
        env = {
            "HOME": directory, "PATH": str(root / "bin"), "TZ": "UTC",
            "TMPDIR": directory, "XDG_CONFIG_HOME": str(root / "config"),
            "XDG_CACHE_HOME": str(root / "cache"), "XDG_DATA_HOME": str(root / "data"),
            "HOMELAB_ENV_FILE": str(root / "config/env"), "PYTHONDONTWRITEBYTECODE": "1",
            "GH_AGENT_HOME": str(root / "loop"), "DASH_DATA_DIR": str(root / "dashboard"),
            "DASH_HOST": HOST, "DASH_PORT": str(AGENTS_PORT),
            "DASH_APERTURE_URL": FIXTURE, "OV_HOST": HOST, "OV_PORT": str(OVERVIEW_PORT),
            "OV_TZ": "UTC", "OV_ALLOW_ANON": "1", "OV_STATUS_URL": FIXTURE,
            "OV_AGENTS_URL": f"http://{HOST}:{AGENTS_PORT}",
            "OV_AGENTS_PUBLIC": f"http://{HOST}:{AGENTS_PORT}", "OV_APERTURE_URL": FIXTURE,
            "OV_TAILSCALE_ENABLED": "1", "OV_PVE_URL": FIXTURE,
            "OV_PVE_TOKEN": "demo@pve!reader=fixture",
            "OV_CMK_URL": FIXTURE, "OV_CMK_USER": "demo-reader", "OV_CMK_SECRET": "fixture",
            "OV_AZ_TENANT": "demo-tenant", "OV_AZ_CLIENT_ID": "demo-client",
            "OV_AZ_CLIENT_SECRET": "fixture", "OV_AZ_SUBSCRIPTION": "demo-subscription",
        }
        children = []
        handler = partial(FixtureHandler, sessions=sessions)
        with ThreadingHTTPServer((HOST, FIXTURE_PORT), handler) as fixture:
            thread = threading.Thread(target=fixture.serve_forever, daemon=True)
            thread.start()
            try:
                for app in ("agents", "overview"):
                    children.append(subprocess.Popen(
                        [sys.executable, str(Path(__file__).resolve()), "--app", app],
                        cwd=root, env=env, start_new_session=True,
                    ))
                wait_ready(children)
                print(f"Demo data only. Agents: http://{HOST}:{AGENTS_PORT}/ · "
                      f"Overview: http://{HOST}:{OVERVIEW_PORT}/ · Ctrl+C to stop.", flush=True)
                print("Sign in to Agents with the demo admin token file named in the startup output.", flush=True)
                while all(child.poll() is None for child in children):
                    time.sleep(0.25)
                raise RuntimeError("A demo server stopped")
            finally:
                for child in children:
                    if child.poll() is None:
                        child.terminate()
                for child in children:
                    try:
                        child.wait(timeout=3)
                    except subprocess.TimeoutExpired:
                        child.kill()
                        child.wait()
                fixture.shutdown()
                thread.join()


if __name__ == "__main__":
    if sys.argv[1:2] == ["--stub"]:
        raise SystemExit(stub(sys.argv[2], sys.argv[3:]))
    if sys.argv[1:2] == ["--app"]:
        run_app(sys.argv[2])
    else:
        signal.signal(signal.SIGTERM, signal.default_int_handler)
        try:
            demo()
        except KeyboardInterrupt:
            pass
        except (OSError, RuntimeError) as error:
            raise SystemExit(str(error))
