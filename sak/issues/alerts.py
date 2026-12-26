"""Alerts to the maintainer: an ntfy push with a button to the report's page, or the
text on the stdin of a configured command (design/issue-agent.md, Alerts)."""

import json
import subprocess
import sys
import urllib.request
from pathlib import Path

MESSAGE_MAX = 3500  # ntfy turns messages over 4096 bytes into attachments


class Alert(str):
    """The alert's text, its first line the title; `link` is the page to open and
    `quiet` says nothing is asked of the maintainer."""

    link = ""
    quiet = False

    def __new__(cls, text: str, *, link: str = "", quiet: bool = False):
        self = super().__new__(cls, text)
        self.link, self.quiet = link, quiet
        return self


def sender(config: dict, post=urllib.request.urlopen):
    if "ntfy" in config:
        return ntfy(config["ntfy"], post)
    return command(config.get("notify", ""))


def ntfy(conf: dict, post):
    """conf: server (how this host reaches ntfy) and topic_file (the secret topic)."""

    def send(text: str) -> None:
        title, _, body = text.partition("\n")
        link, quiet = getattr(text, "link", ""), getattr(text, "quiet", False)
        message = {
            "topic": Path(conf["topic_file"]).expanduser().read_text().strip(),
            "title": title,
            "message": _cut(body.strip() or title),
            "priority": 2 if quiet else 4,
        }
        if link:
            message["click"] = link
            message["actions"] = [{"action": "view", "label": "Open", "url": link}]
        request = urllib.request.Request(
            conf["server"], data=json.dumps(message).encode(), method="POST"
        )
        try:
            post(request, timeout=15).close()
        except OSError as e:
            print(f"notify failed: {e}", file=sys.stderr)

    return send


def _cut(text: str) -> str:
    raw = text.encode()
    if len(raw) <= MESSAGE_MAX:
        return text
    return raw[:MESSAGE_MAX].decode(errors="ignore") + " […]"


def command(line: str):
    def send(text: str) -> None:
        if not line:
            print(text)
            return
        full = text + (f"\n\n{link}" if (link := getattr(text, "link", "")) else "")
        done = subprocess.run(
            line,
            shell=True,
            input=full,
            text=True,
            capture_output=True,
            timeout=120,
            check=False,
        )
        if done.returncode != 0:
            print(f"notify failed: {done.stderr.strip()[-300:]}", file=sys.stderr)

    return send
