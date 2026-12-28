"""File-backed, environment-compatible settings for the homelab dashboard."""
from __future__ import annotations

import ipaddress
import json
import fcntl
import os
import re
import stat
import tempfile
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

ENV_FILE_ENV = "HOMELAB_ENV_FILE"
DEFAULT_ENV_FILE = Path.home() / ".config" / "homelab-dashboard" / "env"
KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
CONTROL_RE = re.compile(r"[\x00-\x1f\x7f-\x9f\u2028\u2029\ud800-\udfff]")

SCHEMA: tuple[dict[str, Any], ...] = (
    {"key": "DASH_HOST", "app": "both", "group": "Access", "label": "Bind address", "help": "Listen address on the dashboard host, typically 127.0.0.1 for access through Tailscale Serve.", "type": "text", "default": "127.0.0.1", "choices": [], "restart": True, "secret_for": [], "advanced": True},
    {"key": "DASH_PORT", "app": "both", "group": "Access", "label": "Port", "help": "Local port the dashboard listens on, such as 8790, which must match the port in your proxy setup.", "type": "int", "default": 8790, "choices": [], "restart": True, "secret_for": [], "advanced": True},
    {"key": "DASH_ALLOW_IPS", "app": "both", "group": "Access", "label": "Trusted proxy addresses", "help": "Comma-separated IPs of trusted proxy hosts, such as 192.0.2.10, as seen by the dashboard host.", "type": "list", "default": [], "choices": [], "restart": False, "secret_for": [], "advanced": True},
    {"key": "DASH_TRUST_TAILSCALE_HEADERS", "app": "both", "group": "Access", "label": "Trust Tailscale identity headers", "help": "Turn this on only when Tailscale Serve or a trusted proxy is the only way into this dashboard. Any program on this machine can fake these headers. If you lose access, open the dashboard directly on its loopback address and sign in with the admin token file named in the startup output.", "type": "bool", "default": False, "choices": [], "restart": False, "secret_for": []},
    {"key": "DASH_ALLOW_INSECURE_HTTP", "app": "both", "group": "Access", "label": "Allow credentials over insecure HTTP", "help": "Use HTTPS for remote services. Turning this on sends credentials and authenticated request data over plain HTTP, where anyone on the network path could read them. Local loopback connections can use HTTP.", "type": "bool", "default": False, "choices": [], "restart": False, "secret_for": [], "advanced": True},
    {"key": "DASH_OWNER_LOGIN", "app": "both", "group": "Access", "label": "Owner login", "help": "Your login from the Tailscale admin console’s Users page, such as you@example.com.", "type": "text", "default": "", "choices": [], "restart": False, "secret_for": []},
    {"key": "DASH_OWNER_NAME", "app": "both", "group": "Access", "label": "Owner name", "help": "The display name you want on the dashboard, such as Alex.", "type": "text", "default": "", "choices": [], "restart": False, "secret_for": []},
    {"key": "DASH_APERTURE_URL", "app": "both", "group": "Aperture", "label": "Aperture URL", "help": "Enter the Aperture API URL from its service setup. Callers are identified by their Tailscale identity. Example: https://aperture.example.invalid.", "type": "url", "default": "", "choices": [], "restart": False, "secret_for": []},
    {"key": "DASH_APERTURE_LOGIN", "app": "agents", "group": "Aperture", "label": "Aperture login", "help": "Optional filter for session costs, using the login shown in Aperture, such as you@example.com.", "type": "text", "default": "", "choices": [], "restart": False, "secret_for": []},
    {"key": "DASH_MODELS_URL", "app": "agents", "group": "Azure Foundry", "label": "Models service URL", "help": "Use HTTPS for a separate host. On the same host, use http://127.0.0.1:8791.", "type": "url", "default": "", "choices": [], "restart": False, "secret_for": ["DASH_MODELS_TOKEN"]},
    {"key": "DASH_DATA_DIR", "app": "agents", "group": "Access", "label": "Dashboard data directory", "help": "The path on the dashboard host for hooks and audit data, such as ~/.local/share/homelab-dashboard/data.", "type": "text", "default": "", "choices": [], "restart": True, "secret_for": [], "readonly": True},
    {"key": "DASH_MODELS_TOKEN", "app": "agents", "group": "Azure Foundry", "label": "Models service token", "help": "The credential in the models service’s token file, usually ~/.config/homelab-dashboard/models.token.", "type": "secret", "default": "", "choices": [], "restart": False, "secret_for": []},
    {"key": "FOUNDRY_SUBSCRIPTION", "app": "agents", "group": "Azure Foundry", "label": "Subscription", "help": "The subscription name or ID on the Foundry resource’s Azure portal page, such as Development.", "type": "text", "default": "", "choices": [], "restart": False, "secret_for": []},
    {"key": "FOUNDRY_RESOURCE_GROUP", "app": "agents", "group": "Azure Foundry", "label": "Resource group", "help": "The resource group on the Foundry resource’s Azure portal page, such as rg-foundry-dev.", "type": "text", "default": "", "choices": [], "restart": False, "secret_for": []},
    {"key": "FOUNDRY_ACCOUNT", "app": "agents", "group": "Azure Foundry", "label": "Account", "help": "The Foundry resource name shown in Azure portal, such as foundry-dev.", "type": "text", "default": "", "choices": [], "restart": False, "secret_for": []},
    {"key": "FOUNDRY_APERTURE_PROVIDER", "app": "agents", "group": "Azure Foundry", "label": "Aperture provider", "help": "The provider name from your Aperture configuration, such as azure-foundry.", "type": "text", "default": "", "choices": [], "restart": False, "secret_for": []},
    {"key": "POKE_API_KEY", "app": "both", "group": "Notifications", "label": "Poke API key", "help": "Save the key here, then enable Poke forwarding and choose which events to send on the Webhooks page.", "type": "secret", "default": "", "choices": [], "restart": False, "secret_for": []},
    {"key": "DASH_LAN_HOST", "app": "agents", "group": "Access", "label": "Additional bind address", "help": "An optional second listen address from the dashboard host’s network settings, such as 192.0.2.20.", "type": "text", "default": "", "choices": [], "restart": True, "secret_for": [], "advanced": True},
    {"key": "DASH_PUBLIC_URL", "app": "both", "group": "Access", "label": "Public URL", "help": "The address assigned by your reverse proxy for links in notifications, such as https://agents.example-tailnet.ts.net.", "type": "url", "default": "", "choices": [], "restart": False, "secret_for": [], "advanced": True},
    {"key": "DASH_ACCOUNT_ALIASES", "app": "agents", "group": "AI agents", "label": "Subscription account aliases", "help": 'Optional JSON object mapping email names before @ to display labels, such as {"demo-builder":"Build account"}. Keys match case-insensitively.', "type": "text", "default": "", "choices": [], "restart": False, "secret_for": []},
    {"key": "DASH_SWARM_MODE", "app": "agents", "group": "AI agents", "label": "Swarm harness", "help": "The OpenCode profile name for Swarm chat from your agent profiles, such as gh-swarm.", "type": "text", "default": "", "choices": [], "restart": False, "secret_for": [], "readonly": True},
    {"key": "DASH_AZ_BIN", "app": "agents", "group": "Azure Foundry", "label": "Azure CLI path", "help": "The Azure CLI executable path reported by command -v az, such as /usr/bin/az.", "type": "text", "default": "", "choices": [], "restart": True, "secret_for": [], "readonly": True},
    {"key": "MODELS_HOST", "app": "agents", "group": "Azure Foundry", "label": "Models service bind", "help": "The listen address for the models service on its host, such as 127.0.0.1.", "type": "text", "default": "127.0.0.1", "choices": [], "restart": True, "secret_for": [], "readonly": True},
    {"key": "MODELS_PORT", "app": "agents", "group": "Azure Foundry", "label": "Models service port", "help": "The local port in your models service configuration, such as 8791.", "type": "int", "default": 8791, "choices": [], "restart": True, "secret_for": [], "readonly": True},
    {"key": "MODELS_ALLOW_IPS", "app": "agents", "group": "Azure Foundry", "label": "Models service callers", "help": "Comma-separated IPs allowed to call the models service, such as the dashboard host’s 192.0.2.20.", "type": "list", "default": [], "choices": [], "restart": True, "secret_for": [], "readonly": True},
    {"key": "MODELS_TOKEN_FILE", "app": "agents", "group": "Azure Foundry", "label": "Models token file", "help": "The token file path on the models server, such as ~/.config/homelab-dashboard/models.token.", "type": "text", "default": "", "choices": [], "restart": True, "secret_for": [], "readonly": True},
    {"key": "MODELS_DATA", "app": "agents", "group": "Azure Foundry", "label": "Models data directory", "help": "The models service’s directory for job history and audit data, such as ~/.local/share/homelab-dashboard/models-data.", "type": "text", "default": "", "choices": [], "restart": True, "secret_for": [], "readonly": True},
    {"key": "OV_HOST", "app": "overview", "group": "Access", "label": "Overview bind address", "help": "Overview server bind address.", "type": "text", "default": "127.0.0.1", "choices": [], "restart": True, "secret_for": [], "readonly": True},
    {"key": "OV_PORT", "app": "overview", "group": "Access", "label": "Overview port", "help": "Overview server port.", "type": "int", "default": 8792, "choices": [], "restart": True, "secret_for": [], "readonly": True},
    {"key": "OV_ALLOW_ANON", "app": "overview", "group": "Access", "label": "Allow anonymous overview", "help": "Set this in the service environment to allow anonymous reads from loopback.", "type": "bool", "default": False, "choices": [], "restart": False, "secret_for": [], "readonly": True, "environment_only": True},
    {"key": "OV_OWNER_LOGINS", "app": "overview", "group": "Access", "label": "Owner logins", "help": "Enter Tailscale sign-in addresses separated by commas.", "type": "list", "default": [], "choices": [], "restart": False, "secret_for": []},
    {"key": "OV_TAILSCALE_ENABLED", "app": "overview", "group": "Tailscale", "label": "Discover Tailscale devices", "help": "Read device status from the local Tailscale installation. Start and sign in to Tailscale on this host first.", "type": "bool", "default": False, "choices": [], "restart": False, "secret_for": []},
    {"key": "OV_AGENTS_PUBLIC", "app": "overview", "group": "Agents dashboard", "label": "Browser URL", "help": "Optional HTTPS address you use to open the agents dashboard in your browser.", "type": "url", "default": "", "choices": [], "restart": False, "secret_for": []},
    {"key": "OV_APERTURE_URL", "app": "overview", "group": "Aperture", "label": "Overview Aperture URL", "help": "Copy the base URL of the Aperture admin interface. The overview host needs access to its usage endpoints.", "type": "url", "default": "", "choices": [], "restart": False, "secret_for": ["OV_APERTURE_TOKEN"]},
    {"key": "OV_APERTURE_TOKEN", "app": "overview", "group": "Aperture", "label": "Overview Aperture token", "help": "Optional bearer token for the Aperture endpoint.", "type": "secret", "default": "", "choices": [], "restart": False, "secret_for": []},
    {"key": "OV_AGENTS_URL", "app": "overview", "group": "Agents dashboard", "label": "Agents dashboard URL", "help": "Base URL of the agents dashboard. For the same host, use http://127.0.0.1:8790.", "type": "url", "default": "", "choices": [], "restart": False, "secret_for": ["OV_AGENTS_TOKEN"]},
    {"key": "OV_AGENTS_TOKEN", "app": "overview", "group": "Agents dashboard", "label": "Service token", "help": "Optional read-only token from the agents dashboard service.token file. Loopback connections use the shared local file when this field is empty.", "type": "secret", "default": "", "choices": [], "restart": False, "secret_for": []},
    {"key": "OV_STATUS_URL", "app": "overview", "group": "Service status board", "label": "Status URL", "help": "Base URL of the board serving /services and /logs.", "type": "url", "default": "", "choices": [], "restart": False, "secret_for": []},
    {"key": "OV_AZ_TENANT", "app": "overview", "group": "Azure costs", "label": "Tenant", "help": "Directory (tenant) ID from the application registration in Microsoft Entra ID.", "type": "text", "default": "", "choices": [], "restart": False, "secret_for": ["OV_AZ_CLIENT_SECRET"]},
    {"key": "OV_AZ_CLIENT_ID", "app": "overview", "group": "Azure costs", "label": "Client ID", "help": "Application (client) ID from the registration assigned Cost Management Reader.", "type": "text", "default": "", "choices": [], "restart": False, "secret_for": []},
    {"key": "OV_AZ_CLIENT_SECRET", "app": "overview", "group": "Azure costs", "label": "Client secret", "help": "Secret value from Certificates & secrets on the application registration.", "type": "secret", "default": "", "choices": [], "restart": False, "secret_for": []},
    {"key": "OV_AZ_SUBSCRIPTION", "app": "overview", "group": "Azure costs", "label": "Subscription", "help": "Subscription ID from Azure Portal → Subscriptions.", "type": "text", "default": "", "choices": [], "restart": False, "secret_for": []},
    {"key": "OV_AZ_CREDIT_USD", "app": "overview", "group": "Azure costs", "label": "Credit amount", "help": "Optional credit grant in USD.", "type": "text", "default": "", "choices": [], "restart": False, "secret_for": []},
    {"key": "OV_AZ_CREDIT_START", "app": "overview", "group": "Azure costs", "label": "Credit start", "help": "Grant start date in YYYY-MM-DD.", "type": "text", "default": "", "choices": [], "restart": False, "secret_for": []},
    {"key": "OV_AZ_CREDIT_EXPIRES", "app": "overview", "group": "Azure costs", "label": "Credit expiry", "help": "Optional grant expiry date in YYYY-MM-DD.", "type": "text", "default": "", "choices": [], "restart": False, "secret_for": []},
    {"key": "OV_CMK_URL", "app": "overview", "group": "Checkmk", "label": "Checkmk URL", "help": "Copy the base URL of the Checkmk site, including its site name.", "type": "url", "default": "", "choices": [], "restart": False, "secret_for": ["OV_CMK_SECRET"]},
    {"key": "OV_CMK_USER", "app": "overview", "group": "Checkmk", "label": "Checkmk user", "help": "Set up a read-only automation user in Checkmk → Setup → Users.", "type": "text", "default": "", "choices": [], "restart": False, "secret_for": []},
    {"key": "OV_CMK_SECRET", "app": "overview", "group": "Checkmk", "label": "Checkmk secret", "help": "Automation secret from the Checkmk user configuration.", "type": "secret", "default": "", "choices": [], "restart": False, "secret_for": []},
    {"key": "OV_ACCESS_POLICY_REPO", "app": "overview", "group": "Access policy", "label": "Policy repository", "help": "Copy the repository HTTPS URL. The ACL view reads a locally synced policy snapshot.", "type": "url", "default": "", "choices": [], "restart": False, "secret_for": []},
    {"key": "OV_PVE_URL", "app": "overview", "group": "Proxmox", "label": "Proxmox URL", "help": "Base URL of the Proxmox web interface, including port 8006 if used.", "type": "url", "default": "", "choices": [], "restart": False, "secret_for": ["OV_PVE_TOKEN"]},
    {"key": "OV_PVE_TOKEN", "app": "overview", "group": "Proxmox", "label": "Proxmox token", "help": "Create a token with the PVEAuditor role in Datacenter → Permissions → API Tokens. Use user@realm!tokenid=secret.", "type": "secret", "default": "", "choices": [], "restart": False, "secret_for": []},
    {"key": "OV_PVE_ALLOW_SELF_SIGNED", "app": "overview", "group": "Proxmox", "label": "Allow self-signed Proxmox TLS", "help": "Skip certificate and hostname verification. Prefer a trusted CA or an installed CA bundle.", "type": "bool", "default": False, "choices": [], "restart": False, "secret_for": []},
    {"key": "OV_PVE_CA_FILE", "app": "overview", "group": "Proxmox", "label": "Proxmox CA file", "help": "Set this environment variable to the local CA bundle path for a private CA.", "type": "text", "default": "", "choices": [], "restart": False, "secret_for": [], "readonly": True},
    {"key": "OV_TOPOLOGY", "app": "overview", "group": "Hosts", "label": "Topology file", "help": "Optional topology JSON path.", "type": "text", "default": "", "choices": [], "restart": True, "secret_for": [], "readonly": True},
    {"key": "OV_TZ", "app": "overview", "group": "Access", "label": "Overview timezone", "help": "Timezone used for overview formatting.", "type": "text", "default": "UTC", "choices": [], "restart": False, "secret_for": [], "readonly": True},
    {"key": "GITHUB_LOGIN", "app": "agents", "group": "GitHub", "label": "GitHub login", "help": "The GitHub username shown by gh auth status on the loop host, such as octocat.", "type": "text", "default": "", "choices": [], "restart": False, "secret_for": []},
    {"key": "GH_AGENT_HOME", "app": "agents", "group": "AI agents", "label": "Agent data directory", "help": "The loop’s data directory containing config.json, such as ~/gh-agent.", "type": "text", "default": str(Path.home() / "gh-agent"), "choices": [], "restart": True, "secret_for": [], "readonly": True},
)
_SCHEMA = {entry["key"]: entry for entry in SCHEMA}
_lock = threading.RLock()
_startup_env = dict(os.environ)
_startup_file_values: dict[str, str] = {}


def env_path() -> Path:
    return Path(os.environ.get(ENV_FILE_ENV) or DEFAULT_ENV_FILE).expanduser()


def topology_path() -> Path:
    return env_path().with_name("topology.json")


def schema(app: str | None = None) -> list[dict[str, Any]]:
    return [dict(item) for item in SCHEMA if app is None or item["app"] in (app, "both")]


def _unquote(value: str) -> str:
    if len(value) >= 2 and value[0] == value[-1]:
        if value[0] == '"':
            return re.sub(r'\\(["\\])', r'\1', value[1:-1])
        if value[0] == "'":
            return value[1:-1]
    return value


def _quote(value: str) -> str:
    if not value or re.search(r"[\s#=\"'\\]", value) or value.startswith(("#", ";")):
        return json.dumps(value, ensure_ascii=False)
    return value


def _parse(path: Path | None = None) -> tuple[list[str], dict[str, str]]:
    path = path or env_path()
    try:
        lines = path.read_text(encoding="utf-8").splitlines(keepends=True)
    except FileNotFoundError:
        return [], {}
    values: dict[str, str] = {}
    for line in lines:
        raw = line.rstrip("\r\n")
        if not raw or raw.lstrip().startswith("#") or "=" not in raw:
            continue
        key, value = raw.split("=", 1)
        key = key.strip()
        if KEY_RE.fullmatch(key):
            values[key] = _unquote(value.strip())
    return lines, values


def _remember_startup() -> None:
    global _startup_file_values
    _, _startup_file_values = _parse()


_remember_startup()


def _check_text(value: Any, key: str) -> str:
    if not isinstance(value, str) or CONTROL_RE.search(value):
        raise ValueError(f"{key} contains a newline or control character")
    return value


def _typed(entry: dict[str, Any], value: Any) -> Any:
    key, typ = entry["key"], entry["type"]
    if typ in ("text", "secret"):
        return _check_text(value, key)
    if typ == "url":
        value = _check_text(value, key)
        if value:
            parsed = urlsplit(value)
            if parsed.scheme not in ("http", "https") or not parsed.netloc or parsed.username or parsed.fragment:
                raise ValueError(f"{key} must be an HTTP or HTTPS URL")
        return value
    if typ == "int":
        if isinstance(value, bool):
            raise ValueError(f"{key} must be an integer")
        try:
            value = int(value)
        except (TypeError, ValueError):
            raise ValueError(f"{key} must be an integer") from None
        if not 1 <= value <= 65535:
            raise ValueError(f"{key} is outside its allowed range")
        return value
    if typ == "bool":
        if isinstance(value, bool):
            return value
        if isinstance(value, str):
            normalized = value.strip().lower()
            if normalized in {"1", "true", "yes", "on"}:
                return True
            if normalized in {"0", "false", "no", "off", ""}:
                return False
        raise ValueError(f"{key} must be true or false")
    if typ == "list":
        if isinstance(value, str):
            value = [part.strip() for part in value.split(",") if part.strip()]
        if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
            raise ValueError(f"{key} must be a list of text")
        return [_check_text(item, key) for item in value]
    if typ == "choice":
        value = _check_text(value, key)
        if value not in entry.get("choices", []):
            raise ValueError(f"{key} is not an allowed choice")
        return value
    raise ValueError(f"unsupported setting type {typ}")


def _file_value(entry: dict[str, Any], value: Any) -> str:
    if entry["type"] == "list":
        raw = ",".join(value)
    elif entry["type"] == "bool":
        raw = "true" if value else "false"
    else:
        raw = str(value)
    return _quote(raw)


def _value(key: str, files: dict[str, str]) -> Any:
    entry = _SCHEMA.get(key)
    if entry is None:
        env = _startup_env.get(key)
        file = files.get(key)
        if env is not None and (key not in _startup_file_values or env != _startup_file_values[key]):
            return env
        return file if file is not None else (env or "")
    env = _startup_env.get(key)
    file = files.get(key)
    startup_file = _startup_file_values.get(key)
    if entry.get("environment_only"):
        raw = env if env is not None else entry["default"]
    elif env is not None and (startup_file is None or env != startup_file):
        raw = env
    elif file is not None:
        raw = file
    else:
        raw = entry["default"]
    try:
        return _typed(entry, raw)
    except (TypeError, ValueError):
        return entry["default"]


def get(key: str, default: Any = None) -> Any:
    with _lock:
        _, files = _parse()
        value = _value(key, files)
        return default if value == "" and default is not None else value


def get_many(*keys: str) -> tuple[Any, ...]:
    """Read related values, such as an endpoint and its token, from one file version."""
    with _lock:
        _, files = _parse()
        return tuple(_value(key, files) for key in keys)


def is_environment_fixed(key: str) -> bool:
    with _lock:
        _, files = _parse()
        env = _startup_env.get(key)
        startup_file = _startup_file_values.get(key)
        return bool(env is not None and (startup_file is None or env != startup_file) or _SCHEMA.get(key, {}).get("readonly"))


def public(app: str | None = None) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for entry in schema(app):
        key = entry["key"]
        out[key] = {"set": bool(get(key, ""))} if entry["type"] == "secret" else get(key)
        out[f"{key}__environment"] = is_environment_fixed(key)
    return out


@contextmanager
def _file_lock(path: Path):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    lock_path = path.with_name(path.name + ".lock")
    lock_path.touch(mode=0o600, exist_ok=True)
    lock_path.chmod(0o600)
    with lock_path.open("a+", encoding="utf-8") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)


def _atomic_unlocked(path: Path, text: str) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        os.fchmod(fd, stat.S_IRUSR | stat.S_IWUSR)
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(name, path)
        path.chmod(0o600)
    finally:
        try:
            os.unlink(name)
        except FileNotFoundError:
            pass


def _atomic(path: Path, text: str) -> None:
    with _file_lock(path):
        _atomic_unlocked(path, text)


def save(updates: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(updates, dict) or not updates:
        raise ValueError("settings must be a non-empty object")
    with _lock:
        path = env_path()
        with _file_lock(path):
            lines, old = _parse(path)
            typed: dict[str, Any] = {}
            for key, value in updates.items():
                if not isinstance(key, str) or not KEY_RE.fullmatch(key) or key not in _SCHEMA:
                    raise ValueError(f"unknown setting {key}")
                if is_environment_fixed(key) or _SCHEMA[key].get("readonly"):
                    raise PermissionError(f"{key} is read-only and must be set in the environment")
                typed[key] = _typed(_SCHEMA[key], value)
            cleared: set[str] = set()
            for entry in SCHEMA:
                endpoint = entry["key"]
                if endpoint not in updates or not entry.get("secret_for"):
                    continue
                if old.get(endpoint, entry["default"]) != typed[endpoint]:
                    for secret in entry["secret_for"]:
                        if is_environment_fixed(secret):
                            raise PermissionError(f"cannot change {endpoint} while {secret} is fixed by the environment")
                        if secret not in updates:
                            old.pop(secret, None)
                            cleared.add(secret)
            replacements = {key: _file_value(_SCHEMA[key], value) for key, value in typed.items()}
            out, seen = [], set()
            for line in lines:
                raw = line.rstrip("\r\n")
                key = raw.split("=", 1)[0].strip() if "=" in raw else ""
                if key in replacements:
                    out.append(f"{key}={replacements[key]}{line[len(raw):] or chr(10)}")
                    seen.add(key)
                elif key in cleared:
                    continue
                else:
                    out.append(line)
            for key, value in replacements.items():
                if key not in seen:
                    out.append(f"{key}={value}\n")
            _atomic_unlocked(path, "".join(out))
            return public()


def load_topology(default: dict[str, Any] | None = None) -> dict[str, Any]:
    try:
        data = json.loads(topology_path().read_text())
        return data if isinstance(data, dict) else (default or {})
    except (FileNotFoundError, json.JSONDecodeError):
        return default or {}


def save_topology(data: dict[str, Any]) -> None:
    if not isinstance(data, dict):
        raise ValueError("topology must be an object")
    _atomic(topology_path(), json.dumps(data, indent=2) + "\n")


class InsecureHTTPError(OSError):
    """A credential-bearing request was blocked before connecting."""


def loopback_endpoint(url: str) -> bool:
    host = urlsplit(url).hostname
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def require_credential_transport(url: str) -> None:
    scheme = urlsplit(url).scheme
    if scheme == "https":
        return
    if scheme == "http" and (loopback_endpoint(url) or get("DASH_ALLOW_INSECURE_HTTP") is True):
        return
    raise InsecureHTTPError("Credentials require HTTPS for remote services. "
                            "To permit plain HTTP, enable Allow credentials over insecure HTTP in Advanced settings.")


def endpoint_probe(url: str, *, timeout: float = 5) -> tuple[bool, str]:
    from urllib.error import HTTPError, URLError
    from urllib.request import HTTPRedirectHandler, Request, build_opener

    class NoRedirect(HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):
            return None

    try:
        req = Request(url, method="GET", headers={"User-Agent": "homelab-dashboard"})
        with build_opener(NoRedirect()).open(req, timeout=timeout) as response:
            return True, f"HTTP {response.status}"
    except HTTPError as exc:
        return 200 <= exc.code < 400, f"HTTP {exc.code}"
    except (URLError, OSError, ValueError) as exc:
        return False, type(exc).__name__
