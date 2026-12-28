"""Data sources for the homelab overview: Azure Cost Management and Checkmk.

Both are read-only and both are optional: with no credentials configured they report
{"configured": False, "needs": [...]} so the page can say exactly what is missing.

Azure settings are read from the shared dashboard env file:
  OV_AZ_TENANT, OV_AZ_CLIENT_ID, OV_AZ_CLIENT_SECRET   service principal with Cost Management Reader only
  OV_AZ_SUBSCRIPTION                                     subscription id
  OV_AZ_CREDIT_USD (optional), OV_AZ_CREDIT_START    YYYY-MM-DD the current credit began
  OV_AZ_CREDIT_EXPIRES   YYYY-MM-DD the credit expires (UTC), from the credit lot in Azure billing. Without it the
                         window is a guess: OV_AZ_CREDIT_START rolled forward a year at a time
Checkmk:
  OV_CMK_URL       Checkmk site URL
  OV_CMK_USER, OV_CMK_SECRET   automation user with read-only (guest) permissions
"""
from __future__ import annotations

import json
import logging
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from contextlib import suppress
from datetime import date, datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import Lock, Thread

import settings

UA = "homelab-overview"
AI_SERVICES = ("Cognitive Services", "Foundry Models", "Azure OpenAI", "Foundry Tools", "Azure AI Foundry")


def _env(k, d=""):
    return str(settings.get(k, d) or "").strip()


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _retry_delay(headers):
    delays = [0]
    for name, value in headers.items():
        name = name.lower()
        if name == "retry-after" or (name.startswith("x-ms-ratelimit-") and name.endswith("-retry-after")):
            try:
                delays.append(int(value))
            except ValueError:
                if name == "retry-after":
                    try:
                        delays.append(parsedate_to_datetime(value).timestamp() - time.time())
                    except (ValueError, TypeError, OverflowError):
                        pass
    return max(delays)


def _req(url, data=None, headers=None, timeout=30, tries=3):
    for i in range(tries):
        try:
            return _req1(url, data, headers, timeout)
        except urllib.error.HTTPError as e:
            if e.code != 429 or i == tries - 1:
                raise
            delay = _retry_delay(e.headers) or 10 * (2 ** i)
            if delay > 60:
                raise  # Let the billing cache schedule the next attempt for a longer cooldown.
            time.sleep(delay + 1)


def _req1(url, data=None, headers=None, timeout=30):
    body = None
    if data is not None:
        body = data if isinstance(data, bytes) else json.dumps(data).encode()
    req = urllib.request.Request(url, data=body, headers={"User-Agent": UA, **(headers or {})},
                                 method="POST" if body is not None else "GET")
    if data is not None or req.has_header("Authorization"):
        settings.require_credential_transport(url)
    handlers = [NoRedirect()]
    if settings.loopback_endpoint(url):
        handlers.append(urllib.request.ProxyHandler({}))
    with urllib.request.build_opener(*handlers).open(req, timeout=timeout) as r:
        return json.loads(r.read().decode() or "null")


# ---------------------------------------------------------------- Azure Cost Management

_tok = {"v": None, "exp": 0, "scope": None}


def az_configured():
    need = [k for k in ("OV_AZ_TENANT", "OV_AZ_CLIENT_ID", "OV_AZ_CLIENT_SECRET", "OV_AZ_SUBSCRIPTION") if not _env(k)]
    return need


def _az_credentials():
    return settings.get_many("OV_AZ_TENANT", "OV_AZ_CLIENT_ID", "OV_AZ_CLIENT_SECRET")


def _token_request(credentials, send):
    tenant, client, secret = credentials
    form = urllib.parse.urlencode({
        "grant_type": "client_credentials", "client_id": client,
        "client_secret": secret, "scope": "https://management.azure.com/.default"}).encode()
    tenant_id = urllib.parse.quote(tenant, safe="")
    return send(f"https://login.microsoftonline.com/{tenant_id}/oauth2/v2.0/token", form,
                {"Content-Type": "application/x-www-form-urlencoded"})


def _az_token():
    credentials = _az_credentials()
    if _tok["scope"] == credentials and _tok["v"] and time.time() < _tok["exp"] - 120:
        return _tok["v"]
    data = _token_request(credentials, _req)
    _tok.update(v=data["access_token"], exp=time.time() + int(data.get("expires_in", 3600)), scope=credentials)
    return data["access_token"]


def test_azure():
    token = _token_request(_az_credentials(), lambda *args: _req1(*args, timeout=5))["access_token"]
    subscription = urllib.parse.quote(_env("OV_AZ_SUBSCRIPTION"), safe="")
    _req1(f"https://management.azure.com/subscriptions/{subscription}?api-version=2020-01-01",
          headers={"Authorization": f"Bearer {token}"}, timeout=5)


def _az_query(body):
    subscription = urllib.parse.quote(_env("OV_AZ_SUBSCRIPTION"), safe="")
    url = (f"https://management.azure.com/subscriptions/{subscription}"
           "/providers/Microsoft.CostManagement/query?api-version=2023-11-01")
    hdr = {"Authorization": f"Bearer {_az_token()}", "Content-Type": "application/json", "ClientType": UA}
    rows, cols = [], None
    d = _req(url, body, hdr) or {}
    while True:
        p = d.get("properties") or {}
        cols = cols or [c["name"] for c in p.get("columns") or []]
        rows += p.get("rows") or []
        nxt = p.get("nextLink")
        if not nxt:
            break
        parsed = urllib.parse.urlsplit(nxt)
        if parsed.scheme != "https" or parsed.netloc != "management.azure.com":
            raise ValueError("Unexpected Azure billing pagination endpoint")
        d = _req(nxt, body, hdr) or {}
    return [dict(zip(cols, r)) for r in rows]


def credit_window(today: date | None = None):
    """The credit's (start, end): the real expiry if set, else OV_AZ_CREDIT_START rolled forward by years."""
    today = today or date.today()
    raw = _env("OV_AZ_CREDIT_START")
    if not raw:
        return None, None
    start = date.fromisoformat(raw)
    if _env("OV_AZ_CREDIT_EXPIRES"):
        return start, date.fromisoformat(_env("OV_AZ_CREDIT_EXPIRES"))
    while True:
        try:
            nxt = start.replace(year=start.year + 1)
        except ValueError:  # Feb 29
            nxt = start.replace(year=start.year + 1, day=28)
        if nxt > today:
            return start, nxt
        start = nxt


def _ymd(v):
    s = str(v)
    return f"{s[:4]}-{s[4:6]}-{s[6:8]}" if re.fullmatch(r"\d{8}", s) else s[:10]


def azure_costs() -> dict:
    need = az_configured()
    try:
        credit = float(_env("OV_AZ_CREDIT_USD") or 0)
    except ValueError:
        credit = 0
    if not 0 < credit <= 999_999_999.99:
        credit = 0
    if need:
        return {"configured": False, "needs": need, "credit_usd": credit}
    today = date.today()
    start, renew = credit_window(today) if credit else (None, None)
    since = start or (today - timedelta(days=89))
    body = {"type": "ActualCost", "timeframe": "Custom",
            "timePeriod": {"from": f"{since}T00:00:00Z", "to": f"{today}T23:59:59Z"},
            "dataset": {"granularity": "Daily",
                        "aggregation": {"cost": {"name": "Cost", "function": "Sum"}},
                        "grouping": [{"type": "Dimension", "name": "ServiceName"}]}}
    rows = _az_query(body)
    days: dict[str, dict] = {}
    services: dict[str, float] = {}
    currency = "USD"
    for r in rows:
        d = _ymd(r.get("UsageDate"))
        svc = r.get("ServiceName") or "Other"
        c = float(r.get("Cost") or 0)
        currency = r.get("Currency") or currency
        day = days.setdefault(d, {"date": d, "total": 0.0, "ai": 0.0})
        day["total"] += c
        if svc in AI_SERVICES:
            day["ai"] += c
        services[svc] = services.get(svc, 0.0) + c
    series = []
    cur = since
    while cur <= today:  # fill gaps so the trajectory has every day
        k = cur.isoformat()
        series.append({k2: round(v, 4) if isinstance(v, float) else v for k2, v in days.get(k, {"date": k, "total": 0.0, "ai": 0.0}).items()})
        cur += timedelta(days=1)
    spent = sum(x["total"] for x in series)
    # Two paces, because AI spend comes in bursts: the last 7 days, and the last 30 with any burst included.
    # Today and yesterday are left out since billing lags a day or two.
    settled = [x for x in series if x["date"] < (today - timedelta(days=1)).isoformat()]

    def pace(n, key="total"):
        return sum(x[key] for x in settled[-n:]) / max(1, len(settled[-n:]))

    rate, ai_rate, rate_30d = pace(7), pace(7, "ai"), pace(30)
    forecast = None
    if renew:
        left = max(0, (renew - today).days)

        def project(per_day):
            total = spent + per_day * left
            runout = None
            if per_day > 0 and spent < credit and total > credit:
                runout = (today + timedelta(days=int((credit - spent) / per_day))).isoformat()
            return {"projected_total": round(total, 2), "runout_date": runout,
                    "over_by": round(max(0.0, total - credit), 2)}

        forecast = {"days_left": left, **project(rate), "busy": project(rate_30d)}
    return {"configured": True, "currency": currency, "credit_usd": credit,
            "credit_start": start.isoformat() if start else None, "credit_renews": renew.isoformat() if renew else None,
            "since": since.isoformat(), "spent": round(spent, 2),
            "month_to_date": round(sum(x["total"] for x in series if x["date"][:7] == today.isoformat()[:7]), 2),
            "rate_per_day": round(rate, 2), "rate_per_day_30d": round(rate_30d, 2), "ai_rate_per_day": round(ai_rate, 2),
            "series": series, "services": sorted(({"service": k, "cost": round(v, 2)} for k, v in services.items()),
                                                 key=lambda s: -s["cost"]),
            "forecast": forecast,
            "note": "Azure actual cost; the last day or two fill in as billing catches up. Forecast is a 7-day run rate, with a 30-day one beside it."}


def azure_ai_meters():
    today = date.today()
    rows = _az_query({"type": "ActualCost", "timeframe": "Custom",
                      "timePeriod": {"from": f"{today - timedelta(days=29)}T00:00:00Z", "to": f"{today}T23:59:59Z"},
                      "dataset": {"granularity": "None", "aggregation": {"cost": {"name": "Cost", "function": "Sum"}},
                                  "grouping": [{"type": "Dimension", "name": "ServiceName"},
                                               {"type": "Dimension", "name": "Meter"}]}})
    meters = ({"meter": r.get("Meter"), "service": r.get("ServiceName"), "cost": round(float(r.get("Cost") or 0), 4)}
              for r in rows if r.get("ServiceName") in AI_SERVICES)
    return sorted(meters, key=lambda meter: -meter["cost"])[:20]


def _billing_failure(error, minimum_delay):
    if isinstance(error, urllib.error.HTTPError):
        if error.code == 429:
            return ("Azure Cost Management is rate-limiting billing requests (HTTP 429).",
                    max(minimum_delay, _retry_delay(error.headers) + 1))
        return f"Azure billing request failed (HTTP {error.code}).", minimum_delay
    return "Azure billing data could not be fetched.", minimum_delay


class AzureBillingCache:
    """One background refresh at a time, with an owner-only last-good snapshot."""

    ttl = 3600

    def __init__(self, path):
        self.path = path
        self.scope = self.current_scope()
        self.lock = Lock()
        self.refreshing = False
        self.value = None
        self.error = None
        self.refresh_after = 0
        if not az_configured():
            try:
                snapshot = json.loads(path.read_text())
                if snapshot["scope"] in (self.scope, self.scope[:-1]):
                    value = snapshot["value"]
                    self.refresh_after = datetime.fromisoformat(value["checked"]).timestamp() + self.ttl
                    self.value = value
            except (OSError, ValueError, TypeError, KeyError):
                pass

    @staticmethod
    def current_scope():
        return [_env(key) for key in ("OV_AZ_TENANT", "OV_AZ_SUBSCRIPTION", "OV_AZ_CREDIT_START",
                                      "OV_AZ_CREDIT_USD", "OV_AZ_CREDIT_EXPIRES", "OV_AZ_CLIENT_ID")]

    def get(self):
        with self.lock:
            if not self.refreshing and time.time() >= self.refresh_after:
                self.refreshing = True
                Thread(target=self._refresh, daemon=True).start()
            if self.error:
                result = {"error": self.error}
                if self.value:
                    result = {**self.value, **result, "stale_since": self.value["checked"]}
                return result
            return self.value or {"loading": True}

    def _refresh(self):
        delay = self.ttl
        try:
            value = azure_costs()
            if value["configured"]:
                value["checked"] = datetime.now().astimezone().isoformat(timespec="seconds")
                try:
                    value["ai_meters"] = azure_ai_meters()
                    value["ai_meters_checked"] = datetime.now().astimezone().isoformat(timespec="seconds")
                except Exception as exc:  # Keep daily totals even if the meter query fails.
                    value["ai_meters_error"], delay = _billing_failure(exc, self.ttl)
                    if self.value and "ai_meters_checked" in self.value:
                        for key in ("ai_meters", "ai_meters_checked"):
                            value[key] = self.value[key]
                if self.scope == self.current_scope():
                    self._save(value)
        except Exception as exc:
            error, delay = _billing_failure(exc, 60)
            value = None
        else:
            error = None
        with self.lock:
            if value is not None:
                self.value = value
            self.error = error
            self.refresh_after = time.time() + delay
            self.refreshing = False

    def _save(self, value):
        temporary = None
        try:
            self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            with NamedTemporaryFile(mode="w", dir=self.path.parent, delete=False) as stream:
                temporary = Path(stream.name)
                json.dump({"scope": self.scope, "value": value}, stream)
            temporary.replace(self.path)
        except OSError as exc:
            # A read-only or full filesystem should not hide freshly fetched billing data.
            logging.warning("Could not write the Azure billing snapshot: %s", exc)
            if temporary is not None:
                with suppress(OSError):
                    temporary.unlink(missing_ok=True)


# ---------------------------------------------------------------- Checkmk

def cmk_configured():
    return [k for k in ("OV_CMK_URL", "OV_CMK_USER", "OV_CMK_SECRET") if not _env(k)]


PERF = re.compile(r"([^=\s]+)=([-\d.]+)([a-zA-Z%/]*)(?:;([-\d.]*))?(?:;([-\d.]*))?(?:;([-\d.]*))?(?:;([-\d.]*))?")


def _perf(s):
    out = {}
    for m in PERF.finditer(s or ""):
        k, v, unit, warn, crit, lo, hi = m.groups()
        out[k.strip("'")] = {"v": float(v), "unit": unit, "warn": float(warn) if warn else None,
                             "crit": float(crit) if crit else None, "max": float(hi) if hi else None}
    return out


CMK_SERVICES = "/check_mk/api/1.0/domain-types/service/collections/all"


def checkmk_connection():
    base, user, secret = settings.get_many("OV_CMK_URL", "OV_CMK_USER", "OV_CMK_SECRET")
    if not (base and user and secret):
        return "", {}
    return base.rstrip("/"), {"Authorization": f"Bearer {user} {secret}", "Accept": "application/json"}


def checkmk_hosts() -> dict:
    base, headers = checkmk_connection()
    if not base:
        return {"configured": False, "needs": cmk_configured()}
    q = urllib.parse.urlencode([("columns", c) for c in ("host_name", "description", "state", "plugin_output", "perf_data", "last_check")])
    d = _req(f"{base}{CMK_SERVICES}?{q}", headers=headers)
    hosts: dict[str, dict] = {}
    for item in d.get("value") or []:
        ext = item.get("extensions") or {}
        h = hosts.setdefault(ext.get("host_name"), {"host": ext.get("host_name"), "worst": 0, "services": 0,
                                                    "cpu": None, "mem": None, "disk": [], "net": None, "problems": []})
        desc, state = ext.get("description") or "", int(ext.get("state") or 0)
        perf = _perf(ext.get("perf_data"))
        h["services"] += 1
        h["worst"] = max(h["worst"], state)
        if state:
            h["problems"].append({"service": desc, "state": state, "output": (ext.get("plugin_output") or "")[:200]})
        if desc in ("CPU utilization", "CPU load") and h["cpu"] is None:
            u = perf.get("util") or perf.get("user")
            h["cpu"] = round(u["v"], 1) if u else None
        elif desc == "Memory" or desc.startswith("Memory"):
            m = perf.get("mem_used_percent")
            if m:
                h["mem"] = round(m["v"], 1)
            elif perf.get("mem_used") and perf["mem_used"].get("max"):
                h["mem"] = round(100 * perf["mem_used"]["v"] / perf["mem_used"]["max"], 1)
        elif desc.startswith("Filesystem "):
            fs = perf.get("fs_used_percent")
            if fs:
                h["disk"].append({"mount": desc[len("Filesystem "):], "pct": round(fs["v"], 1)})
        elif desc.startswith("Interface ") and perf.get("in") and perf.get("out"):
            n = h["net"] or {"in": 0.0, "out": 0.0}
            n["in"] += perf["in"]["v"]
            n["out"] += perf["out"]["v"]
            h["net"] = n
    for h in hosts.values():
        h["disk"].sort(key=lambda x: -x["pct"])
    return {"configured": True, "checked": datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds"),
            "hosts": sorted(hosts.values(), key=lambda h: (-h["worst"], h["host"] or ""))}
