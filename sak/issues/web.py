"""The maintainer's page for one report: what was reported, the fix and its proof, and
the buttons that decide (design/issue-agent.md, Approval). It only shows files from the
inbox and writes answer.md; the next tick acts on it.

Every report has its own secret address, sent in the alert. Everything shown is escaped:
reports and agents' answers are untrusted text.
"""

import hashlib
import hmac
import html
import http.server
import json
import re
import secrets
import urllib.parse
from pathlib import Path

BODY_MAX = 20000
_PATH = re.compile(r"/r/([\w.-]+)/([\w.-]+)/([0-9a-f]{32})")

STYLE = """
:root{color-scheme:light dark}
body{font:17px/1.5 system-ui,sans-serif;max-width:720px;margin:0 auto;padding:16px 16px 40px;overflow-wrap:anywhere}
h1{font-size:22px;line-height:1.25;margin:4px 0 8px}h2{font-size:17px;margin:24px 0 6px}
.dim{opacity:.7;font-size:14px}.box{border:1px solid #8886;border-radius:12px;padding:10px 14px;white-space:pre-wrap}
.warn{border-color:#c77700;background:#c7770018}.good{color:#2f8f46;font-weight:600}
pre{font:13px/1.45 ui-monospace,monospace;overflow-x:auto;white-space:pre;border:1px solid #8886;border-radius:12px;padding:10px;overflow-wrap:normal}
.add{background:#2f8f4626}.del{background:#c4313126}.hunk{opacity:.6}
button{font:600 17px system-ui;padding:13px 18px;border-radius:12px;border:1px solid #8888;width:100%;margin-top:10px;cursor:pointer}
.go{background:#2f7a3d;border-color:#2f7a3d;color:#fff}.no{color:#c43131;background:none}
textarea{font:inherit;width:100%;box-sizing:border-box;border-radius:12px;padding:10px;min-height:90px;margin-top:10px}
"""

STAGES = {
    "awaiting-fix": "The fixer is on it, or will be within a minute.",
    "approved": "Approved. It's being published.",
    "pushed": "Pushed, but not live.",
    "live": "Live.",
    "closed": "Closed.",
    "filed": "Filed, nothing to do.",
    "triage-failed": "Being looked at.",
    None: "Not looked at yet.",
}


def key(home: Path) -> bytes:
    """The secret the addresses are made from, created on first use."""
    path = home / ".web-key"
    if not path.exists():
        home.mkdir(parents=True, exist_ok=True)
        path.touch(mode=0o600)
        path.write_text(secrets.token_hex(32))
    return path.read_text().encode()


def _sign(home: Path, project: str, report: str) -> str:
    message = f"{project}/{report}".encode()
    return hmac.new(key(home), message, hashlib.sha256).hexdigest()[:32]


def link(url: str, home: Path, project: str, report: str) -> str:
    return f"{url.rstrip('/')}/r/{project}/{report}/{_sign(home, project, report)}"


def folder(home: Path, path: str) -> tuple[str, str] | None:
    """The project and report an address is for, if its key is right."""
    m = _PATH.fullmatch(path)
    if not m or not hmac.compare_digest(_sign(home, m[1], m[2]), m[3]):
        return None
    return (m[1], m[2]) if (home / m[1] / m[2] / "report.json").exists() else None


def _text(path: Path) -> str:
    return path.read_text() if path.exists() else ""


def _diff(patch: str) -> str:
    out = []
    for line in patch.splitlines():
        kind = {"+": "add", "-": "del", "@": "hunk"}.get(line[:1], "")
        out.append(f'<span class="{kind}">{html.escape(line)}</span>')
    return "\n".join(out)


def page(d: Path) -> str:
    e = html.escape
    report = json.loads(_text(d / "report.json"))
    status = json.loads(_text(d / "status.json") or "{}")
    stage = status.get("stage")
    fixed = stage in ("awaiting-approval", "approved", "pushed", "live")
    title = status["title"] if fixed else status.get("summary") or "Reported issue"
    parts = [f'<p class="dim">{e(d.parent.name)} · {e(d.name)}</p><h1>{e(title)}</h1>']
    decided = (d / "answer.md").exists()
    if decided:
        parts.append('<p class="good">Got your answer. It\'s applied in a minute.</p>')
    elif stage in STAGES:
        parts.append(f'<p class="good">{e(STAGES[stage])}</p>')
    parts.append(
        f"<h2>What the user wrote</h2><div class=box>{e(report['message'])}</div>"
        f'<p class="dim">{e(report["page"] or "no page")} · {e(report["created_at"])}</p>'
    )
    if fixed:
        parts += _fix(d, status)
    if stage == "awaiting-answer":
        ask = _text(d / "question.md") if status.get("asked") == "fix" else ""
        ask = ask or _text(d / "triage.md").partition("\n---\n")[2]
        ask = ask or "\n".join(status.get("problems", []))
        parts.append(f"<h2>What it needs from you</h2><div class=box>{e(ask)}</div>")
    if not decided and stage in ("awaiting-answer", "awaiting-approval"):
        parts.append(_form(stage, status))
    return (
        '<!doctype html><html lang="en"><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        f"<title>{e(title)}</title><style>{STYLE}</style>{''.join(parts)}</html>"
    )


def _fix(d: Path, status: dict) -> list[str]:
    e = html.escape
    out = [f"<h2>The fix</h2><div class=box>{e(_text(d / 'fix.md').strip())}</div>"]
    if status["warnings"]:
        warnings = "\n".join(f"• {w}" for w in status["warnings"])
        out.append(f'<h2>Look closely</h2><div class="box warn">{e(warnings)}</div>')
    proof = (
        "A test fails without this fix and passes with it. All tests pass."
        if status["evidence"].startswith("reproduced")
        else "All tests pass, but no test shows the problem itself: check it by hand."
    )
    out.append(f"<h2>Proof</h2><p>{proof}</p>")
    out.append(f"<p>Newly allowed: {e(status['newly_allowed'] or 'nothing')}</p>")
    out.append(
        f"<details><summary>Test output</summary><pre>{e(_text(d / 'tests.txt'))}</pre>"
        f"</details><h2>Changes</h2><pre>{_diff(_text(d / 'fix.diff'))}</pre>"
    )
    return out


def _form(stage: str, status: dict) -> str:
    if stage == "awaiting-approval":
        first = (
            f'<button class="go" name="decision" value="approve {status["commit"]}">'
            "Approve and put live</button>"
        )
        hint, again = "What should be different?", "Try again with this"
    else:
        first, hint, again = "", "What do you expect it to do?", "Fix it like this"
    return (
        f'<form method="post">{first}'
        f'<textarea name="text" placeholder="{hint}" aria-label="{hint}"></textarea>'
        f'<button name="decision" value="fix">{again}</button>'
        '<button class="no" name="decision" value="close">Close, change nothing</button>'
        "</form>"
    )


def handler(home: Path, answer):
    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args):  # the addresses are secrets: not in the log
            pass

        def _send(self, status: int, body: str, location: str = ""):
            raw = body.encode()
            self.send_response(status)
            if location:
                self.send_header("Location", location)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("X-Content-Type-Options", "nosniff")
            policy = "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'"
            self.send_header(
                "Content-Security-Policy", f"{policy}; frame-ancestors 'none'"
            )
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self):
            if found := folder(home, self.path):
                return self._send(200, page(home / found[0] / found[1]))
            return self._send(404, "Not found")

        def do_POST(self):
            found = folder(home, self.path)
            if not found:
                return self._send(404, "Not found")
            length = min(int(self.headers.get("Content-Length") or 0), BODY_MAX)
            form = urllib.parse.parse_qs(self.rfile.read(length).decode())
            decision = form.get("decision", [""])[0]
            if answer(*found, decision, form.get("text", [""])[0].strip()) != 0:
                return self._send(409, "That can't be decided any more. Go back.")
            return self._send(303, "", self.path)

    return Handler


def serve(conf: dict, home: Path, answer) -> None:  # pragma: no cover - blocks forever
    address = (conf.get("host", "0.0.0.0"), conf["port"])
    http.server.ThreadingHTTPServer(address, handler(home, answer)).serve_forever()
