"""Dev-review helpers: print the LAN + Tailscale URLs for a port, and the port registry.

Nothing host-specific is stored here: addresses are detected at run time, and each
project declares its port as `REVIEW_PORT := N` in its Makefile.
"""

import http.client
import json
import os
import re
import socket
import subprocess
import sys
import time
from pathlib import Path

VIRTUAL = ("lo", "docker", "br-", "veth", "virbr", "tailscale")
HTTPS_OFFSET = 10000  # tailscale serve can't share the app's own port on the tailnet IP


def _out(cmd: list[str]) -> str:
    return subprocess.run(cmd, check=True, capture_output=True, text=True).stdout


def lan_ip(out=_out) -> str | None:
    for line in out(["ip", "-4", "-o", "addr", "show", "scope", "global"]).splitlines():
        parts = line.split()
        if parts[1].startswith(VIRTUAL):
            continue
        return parts[3].split("/")[0]
    return None


def tailnet(out=_out) -> tuple[str | None, str | None]:
    try:
        me = json.loads(out(["tailscale", "status", "--json"]))["Self"]
    except (OSError, subprocess.CalledProcessError, ValueError):
        return None, None
    ipv4 = next((ip for ip in me["TailscaleIPs"] if "." in ip), None)
    return ipv4, me["DNSName"].rstrip(".")


def listening(port: int) -> bool:
    with socket.socket() as s:
        s.settimeout(0.5)
        return s.connect_ex(("127.0.0.1", port)) == 0


def responding(port: int) -> bool:
    """True once an HTTP server answers (any status). A bare TCP accept isn't enough:
    Docker's port proxy accepts connections before the app inside is up."""
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=2)
    try:
        conn.request("HEAD", "/")
        conn.getresponse()
    except (OSError, http.client.HTTPException):
        return False
    finally:
        conn.close()
    return True


def wait_for(port: int, timeout: float = 30) -> bool:
    """True once the app on the port answers HTTP (servers can take a moment to start)."""
    deadline = time.monotonic() + timeout
    while not responding(port):
        if time.monotonic() > deadline:
            return False
        time.sleep(0.5)
    return True


def https_port(port: int) -> int:
    return port + HTTPS_OFFSET


def urls(port: int, https: bool, out=_out) -> int:
    status = 0
    if not wait_for(port):
        print(
            f"review: nothing is listening on {port}; start the server first",
            file=sys.stderr,
        )
        status = 1
    lan = lan_ip(out)
    ts_ip, ts_name = tailnet(out)
    if lan:
        print(f"LAN:        http://{lan}:{port}/")
    if ts_ip:
        print(f"Tailscale:  http://{ts_ip}:{port}/")
    if https:
        if not ts_name:
            print("review: Tailscale isn't available, so no HTTPS URL", file=sys.stderr)
            return 1
        hp = https_port(port)
        out(["tailscale", "serve", "--bg", f"--https={hp}", f"http://localhost:{port}"])
        print(
            f"HTTPS:      https://{ts_name}:{hp}/  (secure context: mic, GPS, service worker)"
        )
    return status


PORT_LINE = re.compile(r"^REVIEW_PORT\s*:?=\s*(\d+)", re.MULTILINE)


def registry(root: Path) -> dict[int, list[str]]:
    found: dict[int, list[str]] = {}
    for mk in sorted(root.glob("*/Makefile")):
        m = PORT_LINE.search(mk.read_text())
        if m:
            found.setdefault(int(m[1]), []).append(mk.parent.name)
    return found


def ports() -> int:
    root = Path(os.environ.get("DEVTOOLS_PROJECTS") or Path.home())
    clash = False
    for port, names in sorted(registry(root).items()):
        flag = ""
        if len(names) > 1:
            clash, flag = True, "  CLASH"
        live = "  (listening)" if listening(port) else ""
        print(f"{port}  {', '.join(names)}{live}{flag}")
    return 1 if clash else 0


def main(argv: list[str]) -> int:
    https = "--https" in argv
    port = int(argv[-1])  # usage: sak urls [--https] PORT
    return urls(port, https=https)
