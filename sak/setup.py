"""Point the current repo at the shared hooks, unless this machine already does so globally.

Repo-local config only: never touches a collaborator's global git settings.
"""

import subprocess
from pathlib import Path

HOOKS = Path(__file__).resolve().parent.parent / "hooks"


def _config(*args: str) -> str:
    return subprocess.run(
        ["git", "config", *args], capture_output=True, text=True, check=False
    ).stdout.strip()


def main(argv: list[str]) -> int:
    if _config("--global", "core.hooksPath") == str(HOOKS):
        print(f"hooks: already set globally ({HOOKS})")
        return 0
    _config("--local", "core.hooksPath", str(HOOKS))
    print(f"hooks: this repo now uses {HOOKS}")
    return 0
