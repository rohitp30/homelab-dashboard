#!/usr/bin/env python3
"""Flag likely private values in tracked text without printing the values."""

from __future__ import annotations

import ipaddress
from pathlib import Path
import re
import subprocess


ROOT = Path(__file__).resolve().parents[1]
RULES = {
    "private key": re.compile(r"-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY(?: BLOCK)?-----"),
    "token": re.compile(
        r"\b(?:gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{30,}|"
        r"sk-(?:[A-Za-z0-9_-]{24,})|xox[baprs]-[A-Za-z0-9-]{16,}|"
        r"tskey-[a-z]+-[A-Za-z0-9_-]{16,}|AKIA[A-Z0-9]{16}|"
        r"eyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{12,})\b"
    ),
    "home directory": re.compile(r"/home/(?!<)[a-zA-Z0-9._-]+/"),
    "UUID": re.compile(r"\b[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}\b", re.I),
}
TAILNET = re.compile(r"(?<![\w.-])[a-z0-9-]+(?:\.[a-z0-9-]+)*\.ts\.net\b", re.I)
EMAIL = re.compile(r"[\w.+-]+@([a-z0-9-]+(?:\.[a-z0-9-]+)+)", re.I)
IPV4 = re.compile(r"(?<![\w.])(?:\d{1,3}\.){3}\d{1,3}(?![\w.])")
IPV6 = re.compile(r"(?<![\w:])(?:f[cd][0-9a-f]{2}):[0-9a-f:]+(?![\w:])", re.I)
LAN = tuple(ipaddress.ip_network(cidr) for cidr in
            ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "fc00::/7"))
EXAMPLE_DOMAINS = {"example.com", "example.net", "example.org", "example.invalid"}
# Keys are (relative file, rule, entire line). Only add verified public or synthetic text.
ALLOW_LINES = {
    ("dashboard_hooks.py", "LAN address",
     '    "100.64.0.0/10", "fd7a' ':115c:a1e0::/48", "10.' '0.0.0/8", "172.' '16.0.0/12",'),
    ("dashboard_hooks.py", "LAN address", '    "192.' '168.0.0/16", "fc00' '::/7",'),
    ("tools/check_private.py", "LAN address",
     '            ("10.' '0.0.0/8", "172.' '16.0.0/12", "192.' '168.0.0/16", "fc00' '::/7"))'),
}


def findings(line: str):
    for rule, pattern in RULES.items():
        if pattern.search(line):
            yield rule

    if any(match.group().lower().split(".")[-3] != "example-tailnet"
           for match in TAILNET.finditer(line)):
        yield "tailnet"

    if any(not any(domain == example or domain.endswith("." + example)
                   for example in EXAMPLE_DOMAINS)
           for domain in (match[1].lower() for match in EMAIL.finditer(line))):
        yield "email"

    for match in (*IPV4.finditer(line), *IPV6.finditer(line)):
        try:
            address = ipaddress.ip_address(match.group())
        except ValueError:
            continue
        if any(address in network for network in LAN):
            yield "LAN address"
            break


def main() -> int:
    paths = subprocess.check_output(["git", "ls-files", "-z"], cwd=ROOT).split(b"\0")
    failed = False
    for name in filter(None, paths):
        relative = name.decode(errors="surrogateescape")
        path = ROOT / relative
        if path.is_symlink() or not path.is_file():
            continue
        data = path.read_bytes()
        if b"\0" in data:
            continue
        for number, line in enumerate(data.decode("utf-8", errors="replace").splitlines(), 1):
            for rule in findings(line):
                if (relative, rule, line) not in ALLOW_LINES:
                    print(f"{relative}:{number}: possible {rule}")
                    failed = True
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
