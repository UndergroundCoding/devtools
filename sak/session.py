"""Claude Code session hooks shared by projects that keep notes/*.md session notes.

In a project's .claude/settings.json:
  SessionStart → ~/devtools/bin/sak session note   (inject the latest note)
  Stop         → ~/devtools/bin/sak session dirty  (warn about uncommitted changes)
"""

import datetime
import json
import subprocess
from pathlib import Path


def _git(*args: str) -> str | None:
    r = subprocess.run(["git", *args], capture_output=True, text=True, check=False)
    return r.stdout if r.returncode == 0 else None


def latest_note(root: Path, today: str) -> Path | None:
    """Newest notes/*.md by its dated name, skipping today's (still being written)."""
    notes = [p for p in (root / "notes").glob("*.md") if today not in p.stem]
    return max(notes, key=lambda p: p.name, default=None)


def main(argv: list[str]) -> int:
    top = _git("rev-parse", "--show-toplevel")
    if top is None:
        return 0
    if argv[:1] == ["note"]:
        note = latest_note(Path(top.strip()), datetime.date.today().isoformat())
        if note:
            context = f"Last session note ({note.name}):\n\n{note.read_text()}"
            out = {"hookEventName": "SessionStart", "additionalContext": context}
            print(json.dumps({"hookSpecificOutput": out}))
    elif _git("status", "--porcelain"):
        print(json.dumps({"systemMessage": "You have uncommitted changes."}))
    return 0
