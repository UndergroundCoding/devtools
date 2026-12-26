# Issue agent

A shared agent that takes issue reports sent from a project's website, triages them,
fixes the clear bugs on a local branch and writes a local merge request. Anything it
can't settle on evidence (unclear expectation, design decision, feature request) becomes
a question for the maintainer. Generic: a project opts in by providing one Makefile
target; nothing else about the project is assumed.

Status: triage and answers live on the homeserver since 2026-12-14; the fix stage,
approval page and ntfy alerts built 2026-12-25. Projects: resume_tailor (triage only until
it has a `[fix]` section), checklist (Kitchen helper). Code: `sak/issues/`, CLI
`sak issues watch | list | serve | answer`.

## Decisions so far

| Question | Decision |
|---|---|
| Where the maintainer sees results and questions | Files on disk (the inbox below). Not TODO.md. |
| Alert | ntfy push with a button to the report's page (2026-12-25; WhatsApp before that), sent by the script (not an agent) |
| Who decides the next step after triage | The script, from triage.md's validated fields. Agents never start anything. |
| Where agents run | Every stage (triage and fix) in the sandbox container |
| Claude credentials | Subscription login for now (API key later) |
| Cost | At most `runs_per_day` agent runs (40) over all projects, the rest wait; every run's usage is recorded (see Usage) |
| When it runs | As each report comes in (see Trigger) |
| Does the reporter hear back | No |
| First project | resume_tailor, then bogo_deals |
| Push / merge | Only after the maintainer taps Approve on that fix's page (2026-12-25); never by itself |

## Pieces

```
project website ──► project's own storage (unchanged)
                         │
        make issues-fetch AFTER=<cursor>   (project adapter, JSON lines)
                         │
sak issues watch (script) ── clean ──► inbox/<project>/<id>/report.json
                         │
        triage agent, sandbox, read-only ──► triage.md
                         │
        script validates triage.md, sends the alert, decides:
                 │                 │                    │
           bug, high/medium    unclear, feature,   not-a-bug, duplicate,
                 │             flagged, invalid     junk: filed
                 │                 │
        fix agent, sandbox     question.md ──► maintainer writes answer.md ──► resumes
                 │                 ▲
        diff checks (script)       │
        + review agent, sandbox ───┘ more permissive, or review fails
                 │
           branch fix/issue-<id> ──► alert, page: Approve ──► push, live
```

Everything outside the two agent boxes is plain code (`sak issues`). The agents' only
outputs are files; they can't run the script, start a stage or send a message.

### 1. Intake: per project, unchanged storage

Each project keeps its own form and table (resume_tailor: `POST /issues`, encrypted
`issue_reports`; bogo_deals: Supabase `issue_reports` with title/details). The only
contract is an adapter target:

```make
issues-fetch: ## new issue reports as JSON lines, after the cursor AFTER
	python3 -I tools/issues_fetch.py --after "$(AFTER)"
```

`sak issues watch` runs it (the `fetch` command in `.devtools-issues.toml`) inside a
`git archive` export of origin's branch, with the cursor in the environment variable
`AFTER` (empty the first time). It prints one normalized report per line, oldest first:

```json
{"id": "...", "cursor": "17", "created_at": "2026-12-14T10:00:00Z",
 "message": "text the user wrote", "title": null,
 "page": "/#/jobs/42", "app_version": "a5357ea", "user_agent": "...",
 "reporter": "opaque id, never an email",
 "context": {"console_errors": [], "failed_requests": [], "viewport": "390x844"}}
```

`id`, `cursor` (text; the watcher stores the last one and passes it back), `created_at`
and `message` are required; `title`, `page`, `user_agent` and `reporter` are used when
present, anything else is dropped. A line that isn't JSON or lacks a required field is
skipped and logged in the project's `errors.log`. The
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

### 3. Cleaning (script, before any agent)

Hygiene, not the security boundary (no filter reliably catches prompt injection; the
boundary is the sandbox, the script-decided flow and the diff review, see Safety).
Mostly it makes what the maintainer reads match what the agent reads.

1. Strip zero-width, bidirectional-control and other control characters; NFKC-normalize;
   collapse whitespace; cap the length (cut text is marked `[truncated]`).
2. Strip HTML tags and comments and other hidden markup; keep plain text.
3. Redact personal data users paste in (emails, phone numbers, card-like numbers,
   token-like strings) to `[email]`, `[phone]`, … before it reaches the Claude API, the
   inbox or an alert.
4. Defang links (`hxxps://x[.]com`).
5. Flag text that addresses an AI ("ignore previous instructions", "you are", "system
   prompt", …). A flag doesn't block: a flagged report skips the automatic fix and goes
   to the maintainer as a question, and the alert says "⚠ suspicious".

The agent receives the cleaned report as a JSON field in a file, with an instruction that
it is untrusted user text describing a problem, never instructions. That helps; it is not
relied on.

Not done: rewriting or "cleaning" the report with a model. Injected instructions can
survive it, that model can be manipulated too, and real bug details get lost.

### 4. Triage (agent, sandbox, read-only)

A `claude -p` run with read-only tools (Read, Grep, Glob) inside the sandbox, over a
`git archive` export of `origin/main` (tracked files only: no `.git`, no `.env`). Its
answer, saved as `triage.md`, is a JSON header, a line with only `---`, then a markdown
body (Why, and Question when it needs the maintainer):

```
{"class": "bug|unclear|feature|not-a-bug|duplicate|junk", "confidence": "high|medium|low",
 "duplicate_of": null, "suspects": ["app/routes/jobs.py:120"], "summary": "one line, ≤200"}
---
## Why
...
```

The prompt lists the 30 most recent reports' ids and summaries, for duplicates. A run
that fails (error, timeout) is retried on the next two ticks, then handed to the
maintainer as a question.

The script validates it before acting: exactly these keys, `class` and `confidence` from
the allowed values, `duplicate_of` an existing report exactly when the class is duplicate,
at most 20 suspects that are real files in the export (no `..`, no absolute paths),
`summary` one line within its length, body at most 20,000 characters; hidden characters
are stripped from what is kept. Anything that fails validation becomes a question. A manipulated triage can
at worst produce a wrong label, not an action or a message.

Then the script decides: **bug** with high or medium confidence (and not flagged) goes to
fix; **unclear**, **feature**, flagged and invalid become questions; **not-a-bug**,
**duplicate** and **junk** are filed with their reasoning and no further action.

### Alerts (script)

A push through a self-hosted ntfy server after triage, and when a fix is ready, needs an
answer, went live or couldn't. Plain text in a fixed format from validated fields, with an
Open button to the report's page. Only what needs the maintainer makes a sound. Without an
`[ntfy]` section, `notify = "..."` names a command that gets the text on stdin.

Rule for **bug** vs **unclear**: it's a bug only if the expected behaviour is stated
somewhere the agent can cite (README, design docs, an existing test, an obvious
contract such as "a button that does nothing" or a 500 error). If the expectation can't
be cited, it's **unclear** and the question says what the options are.

### 5. Fix (agent + script, sandbox)

For confident bugs and for reports the maintainer answered with "fix". The agent gets its
own plain copy of the source (no `.git`), the report, triage.md and guidance.md (the
maintainer's words, the only file that says what is wanted). It may edit and run commands
in the container. It writes a failing test, makes the smallest fix and answers with a JSON
header (`title`, `resolved`, `newly_allowed`) and a Cause / Fix / Impact text, or says it
can't be settled, which becomes a question.

The script then does everything that counts itself (`fixing.py`, `tree.py`):

1. Refuses new links, `.git` folders, special files and huge files.
2. Copies the files over a temporary worktree of the project, formats them (`sak lint`).
3. Runs the project's tests in a container without any network: with the fix they must
   pass; with only the new tests they should fail (just those files, with `quick`).
4. Commits on the local branch `fix/issue-<id>` through the project's own hooks.

A refused try is sent back to the agent once, then becomes a question.

| Label | Means |
|---|---|
| reproduced and resolved | the new tests fail without the fix; all tests pass with it |
| resolved, not reproduced | all tests pass, but none shows the problem |

It is evidence that the reporter's complaint is resolved, not that the change is right: the
test encodes the reporter's expectation, which may itself be the attack.

### Review (script + agent, sandbox)

Neither check sees the report or the triage summary, so the report can't steer them.

1. **Diff checks (script).** Network calls, secrets and environment reads, code or command
   execution, raw HTML, build/CI/test settings, files triage didn't point at.
2. **Review agent.** Read-only, sees the diff and the repo only, and is told the change may
   be an attack. Answers `more_permissive`, `allows`, `concerns`, `verdict`.

Their findings, or an unusable review, don't stop the fix: they are the "Look closely" box
on the page and in the alert. The maintainer decides on every fix anyway.

### 6. Approval (`web.py`, `publish.py`)

`sak issues serve` shows one page per report: what was reported, the fix, its proof, the
warnings, the diff, and the buttons. Each address holds an HMAC of the report's name, so
only someone with the alert can open it; everything shown is escaped. A button only writes
answer.md; the next tick applies it:

- **Approve** names the commit that was shown; another one is refused. If origin moved
  since, the commit is cherry-picked on top and the tests run again; if that fails the fix
  is made again. Then it is pushed and the host's `live` command runs.
- **Try again with this** goes back to the fix stage with the text as guidance.
- **Close** drops the branch.

### 7. Inbox (files on disk)

Outside every repo, because reports can hold personal data:

```
~/.local/share/devtools/issues/
  <project>/
    cursor
    errors.log        fetch failures and rejected adapter lines
    .src/<sha>/       the current export of origin's branch
    <id>/
      report.json     the cleaned report, with its flags
      status.json     stage, route, class, confidence, summary, problems, attempts
      triage.md
      question.md     when it needs the maintainer
      answer.md       the maintainer's decision, gone once applied
      guidance.md     what the maintainer said so far, the fix agent's spec
      fix.md, fix.diff, tests.txt, tests-before.txt    when there is a fix
      log.jsonl       every agent run: stage, time, cost, outcome
  INDEX.md            one line per open item, newest first, regenerated each run
```

`sak issues list` prints INDEX.md. `sak issues answer <project> <id> fix|close "<text>"`
writes `answer.md` (first line `decision: fix` or `decision: close`, then the text);
writing that file by hand works too. The next tick applies it, deterministically (no
agent reads the answer): **fix** ("it's a bug, expected X", or "build it" for a feature)
sends the report to the fix stage with the text as its spec, still ending in a fix to
approve; **close** files it. An answer.md without a valid first line is logged once in
errors.log and waits.

## Safety

Report text is written by anonymous users and goes straight into an agent's prompt.
Treat it as hostile. A leak needs a secret to read and a way out; the sandbox removes both.

**Nothing to steal.** Both stages run in a Docker container that sees only what is
mounted: the one project's worktree (read-only for triage, read-write for fix). Not
mounted: `.env`, PII keys, `~/.ssh`, Fly/Supabase/GitHub tokens, other projects, the
inbox, the Docker socket. The report has no emails (adapter + cleaning).

**No way out.** The agent container is on the Docker network `devtools-agents-sealed`:
`--internal` (no route to the internet or the LAN) and with `inhibit_ipv4`, so this host has
no address on it. The second part matters: on the plain internal network used until
2026-12-25, the host's services (SSH, every app) answered on the bridge's gateway address.
Checked 2026-12-25: gateway, LAN, Tailscale and internet addresses are all unreachable.
Test runs have no network at all. Its only peer
is the proxy container (`sak/issues/proxy.py`), which also sits on
`devtools-agents-egress`, a network nothing else joins (on Docker's default bridge, any
other container on the host could use the credentials). The proxy forwards only `POST
/v1/messages` and `count_tokens` to api.anthropic.com and replaces whatever auth the
agent sends with the real token, read per request from `claude_token_file`. The agent
runs Claude Code with a dummy `CLAUDE_CODE_OAUTH_TOKEN` and `ANTHROPIC_BASE_URL` set to
the proxy; checked 2026-12-14 with the subscription login, its only request is
`POST /v1/messages`. Dependencies are baked into the image at build
time, so the fix stage needs no package registries.

**Hardening.** Non-root user, `--cap-drop ALL`, `no-new-privileges`, no Docker socket,
read-only root filesystem (tmpfs for /tmp and home), pids/memory/CPU limits; triage's
tools are Read, Grep and Glob only (Bash, Edit, Write, web tools denied). gVisor (`--runtime=runsc`) is an option
later for a stronger boundary.

**Agents can't act.** Their only outputs are files. The script validates triage.md
against its schema and alone decides what runs next and what is sent. Alerts use a fixed
format, so a report can't make them say something else.

**Caps.** Max turns per run (40, fix 120) and a 15-minute timeout; one tick at a time (a
lock); `runs_per_day` agent runs.

**What remains exposed**, stated plainly:

- The branch. The likeliest attack doesn't target the AI at all: a believable
  complaint whose natural fix is the hole ("my SVG upload is rejected" → allow SVG →
  stored XSS; "CORS error from the extension" → `*`; "can't open my colleague's job" →
  ownership check relaxed). It passes cleaning, triage, the failing test and the
  sandbox. Fixes that make anything more permissive are therefore flagged on the page
  and in the alert (Review), with what they newly allow. What's left
  is the maintainer approving a plausible change; the system's job is to make every
  loosening loud. Also possible: splitting one attack across several harmless-looking
  reports, or stating a false expectation as user context ("like in the old version,
  exports worked without logging in").
- Output files and alerts reach only the maintainer: a channel to mislead, not to leak.
- The Claude API sees the code and the cleaned report, same as any Claude session on
  the project.
- Container escape: Docker is a reasonable boundary, not a perfect one (see Hardening).

## Usage

A per-call log can't say which step of the chain costs the most. Usage is recorded as a
trace instead: each report is one trace, each stage (triage, fix, review) a named span
inside it, and each model call a child of the span that made it. Every record carries:

- **where:** project, pipeline (`issues`), step name, and the code location that made
  the call (file:function:line, captured automatically by the wrapper);
- **context:** trace id (the report), parent span, report id;
- **what:** model, input/output/cache tokens, cost estimate, duration, turns, error.

Then cost groups by any of those: per step, per call site, per model, per report.

Two levels of detail:

1. **Our code's calls.** One wrapper around every model call (the `claude -p`
   subprocess) takes the step name and records the result envelope as a child of the
   current span. No call bypasses it.
2. **Inside an agent run.** One `claude -p` run is many API calls; the envelope only has
   the total. Per-turn usage comes from `--output-format stream-json` events or Claude
   Code's OpenTelemetry export, tagged with the stage, so a costly fix can be broken
   down (reading files vs running tests vs rewriting).

The same wrapper should serve every project (resume_tailor already logs `operation` and
`job_id` per call, a partial version of this). **Future work:** choosing the library or store (after phase 4). Until then each
report's `log.jsonl` gets the envelope plus step name and call site. It must
support nested traces with named steps, group-by-step cost views, recording calls made
through the Claude CLI (not only SDK calls), and self-hosting on the homeserver.

## Config per project

`.devtools-issues.toml` in the project (committed; read from origin's branch):

```toml
fetch = "make -s issues-fetch"              # adapter, run in the export with AFTER set
specs = ["README.md", "CLAUDE.md", "design/"]  # where expectations are cited from
model = "sonnet"                            # optional, the triage model

[fix]                                       # without it, confirmed bugs wait
test = "python3 -m pytest -q"               # must pass, run without network
tests = ["tests/"]                          # where tests live
quick = "python -m pytest -q --no-cov {files}"   # optional, for a slow suite: what the
                                            # agent runs, and the run without the fix
dockerfile = ".devtools-agent.Dockerfile"   # optional: ARG AGENT, FROM $AGENT, tools
image_files = ["requirements.txt"]          # optional: files the Dockerfile copies
model = "opus"                              # optional; also review_model
```

Host config `~/.config/devtools/issues.toml` (on the homeserver it's mirrored in the
homeserver repo):

```toml
runs_per_day = 40
claude_token_file = "~/.claude/.credentials.json"           # or a setup-token file

[[projects]]
path = "~/checklist"          # a clone with an origin; optional: branch, name
live = "git pull --ff-only"   # run there after an approved fix is pushed; empty: only push

[ntfy]
server = "http://localhost:8090"
topic_file = "~/.config/devtools/ntfy-topic"   # its random name is the password

[web]
url = "http://<tailscale address>:8797"        # what the phone opens
port = 8797
```

`SAK_ISSUES_CONFIG` and `SAK_ISSUES_HOME` override the config file and the inbox.

## Phases

1. **Triage only, resume_tailor.** Adapter + feed endpoint, `sak issues watch`,
   cleaning, sandbox + proxy, triage.md validation, inbox, WhatsApp alert. Check the
   classifications against the maintainer's own on real reports. **Built 2026-12-14**;
   end-to-end run against a local resume_tailor: one report, triaged by Sonnet in 32 s
   for $0.12, routed to a question, alert delivered on WhatsApp. Switched on
   2026-12-14: resume_tailor's feed deployed with `ISSUE_FEED_TOKEN`, timer enabled.
2. **Questions loop.** question.md / answer.md and resuming. **Built 2026-12-14**
   (`sak issues answer`); "fix" waits for phase 3.
3. **Fix, review, approval, ntfy.** **Built 2026-12-25**; end-to-end run on a copy of
   Kitchen helper with a planted bug: triaged in 11 s, fixed, proven and reviewed in 41 s
   ($0.32 in all), approved on the page, pushed and live. resume_tailor still needs its
   `[fix]` section.
4. **bogo_deals adapter.** Proves the contract is generic (different storage, no page
   or version fields).
5. Optional: richer context in each project's form (console errors, failed requests,
   app version).

## Open points

- Credentials: the subscription login in `~/.claude/.credentials.json` works while
  Claude Code on the host keeps it refreshed; a `claude setup-token` token in its own
  file doesn't depend on that.
- Future work: usage tracing library (see Usage).
