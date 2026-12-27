# Engineering rules (all projects)

Shared by every project via devtools. A project's own CLAUDE.md adds specifics and wins on conflict.

## Commits
- Claude owns the commit history: how work is split, the messages, and tidying *unpushed* commits. One logical change per commit, committed as soon as it's complete; never bundle unrelated changes.
- Conventional Commits: `type(scope)!: subject`. Types: `feat` `fix` `perf` `refactor` `style` `test` `docs` `build` `ci` `chore` `revert`. Scope (optional) is the area of the repo, e.g. `feat(calendar): …`. `feat`/`fix`/`perf`/`BREAKING CHANGE:` cut a release (and deploy, where the project deploys on release); other types never do.
- Keep the `Co-Authored-By` trailer.
- Never rewrite pushed history. Never commit secrets.
- The shared git hooks check messages and lint staged files. Never use `--no-verify`; fix what they report.

## Pushing and deploying are gated
**Never push (commits or tags) or deploy by hand without the developer's explicit OK for that push or deploy.** When asking, list the commits and say what the push triggers (release, deploy, or nothing). An OK covers that one push or deploy only.

## TDD and coverage
- Red → green → refactor: write or change the test, run it and see it fail, then write the minimum code that passes.
- Aim for 100% line and branch coverage of what you add or change; `make test` enforces the project's threshold. Test what is feasible. Code that can't reasonably be tested (hardware I/O, vendor code, thin glue to an external service) gets an inline exclusion with the reason, and you mention it in your summary.
- On a feature branch, run only the tests relevant to the change, including before pushing that branch. Run the full `make test` only before merging into the default branch (main/master).

## Lint and format
`make fmt` fixes, `make lint` checks (ruff, biome, clang-format, shellcheck + shfmt, default styles, pinned versions). Exclude vendor/generated files in `.gitattributes` with `path -lint`.

## Dev review before pushing
Run `make review`: it starts the app on this host bound to all interfaces and prints the LAN and Tailscale URLs (plus HTTPS when the project sets `REVIEW_HTTPS`, needed for mic, GPS and service workers). Give the developer the URLs and what to try, and leave it running until they reply. New projects pick a free `REVIEW_PORT` (`sak ports` shows what's taken).

## Docker cleanup
Clean up after yourself. Use `docker compose run --rm` (or `docker run --rm`) for one-off containers. When a review is finished or its branch is merged, remove its container and image. Never remove volumes, or anything another project uses, without asking.

## Project notes and TODOs
- Projects with `notes/`: the SessionStart hook (`sak session note`) injects the latest session note; read it before starting.
- Projects whose `TODO.md` has a `## User Input` section: whenever you read `TODO.md`, first move each raw item there into the right category table (make a new category if none fits), with today's date as `Added`, then delete it from `## User Input`.

## Commands
Every project: `make help` lists targets; `make dev`, `make test`, `make lint`, `make fmt`, `make review`, `make setup`. Logic specific to one project lives in its `tools/` (Python), called from the Makefile. Logic shared between projects belongs in devtools' `sak`; extend it, don't copy scripts between repos.
