"""sak: the shared Swiss Army Knife behind every project's Makefile."""

import importlib

COMMANDS = {
    "commit-msg": ("sak.commitmsg", "main"),
    "lint": ("sak.lint", "main"),
    "doctor": ("sak.tools", "main"),
    "urls": ("sak.review", "main"),
    "ports": ("sak.review", "ports"),
    "setup": ("sak.setup", "main"),
    "session": ("sak.session", "main"),
    "issues": ("sak.issues.watch", "main"),
}
USAGE = """usage: sak <command> [args]

  commit-msg FILE | --range A..B   check Conventional Commits
  lint [--staged|--all] [--fix]    lint/format files by type (pinned tools)
  doctor [--install]               check / install the pinned tools
  urls [--https] PORT              print LAN + Tailscale review URLs
  ports                            REVIEW_PORT of every project, flag clashes
  setup                            use the shared git hooks in this repo
  session note|dirty               Claude Code SessionStart / Stop hooks
  issues watch|list|serve          issue agent: one tick / the inbox index / its pages
"""


def main(argv: list[str]) -> int:
    if not argv or argv[0] in ("help", "-h", "--help"):
        print(USAGE)
        return 0
    if argv[0] not in COMMANDS:
        print(USAGE)
        return 2
    module, fn = COMMANDS[argv[0]]
    func = getattr(importlib.import_module(module), fn) if isinstance(fn, str) else fn
    return func() if argv[0] == "ports" else func(argv[1:])
