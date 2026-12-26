"""The fix stage from a confirmed report to an approved, published fix, on real git
repositories. The agents are functions that edit files; the tests run without Docker."""

import json
import os
import subprocess

import pytest

from sak.issues import fixing, publish, sandbox, tree, watch, web

ID = ("-c", "user.name=t", "-c", "user.email=t@t", "-c", "core.hooksPath=/dev/null")
TRIAGE = (
    json.dumps(
        {
            "class": "bug",
            "confidence": "high",
            "duplicate_of": None,
            "suspects": ["app.py:1"],
            "summary": "Adding is wrong",
        }
    )
    + "\n---\n## Why\nminus"
)
REVIEW_OK = json.dumps(
    {"more_permissive": False, "allows": "none", "concerns": [], "verdict": "ok"}
)
TEST = "from app import add\n\nassert add(1, 2) == 3\n"


def answer(title="fix(app): adding adds", resolved=True, body="## Cause\nminus"):
    header = {"title": title, "resolved": resolved, "newly_allowed": "nothing"}
    return json.dumps(header) + f"\n---\n{body}"


def git(path, *args):
    done = subprocess.run(
        ["git", "-C", str(path), *args], check=True, capture_output=True, text=True
    )
    return done.stdout.strip()


def run_tests(command, *, src, image):
    done = subprocess.run(
        command, shell=True, cwd=src, capture_output=True, text=True, check=False
    )
    return done.returncode == 0, done.stdout + done.stderr


def solve(work):
    (work / "app.py").write_text("def add(a, b):\n    return a + b\n")
    (work / "tests/test_add.py").write_text(TEST)
    return answer()


@pytest.fixture
def env(tmp_path, monkeypatch):
    for name in ("GIT_AUTHOR", "GIT_COMMITTER"):
        monkeypatch.setenv(f"{name}_NAME", "t")
        monkeypatch.setenv(f"{name}_EMAIL", "t@t")
    monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
    monkeypatch.setenv("GIT_CONFIG_KEY_0", "core.hooksPath")
    hooks = tmp_path / "hooks"
    hooks.mkdir()
    monkeypatch.setenv("GIT_CONFIG_VALUE_0", str(hooks))

    class Env:
        pass

    e = Env()
    e.hooks, e.origin = hooks, tmp_path / "origin.git"
    seed = tmp_path / "seed"
    (seed / "tests").mkdir(parents=True)
    git(seed, "init", "-q", "-b", "main")
    (seed / "app.py").write_text("def add(a, b):\n    return a - b\n")
    (seed / "tests/test_old.py").write_text("import app\n")
    (seed / ".devtools-issues.toml").write_text(
        'fetch = "cat reports.jsonl"\n[fix]\ntests = ["tests/"]\n'
        'test = "for t in tests/*.py; do PYTHONPATH=. python3 -B $t || exit 1; done"\n'
    )
    raw = {"id": "r1", "cursor": "1", "created_at": "2026-12-25T10:00:00Z"}
    raw["message"] = "1 + 2 gives -1 <b>"
    (seed / "reports.jsonl").write_text(json.dumps(raw) + "\n")
    git(seed, "add", "-A")
    git(seed, *ID, "commit", "-qm", "init")
    subprocess.run(["git", "clone", "-q", "--bare", seed, e.origin], check=True)
    e.clone = tmp_path / "myapp"
    subprocess.run(["git", "clone", "-q", e.origin, e.clone], check=True)
    e.home, e.config = tmp_path / "inbox", tmp_path / "issues.toml"
    monkeypatch.setenv("SAK_ISSUES_HOME", str(e.home))
    monkeypatch.setenv("SAK_ISSUES_CONFIG", str(e.config))
    e.config.write_text(
        '[web]\nurl = "http://h:1"\n'
        f'[[projects]]\npath = "{e.clone}"\nlive = "git pull -q --ff-only"\n'
    )
    e.d = e.home / "myapp" / "r1"
    e.alerts, e.prompts, e.fixes, e.review = [], [], [solve], REVIEW_OK
    e.runs = 0

    def agent(prompt, *, src, inputs, step, model, **more):
        e.prompts.append((step, prompt, sorted(p.name for p in inputs.iterdir())))
        usage = {"step": step}
        if step == "triage":
            return sandbox.Run(True, TRIAGE, usage=usage)
        text = e.review if step == "review" else e.fixes.pop(0)
        if callable(text):
            assert more["write"]
            text = text(src)
        if text is None:
            return sandbox.Run(False, error="boom", usage=usage)
        return sandbox.Run(True, text, usage=usage)

    def tick():
        return watch.tick(
            agent=agent,
            notify=e.alerts.append,
            ensure=lambda **k: None,
            run_tests=run_tests,
        )

    e.tick = tick
    e.status = lambda: json.loads((e.d / "status.json").read_text())
    return e


def ready(env):
    env.tick()  # triage
    env.tick()  # fix
    return env.status()


def approve(env):
    commit = env.status()["commit"]
    assert watch.main(["answer", "myapp", "r1", f"approve {commit}", ""]) == 0


def push_to_origin(env, name, text):
    other = env.home.parent / "other"
    subprocess.run(["git", "clone", "-q", env.origin, other], check=True)
    (other / name).write_text(text)
    git(other, "add", "-A")
    git(other, "commit", "-qm", "other work")
    git(other, "push", "-q", "origin", "main")


def test_a_confirmed_bug_gets_a_proven_fix_waiting_for_approval(env):
    status = ready(env)
    assert status["stage"] == "awaiting-approval"
    assert status["evidence"] == fixing.REPRODUCED
    assert status["files"] == ["app.py", "tests/test_add.py"]
    assert status["warnings"] == []
    assert "+    return a + b" in (env.d / "fix.diff").read_text()
    assert "AssertionError" in (env.d / "tests-before.txt").read_text()
    # committed on a branch of the clone; nothing pushed, nothing checked out
    assert git(env.clone, "rev-parse", "fix/issue-r1") == status["commit"]
    assert "a - b" in (env.clone / "app.py").read_text()
    assert git(env.origin, "rev-list", "--count", "main") == "1"
    alert = env.alerts[-1]
    assert alert.startswith("✅ Fix ready · myapp\nfix(app): adding adds")
    assert alert.link.startswith("http://h:1/r/myapp/r1/")
    # the reviewer sees the diff, never the report
    assert env.prompts[-1][0] == "review" and env.prompts[-1][2] == ["fix.diff"]
    env.tick()
    assert len(env.prompts) == 3


def test_approving_pushes_the_fix_and_puts_it_live(env):
    commit = ready(env)["commit"]
    approve(env)
    env.tick()
    status = env.status()
    assert (status["stage"], status["pushed"]) == ("live", commit)
    assert git(env.origin, "rev-parse", "main") == commit
    assert "a + b" in (env.clone / "app.py").read_text()
    assert "fix/issue-r1" not in git(env.clone, "branch")
    assert env.alerts[-1].startswith("🚀 Live") and env.alerts[-1].quiet


def test_without_a_live_command_it_is_only_pushed(env):
    env.config.write_text(env.config.read_text().replace("git pull -q --ff-only", ""))
    ready(env)
    approve(env)
    env.tick()
    assert env.status()["stage"] == "pushed"
    assert "not deployed" in env.alerts[-1]


def test_a_failing_deploy_is_told(env):
    env.config.write_text(
        env.config.read_text().replace("git pull -q --ff-only", "echo no; false")
    )
    ready(env)
    approve(env)
    env.tick()
    assert env.status()["stage"] == "pushed"
    assert (
        env.alerts[-1].startswith("❌ Pushed, but not live") and "no" in env.alerts[-1]
    )


def test_a_deploy_that_hangs_or_says_nothing(env):
    project = watch.Project({"path": str(env.clone), "live": "false"})
    assert publish.go_live(project) == "exit 1"

    def hang(cmd, **kwargs):
        raise subprocess.TimeoutExpired(cmd, 1)

    assert "timed out" in publish.go_live(project, run=hang)


def test_a_fix_approved_after_other_work_is_tested_on_top_of_it(env):
    ready(env)
    push_to_origin(env, "new.py", "x = 1\n")
    approve(env)
    env.tick()
    assert env.status()["stage"] == "live"
    assert git(env.origin, "rev-list", "--count", "main") == "3"


@pytest.mark.parametrize(
    ("name", "text", "why"),
    [
        ("app.py", "def add(a, b):\n    return -b\n", "changed since"),
        ("tests/test_new.py", "from app import add\nassert add(2, 1) == 1\n", "fail"),
    ],
)
def test_a_fix_that_no_longer_fits_is_redone(env, name, text, why):
    ready(env)
    push_to_origin(env, name, text)
    approve(env)
    env.tick()
    assert env.status()["stage"] == "awaiting-fix"
    assert env.alerts[-1].startswith("🔁") and why in env.alerts[-1]
    assert git(env.origin, "rev-list", "--count", "main") == "2"


def test_a_refused_push_leaves_the_fix_waiting(env):
    ready(env)
    hook = env.origin / "hooks/pre-receive"
    hook.parent.mkdir(exist_ok=True)
    hook.write_text("#!/bin/sh\necho protected >&2\nexit 1\n")
    hook.chmod(0o755)
    git(env.origin, "config", "core.hooksPath", str(hook.parent))
    os.environ["GIT_CONFIG_COUNT"] = "0"
    approve(env)
    env.tick()
    assert env.status()["stage"] == "awaiting-approval"
    assert "push was refused" in env.alerts[-1]


def test_approving_another_version_does_nothing(env):
    ready(env)
    (env.d / "answer.md").write_text("decision: approve 123\n")
    env.tick()
    assert env.status()["stage"] == "awaiting-approval"
    assert "another version" in (env.home / "myapp/errors.log").read_text()


def test_the_maintainer_can_ask_for_another_try(env):
    env.fixes.append(solve)
    ready(env)
    watch.main(["answer", "myapp", "r1", "fix", "Handle strings too"])
    env.tick()
    assert env.status()["stage"] == "awaiting-approval"
    assert not (env.d / "answer.md").exists()
    step, _, inputs = env.prompts[-2]
    assert step == "fix" and "guidance.md" in inputs
    assert (env.d / "guidance.md").read_text() == "Handle strings too\n\n"


def test_closing_drops_the_branch(env):
    ready(env)
    watch.main(["answer", "myapp", "r1", "close", ""])
    env.tick()
    assert env.status()["stage"] == "closed"
    assert "fix/issue-r1" not in git(env.clone, "branch")


def test_a_fix_the_agent_cant_settle_becomes_a_question(env):
    env.fixes = [lambda work: answer(resolved=False, body="Which one?")]
    status = ready(env)
    assert (status["stage"], status["asked"]) == ("awaiting-answer", "fix")
    assert (env.d / "question.md").read_text() == "Which one?\n"
    assert "Which one?" in env.alerts[-1]


def test_an_agent_that_cant_run_is_tried_again_then_handed_over(env):
    env.fixes = [None, None, None]
    assert ready(env)["fix_attempts"] == 1
    env.tick()
    env.tick()
    status = env.status()
    assert status["stage"] == "awaiting-answer" and "fix_attempts" not in status
    assert "failed 3 times: boom" in (env.d / "question.md").read_text()


def untested(work):
    solve(work)
    (work / "tests/test_add.py").unlink()
    return answer()


def test_a_fix_without_a_test_says_so(env):
    env.fixes = [untested]
    assert ready(env)["evidence"] == fixing.NOT_REPRODUCED


def test_a_test_that_passes_without_the_fix_proves_nothing(env):
    def fix(work):
        solve(work)
        (work / "tests/test_add.py").write_text("import app\n")
        return answer()

    env.fixes = [fix]
    assert ready(env)["evidence"] == fixing.NOT_REPRODUCED


def nothing(work):
    return answer()


def breaks(work):
    (work / "app.py").write_text("def add(a, b): return 0\n")
    (work / "tests/test_add.py").write_text(TEST)
    return answer()


def link(work):
    solve(work)
    if not (work / "passwd").is_symlink():
        (work / "passwd").symlink_to("/etc/passwd")
    return answer()


def huge(work):
    solve(work)
    for n in range(3):
        (work / f"big{n}.txt").write_text("line of text\n" * 7000)
    return answer()


@pytest.mark.parametrize(
    ("bad", "why"),
    [
        (nothing, "nothing was changed"),
        (breaks, "fails:"),
        (link, "a new or changed link"),
        (huge, "too large"),
        (lambda work: answer(title="whatever"), "title must match"),
        (lambda work: "done!", "layout"),
    ],
)
def test_a_refused_try_is_sent_back_once_then_becomes_a_question(env, bad, why):
    env.fixes = [bad, bad]
    status = ready(env)
    assert status["stage"] == "awaiting-answer"
    assert why in (env.d / "question.md").read_text()
    assert why in env.prompts[-1][1]  # the second try was told
    assert "fix/issue-r1" not in git(env.clone, "branch")


def test_a_quick_command_runs_just_the_new_tests_without_the_fix(env):
    """The whole suite runs once, with the fix; the agent is told to use the quick one."""
    other = env.home.parent / "other"
    subprocess.run(["git", "clone", "-q", env.origin, other], check=True)
    conf = other / ".devtools-issues.toml"
    quick = (
        "for t in {files}; do echo quick $t; PYTHONPATH=. python3 -B $t || exit 1; done"
    )
    conf.write_text(conf.read_text() + f'quick = "{quick}"\n')
    git(other, "commit", "-qam", "quick")
    git(other, "push", "-q", "origin", "main")

    def fix(work):
        (work / "tests/test_old.py").unlink()  # a deleted test can't be run
        return solve(work)

    env.fixes = [fix]
    assert ready(env)["evidence"] == fixing.REPRODUCED
    before = (env.d / "tests-before.txt").read_text()
    assert "quick tests/test_add.py" in before and "test_old" not in before
    prompt = env.prompts[1][1]
    assert "for t in FILES" in prompt and "Don't run the whole suite" in prompt


def test_a_second_try_can_succeed(env):
    env.fixes = [breaks, solve]
    assert ready(env)["stage"] == "awaiting-approval"


def test_the_projects_hooks_have_a_say(env):
    hook = env.hooks / "pre-commit"
    hook.write_text("#!/bin/sh\necho lint says no\nexit 1\n")
    hook.chmod(0o755)
    env.fixes = [solve, solve]
    assert ready(env)["stage"] == "awaiting-answer"
    assert "lint says no" in (env.d / "question.md").read_text()


def test_doubts_of_the_reviewer_and_risky_lines_are_shown(env):
    def fix(work):
        solve(work)
        (work / "extra.py").write_text("import os\n\nX = os.environ['KEY']\n")
        (work / "Makefile").write_text("all:\n")
        return answer()

    env.fixes = [fix]
    env.review = json.dumps(
        {
            "more_permissive": True,
            "allows": "any key",
            "concerns": ["extra.py:3: unused"],
            "verdict": "doubt",
        }
    )
    warnings = ready(env)["warnings"]
    assert "Makefile: changes how the project is built, tested or run" in warnings
    assert "extra.py: not one of the files triage pointed at" in warnings
    assert any("reads the environment" in w for w in warnings)
    assert "Allows something new: any key" in warnings
    assert "extra.py:3: unused" in warnings
    assert "⚠️ Look closely" in env.alerts[-1]


def test_a_review_that_cant_be_used_is_a_warning(env):
    env.review = "looks fine"
    assert "failed the checks" in ready(env)["warnings"][0]


def test_a_review_that_didnt_run_is_a_warning(env):
    env.review = None
    assert "didn't run (boom)" in ready(env)["warnings"][0]


def test_a_doubt_without_a_reason_is_still_told():
    text = REVIEW_OK.replace('"ok"', '"doubt"')
    assert fixing.review_warnings(text) == [
        "The reviewer has doubts but gave no reason."
    ]


@pytest.mark.parametrize(
    "header",
    [
        [],
        {"title": 1, "resolved": True, "newly_allowed": ""},
        {"title": "t", "resolved": "yes", "newly_allowed": ""},
    ],
)
def test_a_malformed_fix_answer_is_refused(header):
    assert fixing.parse_fix(json.dumps(header) + "\n---\nx") == (None, "")


def test_without_suspects_no_file_is_unexpected():
    assert tree.risks("", ["app.py"], [], ["tests/"]) == []


def test_what_may_not_come_back_from_the_container(tmp_path):
    src, work = tmp_path / "src", tmp_path / "work"
    for folder in (src, work):
        folder.mkdir()
        (folder / "same").symlink_to("a")
    (work / ".git").mkdir()
    (work / "big").write_bytes(b"x" * (tree.FILE_MAX + 1))
    (work / "old").write_bytes(b"x" * (tree.FILE_MAX + 1))
    (src / "old").write_text("was here")
    os.mkfifo(work / "pipe")
    assert sorted(tree.problems(work, src)) == [
        ".git: a .git the agent made",
        f"big: a new file over {tree.FILE_MAX} bytes",
        "pipe: not a regular file",
    ]


def test_files_are_formatted_in_projects_that_use_devtools(env, monkeypatch, tmp_path):
    fake = tmp_path / "sak"
    fake.write_text('#!/bin/sh\necho "$@" > formatted\n')
    fake.chmod(0o755)
    monkeypatch.setattr(tree, "SAK", fake)
    with tree.checkout(env.clone, "HEAD") as t:
        (t / ".devtools").write_text("v1")
        tree.tidy(t)
        assert "formatted" in tree.changed(t)
        assert (t / "formatted").read_text() == "lint --staged --fix\n"


def test_a_deleted_test_is_deleted_in_the_run_without_the_fix(env):
    with tree.checkout(env.clone, "HEAD") as t:
        (t / "tests/test_old.py").unlink()
        git(t, "add", "-A")
        with tree.copy(t, keep=["tests/test_old.py"]) as folder:
            assert not (folder / "tests/test_old.py").exists()
            assert (folder / "app.py").exists()


# The page


@pytest.fixture
def site(env):
    import http.server
    import threading
    import urllib.error
    import urllib.parse
    import urllib.request

    server = http.server.ThreadingHTTPServer(
        ("127.0.0.1", 0), web.handler(env.home, watch.answer)
    )
    threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True).start()
    base = f"http://127.0.0.1:{server.server_address[1]}"

    def call(path=None, **form):
        path = path or web.link("", env.home, "myapp", "r1")
        data = urllib.parse.urlencode(form).encode() if form else None
        try:
            with urllib.request.urlopen(base + path, data=data) as r:
                return r.status, r.read().decode()
        except urllib.error.HTTPError as e:
            return e.code, e.read().decode()

    yield call
    server.shutdown()
    server.server_close()


def test_the_page_shows_the_fix_and_approve_puts_it_live(env, site):
    commit = ready(env)["commit"]
    status, page = site()
    assert status == 200
    assert "Approve and put live" in page and "fails without this fix" in page
    assert '<span class="add">+    return a + b</span>' in page
    assert site(decision=f"approve {commit}")[0] == 200  # back on the page
    assert "Got your answer" in site()[1]
    env.tick()
    assert env.status()["stage"] == "live"
    page = site()[1]
    assert "Live." in page and "<form" not in page
    assert site(decision="close")[0] == 409


def test_the_page_asks_the_question(env, site):
    env.fixes = [lambda work: answer(resolved=False, body="A <i>or</i> B?")]
    ready(env)
    page = site()[1]
    assert "A &lt;i&gt;or&lt;/i&gt; B?" in page and "Approve" not in page
    site(decision="fix", text="B")
    assert (env.d / "answer.md").read_text() == "decision: fix\n\nB\n"


def test_triages_question_and_warnings_are_shown(env, site):
    env.review = "bad"
    env.fixes = [untested]
    ready(env)
    page = site()[1]
    assert "Look closely" in page and "no test shows the problem" in page
    status = env.status() | {"stage": "awaiting-answer"}
    (env.d / "status.json").write_text(json.dumps(status))
    assert "minus" in site()[1]


def test_addresses_cant_be_guessed(env, site):
    env.tick()
    good = web.link("", env.home, "myapp", "r1")
    assert site(good)[0] == 200
    assert site(good.replace("r1", "r2"))[0] == 404
    assert site("/")[0] == 404
    assert site("/r/myapp/r1/" + "0" * 32, decision="close")[0] == 404
    assert site(web.link("", env.home, "myapp", "gone"))[0] == 404
    assert (env.home / ".web-key").stat().st_mode & 0o777 == 0o600


def test_the_key_is_made_before_the_inbox_exists(tmp_path):
    assert web.key(tmp_path / "new") == web.key(tmp_path / "new")
