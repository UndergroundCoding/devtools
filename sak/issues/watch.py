"""sak issues: the issue agent's script (design/issue-agent.md).

`sak issues answer` records the maintainer's decision on a question; the next tick
applies it. `sak issues watch` runs one tick, from a timer every minute: for every project in
~/.config/devtools/issues.toml it exports origin's default branch, runs the project's
fetch adapter, cleans and saves new reports, triages each in the sandbox, routes it,
alerts the maintainer and rewrites the inbox index. Agents only write answers; this
script alone decides what happens next.
"""

import contextlib
import fcntl
import hashlib
import io
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tarfile
import tempfile
import tomllib
from datetime import UTC, datetime, timedelta
from pathlib import Path

from sak.issues import alerts, clean, fixing, publish, sandbox, tree, triage, web

ATTEMPTS = 3  # triage runs before a report is handed to the maintainer
RECENT = 30  # earlier reports shown to triage, for duplicates
STAGES = {"fix": "awaiting-fix", "question": "awaiting-answer", "filed": "filed"}
# The maintainer's answer: decision → (route, stage). "approve" is for a finished fix.
DECISIONS = {"fix": ("fix", "awaiting-fix"), "close": ("filed", "closed")}
WAITING = ("awaiting-answer", "awaiting-approval")
RUNS_PER_DAY = 40  # agent runs over all projects, so a flood of reports can't use up
# the subscription; the rest wait
USAGE = """usage: sak issues watch | list | serve
       sak issues answer <project> <report> fix|close "<what you expect / why>"
"""


def home() -> Path:
    default = "~/.local/share/devtools/issues"
    return Path(os.environ.get("SAK_ISSUES_HOME", default)).expanduser()


def load_config() -> dict:
    default = "~/.config/devtools/issues.toml"
    path = Path(os.environ.get("SAK_ISSUES_CONFIG", default)).expanduser()
    return tomllib.loads(path.read_text())


@contextlib.contextmanager
def locked():
    """Hold the inbox lock if no other tick does; yields whether it was taken."""
    base = home()
    base.mkdir(parents=True, exist_ok=True)
    with (base / ".lock").open("w") as f:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
            return
        yield True


def runs_today() -> int:
    """Agent runs in the last 24 hours, from every report's log."""
    since = (datetime.now(UTC) - timedelta(days=1)).isoformat(timespec="seconds")
    lines = (
        x for p in home().glob("*/*/log.jsonl") for x in p.read_text().splitlines()
    )
    return sum(json.loads(x).get("ts", "") > since for x in lines)


def tick(
    *,
    agent=sandbox.run_agent,
    notify=None,
    ensure=sandbox.ensure,
    run_tests=sandbox.run_tests,
) -> int:
    """One pass over every project. Returns how many reports were worked on."""
    with locked() as got:
        if not got:
            return 0
        config = load_config()
        notify = notify or alerts.sender(config)
        token = config.get("claude_token_file", "~/.config/devtools/claude-token")
        ready = []

        def sandbox_ready():
            if not ready:
                ensure(token_file=Path(token).expanduser())
                ready.append(True)

        count = 0
        for entry in config.get("projects", []):
            project = Project(entry)
            project.web = config.get("web", {})
            project.budget = config.get("runs_per_day", RUNS_PER_DAY)
            try:
                count += project.tick(agent, notify, sandbox_ready, run_tests)
            except (OSError, KeyError, ValueError, subprocess.SubprocessError) as e:
                # one project's trouble (offline, a broken config) leaves the others be
                said = getattr(e, "stderr", None) or ""
                said = said.decode() if isinstance(said, bytes) else said
                project.error(f"{type(e).__name__}: {e} {said.strip()[-500:]}".strip())
        write_index()
        return count


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _read(path: Path, default=None):
    return json.loads(path.read_text()) if path.exists() else default


def _write(path: Path, data) -> None:
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n")


def safe_name(report_id: str) -> str:
    """A folder name for a report id that can't leave the project's inbox."""
    name = re.sub(r"[^\w.-]", "_", report_id)[:64].lstrip("._")
    if name == report_id:
        return name
    return f"{name}-{hashlib.sha256(report_id.encode()).hexdigest()[:6]}"


class Project:
    def __init__(self, entry: dict):
        self.path = Path(entry["path"]).expanduser()
        self.branch = entry.get("branch", "main")
        self.name = entry.get("name", self.path.name)
        self.live = entry.get("live", "")  # the host's command that deploys the branch
        self.web: dict = {}
        self.budget = RUNS_PER_DAY
        self.dir = home() / self.name
        self.dir.mkdir(parents=True, exist_ok=True)

    def error(self, text: str) -> None:
        log = self.dir / "errors.log"
        last = log.read_text() if log.exists() else ""
        if not last.endswith(f" {text}\n"):  # the same trouble every minute: once
            with log.open("a") as f:
                f.write(f"{_now()} {text}\n")

    def items(self) -> list[Path]:
        dirs = [p for p in self.dir.iterdir() if p.is_dir() and p.name[0] != "."]
        return sorted(dirs, key=lambda p: _read(p / "report.json")["created_at"])

    def source(self) -> Path:
        """origin's branch exported with git archive: tracked files only, no .git,
        no .env. Cached per commit; older exports are removed."""
        git = ["git", "-C", str(self.path)]
        subprocess.run([*git, "fetch", "-q", "origin", self.branch], check=True)
        ref = f"origin/{self.branch}"
        sha = subprocess.run(
            [*git, "rev-parse", ref], check=True, capture_output=True, text=True
        ).stdout.strip()
        cache = self.dir / ".src"
        dest = cache / sha
        if not dest.exists():
            tar = subprocess.run(
                [*git, "archive", "--format=tar", ref], check=True, capture_output=True
            ).stdout
            tmp = cache / f".{sha}.tmp"
            shutil.rmtree(tmp, ignore_errors=True)
            with tarfile.open(fileobj=io.BytesIO(tar)) as t:
                t.extractall(tmp, filter="data")
            tmp.rename(dest)
        for old in cache.iterdir():
            if old != dest:
                shutil.rmtree(old)
        return dest

    def log(self, d: Path, usage: dict) -> None:
        with (d / "log.jsonl").open("a") as f:
            f.write(json.dumps(usage | {"project": self.name, "report": d.name}))
            f.write("\n")

    def link(self, d: Path) -> str:
        return web.link(self.web["url"], home(), self.name, d.name) if self.web else ""

    def tick(self, agent, notify, sandbox_ready, run_tests) -> int:
        src = self.source()
        conf = tomllib.loads((src / ".devtools-issues.toml").read_text())
        self.fetch(src, conf["fetch"])
        count = 0
        for d in self.items():  # what the maintainer decided comes first
            status = _read(d / "status.json")
            if status and status["stage"] in WAITING:
                self.apply_answer(d, status)
        for d in self.items():
            status = _read(d / "status.json") or {}
            stage = status.get("stage")
            if stage == "approved":
                self.publish(d, src, conf, status, notify, run_tests)
                src = self.source()
            elif stage in (None, "triage-failed") and runs_today() < self.budget:
                sandbox_ready()
                self.triage(d, src, conf, status, agent, notify)
            elif (
                stage == "awaiting-fix" and "fix" in conf and runs_today() < self.budget
            ):
                sandbox_ready()
                self.fix(d, src, conf, status, agent, notify, run_tests)
            else:
                continue
            count += 1
        return count

    def fix(self, d, src, conf, status, agent, notify, run_tests) -> None:
        done = fixing.fix(self, d, src, conf, status, agent, run_tests)
        report = _read(d / "report.json")
        tries = status.get("fix_attempts", 0) + 1
        if done.error and tries < ATTEMPTS:
            _write(d / "status.json", status | {"fix_attempts": tries})
            return
        status = {k: v for k, v in status.items() if k != "fix_attempts"}
        if done.commit:
            (d / "fix.md").write_text(done.body + "\n")
            fields = ("commit", "branch", "base", "title", "evidence")
            fields += ("newly_allowed", "warnings", "files")
            status |= {k: getattr(done, k) for k in fields}
            status |= {"stage": "awaiting-approval", "fixed_at": _now()}
            _write(d / "status.json", status)
            careful = "\n\n⚠️ Look closely:\n" if done.warnings else ""
            careful += "\n".join(f"• {w}" for w in done.warnings[:5])
            self.tell(
                notify,
                d,
                f"✅ Fix ready · {self.name}\n{done.title}\n"
                f"{done.evidence[0].upper()}{done.evidence[1:]}.{careful}\n\n"
                f"Report: {_short(report['message'])}",
            )
            return
        why = done.question or f"The fix agent failed {ATTEMPTS} times: {done.error}"
        (d / "question.md").write_text(clean.visible(why) + "\n")
        status |= {"stage": "awaiting-answer", "route": "question", "asked": "fix"}
        _write(d / "status.json", status)
        self.tell(
            notify,
            d,
            f"❓ No fix yet, needs you · {self.name}\n{status['summary']}\n\n"
            f"{clean.text(why, ALERT_QUESTION_MAX)}",
        )

    def publish(self, d, src, conf, status, notify, run_tests) -> None:
        """An approved fix: pushed, then put live."""
        title = status["title"]
        try:
            pushed = publish.publish(self, src, conf, status, run_tests)
        except publish.Redo as e:
            with (d / "guidance.md").open("a") as f:
                f.write("The maintainer approved this fix, but it must be redone.\n")
            _write(d / "status.json", status | {"stage": "awaiting-fix"})
            self.tell(notify, d, f"🔁 Redoing the fix · {self.name}\n{title}\n\n{e}")
            return
        except publish.Failed as e:
            _write(d / "status.json", status | {"stage": "awaiting-approval"})
            self.tell(notify, d, f"❌ Not published · {self.name}\n{title}\n\n{e}")
            return
        status |= {"stage": "pushed", "pushed": pushed, "pushed_at": _now()}
        _write(d / "status.json", status)
        tree.git(self.path, "branch", "-D", status["branch"], check=False)
        if not self.live:
            self.tell(
                notify, d, f"✅ Pushed, not deployed · {self.name}\n{title}", quiet=True
            )
            return
        if problem := publish.go_live(self):
            text = f"❌ Pushed, but not live · {self.name}\n{title}\n\n{problem}"
            self.tell(notify, d, text)
            return
        _write(d / "status.json", status | {"stage": "live"})
        self.tell(notify, d, f"🚀 Live · {self.name}\n{title}", quiet=True)

    def tell(self, notify, d: Path, text: str, *, quiet: bool = False) -> None:
        link = self.link(d)
        where = "" if link else f"\n\nDetails: {d}"
        notify(alerts.Alert(text + where, link=link, quiet=quiet))

    def fetch(self, src: Path, command: str) -> None:
        cursor_file = self.dir / "cursor"
        cursor = cursor_file.read_text() if cursor_file.exists() else ""
        done = subprocess.run(
            shlex.split(command),
            cwd=src,
            env=os.environ | {"AFTER": cursor},
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
        if done.returncode != 0:
            self.error(f"fetch failed: {done.stderr.strip()[-500:]}")
            return
        for line in done.stdout.splitlines():
            raw = self.parse_line(line)
            if raw is None:
                continue
            report = clean.report(raw)
            d = self.dir / safe_name(raw["id"])
            if not d.exists():
                d.mkdir()
                _write(d / "report.json", report)
            cursor_file.write_text(raw["cursor"])

    def apply_answer(self, d: Path, status: dict) -> None:
        """The maintainer's answer.md, if any: its first line names the decision, the
        rest is what they expect, kept in guidance.md as the fix agent's spec."""
        path = d / "answer.md"
        if not path.exists():
            return
        first, _, text = path.read_text().partition("\n")
        decision, _, commit = first.removeprefix("decision:").strip().partition(" ")
        approving = status["stage"] == "awaiting-approval" and decision == "approve"
        if approving and commit == status["commit"]:
            route, stage = "fix", "approved"
        elif first.startswith("decision:") and decision in DECISIONS:
            route, stage = DECISIONS[decision]
        else:
            problem = (
                "answer.md needs a first line 'decision: fix' or 'decision: close'"
            )
            if approving:
                problem = "answer.md approves another version of the fix"
            if status.get("answer_problem") != problem:
                self.error(f"{d.name}: {problem}")
                _write(d / "status.json", status | {"answer_problem": problem})
            return
        status = {k: v for k, v in status.items() if k != "answer_problem"}
        status |= {"route": route, "stage": stage, "decision": decision}
        if text.strip():
            with (d / "guidance.md").open("a") as f:
                f.write(text.strip() + "\n\n")
        if stage == "closed" and status.get("branch"):
            tree.git(self.path, "branch", "-D", status["branch"], check=False)
        _write(d / "status.json", status | {"answered_at": _now()})
        path.unlink()

    def parse_line(self, line: str) -> dict | None:
        try:
            raw = json.loads(line)
        except json.JSONDecodeError:
            self.error(f"fetch line is not JSON: {line[:200]!r}")
            return None
        required = ("id", "cursor", "created_at", "message")
        if not isinstance(raw, dict) or not all(
            isinstance(raw.get(k), str) and raw[k] for k in required
        ):
            self.error(f"fetch line is missing {required}: {line[:200]!r}")
            return None
        return raw

    def triage(self, d: Path, src: Path, conf: dict, status: dict, agent, notify):
        report = _read(d / "report.json")
        others = [p for p in self.items() if p != d]
        recent = [
            (p.name, s["summary"])
            for p in reversed(others)
            if (s := _read(p / "status.json")) and s.get("summary")
        ][:RECENT]
        prompt = triage.prompt(specs=conf.get("specs", []), recent=recent)
        with tempfile.TemporaryDirectory() as inputs:
            _write(Path(inputs) / "report.json", report)
            os.chmod(inputs, 0o755)
            run = agent(
                prompt,
                src=src,
                inputs=Path(inputs),
                step="triage",
                model=conf.get("model", "sonnet"),
            )
        self.log(d, run.usage)
        attempts = status.get("attempts", 0) + 1
        if not run.ok and attempts < ATTEMPTS:
            _write(d / "status.json", {"stage": "triage-failed", "attempts": attempts})
            return
        if run.ok:
            (d / "triage.md").write_text(clean.visible(run.text))
            t = triage.parse(run.text, src=src, known_ids={p.name for p in others})
        else:
            t = triage.Triage(problems=[f"triage failed {ATTEMPTS} times: {run.error}"])
        route = triage.route(t, report["flags"])
        status = {
            "stage": STAGES[route],
            "route": route,
            "class": t.cls,
            "confidence": t.confidence,
            "summary": t.summary,
            "suspects": t.suspects,
            "duplicate_of": t.duplicate_of,
            "flags": report["flags"],
            "problems": t.problems,
            "attempts": attempts,
            "created_at": report["created_at"],
            "triaged_at": _now(),
        }
        _write(d / "status.json", status)
        if route == "question":
            (d / "question.md").write_text(question(self.name, d, report, t))
        text = alert(self.name, report, status, t.body)
        self.tell(notify, d, text, quiet=route != "question")


ALERT_REPORT_MAX = 1500  # characters of the report quoted in an alert
ALERT_QUESTION_MAX = 800
TITLES = {
    "fix": "🔧 Fixing a reported bug",
    "question": "❓ Report needs your answer",
    "filed": "🗂 Report filed, nothing to do",
}
_QUESTION = re.compile(
    r"^## Question[ \t]*\n(.*?)(?=^## |\Z)", re.MULTILINE | re.DOTALL
)


def _short(message: str) -> str:
    return message if len(message) <= 300 else message[:300] + "…"


def alert(project: str, report: dict, status: dict, body: str) -> str:
    """The alert after triage, in plain text: a title line, the verdict, what triage
    asks and the report (up to ALERT_REPORT_MAX)."""
    route, problems = status["route"], status["problems"]
    lines = [f"{TITLES[route]} · {project}"]
    if status["summary"]:
        lines.append(status["summary"])
    if problems:
        lines += ["", *(f"• {p}" for p in problems)]
    else:
        verdict = f"Triage: {status['class']}, {status['confidence']} confidence"
        if status["duplicate_of"]:
            verdict += f" (of {status['duplicate_of']})"
        lines.append(verdict)
    if status["flags"]:
        lines.append(f"⚠️ It addresses an AI ({', '.join(status['flags'])})")
    if route == "question" and (m := _QUESTION.search(body)):
        lines += ["", clean.text(m[1], ALERT_QUESTION_MAX)]
    message = report["message"]
    if len(message) > ALERT_REPORT_MAX:
        message = message[:ALERT_REPORT_MAX] + "… (cut)"
    where = f"{report['page'] or 'no page'}, {_when(report['created_at'])}"
    return "\n".join([*lines, "", f"What the user wrote ({where}):", message])


def _when(created_at: str) -> str:
    try:
        when = datetime.fromisoformat(created_at)  # Python 3.11+ reads the Z
    except ValueError:
        return created_at
    return when.strftime("%-d %b %Y, %H:%M UTC")


def question(project: str, d: Path, report: dict, t: triage.Triage) -> str:
    quoted = "\n".join(f"> {line}" for line in report["message"].splitlines())
    why = []
    if t.problems:
        why.append("The triage answer failed the checks:")
        why += [f"- {p}" for p in t.problems]
    else:
        why.append(f"Triage: {t.cls}, confidence {t.confidence}.")
    if report["flags"]:
        why.append(f"⚠ The report addresses an AI: {', '.join(report['flags'])}.")
    return (
        f"# {t.summary or 'Report ' + d.name}\n\n"
        f"{project} · report {d.name} · {report['created_at']} · page "
        f"{report['page'] or '-'}\n\n## Report\n\n{quoted}\n\n"
        f"## Why it needs you\n\n" + "\n".join(why) + "\n\n"
        f"## Triage\n\n{t.body or '(no answer)'}\n\n---\n"
        f"Answer on the report's page, or with: sak issues answer {project} {d.name} "
        'fix|close "<what you expect / why>" (it writes answer.md here).\n'
    )


def write_index() -> None:
    rows = []
    for project_dir in sorted(p for p in home().iterdir() if p.is_dir()):
        for d in project_dir.iterdir():
            s = _read(d / "status.json") if d.is_dir() else None
            if s and "route" in s:
                rows.append((s["created_at"], project_dir.name, d, s))
    rows.sort(key=lambda r: r[0], reverse=True)
    lines = [
        "# Issue inbox",
        "",
        f"Updated {_now()}. Newest first; each report's folder has the details.",
        "",
        "| Date | Project | Report | Route | Stage | Class | Summary |",
        "|---|---|---|---|---|---|---|",
    ]
    for created, project, d, s in rows[:200]:
        summary = (s["summary"] or s["problems"][0]).replace("|", "/")
        flag = " ⚠" if s["flags"] else ""
        lines.append(
            f"| {created} | {project} | [{d.name}]({d}) | {s['route']}{flag} "
            f"| {s['stage']} | {s['class'] or '?'} | {summary} |"
        )
    (home() / "INDEX.md").write_text("\n".join(lines) + "\n")


def answer(project: str, report_id: str, decision: str, text: str) -> int:
    """Write answer.md for a report waiting for the maintainer."""
    d = home() / project / report_id
    if safe_name(project) != project or safe_name(report_id) != report_id:
        d = None
    status = _read(d / "status.json") if d else None
    if status is None:
        print(f"no report {report_id} in {project}", file=sys.stderr)
        return 1
    approving = status["stage"] == "awaiting-approval" and decision.startswith(
        "approve "
    )
    if decision not in DECISIONS and not approving:
        print(f"decision must be one of {', '.join(DECISIONS)}", file=sys.stderr)
        return 1
    if status["stage"] not in WAITING:
        print(
            f"{report_id} is not waiting for an answer ({status['stage']})",
            file=sys.stderr,
        )
        return 1
    (d / "answer.md").write_text(f"decision: {decision}\n\n{text}\n")
    print(f"recorded; the next tick applies it ({d / 'answer.md'})")
    return 0


def main(argv: list[str]) -> int:
    if argv[:1] == ["answer"] and len(argv) == 5:
        return answer(*argv[1:])
    if argv == ["watch"]:
        tick()
        return 0
    if argv == ["serve"]:
        web.serve(load_config()["web"], home(), answer)
        return 0
    if argv == ["list"]:
        index = home() / "INDEX.md"
        print(index.read_text() if index.exists() else "no reports yet")
        return 0
    print(USAGE)
    return 2
