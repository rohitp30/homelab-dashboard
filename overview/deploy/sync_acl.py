#!/usr/bin/env python3
"""Copy a policy snapshot from a configured repository to a configured cache host."""
import json
import os
import re
import subprocess
import sys
from urllib.parse import urlsplit
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from dashboard_models import loads as load_hujson
import settings

REPO = settings.get("OV_ACCESS_POLICY_REPO").rstrip("/")
TARGET = os.environ.get("OV_ACL_SYNC_TARGET", "")
JOBS = {"Policy syntax": "syntax", "Tailscale policy tests": "tests", "Apply Tailscale policy": "apply"}


def github(path, *, raw=False):
    parsed = urlsplit(REPO)
    if (parsed.scheme, parsed.netloc) != ("https", "github.com") or parsed.query or parsed.fragment or not re.fullmatch(
            r"/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", parsed.path):
        raise ValueError("OV_ACCESS_POLICY_REPO must be a GitHub repository HTTPS URL")
    owner_repo = parsed.path.strip("/")
    command = ["gh", "api", "--hostname", "github.com", "--method", "GET", f"repos/{owner_repo}/{path}"]
    if raw:
        command.extend(["--header", "Accept: application/vnd.github.raw+json"])
    text = subprocess.check_output(command, text=True, timeout=15)
    return text if raw else json.loads(text)


def workflow_jobs(revision):
    query = f"actions/workflows/tailscale.yml/runs?branch=main&head_sha={revision}&per_page=5"
    results = {}
    for run in github(query)["workflow_runs"]:
        if run["head_sha"] != revision or run["event"] not in {"push", "workflow_dispatch"}:
            continue
        run_id, attempt = int(run["id"]), int(run["run_attempt"])
        for job in github(f"actions/runs/{run_id}/attempts/{attempt}/jobs")["jobs"]:
            key = JOBS.get(job["name"])
            if not key or job["head_sha"] != revision or (key == "apply" and run["event"] != "push"):
                continue
            status = job["conclusion"] or job["status"]
            if key not in results or (results[key]["status"] == "skipped" and status != "skipped"):
                results[key] = {"status": status, "run": run_id}
        if all(results.get(key, {}).get("status") not in {None, "skipped"} for key in JOBS.values()):
            break
    return results


def snapshot():
    revision = github("git/ref/heads/main")["object"]["sha"]
    if not re.fullmatch(r"[0-9a-f]{40}", revision):
        raise ValueError("Invalid main revision")
    source = github(f"contents/policy.hujson?ref={revision}", raw=True)
    policy = load_hujson(source)
    if not isinstance(policy, dict):
        raise ValueError("Expected a policy object")
    try:
        jobs = workflow_jobs(revision)
    except (subprocess.SubprocessError, OSError, ValueError, KeyError):
        print("Could not read policy workflow jobs", file=sys.stderr)
        jobs = None
    return {"revision": revision, "synced": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "policy": policy, "source": source, "jobs": jobs, "repository": REPO}


INSTALL = r"""
set -eu
umask 077
directory=${XDG_CACHE_HOME:-$HOME/.cache}/homelab-overview
mkdir -p "$directory"
temp=$(mktemp "$directory/acl.XXXXXXXX")
trap 'rm -f -- "$temp"' EXIT
cat > "$temp"
python3 -m json.tool "$temp" >/dev/null
mv -T -- "$temp" "$directory/acl.json"
"""


def main():
    if not REPO:
        print("Access policy repository is not connected.")
        return
    result = snapshot()
    data = json.dumps(result)
    payload = data.encode()
    if len(payload) > 1_048_576:
        sys.exit("Policy snapshot exceeds 1 MiB")
    if TARGET:
        subprocess.run(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5", "--", TARGET, INSTALL],
                       input=payload, check=True, timeout=20)
    else:
        cache = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "homelab-overview"
        settings._atomic(cache / "acl.json", data + "\n")
    print(f'Synced policy {result["revision"][:12]}')


if __name__ == "__main__":
    main()
