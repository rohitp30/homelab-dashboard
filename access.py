"""Owner authentication and write-request guards for the dashboard apps."""
from __future__ import annotations

import hmac
import ipaddress
import json
import os
import secrets
import threading
import time
from http import cookies
from pathlib import Path
from typing import Iterable
from urllib.parse import urlsplit

import settings

SESSION_TTL = 12 * 60 * 60
LOGIN_WINDOW = 60.0
LOGIN_LIMIT = 8
COOKIE_NAME = "homelab_dashboard_session"


class Access:
    cookie_name = COOKIE_NAME

    def __init__(self, *, env_file: Path | None = None, owner_login: str | None = None,
                 allowed_proxy_ips: Iterable[str] = (), data_dir: Path | None = None):
        self.env_file = Path(env_file or settings.env_path())
        self.owner_login = owner_login if owner_login is not None else settings.get("DASH_OWNER_LOGIN", "")
        raw_ips = list(allowed_proxy_ips) or settings.get("DASH_ALLOW_IPS", [])
        self.allowed_proxy_ips = {str(ip).strip() for ip in raw_ips if str(ip).strip()}
        self.token_path = self.env_file.with_name("admin.token")
        self.service_token_path = self.env_file.with_name("service.token")
        self.audit_path = Path(data_dir or self.env_file.parent) / "audit.jsonl"
        self._sessions: dict[str, tuple[str, float]] = {}
        self._attempts: dict[str, list[float]] = {}
        self._lock = threading.RLock()
        self._token: str | None = None
        self._header_csrf = secrets.token_urlsafe(32)

    def ensure_admin_token(self) -> Path:
        return self._ensure_token(self.token_path)

    def ensure_service_token(self) -> Path:
        return self._ensure_token(self.service_token_path)

    def _ensure_token(self, path: Path) -> Path:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with self._lock:
            try:
                fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            except FileExistsError:
                pass
            else:
                with os.fdopen(fd, "w", encoding="utf-8") as stream:
                    stream.write(secrets.token_urlsafe(32) + "\n")
            path.chmod(0o600)
            return path

    def read_service_token(self) -> str:
        try:
            return self.service_token_path.read_text(encoding="ascii").strip()
        except (OSError, UnicodeError):
            return ""

    def service_authorized(self, authorization: str | None) -> bool:
        scheme, _, candidate = (authorization or "").partition(" ")
        if scheme.lower() != "bearer" or not candidate:
            return False
        expected = self.read_service_token()
        return bool(expected and hmac.compare_digest(candidate.encode(), expected.encode()))

    def _read_token(self) -> str:
        self.ensure_admin_token()
        token = self.token_path.read_text(encoding="utf-8").strip()
        if not token:
            raise RuntimeError("admin token file is empty")
        return token

    @staticmethod
    def _loopback(ip: str) -> bool:
        try:
            return ipaddress.ip_address(ip).is_loopback
        except ValueError:
            return False

    def trusted_proxy(self, client_ip: str) -> bool:
        return self._loopback(client_ip) or client_ip in self.allowed_proxy_ips

    def trusts_identity_headers(self, client_ip: str) -> bool:
        return self.trusted_proxy(client_ip) and settings.get("DASH_TRUST_TAILSCALE_HEADERS") is True

    def owner_logins(self) -> set[str]:
        return {self.owner_login} if self.owner_login else set()

    def header_owner(self, client_ip: str, login: str | None) -> bool:
        return self.trusts_identity_headers(client_ip) and login in self.owner_logins()

    def header_notice(self, client_ip: str, headers) -> bool:
        has_identity_header = bool(headers.get("Tailscale-User-Login") or headers.get("Tailscale-User-Name"))
        return has_identity_header and not self.trusts_identity_headers(client_ip)

    @staticmethod
    def same_origin(origin: str | None, scheme: str, host: str | None, forwarded_host: str | None = None) -> bool:
        if not origin:
            return False
        try:
            parsed = urlsplit(origin)
        except ValueError:
            return False
        hosts = {value.lower() for value in (host, forwarded_host) if value}
        return (parsed.scheme == scheme and parsed.netloc.lower() in hosts and
                not (parsed.path or parsed.query or parsed.fragment))

    def _prune(self, now: float) -> None:
        for sid, (_, expires) in list(self._sessions.items()):
            if expires <= now:
                self._sessions.pop(sid, None)
        for ip, attempts in list(self._attempts.items()):
            kept = [at for at in attempts if now - at < LOGIN_WINDOW]
            if kept:
                self._attempts[ip] = kept
            else:
                self._attempts.pop(ip, None)

    def sign_in(self, token: str, client_ip: str = "127.0.0.1", *, secure: bool = False) -> dict[str, str | int | bool]:
        now = time.time()
        with self._lock:
            self._prune(now)
            attempts = self._attempts.setdefault(client_ip, [])
            if len(attempts) >= LOGIN_LIMIT:
                raise PermissionError("too many sign-in attempts")
            attempts.append(now)
            expected = self._read_token()
            if not hmac.compare_digest(str(token).encode(), expected.encode()):
                raise PermissionError("invalid admin token")
            sid = secrets.token_urlsafe(32)
            csrf = secrets.token_urlsafe(32)
            expires = time.time() + SESSION_TTL
            self._sessions[sid] = (csrf, expires)
            return {"session": sid, "csrf": csrf, "expires": int(expires), "secure": bool(secure)}

    def _session(self, sid: str | None) -> tuple[str, float] | None:
        if not sid:
            return None
        with self._lock:
            self._prune(time.time())
            row = self._sessions.get(sid)
            return row if row and row[1] > time.time() else None

    def session_cookie(self, sid: str, secure: bool = False) -> str:
        morsel = cookies.SimpleCookie()
        morsel[self.cookie_name] = sid
        morsel[self.cookie_name]["httponly"] = True
        morsel[self.cookie_name]["samesite"] = "Strict"
        morsel[self.cookie_name]["path"] = "/"
        morsel[self.cookie_name]["max-age"] = str(SESSION_TTL)
        if secure:
            morsel[self.cookie_name]["secure"] = True
        return morsel.output(header="").strip()

    def cookie_value(self, header: str | None) -> str | None:
        if not header:
            return None
        jar = cookies.SimpleCookie()
        try:
            jar.load(header)
        except cookies.CookieError:
            return None
        return jar.get(self.cookie_name).value if jar.get(self.cookie_name) else None

    def identity(self, *, client_ip: str, login: str | None = None, name: str | None = None,
                 cookie: str | None = None) -> dict:
        session = self._session(cookie)
        owners = self.owner_logins()
        if not (owners and login and self.trusts_identity_headers(client_ip)):
            login = name = None
        by_header = login in owners
        return {"login": login, "name": name, "via": client_ip,
                "can_write": bool(by_header or session),
                "auth": "tailscale" if by_header else ("session" if session else None),
                "csrf": self._header_csrf if by_header else (session[0] if session else None)}

    def write_gate(self, *, identity: dict, csrf: str | None, content_type: str | None,
                   origin: str | None, host: str | None, forwarded_host: str | None = None) -> tuple[int, str] | None:
        if not identity.get("can_write"):
            return 403, "owner only"
        expected = identity.get("csrf")
        if not csrf or not hmac.compare_digest(str(csrf).encode(), str(expected).encode()):
            return 403, "bad or missing X-CSRF token"
        if (content_type or "").split(";", 1)[0].strip().lower() != "application/json":
            return 415, "Content-Type must be application/json"
        if not origin:
            return 403, "same-origin request required"
        try:
            from urllib.parse import urlsplit
            parsed = urlsplit(origin)
            hosts = {str(value).lower() for value in (host, forwarded_host) if value}
            if parsed.scheme not in ("http", "https") or parsed.netloc.lower() not in hosts:
                return 403, "cross-origin request refused"
        except ValueError:
            return 403, "cross-origin request refused"
        return None

    def csrf_for_identity(self, identity: dict) -> str:
        return identity.get("csrf") or ""

    def audit(self, *, ip: str, path: str, keys: Iterable[str] = (), status: int = 200,
              login: str | None = None, source: str | None = None) -> None:
        row = {"at": time.time(), "ip": ip, "path": path, "keys": sorted({str(key) for key in keys}),
               "status": status, "by": login or "admin token"}
        if source:
            row["source"] = source
        with self._lock:
            self.audit_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            with self.audit_path.open("a", encoding="utf-8") as stream:
                stream.write(json.dumps(row, separators=(",", ":")) + "\n")
            self.audit_path.chmod(0o600)

    @staticmethod
    def probe(url: str) -> dict[str, str | bool]:
        ok, status = settings.endpoint_probe(url, timeout=5)
        return {"ok": ok, "status": status}
