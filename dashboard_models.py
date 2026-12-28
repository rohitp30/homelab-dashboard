"""Azure Foundry model deployments and the Aperture provider model list, for the Models page.

Deploying a model means two writes, done in order by a background job:
  1. `az cognitiveservices account deployment create` on the Foundry resource;
  2. add the deployment name to the Aperture provider's `models` list (GET/PUT /api/config).
Removing does the reverse: take it out of Aperture first (so clients stop routing to it),
then delete the deployment.

The Aperture config is HuJSON (comments, trailing commas). It is edited in place, as text,
so owner's comments and layout survive; only the one array element is added or removed.
"""
from __future__ import annotations

import json
import os
import re
import secrets
import shutil
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

import settings

DEPLOY_PATH = "/api/models/deploy"
REMOVE_PATH = "/api/models/remove"
APERTURE_ADD_PATH = "/api/models/aperture-add"
WRITE_PATHS = {DEPLOY_PATH, REMOVE_PATH, APERTURE_ADD_PATH}
DEPLOYMENT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{1,63}$")
MODEL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")
SKU_RE = re.compile(r"^[A-Za-z]{2,40}$")
CATALOG_TTL = 30 * 60
DEPLOY_TTL = 60
AZ_TIMEOUT = 60
DEPLOY_TIMEOUT = 15 * 60
FOUNDRY_HOSTS = (".openai.azure.com", ".services.ai.azure.com", ".cognitiveservices.azure.com")
# Models "sold by Azure" are billed on Azure meters, so Azure credit applies; partner/community models
# (Claude, and some Meta/Mistral/Cohere listings) are billed through Marketplace and it doesn't.
# The catalog API has no field for this, so the list comes from Microsoft's page, with a bundled fallback.
SOLD_BY_AZURE_URL = ("https://learn.microsoft.com/en-us/azure/foundry/foundry-models/concepts/"
                     "models-sold-directly-by-azure?pivots=azure-direct-others")
FIRST_PARTY_FILE = Path(__file__).parent / "foundry_first_party.json"
FIRST_PARTY_TTL = 24 * 3600


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


# ---------------------------------------------------------------- HuJSON

class HuJSONError(ValueError):
    pass


class Node:
    __slots__ = ("kind", "start", "end", "items", "keys")

    def __init__(self, kind: str, start: int):
        self.kind, self.start, self.end = kind, start, start
        self.items: list = []  # array: [(node, comma_end or None)]; object: [(key, key_start, node, comma_end)]
        self.keys: dict = {}


class _Parser:
    """Just enough HuJSON to know where each value starts and ends."""

    def __init__(self, text: str):
        self.t, self.i = text, 0

    def ws(self) -> None:
        t = self.t
        while self.i < len(t):
            c = t[self.i]
            if c in " \t\r\n":
                self.i += 1
            elif t.startswith("//", self.i):
                j = t.find("\n", self.i)
                self.i = len(t) if j < 0 else j + 1
            elif t.startswith("/*", self.i):
                j = t.find("*/", self.i + 2)
                if j < 0:
                    raise HuJSONError("unterminated comment")
                self.i = j + 2
            else:
                return

    def string(self) -> tuple[str, int, int]:
        s = self.i
        if self.t[s] != '"':
            raise HuJSONError(f"expected a string at {s}")
        j = s + 1
        while j < len(self.t):
            if self.t[j] == "\\":
                j += 2
                continue
            if self.t[j] == '"':
                self.i = j + 1
                return json.loads(self.t[s:j + 1]), s, j + 1
            j += 1
        raise HuJSONError("unterminated string")

    def value(self) -> Node:
        self.ws()
        if self.i >= len(self.t):
            raise HuJSONError("unexpected end of config")
        c = self.t[self.i]
        if c == "{":
            n = Node("object", self.i)
            self.i += 1
            while True:
                self.ws()
                if self.t[self.i:self.i + 1] == "}":
                    self.i += 1
                    break
                key, ks, _ = self.string()
                self.ws()
                if self.t[self.i:self.i + 1] != ":":
                    raise HuJSONError(f"expected ':' at {self.i}")
                self.i += 1
                v = self.value()
                self.ws()
                comma = None
                if self.t[self.i:self.i + 1] == ",":
                    self.i += 1
                    comma = self.i
                n.items.append((key, ks, v, comma))
                n.keys[key] = v
                if comma is None:
                    self.ws()
                    if self.t[self.i:self.i + 1] != "}":
                        raise HuJSONError(f"expected ',' or '}}' at {self.i}")
            n.end = self.i
            return n
        if c == "[":
            n = Node("array", self.i)
            self.i += 1
            while True:
                self.ws()
                if self.t[self.i:self.i + 1] == "]":
                    self.i += 1
                    break
                v = self.value()
                self.ws()
                comma = None
                if self.t[self.i:self.i + 1] == ",":
                    self.i += 1
                    comma = self.i
                n.items.append((v, comma))
                if comma is None:
                    self.ws()
                    if self.t[self.i:self.i + 1] != "]":
                        raise HuJSONError(f"expected ',' or ']' at {self.i}")
            n.end = self.i
            return n
        if c == '"':
            n = Node("string", self.i)
            self.string()
            n.end = self.i
            return n
        m = re.compile(r"-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?|true|false|null").match(self.t, self.i)
        if not m:
            raise HuJSONError(f"unexpected character at {self.i}")
        n = Node("scalar", self.i)
        self.i = n.end = m.end()
        return n


def parse_tree(text: str) -> Node:
    p = _Parser(text)
    root = p.value()
    p.ws()
    if p.i != len(text):
        raise HuJSONError("trailing data after config")
    return root


def standardize(text: str) -> str:
    """HuJSON -> JSON: drop comments and trailing commas, keep everything else byte for byte."""
    out, i, t = [], 0, text
    while i < len(t):
        c = t[i]
        if c == '"':
            j = i + 1
            while j < len(t) and t[j] != '"':
                j += 2 if t[j] == "\\" else 1
            out.append(t[i:j + 1])
            i = j + 1
        elif t.startswith("//", i):
            j = t.find("\n", i)
            i = len(t) if j < 0 else j
        elif t.startswith("/*", i):
            j = t.find("*/", i + 2)
            i = len(t) if j < 0 else j + 2
        elif c == ",":
            j = i + 1
            # look past whitespace and comments for a closing bracket
            while j < len(t):
                if t[j] in " \t\r\n":
                    j += 1
                elif t.startswith("//", j):
                    k = t.find("\n", j)
                    j = len(t) if k < 0 else k
                elif t.startswith("/*", j):
                    k = t.find("*/", j + 2)
                    j = len(t) if k < 0 else k + 2
                else:
                    break
            if j >= len(t) or t[j] not in "]}":
                out.append(c)
            i += 1
        else:
            out.append(c)
            i += 1
    return "".join(out)


def loads(text: str):
    return json.loads(standardize(text))


def _line_indent(text: str, pos: int) -> str:
    ls = text.rfind("\n", 0, pos) + 1
    m = re.match(r"[ \t]*", text[ls:])
    return m.group(0)


def _step(indent: str) -> str:
    return "\t" if indent.startswith("\t") else "  "


def _models_node(text: str, provider: str) -> tuple[Node, Node | None]:
    root = parse_tree(text)
    provs = root.keys.get("providers") if root.kind == "object" else None
    if provs is None or provs.kind != "object":
        raise LookupError("the Aperture config has no providers section")
    prov = provs.keys.get(provider)
    if prov is None or prov.kind != "object":
        raise LookupError(f"no Aperture provider named {provider!r}")
    models = prov.keys.get("models")
    if models is not None and models.kind != "array":
        raise HuJSONError(f"providers.{provider}.models is not a list")
    return prov, models


def add_model(text: str, provider: str, model: str) -> str:
    """Return the config text with `model` appended to providers.<provider>.models (no-op if present)."""
    prov, models = _models_node(text, provider)
    enc = json.dumps(model)
    if models is None:  # no models key yet: add one as the provider's first key
        ind = _line_indent(text, prov.items[0][1]) if prov.items else _line_indent(text, prov.start) + _step(
            _line_indent(text, prov.start))
        ins = f'\n{ind}"models": [{enc}],' if prov.items else f'\n{ind}"models": [{enc}]\n{_line_indent(text, prov.start)}'
        new = text[:prov.start + 1] + ins + text[prov.start + 1:]
    else:
        existing = [json.loads(text[n.start:n.end]) for n, _ in models.items if n.kind == "string"]
        if model in existing:
            return text
        if not models.items:
            new = text[:models.start] + f"[{enc}]" + text[models.end:]
        else:
            last, comma = models.items[-1]
            multiline = "\n" in text[models.start:models.end]
            if multiline:
                ind = _line_indent(text, last.start)
                if comma is not None:  # trailing comma style: keep it
                    new = text[:comma] + f"\n{ind}{enc}," + text[comma:]
                else:
                    new = text[:last.end] + f",\n{ind}{enc}" + text[last.end:]
            else:
                at = comma if comma is not None else last.end
                new = text[:at] + ("" if comma is not None else ",") + f" {enc}" + text[at:]
    check = loads(new)["providers"][provider].get("models") or []
    if model not in check:
        raise HuJSONError("could not add the model to the Aperture config")
    return new


def remove_model(text: str, provider: str, model: str) -> str:
    """Return the config text without `model` in providers.<provider>.models (no-op if absent)."""
    _, models = _models_node(text, provider)
    if models is None:
        return text
    for idx, (n, comma) in enumerate(models.items):
        if n.kind == "string" and json.loads(text[n.start:n.end]) == model:
            break
    else:
        return text
    ls = text.rfind("\n", 0, n.start) + 1
    end = comma if comma is not None else n.end
    le = text.find("\n", end)
    le = len(text) if le < 0 else le
    own_line = text[ls:n.start].strip() == "" and re.fullmatch(r"[ \t]*(//[^\n]*)?", text[end:le]) is not None
    if own_line:  # HuJSON allows a trailing comma, so the previous element can keep its comma
        new = text[:ls] + text[min(le + 1, len(text)):]
    elif comma is not None:
        j = comma
        while j < len(text) and text[j] in " \t":
            j += 1
        new = text[:n.start] + text[j:]
    elif idx > 0:
        prev, pcomma = models.items[idx - 1]
        new = text[:prev.end] + text[n.end:]
    else:
        new = text[:n.start] + text[n.end:]
    if model in (loads(new)["providers"][provider].get("models") or []):
        raise HuJSONError("could not remove the model from the Aperture config")
    return new


def parse_sold_by_azure(page: str) -> set[str]:
    """Model names from the tables on Microsoft's "Foundry Models sold by Azure" page (HTML or markdown)."""
    names = re.findall(r"<td[^>]*>\s*(?:<a [^>]*>\s*)?<code>([A-Za-z0-9][A-Za-z0-9._-]{1,79})</code>", page)
    names += re.findall(r"^\|\s*\[?`([A-Za-z0-9][A-Za-z0-9._-]{1,79})`", page, re.M)
    return {n.lower() for n in names}


def is_first_party(m: dict, sold: set[str]) -> bool:
    if m.get("format") == "OpenAI":  # every Azure OpenAI model is sold by Azure
        return True
    if m.get("format") == "Anthropic":  # Claude is always Marketplace (CCU) billing
        return False
    return str(m.get("name", "")).lower() in sold


def version_key(v) -> tuple:
    return tuple(int(x) for x in re.findall(r"\d+", str(v)))


# ---------------------------------------------------------------- Azure + Aperture

class Models:
    def __init__(self, data_dir: Path, aperture_url: str, audit=None):
        self.data = data_dir
        self.aperture = aperture_url.rstrip("/")
        self.jobs_file = data_dir / "model-jobs.jsonl"
        self.az_bin = settings.get("DASH_AZ_BIN") or shutil.which("az") or "az"
        self.account = str(settings.get("FOUNDRY_ACCOUNT") or "").strip()
        self.group = str(settings.get("FOUNDRY_RESOURCE_GROUP") or "").strip()
        self.subscription = str(settings.get("FOUNDRY_SUBSCRIPTION") or "").strip()
        self.provider_pref = str(settings.get("FOUNDRY_APERTURE_PROVIDER") or "").strip()
        self._lock = threading.Lock()
        self._aperture_lock = threading.Lock()  # one config edit at a time from this process
        self._cache: dict = {}
        self._jobs: list[dict] = []
        self._load_jobs()

    # -- az
    def az(self, args: list[str], timeout: int = AZ_TIMEOUT):
        cmd = [self.az_bin, *args, "-o", "json", "--only-show-errors"]
        if self.subscription:
            cmd += ["--subscription", self.subscription]
        try:
            p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        except FileNotFoundError:
            raise RuntimeError("the Azure CLI (az) is not installed on this host") from None
        except subprocess.TimeoutExpired:
            raise TimeoutError(f"az {' '.join(args[:3])} took longer than {timeout} s") from None
        if p.returncode != 0:
            err = (p.stderr or p.stdout or "").strip().splitlines()
            msg = next((line for line in err if line.startswith("ERROR")), err[-1] if err else "az failed")
            if "az login" in (p.stderr or ""):
                msg = "the Azure CLI is not logged in (run az login on this host)"
            raise RuntimeError(msg.removeprefix("ERROR: ")[:300])
        out = p.stdout.strip()
        return json.loads(out) if out else None

    def cached(self, key: str, ttl: float, fn, refresh: bool = False):
        with self._lock:
            hit = self._cache.get(key)
        if hit and not refresh and time.time() - hit[0] < ttl:
            return hit[1]
        val = fn()
        with self._lock:
            self._cache[key] = (time.time(), val)
        return val

    def forget(self, *keys: str) -> None:
        with self._lock:
            for k in keys:
                self._cache.pop(k, None)

    # -- Aperture
    def aperture_get(self) -> tuple[str, str | None]:
        req = urllib.request.Request(f"{self.aperture}/api/config", headers={"User-Agent": "gh-agent-dashboard"})
        with urllib.request.urlopen(req, timeout=20) as r:
            j = json.load(r)
        cfg = j.get("config") if isinstance(j, dict) and "config" in j else j
        text = cfg if isinstance(cfg, str) else json.dumps(cfg, indent=2)
        return text, (j.get("hash") if isinstance(j, dict) else None)

    def aperture_put(self, text: str, hsh: str | None) -> None:
        url = f"{self.aperture}/api/config"
        settings.require_credential_transport(url)
        body = json.dumps({"config": text, "hash": hsh}).encode()
        req = urllib.request.Request(url, data=body, method="PUT",
                                     headers={"Content-Type": "application/json", "User-Agent": "gh-agent-dashboard"})
        with models_opener(url).open(req, timeout=30) as r:
            r.read()

    def aperture_edit(self, edit) -> bool:
        """GET, edit, PUT with the hash; retry if someone else changed it in between. Returns changed."""
        with self._aperture_lock:
            for attempt in range(4):
                text, hsh = self.aperture_get()
                new = edit(text)
                if new == text:
                    return False
                try:
                    self.aperture_put(new, hsh)
                    self.forget("aperture")
                    return True
                except urllib.error.HTTPError as e:
                    detail = e.read().decode(errors="replace")[:200]
                    if e.code in (409, 412) or "hash" in detail.lower():
                        time.sleep(1 + attempt)
                        continue
                    if e.code in (401, 403):
                        raise PermissionError("Aperture refused the config change: the dashboard host's identity "
                                              "needs the Aperture admin role") from None
                    raise RuntimeError(f"Aperture answered {e.code}: {detail}") from None
            raise RuntimeError("the Aperture config kept changing underneath; try again")

    def providers(self, refresh: bool = False) -> list[dict]:
        def fetch():
            text, _ = self.aperture_get()
            provs = (loads(text).get("providers") or {})
            out = []
            for key, p in provs.items():
                if not isinstance(p, dict):
                    continue
                host = urllib.parse.urlsplit(str(p.get("baseurl") or "")).hostname or ""
                out.append({"key": key, "name": p.get("name") or key, "host": host,
                            "foundry": host.endswith(FOUNDRY_HOSTS), "disabled": bool(p.get("disabled")),
                            "discovery": p.get("discovery") or "off",
                            "models": [m for m in (p.get("models") or []) if isinstance(m, str)]})
            return out
        return self.cached("aperture", 60, fetch, refresh)

    # -- Foundry
    def target(self, refresh: bool = False) -> dict:
        def find():
            accts = self.az(["cognitiveservices", "account", "list"]) or []
            accts = [a for a in accts if a.get("kind") in ("AIServices", "OpenAI")]
            pick = None
            if self.account:
                pick = next((a for a in accts if a.get("name") == self.account
                             and (not self.group or a.get("resourceGroup") == self.group)), None)
                if not pick:
                    raise LookupError(f"no Foundry resource named {self.account} in this subscription")
            else:
                # the Foundry resource that an Aperture provider already points at
                hosts = {p["host"].split(".")[0].lower() for p in self.providers(refresh) if p["foundry"]}
                pick = next((a for a in accts if str((a.get("properties") or {}).get("customSubDomainName")
                                                     or a.get("name")).lower() in hosts), None)
                if not pick and len(accts) == 1:
                    pick = accts[0]
                if not pick:
                    raise LookupError("couldn't tell which Foundry resource to use; set FOUNDRY_ACCOUNT and "
                                      "FOUNDRY_RESOURCE_GROUP in ~/.config/homelab-dashboard/env")
            sub = (pick.get("properties") or {}).get("customSubDomainName") or pick.get("name")
            return {"name": pick["name"], "group": pick["resourceGroup"], "location": pick.get("location"),
                    "kind": pick.get("kind"), "subdomain": str(sub).lower(),
                    "subscription": (pick.get("id") or "").split("/")[2] if pick.get("id") else None}
        return self.cached("target", 3600, find, refresh)

    def catalog(self, refresh: bool = False) -> list[dict]:
        t = self.target()

        def fetch():
            raw = self.az(["cognitiveservices", "account", "list-models", "-n", t["name"], "-g", t["group"]],
                          timeout=120) or []
            out = []
            for m in raw:
                caps = m.get("capabilities") or {}
                skus = []
                for s in m.get("skus") or []:
                    cap = s.get("capacity") or {}
                    skus.append({"name": s.get("name"), "default": cap.get("default"), "max": cap.get("maximum"),
                                 "retires": s.get("deprecationDate")})
                out.append({
                    "name": m.get("name"), "version": m.get("version"), "format": m.get("format"),
                    "default_version": bool(m.get("isDefaultVersion")),
                    "lifecycle": m.get("lifecycleStatus"),
                    "added": (m.get("systemData") or {}).get("createdAt"),
                    "retires": (m.get("deprecation") or {}).get("inference"),
                    "caps": sorted(k for k, v in caps.items() if str(v).lower() == "true"),
                    "skus": [s for s in skus if s["name"]],
                })
            return [m for m in out if m["name"] and m["skus"]]
        return self.cached("catalog", CATALOG_TTL, fetch, refresh)

    def sold_by_azure(self, refresh: bool = False) -> set[str]:
        def fetch():
            try:
                bundled = {n.lower() for n in json.loads(FIRST_PARTY_FILE.read_text())["models"]}
            except (OSError, ValueError, KeyError):
                bundled = set()
            try:
                req = urllib.request.Request(SOLD_BY_AZURE_URL, headers={"User-Agent": "gh-agent-dashboard"})
                with urllib.request.urlopen(req, timeout=20) as r:
                    live = parse_sold_by_azure(r.read().decode("utf-8", "replace"))
            except Exception:  # noqa: BLE001
                live = set()
            # a page redesign that breaks the parse shouldn't grey out everything
            return live | bundled if len(live) >= 10 else bundled
        return self.cached("sold_by_azure", FIRST_PARTY_TTL, fetch, refresh)

    def deployments(self, refresh: bool = False) -> list[dict]:
        t = self.target()

        def fetch():
            raw = self.az(["cognitiveservices", "account", "deployment", "list", "-n", t["name"], "-g", t["group"]]) or []
            out = []
            for d in raw:
                p = d.get("properties") or {}
                m = p.get("model") or {}
                s = d.get("sku") or {}
                out.append({"name": d.get("name"), "model": m.get("name"), "version": m.get("version"),
                            "format": m.get("format"), "sku": s.get("name"), "capacity": s.get("capacity"),
                            "state": p.get("provisioningState"),
                            "created": (d.get("systemData") or {}).get("createdAt")})
            return out
        return self.cached("deployments", DEPLOY_TTL, fetch, refresh)

    def default_provider(self, provs: list[dict], target: dict | None) -> str | None:
        if self.provider_pref and any(p["key"] == self.provider_pref for p in provs):
            return self.provider_pref
        if target:
            hit = next((p["key"] for p in provs if p["foundry"] and p["host"].split(".")[0] == target["subdomain"]), None)
            if hit:
                return hit
        return next((p["key"] for p in provs if p["foundry"]), None)

    def state(self, refresh: bool = False) -> dict:
        res: dict = {"jobs": self.jobs(), "errors": []}
        if self.aperture:
            try:
                res["providers"] = self.providers(refresh)
            except Exception as e:  # noqa: BLE001
                res["providers"] = []
                res["errors"].append(f"Couldn't read the Aperture config: {str(e)[:200]}")
        else:
            res["providers"] = []
        if self.account or self.subscription or self.aperture:
            try:
                res["target"] = self.target(refresh)
            except Exception as e:  # noqa: BLE001
                res["target"] = None
                res["errors"].append(str(e)[:300])
        else:
            res["target"] = None
        res["default_provider"] = self.default_provider(res["providers"], res["target"])
        res["connected"] = bool(res["providers"] or res["target"])
        res["catalog"], res["deployments"] = [], []
        if res["target"]:
            for key, fn in (("deployments", self.deployments), ("catalog", self.catalog)):
                try:
                    res[key] = fn(refresh)
                except Exception as e:  # noqa: BLE001
                    res["errors"].append(f"Couldn't list Foundry {key}: {str(e)[:200]}")
        for d in res["deployments"]:
            d["aperture"] = [p["key"] for p in res["providers"] if d["name"] in p["models"]]
            same = [m for m in res["catalog"] if m["name"] == d["model"] and m["format"] == d["format"]]
            cur = next((m for m in same if m["version"] == d["version"]), None)
            d["retires"] = cur["retires"] if cur else None
            newer = sorted((m["version"] for m in same if version_key(m["version"]) > version_key(d["version"])),
                           key=version_key, reverse=True)
            d["newer"] = newer[0] if newer else None
        sold = self.sold_by_azure(refresh) if res["catalog"] else set()
        deployed = {(d["model"], d["version"]) for d in res["deployments"]}
        for m in res["catalog"]:
            m["deployed"] = (m["name"], m["version"]) in deployed
            m["first_party"] = is_first_party(m, sold)
        for d in res["deployments"]:
            d["first_party"] = is_first_party({"name": d["model"], "format": d["format"]}, sold)
        deployed_names = {d["name"] for d in res["deployments"]}
        res["orphans"] = [{"name": m, "providers": [p["key"] for p in res["providers"] if m in p["models"]]}
                          for m in sorted({m for p in res["providers"] if p["foundry"] for m in p["models"]})
                          if m not in deployed_names] if res["target"] and not res["errors"] else []
        return res

    # -- jobs
    def _load_jobs(self) -> None:
        try:
            lines = self.jobs_file.read_text().splitlines()[-200:]
        except OSError:
            return
        latest: dict[str, dict] = {}
        for line in lines:
            try:
                j = json.loads(line)
                latest[j["id"]] = j
            except (ValueError, KeyError):
                continue
        for j in latest.values():
            if j.get("status") == "running":  # the dashboard restarted mid-job
                j.update(status="unknown", steps=j.get("steps", []) + [
                    {"at": now_iso(), "text": "The dashboard restarted while this ran; check the result below.",
                     "ok": False}])
        self._jobs = sorted(latest.values(), key=lambda j: j.get("started", ""))[-30:]

    def _save(self, job: dict) -> None:
        self.data.mkdir(parents=True, exist_ok=True)
        with open(self.jobs_file, "a") as f:
            f.write(json.dumps(job) + "\n")

    def jobs(self) -> list[dict]:
        with self._lock:
            return [json.loads(json.dumps(j)) for j in reversed(self._jobs[-20:])]

    def _step(self, job: dict, text: str, ok: bool | None = True) -> None:
        with self._lock:
            job["steps"].append({"at": now_iso(), "text": text, "ok": ok})
        self._save(job)

    def _start(self, kind: str, title: str, work) -> dict:
        with self._lock:
            if any(j["status"] == "running" and j["title"] == title for j in self._jobs):
                raise PermissionError(f"{title} is already running")
            job = {"id": secrets.token_hex(6), "kind": kind, "title": title, "status": "running",
                   "started": now_iso(), "finished": None, "steps": []}
            self._jobs.append(job)
            self._jobs = self._jobs[-30:]
        self._save(job)

        def run():
            try:
                work(job)
                status = "done"
            except Exception as e:  # noqa: BLE001
                self._step(job, str(e)[:400], ok=False)
                status = "failed"
            finally:
                self.forget("deployments", "aperture")
            with self._lock:
                job.update(status=status, finished=now_iso())
            self._save(job)
        threading.Thread(target=run, daemon=True).start()
        return {"ok": True, "job": job["id"]}

    def _provider_arg(self, body: dict) -> str:
        provs = self.providers()
        p = body.get("provider")
        if p is None:
            p = self.default_provider(provs, self.target())
        if not isinstance(p, str) or not any(x["key"] == p for x in provs):
            raise ValueError("pick an Aperture provider that exists")
        return p

    # -- writes
    def deploy(self, body: dict) -> dict:
        model, version, fmt = body.get("model"), body.get("version"), body.get("format")
        sku, name = body.get("sku"), body.get("deployment")
        cap = body.get("capacity")
        for v, what, rx in ((model, "model", MODEL_RE), (version, "version", MODEL_RE), (fmt, "format", MODEL_RE),
                            (sku, "deployment type", SKU_RE), (name, "deployment name", DEPLOYMENT_RE)):
            if not isinstance(v, str) or not rx.fullmatch(v):
                raise ValueError(f"bad {what}")
        if type(cap) is not int or not 1 <= cap <= 100000:
            raise ValueError("capacity must be a whole number from 1 to 100000")
        entry = next((m for m in self.catalog() if m["name"] == model and m["version"] == version
                      and m["format"] == fmt), None)
        if not entry:
            raise LookupError(f"{model} {version} isn't in this resource's model catalog")
        if sku not in {s["name"] for s in entry["skus"]}:
            raise ValueError(f"{model} {version} can't be deployed as {sku}")
        if any(d["name"] == name for d in self.deployments(refresh=True)):
            raise PermissionError(f"there's already a deployment named {name}")
        provider = self._provider_arg(body)
        t = self.target()

        def work(job):
            self._step(job, f"Creating deployment {name} ({model} {version}, {sku}, capacity {cap}) "
                            f"on {t['name']}…", ok=None)
            self.az(["cognitiveservices", "account", "deployment", "create", "-n", t["name"], "-g", t["group"],
                     "--deployment-name", name, "--model-name", model, "--model-version", version,
                     "--model-format", fmt, "--sku-name", sku, "--sku-capacity", str(cap)], timeout=DEPLOY_TIMEOUT)
            self.forget("deployments")
            d = next((d for d in self.deployments(refresh=True) if d["name"] == name), None)
            if not d or d["state"] != "Succeeded":
                raise RuntimeError(f"Foundry reports the deployment as {d['state'] if d else 'missing'}")
            self._step(job, f"Deployed {name} on Foundry.")
            changed = self.aperture_edit(lambda text: add_model(text, provider, name))
            self._step(job, f"Added {name} to Aperture provider {provider}." if changed
                       else f"{name} was already in Aperture provider {provider}.")
        return self._start("deploy", f"Deploy {name}", work)

    def aperture_add(self, body: dict) -> dict:
        name = body.get("deployment")
        if not isinstance(name, str) or not DEPLOYMENT_RE.fullmatch(name):
            raise ValueError("bad deployment name")
        if not any(d["name"] == name for d in self.deployments(refresh=True)):
            raise LookupError(f"no deployment named {name}")
        provider = self._provider_arg(body)

        def work(job):
            changed = self.aperture_edit(lambda text: add_model(text, provider, name))
            self._step(job, f"Added {name} to Aperture provider {provider}." if changed
                       else f"{name} was already in Aperture provider {provider}.")
        return self._start("aperture", f"Add {name} to Aperture", work)

    def remove(self, body: dict) -> dict:
        name = body.get("deployment")
        if not isinstance(name, str) or not DEPLOYMENT_RE.fullmatch(name):
            raise ValueError("bad deployment name")
        keep = body.get("keep_deployment") is True
        exists = any(d["name"] == name for d in self.deployments(refresh=True))
        provs = [p["key"] for p in self.providers(refresh=True) if name in p["models"]]
        if not exists and not provs:
            raise LookupError(f"{name} isn't deployed or listed in Aperture")
        t = self.target()

        def work(job):
            for p in provs:
                changed = self.aperture_edit(lambda text, p=p: remove_model(text, p, name))
                self._step(job, f"Removed {name} from Aperture provider {p}." if changed
                           else f"{name} was no longer in Aperture provider {p}.")
            if not provs:
                self._step(job, f"{name} wasn't listed in Aperture.")
            if keep:
                self._step(job, f"Kept the Foundry deployment {name}.")
                return
            if exists:
                self._step(job, f"Deleting deployment {name} on {t['name']}…", ok=None)
                self.az(["cognitiveservices", "account", "deployment", "delete", "-n", t["name"], "-g", t["group"],
                         "--deployment-name", name], timeout=DEPLOY_TIMEOUT)
                self._step(job, f"Deleted the Foundry deployment {name}.")
        return self._start("remove", f"Remove {name}", work)

    def write(self, path: str, body: dict) -> dict:
        return {DEPLOY_PATH: self.deploy, REMOVE_PATH: self.remove, APERTURE_ADD_PATH: self.aperture_add}[path](body)


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def models_opener(url: str):
    handlers = [NoRedirect()]
    if settings.loopback_endpoint(url):
        handlers.append(urllib.request.ProxyHandler({}))
    return urllib.request.build_opener(*handlers)


class RemoteModels:
    """Same interface as Models, served by models_service.py on the models host."""

    ERRORS = {400: ValueError, 404: LookupError, 409: PermissionError, 503: TimeoutError}

    def __init__(self, url: str, token: str):
        self.url, self.token = url.rstrip("/"), token

    def _call(self, path: str, body: dict | None = None, login: str | None = None):
        url = self.url + path
        settings.require_credential_transport(url)
        data = None if body is None else json.dumps(body).encode()
        req = urllib.request.Request(url, data=data, method="GET" if body is None else "POST",
                                     headers={"Content-Type": "application/json", "X-Models-Token": self.token,
                                              "X-Dashboard-Login": login or "", "User-Agent": "gh-agent-dashboard"})
        try:
            with models_opener(url).open(req, timeout=60) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            msg = f"Models service answered HTTP {e.code}."
            raise self.ERRORS.get(e.code, RuntimeError)(msg) from None
        except urllib.error.URLError:
            raise RuntimeError("Could not reach the models service.") from None

    def state(self, refresh: bool = False) -> dict:
        return self._call("/api/models" + ("?refresh=1" if refresh else ""))

    def write(self, path: str, body: dict, login: str | None = None) -> dict:
        if path not in WRITE_PATHS:
            raise LookupError("not found")
        return self._call(path, body, login)
