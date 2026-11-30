"""Lint/format files by type with the pinned tools, using each tool's default style.

Exclude vendor or generated files with a .gitattributes line such as `EPD* -lint`.
"""

import subprocess
import sys
from pathlib import Path

from sak import tools

EXTENSIONS = {
    ".py": "python",
    **dict.fromkeys(
        (".js", ".mjs", ".cjs", ".jsx", ".ts", ".tsx", ".json", ".jsonc", ".css"),
        "biome",
    ),
    **dict.fromkeys((".c", ".h", ".cc", ".cpp", ".hpp", ".ino"), "cpp"),
    **dict.fromkeys((".sh", ".bash"), "shell"),
}
SKIP_NAMES = {"package-lock.json"}
SKIP_SUFFIXES = (".min.js", ".min.css")


def classify(name: str) -> str | None:
    p = Path(name)
    if p.name in SKIP_NAMES or p.name.endswith(SKIP_SUFFIXES):
        return None
    if p.suffix:
        return EXTENSIONS.get(p.suffix)
    try:
        with open(p, encoding="utf-8") as f:
            first = f.readline()
    except (OSError, UnicodeDecodeError):
        return None
    if first.startswith("#!"):
        if "python" in first:
            return "python"
        if first.rstrip().endswith(("sh", "bash")):
            return "shell"
    return None


def _git_z(*args: str) -> list[str]:
    out = subprocess.run(
        ["git", *args], check=True, capture_output=True, text=True
    ).stdout
    return [x for x in out.split("\0") if x]


def files(staged: bool) -> list[str]:
    if staged:
        names = _git_z("diff", "--cached", "--name-only", "--diff-filter=ACMR", "-z")
    else:
        names = _git_z("ls-files", "-z")
    if not names:
        return []
    attrs = _git_z("check-attr", "-z", "lint", "--", *names)
    # check-attr -z emits triples: path, attribute, value
    off = {attrs[i] for i in range(0, len(attrs), 3) if attrs[i + 2] == "unset"}
    return [n for n in names if n not in off]


def commands(group: str, names: list[str], fix: bool) -> list[list[str]]:
    t = {name: str(tools.path(name)) for name in tools.TOOLS}
    if group == "python":
        if fix:
            return [
                [t["ruff"], "check", "--fix", *names],
                [t["ruff"], "format", *names],
            ]
        return [[t["ruff"], "check", *names], [t["ruff"], "format", "--check", *names]]
    if group == "biome":
        return [[t["biome"], "check", *(["--write"] if fix else []), *names]]
    if group == "cpp":
        return [
            [t["clang-format"], *(["-i"] if fix else ["--dry-run", "-Werror"]), *names]
        ]
    if fix:
        return [[t["shfmt"], "-w", *names], [t["shellcheck"], *names]]
    return [[t["shellcheck"], *names], [t["shfmt"], "-d", *names]]


def _run(cmd: list[str]) -> int:
    return subprocess.run(cmd, check=False).returncode


def run(names: list[str], fix: bool, runner=_run) -> int:
    groups: dict[str, list[str]] = {}
    for n in names:
        g = classify(n)
        if g:
            groups.setdefault(g, []).append(n)
    if not groups:
        return 0
    gaps = tools.missing()
    if gaps:
        print(
            f"lint: missing tools {', '.join(gaps)}. Run: sak doctor --install",
            file=sys.stderr,
        )
        return 1
    failed = False
    for group, members in groups.items():
        for cmd in commands(group, members, fix):
            failed |= runner(cmd) != 0
    if failed:
        print(
            "lint: ✗ problems found. `make fmt` fixes formatting; fix the rest by hand.",
            file=sys.stderr,
        )
    return 1 if failed else 0


def main(argv: list[str]) -> int:
    return run(files(staged="--staged" in argv), fix="--fix" in argv)
