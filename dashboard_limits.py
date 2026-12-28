"""Read and sanitize subscription usage from the local Orchestrator API."""
from collections import Counter
from datetime import datetime, timezone
from http.client import HTTPConnection, HTTPException
import json
import math
from pathlib import Path
from threading import Lock
import time

import settings

RUNFILE = Path.home() / ".ao/running.json"
PLANS = {"pro": "Pro", "plus": "Plus", "team": "Team"}
WINDOW_LABELS = ("Session (5h)", "Weekly")
_lock = Lock()
_cached = None
_expires = 0


def _accounts():
    try:
        port = int(json.loads(RUNFILE.read_text())["port"])
    except (OSError, ValueError, TypeError, KeyError):
        return []
    if not 1 <= port <= 65535:
        return []
    conn = HTTPConnection("127.0.0.1", port, timeout=10)
    try:
        conn.request("GET", "/api/v1/agents/accounts?refresh=true")
        with conn.getresponse() as response:
            if response.status != 200:
                raise HTTPException("Account lookup failed")
            return json.load(response)["accounts"]
    finally:
        conn.close()


def _utc(value):
    if not isinstance(value, str):
        return None
    try:
        stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return stamp.astimezone(timezone.utc) if stamp.tzinfo else None
    except (ValueError, OverflowError):
        return None


def _iso(stamp):
    return stamp.isoformat().replace("+00:00", "Z") if stamp else None


def _windows(limits):
    windows = []
    for window in limits.get("windows") or []:
        label = window.get("label")
        if label not in WINDOW_LABELS:
            continue
        used = window.get("usedPercent")
        duration = window.get("durationMinutes")
        windows.append({
            "label": label,
            "usedPercent": used if type(used) in (int, float) and used >= 0 and math.isfinite(used) else None,
            "resetsAt": _iso(_utc(window.get("resetsAt"))),
            "durationMinutes": duration if type(duration) is int and duration > 0 else None,
        })
    return windows


def _account_aliases():
    try:
        aliases = json.loads(settings.get("DASH_ACCOUNT_ALIASES", "{}"))
    except (ValueError, RecursionError):
        return {}
    if not isinstance(aliases, dict):
        return {}
    return {key.casefold(): value for key, value in aliases.items() if isinstance(value, str)}


def _email_label(account, aliases):
    email = account.get("email")
    if isinstance(email, str):
        local_part, separator, _ = email.strip().partition("@")
        if separator and local_part:
            return aliases.get(local_part.casefold(), local_part)
    return None


def _sanitize(accounts):
    accounts = [a for a in accounts if a.get("provider") in ("claude", "codex")]
    accounts.sort(key=lambda a: str(a.get("id") or ""))
    aliases = _account_aliases()
    email_labels = [_email_label(account, aliases) for account in accounts]
    email_totals = Counter(
        (account["provider"], label.casefold())
        for account, label in zip(accounts, email_labels) if label is not None
    )
    totals = Counter((a["provider"], a.get("plan")) for a in accounts)
    seen = Counter()
    output, fetched = [], []
    for account, email_label in zip(accounts, email_labels):
        provider, plan = account["provider"], account.get("plan")
        group = (provider, plan)
        seen[group] += 1
        plan_label = PLANS.get(plan, "Account")
        if email_label is not None:
            label = email_label
            if email_totals[provider, email_label.casefold()] > 1:
                label += f" ({plan_label})"
        else:
            label = plan_label
            if totals[group] > 1:
                label += f" {seen[group]}"
        signed_in = account.get("signedIn") is True
        limits = (account.get("limits") or {}) if signed_in else {}
        stamp = _utc(limits.get("fetchedAt"))
        if stamp:
            fetched.append(stamp)
        output.append({
            "provider": provider,
            "plan": plan if plan in PLANS else None,
            "label": label,
            "signedIn": signed_in,
            "windows": _windows(limits),
        })
    output.sort(key=lambda account: (account["provider"], account["label"].casefold()))
    return {"accounts": output, "fetchedAt": _iso(max(fetched, default=None))}


def usage_limits():
    global _cached, _expires
    with _lock:
        if time.monotonic() >= _expires:
            try:
                _cached = _sanitize(_accounts())
            except (OSError, HTTPException, ValueError, KeyError, TypeError, AttributeError, OverflowError):
                _cached = {"accounts": [], "fetchedAt": None}
            _expires = time.monotonic() + 60
        return _cached
