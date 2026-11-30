"""Claude Code session hooks shared by projects that keep notes/*.md session notes.

In a project's .claude/settings.json:
  SessionStart → ~/devtools/bin/sak session note   (inject the latest note)
  Stop         → ~/devtools/bin/sak session dirty  (warn about uncommitted changes)
"""

import datetime
import json
import re
import subprocess
from pathlib import Path


def _git(*args: str) -> str | None:
    r = subprocess.run(["git", *args], capture_output=True, text=True, check=False)
    return r.stdout if r.returncode == 0 else None


def _note_date(p: Path) -> tuple[str, str]:
    """Sort key: the YYYY-MM-DD in the name (whatever the prefix), then the name; undated first."""
    m = re.search(r"\d{4}-\d{2}-\d{2}", p.stem)
    return (m.group() if m else "", p.name)


def latest_note(root: Path, today: str) -> Path | None:
    """Newest notes/*.md by the date in its name, skipping today's (still being written).

    Names don't decide alone: session-2026-04-22.md is older than 2026-05-26.md.
    """
    notes = [p for p in (root / "notes").glob("*.md") if today not in p.stem]
    return max(notes, key=_note_date, default=None)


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
