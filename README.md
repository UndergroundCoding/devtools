# devtools

Shared tooling for all projects, so nothing is copied between repos:

| Piece | What it does |
|---|---|
| `CLAUDE.md` | Engineering rules for every project (commits, gated pushes, TDD, review) |
| `hooks/` | `commit-msg` (Conventional Commits) and `pre-commit` (lint staged files) |
| `make/common.mk` | `help`, `lint`, `fmt`, `setup`, `doctor`, `review`, `urls` for every Makefile |
| `bin/sak` | The shared CLI behind those targets (`sak help`) |
| `.github/workflows/checks.yml` | Reusable CI: commit messages + lint |
| `.github/workflows/release.yml` | Reusable CI: semantic-release → `vX.Y.Z` tag + GitHub Release |
| `sak/issues/` | Issue agent: triages issue reports from projects, fixes confirmed bugs in a sandbox and publishes them once approved (`design/issue-agent.md`) |

## Using it in a project

1. `echo v1 > .devtools`: opts the repo into lint on commit and pins the devtools version.
2. Makefile:
   ```make
   REVIEW_PORT  := 8095
   REVIEW_START := docker compose up -d

   DEVTOOLS ?= $(HOME)/devtools
   -include $(DEVTOOLS)/make/common.mk
   $(DEVTOOLS)/make/common.mk:
   	git clone -q --depth 1 --branch $(shell cat .devtools) https://github.com/UndergroundCoding/devtools $(DEVTOOLS)

   test: ## tests with the coverage gate
   	pytest --cov --cov-fail-under=100
   ```
3. Workflow: call `checks.yml` and `release.yml` (see the comments at the top of each), then deploy only when `released == 'true'`.
4. CLAUDE.md: keep only what is specific to the project; the shared rules come from here.
5. `make setup` once per clone: the shared hooks for that repo and the pinned tools.

## On the homeserver
`~/devtools` is the working copy, `~/.claude/CLAUDE.md` links to `CLAUDE.md`, and `core.hooksPath` points at `hooks/` globally.

## Versioning
Releases come from Conventional Commits; each release also moves the `v1` tag, which projects use. Breaking changes become `v2`, and projects move to it on purpose.

## Tools
Pinned in `sak/tools.py` and installed under `~/.cache/devtools/` by `sak doctor --install`. ruff, clang-format, shellcheck and shfmt come from PyPI into a private venv; biome is a release binary verified by sha256. Bumping a pin installs to a new directory.
