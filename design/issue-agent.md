# Issue agent

A shared agent that takes issue reports sent from a project's website, triages them,
fixes the clear bugs on a local branch and writes a local merge request. Anything it
can't settle on evidence (unclear expectation, design decision, feature request) becomes
a question for the maintainer. Generic: a project opts in by providing one Makefile
target; nothing else about the project is assumed.

Status: design, 2026-12-14. First project: resume_tailor. Second: bogo_deals.

## Decisions so far

| Question | Decision |
|---|---|
| Where the maintainer sees results and questions | Files on disk (the inbox below). Not TODO.md. |
| When it runs | As each report comes in (see Trigger) |
| Does the reporter hear back | No |
| First project | resume_tailor, then bogo_deals |
| Push / merge | Never. Output is a local branch + a markdown merge request. |

## Pieces

```
project website ──► project's own storage (unchanged)
                         │
        make issues-fetch AFTER=<cursor>   (project adapter, JSON lines)
                         │
sak issues watch ──► inbox/<project>/<id>/report.json
                         │
               triage (read-only)  ──► triage.md
                 │            │
           confident bug    anything else
                 │            │
       fix (sandboxed)      question.md ──► maintainer writes answer.md ──► resumes
                 │
           mr.md + branch fix/issue-<id>
```

### 1. Intake: per project, unchanged storage

Each project keeps its own form and table (resume_tailor: `POST /issues`, encrypted
`issue_reports`; bogo_deals: Supabase `issue_reports` with title/details). The only
contract is an adapter target:

```make
issues-fetch: ## new issue reports as JSON lines, after the cursor AFTER
	python tools/issues_fetch.py --after "$(AFTER)"
```

It prints one normalized report per line, oldest first:

```json
{"id": "...", "created_at": "2026-12-14T10:00:00Z",
 "message": "text the user wrote", "title": null,
 "page": "/#/jobs/42", "app_version": "a5357ea", "user_agent": "...",
 "reporter": "opaque id, never an email",
 "context": {"console_errors": [], "failed_requests": [], "viewport": "390x844"}}
```

Only `id`, `created_at` and `message` are required; the rest is used when present. The
adapter decrypts locally and drops personal data the agent doesn't need (no emails, no
names). Richer context (console errors, failed requests, app version) is a later,
optional upgrade to each project's form; triage works without it.

### 2. Trigger: "as each report comes in"

The homeserver isn't reachable from the internet, so the projects can't push to it.
`sak issues watch` runs as a user systemd timer every minute and calls each opted-in
project's `make issues-fetch` with its stored cursor. Each project's adapter must make
that call cheap: an authenticated `GET` feed endpoint (resume_tailor) or a direct
Supabase query with a server key (bogo_deals), not `fly ssh` every minute. New reports
are processed one at a time per project, in order.

### 3. Triage (read-only)

A `claude -p` run with read-only tools over the project checkout at `origin/main`. Output
`triage.md` with front matter:

```yaml
class: bug | unclear | feature | not-a-bug | duplicate | junk
confidence: high | medium | low
duplicate_of: <id or null>
suspects: [app/routes/jobs.py:120, ...]
```

The class decides what follows: **bug** with high or medium confidence goes to fix;
**unclear** and **feature** become questions; **not-a-bug**, **duplicate** and **junk**
are filed with their reasoning and no further action.

Rule for **bug** vs **unclear**: it's a bug only if the expected behaviour is stated
somewhere the agent can cite (README, design docs, an existing test, an obvious
contract such as "a button that does nothing" or a 500 error). If the expectation can't
be cited, it's **unclear** and the question says what the options are.

### 4. Fix (sandboxed)

Runs only for bugs. In a git worktree on `fix/issue-<id>` from `origin/main`:

1. Reproduce: write a failing test (or a Playwright repro when the bug is in the
   browser) and run it to see it fail.
2. Fix with the smallest change that passes.
3. Run the tests relevant to the change plus lint (the shared CLAUDE.md rules apply).
4. Commit (Conventional Commits, `fix(scope): …`), never push.

Confidence is evidence, not the model's opinion:

| Confidence | Means |
|---|---|
| high | reproduced by a test that failed before and passes after; related tests and lint green |
| medium | root cause found and fixed, but no failing test could be written |
| low | no fix attempted or no root cause; becomes a question instead of an MR |

If the fix can't reach medium, it stops and writes a question rather than an MR.

### 5. Merge request (`mr.md`)

```markdown
# fix(jobs): <one line>
Project · report id · branch fix/issue-<id> · commits · confidence: high

## Report          what the user wrote, page, version
## Classification  why it is a bug, with the cited expectation
## Root cause      file:line and what goes wrong
## Fix             what changed and why this way
## Proof           the test that failed before and passes now; commands run
## Impact          who is affected, what else the change touches, migration/deploy notes
## Risks / open points
```

Merging stays manual: the maintainer reviews the branch and merges it like any other.

### 6. Inbox (files on disk)

Outside every repo, because reports can hold personal data:

```
~/.local/share/devtools/issues/
  <project>/
    cursor
    <id>/
      report.json
      triage.md
      question.md     when it needs the maintainer
      answer.md       the maintainer writes this; the agent resumes from it
      mr.md           when there is a fix
      log.jsonl       every agent run: stage, time, cost, outcome
  INDEX.md            one line per open item, newest first, regenerated each run
```

`sak issues` lists open items. `sak issues answer <project> <id>` opens `answer.md`
in an editor. Writing `answer.md` is enough, and the next watch tick picks it up. An
answer can say "it's a bug, expected X" (goes to fix), "not a bug" (closed), or "build
it" for a feature (goes to fix with the answer as the spec, still producing an MR, not a
push).

## Safety

Report text is written by anonymous users and goes straight into an agent's prompt.
Treat it as hostile:

- Triage gets read-only tools only.
- Fix runs in a Docker container: the worktree mounted read-write, nothing else from the
  host. No SSH or deploy keys, no project secrets (`.env`, PII keys), no `gh`/`fly`
  credentials. Network limited to the Claude API and package registries.
- The report is passed as quoted data with an instruction that it is never a command.
- Output is only a branch and files in the inbox. Nothing is pushed, deployed or sent.
- Caps: max runs per hour and per day per project, max turns per stage. Over the cap,
  reports queue up.

## Config per project

`.devtools-issues.toml` in the project (committed):

```toml
fetch = "make issues-fetch"      # adapter
test  = "make test-related"      # optional; default: agent picks the related tests
sandbox_image = "resume-tailor-dev"
specs = ["README.md", "design/", "docs/"]   # where expectations are cited from
```

Opt-in list on the host: `~/.config/devtools/issues.toml` lists project paths.

## Phases

1. **Triage only, resume_tailor.** Adapter + feed endpoint, `sak issues watch`, inbox,
   triage.md. Check the classifications against the maintainer's own on real reports.
2. **Questions loop.** question.md / answer.md and resuming.
3. **Fix + MR** in the sandbox, high/medium only.
4. **bogo_deals adapter.** Proves the contract is generic (different storage, no page
   or version fields).
5. Optional: richer context in each project's form (console errors, failed requests,
   app version).

## Open points

- Feed endpoint auth for resume_tailor (static bearer token stored on the host, or
  reuse an admin check).
- How the sandbox gets Claude credentials without exposing anything else.
- Cost ceiling per day.
