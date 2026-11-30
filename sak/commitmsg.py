"""Conventional Commits check, used by the commit-msg hook and by CI over a pushed range."""

import re
import subprocess
import sys

TYPES = (
    "feat",
    "fix",
    "perf",
    "refactor",
    "style",
    "test",
    "docs",
    "build",
    "ci",
    "chore",
    "revert",
)
MAX_HEADER = 100
# Messages git or its tooling writes itself; let them through untouched.
PASSTHROUGH = ("Merge ", 'Revert "', "fixup! ", "squash! ", "amend! ")
HEADER = re.compile(r"^(?P<type>[a-z]+)(?:\((?P<scope>[^()]*)\))?!?:(?P<subject>.*)$")
HELP = (
    "Expected Conventional Commits: type(scope)!: subject\n"
    f"  types: {', '.join(TYPES)}\n"
    "  scope and ! are optional; feat/fix/BREAKING CHANGE cut a release."
)


def check(message: str) -> str | None:
    """Return None if the message is valid, else the reason it isn't."""
    lines = [line for line in message.splitlines() if not line.startswith("#")]
    while lines and not lines[0].strip():
        lines.pop(0)
    if not lines:
        return "empty commit message"
    header = lines[0]
    if header.startswith(PASSTHROUGH):
        return None
    m = HEADER.match(header)
    if not m or m["type"] not in TYPES:
        return f"header must start with a known type: {header!r}"
    if m["scope"] is not None and not m["scope"].strip():
        return "empty scope: drop the parentheses or name the area"
    if not m["subject"].strip():
        return "missing subject after the colon"
    if not m["subject"].startswith(" "):
        return "put a space after the colon"
    if len(header) > MAX_HEADER:
        return f"header is {len(header)} chars; keep it within {MAX_HEADER}"
    if len(lines) > 1 and lines[1].strip():
        return "leave a blank line between the header and the body"
    return None


def _range_messages(rev_range: str) -> list[tuple[str, str]]:
    base, _, head = rev_range.partition("..")
    known = (
        subprocess.run(
            ["git", "cat-file", "-e", f"{base}^{{commit}}"],
            capture_output=True,
            check=False,
        ).returncode
        == 0
    )
    # new branch (base 000..0), force-push (base gone) or no base: check just the tip
    spec = [rev_range] if base.strip("0") and known else [head, "-1"]
    out = subprocess.run(
        ["git", "log", "--format=%H%x00%B%x1e", *spec],
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    commits = []
    for record in out.split("\x1e"):
        if record.strip():
            sha, _, body = record.strip("\n").partition("\x00")
            commits.append((sha, body))
    return commits


def main(argv: list[str]) -> int:
    if argv[:1] == ["--range"]:
        failures = 0
        for sha, body in _range_messages(argv[1]):
            err = check(body)
            if err:
                failures += 1
                first = body.splitlines()[0] if body.strip() else ""
                print(f"{sha[:10]} {first}\n  ✗ {err}", file=sys.stderr)
        if failures:
            print(HELP, file=sys.stderr)
        return 1 if failures else 0
    with open(argv[0], encoding="utf-8") as f:
        message = f.read()
    err = check(message)
    if err:
        print(f"commit-msg: ✗ {err}\n\n{message.strip()}\n\n{HELP}", file=sys.stderr)
        return 1
    return 0
