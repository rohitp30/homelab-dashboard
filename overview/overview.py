#!/usr/bin/env python3
"""Homelab overview: one page over optional status, agent, cost, host and tailnet sources.

It does not modify its sources. The last successful Azure billing snapshot is cached locally. Sources:
  - the configured status and agents URLs
  - Aperture (OV_APERTURE_URL), when configured
  - `tailscale status --json` on this host, plus LAN TCP probes listed in topology.json
  - Proxmox (optional, OV_PVE_URL + OV_PVE_TOKEN): read-only API token for the VM list
"""
from __future__ import annotations

import ipaddress
import json
import math
import os
import re
import socket
import ssl
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
if __package__:
    from . import sources
else:
    if not (HERE / "settings.py").is_file():
        sys.path.append(str(HERE.parent))
    import sources

import access
import settings

cfg = settings.get
HOST = cfg("OV_HOST")
PORT = cfg("OV_PORT")
TOPOLOGY = Path(cfg("OV_TOPOLOGY")).expanduser() if cfg("OV_TOPOLOGY") else settings.topology_path()


class OverviewAccess(access.Access):
    cookie_name = "homelab_overview_session"

    def trusted_proxy(self, ip: str) -> bool:
        return self._loopback(ip) or ip in (cfg("DASH_ALLOW_IPS") or [])

    def owner_logins(self) -> set[str]:
        shared = cfg("DASH_OWNER_LOGIN")
        return set(cfg("OV_OWNER_LOGINS") or []) | ({shared} if shared else set())

UA = "homelab-overview"

RANGES = {"24h": 24, "7d": 24 * 7, "30d": 24 * 30}


# ---------------------------------------------------------------- helpers

class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def request(url, *, timeout, headers=None, context=None):
    req = urllib.request.Request(url, headers={"User-Agent": UA, **(headers or {})})
    if req.has_header("Authorization"):
        settings.require_credential_transport(url)
    handlers = [NoRedirect()]
    if settings.loopback_endpoint(url):
        handlers.append(urllib.request.ProxyHandler({}))
    if context is not None:
        handlers.append(urllib.request.HTTPSHandler(context=context))
    return urllib.request.build_opener(*handlers).open(req, timeout=timeout)


def fetch_json(url: str, timeout: float = 12, headers: dict | None = None, context=None):
    with request(url, timeout=timeout, headers={"Accept": "application/json", **(headers or {})}, context=context) as response:
        return json.load(response)


def fetch_text(url: str, timeout: float = 12) -> str:
    with request(url, timeout=timeout) as response:
        return response.read().decode(errors="replace")


def now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def short_err(e: Exception) -> str:
    if isinstance(e, settings.InsecureHTTPError):
        return str(e)
    return f"HTTP {e.code}" if isinstance(e, urllib.error.HTTPError) else type(e).__name__


class Cache:
    """Per-key TTL cache. A failed refresh keeps the last good value and records the error."""

    def __init__(self):
        self._d: dict = {}
        self._locks: dict = {}
        self._g = threading.Lock()

    def get(self, key, ttl: float, fn, *, scope=None):
        with self._g:
            lock = self._locks.setdefault(key, threading.Lock())
        hit = self._d.get(key)
        if hit and hit["scope"] == scope and time.time() - hit["t"] < ttl:
            return hit["v"]
        # Never queue behind a slow refresh: serve the last value (or a loading marker) while another thread fetches.
        if not lock.acquire(blocking=False):
            return hit["v"] if hit and hit["scope"] == scope else {"loading": True}
        with _Release(lock):
            hit = self._d.get(key)
            if hit and hit["scope"] == scope and time.time() - hit["t"] < ttl:
                return hit["v"]
            try:
                v = fn()
                self._d[key] = {"t": time.time(), "v": v, "scope": scope}
                return v
            except Exception as e:  # noqa: BLE001
                if hit and hit["scope"] == scope:
                    stale = dict(hit["v"]) if isinstance(hit["v"], dict) else {"data": hit["v"]}
                    stale["error"] = short_err(e)
                    stale["stale_since"] = datetime.fromtimestamp(hit["t"]).astimezone().isoformat(timespec="seconds")
                    return stale
                return {"error": short_err(e)}


class _Release:
    def __init__(self, lock):
        self.lock = lock

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.lock.release()


CACHE = Cache()
CACHE_DIR = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "homelab-overview"
ACCESS = OverviewAccess()


# ---------------------------------------------------------------- service status

def status() -> dict:
    endpoint = str(cfg("OV_STATUS_URL", "")).rstrip("/")
    if not endpoint:
        return {"configured": False, "needs": ["OV_STATUS_URL"]}
    def load():
        d = fetch_json(f"{endpoint}/services", timeout=15)
        d["source"] = endpoint
        d["checked"] = now_iso()
        return d
    return CACHE.get("status", 10, load, scope=endpoint)


def status_logs(idx: int) -> str:
    endpoint = str(cfg("OV_STATUS_URL", "")).rstrip("/")
    if not endpoint:
        return "Status checks are not connected."
    return fetch_text(f"{endpoint}/logs?idx={idx}", timeout=15)


# ---------------------------------------------------------------- agents (gh-agent dashboard)

AGENT_FIELDS = ("repo", "number", "type", "title", "reason", "agent", "requester", "outcome", "detail", "url",
                "result_url", "runner", "agent_id", "seq", "started", "ended", "cost_usd", "tokens", "requests")


def agents_connection():
    endpoint, token = settings.get_many("OV_AGENTS_URL", "OV_AGENTS_TOKEN")
    endpoint = endpoint.rstrip("/")
    if endpoint and not token and settings.loopback_endpoint(endpoint):
        token = ACCESS.read_service_token()
    return endpoint, {"Authorization": f"Bearer {token}"} if endpoint and token else {}


def agents() -> dict:
    endpoint, headers = agents_connection()
    if not endpoint:
        return {"configured": False, "needs": ["OV_AGENTS_URL"], "repos": [], "running": [], "queued": [], "finished": [], "attention": []}
    def load():
        d = fetch_json(f"{endpoint}/api/status", timeout=20, headers=headers)
        config = d.get("config") or {}
        return {
            "checked": now_iso(),
            "source": endpoint,
            "public": str(cfg("OV_AGENTS_PUBLIC", "")).rstrip("/"),
            "now": d.get("now"),
            "loop": d.get("loop"),
            "config": {k: config.get(k) for k in ("mode", "model", "max_parallel", "runner", "timeout_seconds")},
            "repos": d.get("repos") or [],
            "running": d.get("running") or [],
            "queued": d.get("queued") or [],
            "queue_error": d.get("queue_error"),
            "finished": [{k: r.get(k) for k in AGENT_FIELDS} for r in (d.get("finished") or [])[:40]],
            "today": d.get("today"),
            "cost": d.get("cost"),
            "attention": d.get("attention") or [],
        }
    return CACHE.get("agents", 15, load, scope=(endpoint, headers.get("Authorization"), cfg("OV_AGENTS_PUBLIC")))


def limits() -> dict:
    endpoint, headers = agents_connection()
    if not endpoint:
        return {"configured": False}

    def load():
        try:
            return fetch_json(f"{endpoint}/api/usage-limits", timeout=15, headers=headers)
        except settings.InsecureHTTPError as exc:
            return {"error": str(exc)}
        except (OSError, ValueError):
            return {"error": "Could not reach subscription limits on the agents dashboard."}
    return CACHE.get("limits", 60, load, scope=(endpoint, headers.get("Authorization")))


# ---------------------------------------------------------------- Aperture usage

def aperture_connection():
    endpoint, token = settings.get_many("OV_APERTURE_URL", "OV_APERTURE_TOKEN")
    return endpoint.rstrip("/"), {"Authorization": f"Bearer {token}"} if token else {}


def ap(path: str, params: dict | list | None = None, timeout: float = 20):
    endpoint, headers = aperture_connection()
    if not endpoint:
        raise RuntimeError("Aperture is not connected")
    q = ("?" + urllib.parse.urlencode(params, doseq=True)) if params else ""
    return fetch_json(f"{endpoint}{path}{q}", timeout=timeout, headers=headers)


def iso_z(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def local_tz():
    try:
        from zoneinfo import ZoneInfo
        return ZoneInfo(cfg("OV_TZ"))
    except Exception:  # noqa: BLE001
        return datetime.now().astimezone().tzinfo


def totals(entries: list) -> dict:
    keys = ("total_input_tokens", "total_output_tokens", "total_cached_tokens", "total_reasoning_tokens",
            "total_requests", "cost_data_count", "cost_eligible_count")
    t = {k: sum(int(e.get(k) or 0) for e in entries) for k in keys}
    t["total_estimated_cost_dollars"] = round(sum(float(e.get("total_estimated_cost_dollars") or 0) for e in entries), 6)
    return t


def buckets(range_key: str) -> list[tuple[datetime, datetime, str]]:
    """Hourly buckets for 24h, local-day buckets for 7d/30d (oldest first)."""
    tz = local_tz()
    now = datetime.now(tz)
    if range_key == "24h":
        end = now.replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)
        return [(end - timedelta(hours=i + 1), end - timedelta(hours=i), (end - timedelta(hours=i + 1)).isoformat())
                for i in reversed(range(24))]
    days = RANGES[range_key] // 24
    today = now.replace(hour=0, minute=0, second=0, microsecond=0)
    out = []
    for i in reversed(range(days)):
        start = today - timedelta(days=i)
        # recompute midnight in tz to survive DST shifts
        start = datetime(start.year, start.month, start.day, tzinfo=tz)
        nxt = start + timedelta(days=1)
        end = datetime(nxt.year, nxt.month, nxt.day, tzinfo=tz)
        out.append((start, end, start.date().isoformat()))
    return out


def usage(range_key: str) -> dict:
    if range_key not in RANGES:
        range_key = "7d"
    if not str(cfg("OV_APERTURE_URL", "")).strip():
        return {"configured": False, "needs": ["OV_APERTURE_URL"], "range": range_key, "series": [], "users": [], "models": [], "clients": [], "sessions": []}

    def load():
        rng = {"timestamp_range": range_key}
        with ThreadPoolExecutor(max_workers=8) as pool:
            f_users = pool.submit(ap, "/api/adoption-dashboard", rng)
            f_models = pool.submit(ap, "/api/adoption-dashboard/by-dimension", {"dimension": "model", **rng})
            f_clients = pool.submit(ap, "/api/adoption-dashboard/by-dimension", {"dimension": "user_agent", **rng})
            f_ids = pool.submit(ap, "/api/filter-options", rng)
            bk = buckets(range_key)
            f_series = [pool.submit(ap, "/api/adoption-dashboard",
                                    {"timestamp_from": iso_z(a), "timestamp_to": iso_z(b)}) for a, b, _ in bk]
            users = f_users.result().get("entries") or []
            models = f_models.result().get("entries") or []
            clients = f_clients.result().get("entries") or []
            try:
                ids = {i["login_name"]: i for i in (f_ids.result().get("identities") or [])}
            except Exception:  # noqa: BLE001
                ids = {}
            series = []
            for (a, b, label), fut in zip(bk, f_series):
                ent = fut.result().get("entries") or []
                t = totals(ent)
                series.append({"label": label, "from": a.isoformat(), "to": b.isoformat(),
                               "cost": t["total_estimated_cost_dollars"], "requests": t["total_requests"],
                               "tokens": t["total_input_tokens"] + t["total_output_tokens"] + t["total_cached_tokens"],
                               "by_user": {e["login_name"]: round(float(e.get("total_estimated_cost_dollars") or 0), 6)
                                           for e in ent}})
        for u in users:
            i = ids.get(u["login_name"]) or {}
            u["display_name"] = i.get("display_name") or ""
            u["kind"] = i.get("kind") or ("tagged" if u["login_name"].startswith("tag:") else "user")
        key = lambda e: float(e.get("total_estimated_cost_dollars") or 0)  # noqa: E731
        return {
            "range": range_key,
            "checked": now_iso(),
            "source": str(cfg("OV_APERTURE_URL", "")).rstrip("/"),
            "totals": totals(users),
            "users": sorted(users, key=key, reverse=True),
            "models": sorted(models, key=key, reverse=True),
            "clients": sorted(clients, key=key, reverse=True),
            "series": series,
            "series_unit": "hour" if range_key == "24h" else "day",
            "sessions": top_sessions(RANGES[range_key]),
        }
    return CACHE.get(("usage", range_key), 120, load, scope=cfg("OV_APERTURE_URL"))


def top_sessions(hours: int, n: int = 12) -> list:
    since = datetime.now(timezone.utc) - timedelta(hours=hours)
    rows = []
    for page in range(12):
        d = ap("/api/sessions", {"page": page, "limit": 100})
        batch = d.get("sessions") or []
        rows.extend(batch)
        if not batch or len(batch) < 100:
            break
        last = batch[-1].get("latest_timestamp") or ""
        if last and parse_ts(last) < since:
            break
    rows = [r for r in rows if r.get("latest_timestamp") and parse_ts(r["latest_timestamp"]) >= since]
    rows.sort(key=lambda r: float(r.get("total_estimated_cost_dollars") or 0), reverse=True)
    keep = ("session_id", "request_count", "total_input_tokens", "total_output_tokens", "total_cached_tokens",
            "total_estimated_cost_dollars", "models", "login_name", "user_agent", "latest_timestamp",
            "oldest_timestamp", "total_duration_ms", "total_tool_use_count")
    return [{k: r.get(k) for k in keep} for r in rows[:n]]


def parse_ts(s: str) -> datetime:
    # Aperture sends nanosecond precision; trim to microseconds for fromisoformat
    s = re.sub(r"(\.\d{6})\d+", r"\1", s.replace("Z", "+00:00"))
    return datetime.fromisoformat(s)


# ---------------------------------------------------------------- network

def tailscale_status(timeout=5) -> dict:
    if cfg("OV_TAILSCALE_ENABLED", False) is not True:
        return {"configured": False, "peers": {}}
    try:
        out = subprocess.run(["tailscale", "status", "--json"], capture_output=True, text=True, timeout=timeout, check=True)
        d = json.loads(out.stdout)
    except Exception as e:  # noqa: BLE001
        return {"configured": True, "error": short_err(e), "peers": {}}
    peers = {}
    for p in [d.get("Self") or {}, *(d.get("Peer") or {}).values()]:
        name = (p.get("DNSName") or "").split(".")[0]
        if not name:
            continue
        last = p.get("LastSeen") or ""
        peers[name] = {
            "dns": name,
            "host": p.get("HostName"),
            "os": p.get("OS"),
            "online": bool(p.get("Online")) or p is d.get("Self"),
            "tags": p.get("Tags") or [],
            "ip": (p.get("TailscaleIPs") or [None])[0],
            "last_seen": None if last.startswith("0001") else last,
            "exit_node": bool(p.get("ExitNodeOption")),
            "relay": p.get("Relay"),
            "direct": bool(p.get("CurAddr")),
            "self": p is d.get("Self"),
        }
    if d.get("BackendState") not in (None, "Running"):
        return {"configured": True, "error": "Tailscale is not running.", "peers": {}}
    return {"configured": True, "peers": peers, "self": (d.get("Self") or {}).get("HostName"), "version": d.get("Version"),
            "services": (d.get("CertDomains") or [])}


def tcp_probe(host: str, port: int, timeout: float = 2.0) -> dict:
    t0 = time.time()
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return {"ok": True, "ms": int((time.time() - t0) * 1000)}
    except OSError as e:
        return {"ok": False, "ms": int((time.time() - t0) * 1000), "error": str(e)[:80]}


def _pve_context():
    endpoint, token = settings.get_many("OV_PVE_URL", "OV_PVE_TOKEN")
    if not (endpoint and token):
        return None
    return endpoint.rstrip("/"), token


def _pve_ssl_context():
    allow = cfg("OV_PVE_ALLOW_SELF_SIGNED", False)
    if isinstance(allow, str):
        allow = allow.strip().lower() in {"1", "true", "yes", "on"}
    if allow:
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        return ctx
    ca = cfg("OV_PVE_CA_FILE")
    return ssl.create_default_context(cafile=ca or None)


def percent(value, capacity):
    if not isinstance(value, (int, float)) or not isinstance(capacity, (int, float)) or capacity <= 0:
        return None
    if not math.isfinite(value) or not math.isfinite(capacity):
        return None
    return round(min(100, max(0, 100 * value / capacity)), 1)


def pve_vms() -> dict:
    context = _pve_context()
    if not context:
        return {"configured": False}
    endpoint, token = context
    d = fetch_json(f"{endpoint}/api2/json/cluster/resources", timeout=8,
                   headers={"Authorization": f"PVEAPIToken={token}"}, context=_pve_ssl_context())
    resources = [{k: v.get(k) for k in ("vmid", "name", "status", "type", "node", "cpu", "maxcpu", "mem", "maxmem", "uptime")}
                 for v in d.get("data") or [] if v.get("type") in ("qemu", "lxc", "node")]
    vms = [r for r in resources if r.get("type") in ("qemu", "lxc")]
    for row in resources:
        row["cpu_pct"] = percent(row["cpu"], 1) if row["maxcpu"] else None
        row["mem_pct"] = percent(row["mem"], row["maxmem"])
    return {"configured": True, "resources": resources, "vms": sorted(vms, key=lambda v: v.get("vmid") or 0)}


def discovery() -> dict:
    data = network()
    peers = data.get("tailscale", {}).get("peers", {})
    excluded = set(data.get("topology", {}).get("exclude_peers", []))
    return {"tailscale": sorted((peer for name, peer in peers.items() if name not in excluded),
                                key=lambda peer: peer["dns"]),
            "proxmox": data.get("proxmox", {}).get("resources", [])}


def load_topology() -> dict:
    try:
        data = json.loads(TOPOLOGY.read_text())
    except FileNotFoundError:
        return {"hosts": [], "edges": [], "exclude_peers": []}
    if not isinstance(data, dict):
        raise ValueError("topology must be an object")
    if "hosts" not in data:
        hosts = []

        def flatten(row, parent=None):
            host = {key: value for key, value in row.items() if key not in {"groups", "nodes"}}
            if parent:
                host["parent"] = parent
            hosts.append(host)
            for child in [*row.get("nodes", []), *row.get("groups", [])]:
                flatten(child, host["id"])

        for group in data.get("groups", []):
            flatten(group)
        data = {key: value for key, value in data.items() if key != "groups"} | {"hosts": hosts}
    return data


def probe_address(value):
    if not isinstance(value, str) or len(value) > 253 or not value.isascii():
        raise ValueError("probes must use hostname:port, IPv4:port or [IPv6]:port")
    address, _, port = value.rpartition(":")
    if not port.isdecimal() or len(port) > 5 or not 1 <= int(port) <= 65535:
        raise ValueError("probe ports must be between 1 and 65535")
    if address.startswith("[") and address.endswith("]"):
        host = str(ipaddress.IPv6Address(address[1:-1]))
    else:
        host = address
        if not all(re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?", label)
                   for label in host.removesuffix(".").split(".")):
            raise ValueError("invalid probe host")
    return host, int(port)


HOST_TEXT = {"kind": 40, "role": 200, "sub": 200, "ts": 200, "check": 200, "monitor": 200,
             "guest": 40, "pve_node": 80, "parent": 80, "site": 80, "expect": 20, "icon": 20}


def validate_hosts(hosts):
    if not isinstance(hosts, list) or len(hosts) > 250:
        raise ValueError("hosts must be a list with at most 250 entries")
    rows = {}
    total_probes = 0
    for host in hosts:
        if not isinstance(host, dict):
            raise ValueError("each host must be an object")
        ident, label = host.get("id"), host.get("label")
        if not isinstance(ident, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,79}", ident) or ident in rows:
            raise ValueError("host IDs must be unique and use letters, numbers, periods, underscores, colons or hyphens")
        if not isinstance(label, str) or not label.strip() or len(label) > 160 or not label.isprintable():
            raise ValueError("host labels must be 1–160 printable characters")
        row = {"id": ident, "label": label}
        for key, limit in HOST_TEXT.items():
            value = host.get(key)
            if value is None or value == "":
                continue
            if not isinstance(value, str) or len(value) > limit or not value.isprintable():
                raise ValueError(f"invalid host field {key}")
            row[key] = value
        vmid = host.get("vmid")
        if vmid is not None and vmid != "":
            if isinstance(vmid, str) and re.fullmatch(r"[0-9]{1,9}", vmid):
                vmid = int(vmid)
            if type(vmid) is not int or not 1 <= vmid <= 999_999_999:
                raise ValueError("VM ID must be a positive integer")
            row["vmid"] = vmid
        probes = host.get("probes", [])
        if not isinstance(probes, list) or len(probes) > 8:
            raise ValueError("each host may have up to eight probes")
        for probe in probes:
            probe_address(probe)
        total_probes += len(probes)
        if total_probes > 32:
            raise ValueError("topology may have up to 32 probes")
        row["probes"] = probes
        if "pos" in host:
            pos = host["pos"]
            if not isinstance(pos, list) or len(pos) != 2 or not all(
                    type(v) in (int, float) and 0 <= v <= limit for v, limit in zip(pos, (862, 50_000))):
                raise ValueError("invalid diagram position")
            row["pos"] = pos
        featured = host.get("featured", [])
        allowed = {"services", "agents", "overview", "status"}
        if not isinstance(featured, list) or len(featured) > len(allowed) or any(
                not isinstance(role, str) or role not in allowed for role in featured):
            raise ValueError("invalid featured host role")
        row["featured"] = list(dict.fromkeys(featured))
        for key in ("show_map", "inferred", "local_checks", "only_discovered"):
            if key in host:
                if type(host[key]) is not bool:
                    raise ValueError(f"{key} must be true or false")
                row[key] = host[key]
        rows[ident] = row
    for ident, host in rows.items():
        seen = {ident}
        while (parent := host.get("parent")) is not None:
            if parent not in rows or parent in seen:
                raise ValueError("host parents must exist and cannot form a cycle")
            seen.add(parent)
            host = rows[parent]
    return list(rows.values())


def save_hosts(hosts):
    clean = validate_hosts(hosts)
    ids = {host["id"] for host in clean}
    path = TOPOLOGY
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with settings._file_lock(path):
        current = load_topology()
        updated = {**current, "hosts": clean, "edges": [edge for edge in current.get("edges", [])
                                                       if edge["from"] in ids and edge["to"] in ids]}
        if path.exists():
            settings._atomic_unlocked(path.with_suffix(path.suffix + ".bak"), path.read_text())
        settings._atomic_unlocked(path, json.dumps(updated, indent=2) + "\n")
    return updated


def network() -> dict:
    def load():
        topo = load_topology()
        ts = tailscale_status()
        probes = {}
        with ThreadPoolExecutor(max_workers=8) as pool:
            futs = {}
            for n in topo["hosts"]:
                for pr in n.get("probes") or []:
                    h, p = probe_address(pr)
                    futs[(n["id"], pr)] = pool.submit(tcp_probe, h, p)
            for (nid, pr), f in futs.items():
                probes.setdefault(nid, {})[pr] = f.result()
        try:
            pve = pve_vms()
        except Exception as e:  # noqa: BLE001
            pve = {"configured": True, "error": short_err(e)}
        return {"checked": now_iso(), "topology": topo, "tailscale": ts, "probes": probes, "proxmox": pve}
    try:
        revision = TOPOLOGY.stat().st_mtime_ns
    except FileNotFoundError:
        revision = None
    key = (revision, cfg("OV_TAILSCALE_ENABLED"), cfg("OV_PVE_URL"),
           cfg("OV_PVE_ALLOW_SELF_SIGNED"), cfg("OV_PVE_CA_FILE"))
    return CACHE.get("network", 20, load, scope=key)


# ---------------------------------------------------------------- http

PAGE = HERE / "index.html"


APP_KEYS = {entry["key"] for entry in settings.schema("overview")
            if entry["key"].startswith("OV_") or entry["key"] in (
                "DASH_OWNER_LOGIN", "DASH_ALLOW_IPS", "DASH_TRUST_TAILSCALE_HEADERS", "DASH_ALLOW_INSECURE_HTTP",
            )}


def settings_payload():
    return {"schema": [entry for entry in settings.schema("overview") if entry["key"] in APP_KEYS],
            "settings": {key: value for key, value in settings.public("overview").items()
                         if key.removesuffix("__environment") in APP_KEYS}}


def save_settings(data):
    updates = data.get("settings")
    if not isinstance(updates, dict) or updates.keys() - APP_KEYS:
        raise ValueError("invalid overview settings")
    for key in ("OV_AZ_CREDIT_START", "OV_AZ_CREDIT_EXPIRES"):
        if updates.get(key):
            if not isinstance(updates[key], str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", updates[key]):
                raise ValueError("credit dates must use YYYY-MM-DD")
            date.fromisoformat(updates[key])
    amount = updates.get("OV_AZ_CREDIT_USD")
    if amount and (not isinstance(amount, str) or not re.fullmatch(r"[0-9]{1,9}(?:\.[0-9]{1,2})?", amount)):
        raise ValueError("credit amount must be a non-negative dollar amount")
    settings.save(updates)
    return settings_payload()


def probe_connection(data):
    key = data.get("key")
    context = None
    headers = {}
    routes = {"OV_STATUS_URL": "/services", "OV_AGENTS_URL": "/api/status",
              "OV_APERTURE_URL": "/api/adoption-dashboard?timestamp_range=24h", "OV_ACCESS_POLICY_REPO": ""}
    try:
        if key == "OV_TAILSCALE_ENABLED":
            result = tailscale_status()
            return connection_status(result["configured"], not result.get("error"))
        if key == "OV_AZ_SUBSCRIPTION":
            if sources.az_configured():
                return connection_status(False)
            sources.test_azure()
            return connection_status(True, True)
        if key == "OV_PVE_URL":
            configured = _pve_context()
            if not configured:
                return connection_status(False)
            endpoint, token = configured
            context = _pve_ssl_context()
            route = "/api2/json/cluster/resources"
            headers["Authorization"] = f"PVEAPIToken={token}"
        elif key == "OV_CMK_URL":
            endpoint, headers = sources.checkmk_connection()
            if not endpoint:
                return connection_status(False)
            route = sources.CMK_SERVICES
        elif isinstance(key, str) and key in routes:
            endpoint, route = cfg(key), routes[key]
            if not endpoint:
                return connection_status(False)
            if key == "OV_APERTURE_URL":
                endpoint, headers = aperture_connection()
            elif key == "OV_AGENTS_URL":
                endpoint, headers = agents_connection()
        else:
            raise ValueError("unsupported connection")
        if not endpoint:
            return connection_status(False)
        with request(endpoint.rstrip("/") + route, timeout=5, headers=headers, context=context):
            return connection_status(True, True)
    except (OSError, KeyError, TypeError, json.JSONDecodeError) as exc:
        return {**connection_status(True), "detail": short_err(exc)}


def connection_status(configured, ok=False):
    return {"ok": bool(configured and ok), "status": "Connected" if configured and ok else
            "Problem" if configured else "Not connected"}


def azure_data():
    if sources.az_configured():
        return sources.azure_costs()
    scope = sources.AzureBillingCache.current_scope()
    with AZURE_LOCK:
        global AZURE
        if AZURE is None or AZURE.scope != scope:
            AZURE = sources.AzureBillingCache(CACHE_DIR / "azure.json")
        return AZURE.get()


def checkmk_data():
    endpoint, headers = sources.checkmk_connection()
    if not endpoint:
        return sources.checkmk_hosts()
    return CACHE.get("checkmk", 30, sources.checkmk_hosts, scope=endpoint)


AZURE_LOCK = threading.Lock()
AZURE = None


def acl():
    repository = cfg("OV_ACCESS_POLICY_REPO")
    if not repository:
        return {"configured": False}
    try:
        payload = json.loads((CACHE_DIR / "acl.json").read_text())
    except FileNotFoundError:
        return {"configured": True, "error": "The policy snapshot has not synced yet."}
    if payload.get("repository", repository).rstrip("/") != repository.rstrip("/"):
        return {"configured": True, "error": "Waiting for a snapshot from the configured policy repository."}
    return {**payload, "repository": repository}


class Handler(BaseHTTPRequestHandler):
    server_version = UA

    def log_message(self, fmt, *args):  # quieter journal: errors only
        if len(args) > 1 and str(args[1]).startswith(("4", "5")):
            sys.stderr.write(f"Overview request returned {args[1]}\n")

    def _send(self, code: int, body: bytes, ctype: str, *, cookie=None):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Frame-Options", "DENY")
        if cookie:
            self.send_header("Set-Cookie", cookie)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, obj, code: int = 200):
        self._send(code, json.dumps(obj).encode(), "application/json")

    def _identity(self) -> dict:
        ip = self.client_address[0]
        return ACCESS.identity(
            client_ip=ip,
            login=self.headers.get("Tailscale-User-Login"),
            name=self.headers.get("Tailscale-User-Name"),
            cookie=ACCESS.cookie_value(self.headers.get("Cookie")),
        )

    def _allowed(self, identity) -> bool:
        ip = self.client_address[0]
        return (identity["can_write"] or
                (cfg("OV_ALLOW_ANON") is True and ACCESS._loopback(ip) and not identity["login"]))

    def _read_object(self, limit):
        size = int(self.headers.get("Content-Length", "0"))
        if not 0 < size <= limit:
            raise ValueError("invalid request size")
        data = json.loads(self.rfile.read(size))
        if not isinstance(data, dict):
            raise ValueError("expected a JSON object")
        return data

    def _scheme(self):
        if isinstance(self.connection, ssl.SSLSocket):
            return "https"
        if ACCESS.trusted_proxy(self.client_address[0]):
            if self.headers.get("X-Forwarded-Proto", "").lower() == "https":
                return "https"
        return "http"

    def _forwarded_host(self):
        return self.headers.get("X-Forwarded-Host") if ACCESS.trusted_proxy(self.client_address[0]) else None

    def _same_origin(self):
        return ACCESS.same_origin(self.headers.get("Origin"), self._scheme(), self.headers.get("Host"),
                                  self._forwarded_host())

    def _write_json(self, path: str, fn):
        identity = self._identity()
        origin = self.headers.get("Origin") if self._same_origin() else None
        gate = ACCESS.write_gate(identity=identity, csrf=self.headers.get("X-CSRF-Token"),
                                 content_type=self.headers.get("Content-Type"),
                                 origin=origin, host=self.headers.get("Host"), forwarded_host=self._forwarded_host())
        if gate:
            self._json({"error": gate[1]}, gate[0])
            return
        status_code, keys = 200, []
        try:
            data = self._read_object(1_000_000)
            if path == "/api/settings" and isinstance(data.get("settings"), dict):
                keys = data["settings"].keys() & APP_KEYS
            elif path == "/api/hosts":
                keys = ["hosts"]
            elif path == "/api/test":
                keys = ["key"]
            result = fn(data)
        except PermissionError as exc:
            status_code, result = 403, {"error": str(exc)}
        except (ValueError, TypeError) as exc:
            status_code, result = 400, {"error": str(exc)}
        except OSError:
            status_code, result = 500, {"error": "Could not write the overview configuration."}
        ACCESS.audit(ip=self.client_address[0], path=path, keys=keys, status=status_code,
                     login=identity["login"] if identity["auth"] == "tailscale" else None, source=identity["auth"])
        self._json(result, status_code)

    def do_GET(self):  # noqa: N802
        path, _, query = self.path.partition("?")
        q = urllib.parse.parse_qs(query)
        if path == "/healthz":
            return self._send(200, b"ok\n", "text/plain")
        bootstrap = path in ("/", "/index.html", "/api/whoami") or bool(re.fullmatch(r"/ui/[a-z]+\.(?:js|css)", path)) or path.startswith("/static/fonts/")
        ident = self._identity()
        allowed = self._allowed(ident)
        if not bootstrap and not allowed:
            return self._send(403, b"sign-in required\n", "text/plain")
        try:
            if path in ("/", "/index.html"):
                return self._send(200, PAGE.read_bytes(), "text/html; charset=utf-8")
            m = re.fullmatch(r"/ui/([a-z]+)\.(js|css)", path)
            if m and (HERE / "ui" / f"{m.group(1)}.{m.group(2)}").is_file():
                ctype = "text/javascript" if m.group(2) == "js" else "text/css"
                return self._send(200, (HERE / "ui" / f"{m.group(1)}.{m.group(2)}").read_bytes(), ctype + "; charset=utf-8")
            if path.startswith("/static/fonts/"):
                name = path.rsplit("/", 1)[-1]
                f = HERE / "static" / "fonts" / name
                if re.fullmatch(r"[a-z0-9-]+\.woff2", name) and f.is_file():
                    return self._send(200, f.read_bytes(), "font/woff2")
                return self._send(404, b"not found\n", "text/plain")
            if path == "/api/whoami":
                return self._json({key: ident[key] for key in ("login", "name", "can_write", "csrf", "auth")} |
                                  {"can_read": allowed,
                                   "identity_headers_ignored": ACCESS.header_notice(self.client_address[0], self.headers)})
            if path in ("/api/settings", "/api/hosts") and not ident["can_write"]:
                return self._json({"error": "owner only"}, 403)
            if path == "/api/settings":
                return self._json(settings_payload())
            if path == "/api/hosts":
                return self._json({"topology": load_topology(), "discovery": discovery()})
            if path == "/api/status":
                return self._json(status())
            if path == "/api/status/logs":
                idx = int((q.get("idx") or ["-1"])[0])
                return self._send(200, status_logs(idx).encode(), "text/plain; charset=utf-8")
            if path == "/api/agents":
                return self._json(agents())
            if path == "/api/limits":
                return self._json(limits())
            if path == "/api/usage":
                return self._json(usage((q.get("range") or ["7d"])[0]))
            if path == "/api/network":
                return self._json(network())
            if path == "/api/acl":
                if ident["auth"] != "tailscale" or not ACCESS.header_owner(self.client_address[0], ident["login"]):
                    return self._json({"error": "explicit Tailscale owner required"}, 403)
                return self._json(acl())
            if path == "/api/azure":
                return self._json(azure_data())
            if path == "/api/checkmk":
                return self._json(checkmk_data())
            if path == "/api/overview":
                return self._json(overview())
        except Exception as e:  # noqa: BLE001
            return self._json({"error": short_err(e)}, 502)
        self._send(404, b"not found\n", "text/plain")

    def do_POST(self):  # noqa: N802
        path, _, _ = self.path.partition("?")
        if path == "/api/sign-in":
            if not self._same_origin():
                return self._json({"error": "same-origin request required"}, 403)
            if self.headers.get_content_type() != "application/json":
                return self._json({"error": "Content-Type must be application/json"}, 415)
            try:
                token = self._read_object(8192).get("token")
                if not isinstance(token, str):
                    raise ValueError("enter the admin token")
                result = ACCESS.sign_in(token, self.client_address[0], secure=self._scheme() == "https")
            except PermissionError as exc:
                return self._json({"error": str(exc)}, 403)
            except ValueError as exc:
                return self._json({"error": str(exc)}, 400)
            cookie = ACCESS.session_cookie(result["session"], result["secure"])
            return self._send(200, json.dumps({"can_read": True, "can_write": True, "auth": "session",
                                               "csrf": result["csrf"]}).encode(), "application/json", cookie=cookie)
        handlers = {"/api/settings": save_settings, "/api/hosts": lambda data: {"topology": save_hosts(data.get("hosts"))},
                    "/api/test": probe_connection}
        if path in handlers:
            return self._write_json(path, handlers[path])
        self._send(404, b"not found\n", "text/plain")

    do_HEAD = do_GET


def overview() -> dict:
    with ThreadPoolExecutor(max_workers=4) as pool:
        fs = pool.submit(status)
        fa = pool.submit(agents)
        fu = pool.submit(usage, "24h")
        fw = pool.submit(usage, "7d")
        fn = pool.submit(network)
        return {"checked": now_iso(), "status": fs.result(), "agents": fa.result(),
                "usage_24h": strip_usage(fu.result()), "usage_7d": strip_usage(fw.result()),
                "network": fn.result()}


def strip_usage(u: dict) -> dict:
    return {k: u.get(k) for k in ("range", "totals", "error", "checked", "series", "users")}


def warm():
    """Warm billing and the slow Aperture ranges without blocking page loads."""
    while True:
        if not sources.az_configured():
            azure_data()
        for r in (RANGES if cfg("OV_APERTURE_URL") else ()):
            try:
                usage(r)
            except Exception:  # noqa: BLE001
                pass
        time.sleep(100)


def main():
    if len(sys.argv) > 1 and sys.argv[1] == "dump":
        what = sys.argv[2] if len(sys.argv) > 2 else "overview"
        fn = {"overview": overview, "status": status, "agents": agents, "network": network,
              "usage": lambda: usage(sys.argv[3] if len(sys.argv) > 3 else "7d")}[what]
        print(json.dumps(fn(), indent=2))
        return
    token_path = ACCESS.ensure_admin_token()
    threading.Thread(target=warm, daemon=True).start()
    srv = ThreadingHTTPServer((HOST, PORT), Handler)
    srv.daemon_threads = True
    print(f"homelab-overview on http://{HOST}:{PORT}", flush=True)
    print(f"Admin token file: {token_path}", flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()
