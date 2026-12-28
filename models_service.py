#!/usr/bin/env python3
"""Models service for models host: owns the Azure credentials and the Aperture config edits.

The gh-agent dashboard on dashboard host forwards its Models page calls here (after its own owner and
CSRF checks), so dashboard host, where agents run, never holds credentials that can deploy or delete.

Env:
  MODELS_HOST / MODELS_PORT   bind address (default 127.0.0.1:8791; on models host 192.0.2.10)
  MODELS_ALLOW_IPS            comma-separated callers allowed besides 127.0.0.1 (dashboard host: 192.0.2.11)
  MODELS_TOKEN_FILE           shared secret, sent by the dashboard as X-Models-Token
                              (default ~/.config/models-svc/token, created 0600 if missing)
  AZURE_CONFIG_DIR            az profile holding the service principal login (see deploy/models-svc/SETUP.md)
  DASH_APERTURE_URL, FOUNDRY_* as in dashboard_models.py
"""
from __future__ import annotations

import hmac
import json
import os
import secrets
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import settings

import dashboard_models as foundry

HOST = settings.get("MODELS_HOST") or "127.0.0.1"
PORT = int(settings.get("MODELS_PORT") or 8791)
ALLOW = {"127.0.0.1", *filter(None, settings.get("MODELS_ALLOW_IPS") or [])}
TOKEN_FILE = Path(settings.get("MODELS_TOKEN_FILE") or settings.env_path().with_name("models.token")).expanduser()
DATA = Path(settings.get("MODELS_DATA") or Path(__file__).parent / "data").expanduser()
APERTURE = str(settings.get("DASH_APERTURE_URL") or "")
MAX_BODY = 32 * 1024
AUDIT = DATA / "models-audit.jsonl"


def load_token() -> str:
    if not TOKEN_FILE.exists():
        TOKEN_FILE.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(TOKEN_FILE, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(secrets.token_urlsafe(32) + "\n")
        print(f"created {TOKEN_FILE}; set DASH_MODELS_TOKEN on the dashboard host", flush=True)
    TOKEN_FILE.chmod(0o600)
    return TOKEN_FILE.read_text().strip()


TOKEN = ""
MODELS: foundry.Models | None = None


class Handler(BaseHTTPRequestHandler):
    server_version = "models-svc"

    def _json(self, code: int, obj) -> None:
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _gate(self) -> bool:
        if self.client_address[0] not in ALLOW:
            self._json(403, {"error": "forbidden"})
            return False
        if not TOKEN or not hmac.compare_digest((self.headers.get("X-Models-Token") or "").encode(), TOKEN.encode()):
            self._json(403, {"error": "bad or missing X-Models-Token"})
            return False
        return True

    def do_GET(self):  # noqa: N802
        path, _, query = self.path.partition("?")
        if path == "/healthz":
            self._json(200, {"ok": True})
            return
        if not self._gate():
            return
        if path != "/api/models":
            self._json(404, {"error": "not found"})
            return
        try:
            self._json(200, MODELS.state(refresh="refresh=1" in query.split("&")))
        except Exception as e:  # noqa: BLE001
            self._json(502, {"error": str(e)[:300]})

    def do_POST(self):  # noqa: N802
        path = self.path.split("?", 1)[0]
        if not self._gate():
            return
        if path not in foundry.WRITE_PATHS:
            self._json(404, {"error": "not found"})
            return
        length = int(self.headers.get("Content-Length") or "0")
        if length > MAX_BODY:
            self._json(413, {"error": "body too large"})
            return
        code, res = 200, {}
        body: dict = {}
        try:
            body = json.loads(self.rfile.read(length) or b"{}")
            if not isinstance(body, dict):
                raise ValueError("body must be a JSON object")
            res = MODELS.write(path, body)
        except PermissionError as e:
            code, res = 409, {"error": str(e)[:300]}
        except TimeoutError as e:
            code, res = 503, {"error": str(e)[:300]}
        except ValueError as e:
            code, res = 400, {"error": str(e)[:300]}
        except LookupError as e:
            code, res = 404, {"error": str(e)[:300]}
        except Exception as e:  # noqa: BLE001
            code, res = 502, {"error": str(e)[:300]}
        DATA.mkdir(parents=True, exist_ok=True)
        fd = os.open(AUDIT, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
        with os.fdopen(fd, "a") as f:
            f.write(json.dumps({"at": foundry.now_iso(), "ip": self.client_address[0], "by": self.headers.get(
                "X-Dashboard-Login"), "path": path, "keys": sorted(body) if isinstance(body, dict) else [],
                "status": code}) + "\n")
        self._json(code, res)

    def log_message(self, fmt, *args):
        pass


def main():
    global TOKEN, MODELS
    TOKEN = load_token()
    MODELS = foundry.Models(DATA, APERTURE)
    if len(sys.argv) > 1 and sys.argv[1] == "check":  # setup check: can we see Azure and Aperture?
        s = MODELS.state(refresh=True)
        print(json.dumps({"target": s["target"], "default_provider": s["default_provider"],
                          "deployments": len(s["deployments"]), "catalog": len(s["catalog"]),
                          "errors": s["errors"]}, indent=1))
        return
    srv = ThreadingHTTPServer((HOST, PORT), Handler)
    print(f"models service on http://{HOST}:{PORT}, allowed: {sorted(ALLOW)}", flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    time.tzset()
    main()
