import subprocess

import pytest

from sak import commitmsg


@pytest.mark.parametrize(
    "msg",
    [
        "feat: add PREV button",
        "fix(calendar): stop ghosting after sync",
        "feat(web)!: drop the old pairing page",
        "chore: update session notes\n\nbody text\n\nCo-Authored-By: X <x@example.com>",
        "refactor(db,web): share the RPC helper",
        "revert: feat: add PREV button",
        "# a comment git strips\nfix: real header",
        "Merge branch 'main' into feature",
        'Revert "feat: add PREV button"',
        "fixup! feat: add PREV button",
        "squash! fix: x",
        "\n\nfix: leading blank lines",
        "amend! fix: x",
    ],
)
def test_valid_messages(msg):
    assert commitmsg.check(msg) is None


@pytest.mark.parametrize(
    "msg, reason",
    [
        ("", "empty"),
        ("# only a comment\n", "empty"),
        ("Add PREV button", "type"),
        ("feature: add PREV button", "type"),
        ("feat add PREV button", "type"),
        ("feat:", "subject"),
        ("feat:   ", "subject"),
        ("feat:no space", "space"),
        ("feat():  x", "scope"),
        ("feat: " + "x" * 100, "100"),
        ("feat: x\nsecond line not blank", "blank"),
    ],
)
def test_invalid_messages(msg, reason):
    err = commitmsg.check(msg)
    assert err is not None
    assert reason in err


def test_main_file_ok(tmp_path, capsys):
    f = tmp_path / "MSG"
    f.write_text("fix: x\n")
    assert commitmsg.main([str(f)]) == 0


def test_main_file_bad(tmp_path, capsys):
    f = tmp_path / "MSG"
    f.write_text("bad message\n")
    assert commitmsg.main([str(f)]) == 1
    err = capsys.readouterr().err
    assert "bad message" in err
    assert "feat" in err  # shows the allowed types


def _git(repo, *args):
    return subprocess.run(
        ["git", "-C", str(repo), *args], check=True, capture_output=True, text=True
    ).stdout.strip()


@pytest.fixture
def repo(tmp_path):
    _git(tmp_path, "init", "-q", "-b", "main")
    _git(tmp_path, "config", "user.email", "t@example.com")
    _git(tmp_path, "config", "user.name", "t")
    _git(tmp_path, "config", "core.hooksPath", "/dev/null")
    return tmp_path


def _commit(repo, msg):
    _git(repo, "commit", "-q", "--allow-empty", "-m", msg)
    return _git(repo, "rev-parse", "HEAD")


def test_range_all_valid(repo, monkeypatch, capsys):
    base = _commit(repo, "chore: init")
    _commit(repo, "feat: one")
    head = _commit(repo, "fix(x): two")
    monkeypatch.chdir(repo)
    assert commitmsg.main(["--range", f"{base}..{head}"]) == 0


def test_range_reports_each_bad_commit(repo, monkeypatch, capsys):
    base = _commit(repo, "chore: init")
    _commit(repo, "bad one")
    _commit(repo, "feat: fine")
    head = _commit(repo, "bad two")
    monkeypatch.chdir(repo)
    assert commitmsg.main(["--range", f"{base}..{head}"]) == 1
    err = capsys.readouterr().err
    assert "bad one" in err and "bad two" in err and "feat: fine" not in err


def test_range_single_commit_when_no_base(repo, monkeypatch):
    head = _commit(repo, "bad root")
    monkeypatch.chdir(repo)
    # a new branch push has before=000..0: check just the head commit
    assert commitmsg.main(["--range", f"{'0' * 40}..{head}"]) == 1


def test_range_unknown_base_checks_head_only(repo, monkeypatch):
    # after a force-push the old tip may not exist in CI's clone
    _commit(repo, "bad older")
    head = _commit(repo, "feat: new tip")
    monkeypatch.chdir(repo)
    assert commitmsg.main(["--range", f"{'a' * 40}..{head}"]) == 0


def test_range_empty_base_checks_head_only(repo, monkeypatch):
    _commit(repo, "bad older")
    head = _commit(repo, "feat: tip")
    monkeypatch.chdir(repo)
    assert commitmsg.main(["--range", f"..{head}"]) == 0
