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
from datetime import UTC, datetime
from pathlib import Path

from sak.issues import clean, sandbox, triage

ATTEMPTS = 3  # triage runs before a report is handed to the maintainer
RECENT = 30  # earlier reports shown to triage, for duplicates
STAGES = {"fix": "awaiting-fix", "question": "awaiting-answer", "filed": "filed"}
# The maintainer's answer to a question: decision → (route, stage).
DECISIONS = {"fix": ("fix", "awaiting-fix"), "close": ("filed", "closed")}
USAGE = """usage: sak issues watch | list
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


def notify_command(command: str):
    """The alert sender: the configured command gets the alert on stdin."""

    def send(text: str) -> None:
        if not command:
            print(text)
            return
        done = subprocess.run(
            command,
            shell=True,
            input=text,
            text=True,
            capture_output=True,
            timeout=120,
            check=False,
        )
        if done.returncode != 0:
            print(f"notify failed: {done.stderr.strip()[-300:]}", file=sys.stderr)

    return send


def tick(*, agent=sandbox.run_agent, notify=None, ensure=sandbox.ensure) -> int:
    """One pass over every project. Returns how many reports were triaged."""
    with locked() as got:
        if not got:
            return 0
        config = load_config()
        notify = notify or notify_command(config.get("notify", ""))
        token = config.get("claude_token_file", "~/.config/devtools/claude-token")
        ready = []

        def sandbox_ready():
            if not ready:
                ensure(token_file=Path(token).expanduser())
                ready.append(True)

        count = 0
        for entry in config.get("projects", []):
            project = Project(entry)
            count += project.tick(agent, notify, sandbox_ready)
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
        self.dir = home() / self.name
        self.dir.mkdir(parents=True, exist_ok=True)

    def error(self, text: str) -> None:
        with (self.dir / "errors.log").open("a") as f:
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

    def tick(self, agent, notify, sandbox_ready) -> int:
        src = self.source()
        conf = tomllib.loads((src / ".devtools-issues.toml").read_text())
        self.fetch(src, conf["fetch"])
        count = 0
        for d in self.items():
            status = _read(d / "status.json")
            if status and status["stage"] == "awaiting-answer":
                self.apply_answer(d, status)
            elif status is None or status["stage"] == "triage-failed":
                sandbox_ready()
                self.triage(d, src, conf, status or {}, agent, notify)
                count += 1
        return count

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
        rest is what they expect (the fix stage's spec)."""
        path = d / "answer.md"
        if not path.exists():
            return
        first = path.read_text().partition("\n")[0]
        decision = first.removeprefix("decision:").strip()
        if not first.startswith("decision:") or decision not in DECISIONS:
            problem = (
                "answer.md needs a first line 'decision: fix' or 'decision: close'"
            )
            if status.get("answer_problem") != problem:
                self.error(f"{d.name}: {problem}")
                _write(d / "status.json", status | {"answer_problem": problem})
            return
        route, stage = DECISIONS[decision]
        status = {k: v for k, v in status.items() if k != "answer_problem"}
        status |= {"route": route, "stage": stage, "decision": decision}
        _write(d / "status.json", status | {"answered_at": _now()})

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
        with (d / "log.jsonl").open("a") as f:
            f.write(json.dumps(run.usage | {"project": self.name, "report": d.name}))
            f.write("\n")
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
        notify(alert(self.name, d, report, status, t.body))


ALERT_REPORT_MAX = 1500  # characters of the report quoted in an alert
ALERT_QUESTION_MAX = 800
ROUTE_TEXT = {
    "fix": "goes to the fix stage",
    "question": "*needs your answer*",
    "filed": "filed, nothing to do",
}
_QUESTION = re.compile(
    r"^## Question[ \t]*\n(.*?)(?=^## |\Z)", re.MULTILINE | re.DOTALL
)


def alert(project: str, d: Path, report: dict, status: dict, body: str) -> str:
    """The WhatsApp alert, in WhatsApp's markup: verdict, summary, the whole report
    (up to ALERT_REPORT_MAX), triage's question and how to answer it."""
    route, problems = status["route"], status["problems"]
    if status["class"]:
        verdict = f"*{status['class']}* ({status['confidence']} confidence)"
    elif problems and problems[0].startswith("triage failed"):
        verdict = "*triage failed*"
    else:
        verdict = "*triage answer failed the checks*"
    verdict += f" → {ROUTE_TEXT[route]}"
    if route == "filed":
        why = status["class"]
        if why == "duplicate":
            why = f"duplicate of {status['duplicate_of']}"
        verdict += f" ({why})"
    parts = [f"🐞 *Issue report · {project}*\n{verdict}"]
    if status["flags"]:
        parts[0] += (
            "\n⚠️ *Suspicious:* it addresses an AI (" + ", ".join(status["flags"]) + ")"
        )
    if status["summary"]:
        parts.append(f"*Summary*\n{status['summary']}")
    message = report["message"]
    cut = len(message) > ALERT_REPORT_MAX
    quoted = "\n".join(
        f"> {line}" if line else ">" for line in message[:ALERT_REPORT_MAX].splitlines()
    )
    if cut:
        quoted += "\n_(cut: full text in report.json)_"
    where = f"{report['page'] or 'no page'} · {_when(report['created_at'])}"
    parts.append(f"*What the user wrote* ({where})\n{quoted}")
    if route == "question":
        if problems:
            parts.append("*Problems*\n" + "\n".join(f"• {p}" for p in problems))
        elif m := _QUESTION.search(body):
            asks = _no_lists(clean.text(m[1], ALERT_QUESTION_MAX))
            parts.append(f"*Triage asks*\n{asks}")
        parts.append(
            f'*Answer*\n```sak issues answer {project} {d.name} fix "<what you '
            f'expect>"```\nor *close* instead of *fix*. Details: {d}'
        )
    else:
        parts.append(f"Details: {d}")
    return "\n\n".join(parts)


def _no_lists(text: str) -> str:
    """WhatsApp Web's composer continues a "1. " or "- " list on every following line
    the send tool types, doubling markers ("2. 2. "); "N)" and "•" start no list."""
    text = re.sub(r"^(\d+)\. ", r"\1) ", text, flags=re.MULTILINE)
    return re.sub(r"^[-*] ", "• ", text, flags=re.MULTILINE)


def _when(created_at: str) -> str:
    """15 Dec 2026, 01:54 UTC: WhatsApp turns 2026-12-15 01:54 into a phone link."""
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
        "Write your answer in answer.md next to this file: what the expected "
        "behaviour is (then it's a bug to fix), that it's not a bug, or, for a "
        "feature, whether to build it.\n"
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
    if decision not in DECISIONS:
        print(f"decision must be one of {', '.join(DECISIONS)}", file=sys.stderr)
        return 1
    if status["stage"] != "awaiting-answer":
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
    if argv == ["list"]:
        index = home() / "INDEX.md"
        print(index.read_text() if index.exists() else "no reports yet")
        return 0
    print(USAGE)
    return 2
