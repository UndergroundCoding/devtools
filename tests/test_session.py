import json
import os
import subprocess

import pytest

from sak import session


def _git(repo, *args):
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)


@pytest.fixture
def repo(tmp_path, monkeypatch):
    _git(tmp_path, "init", "-q")
    monkeypatch.chdir(tmp_path)
    return tmp_path


def _note(repo, name, text, mtime):
    p = repo / "notes" / name
    p.parent.mkdir(exist_ok=True)
    p.write_text(text)
    os.utime(p, (mtime, mtime))
    return p


def test_latest_note_goes_by_dated_name_not_mtime(repo):
    # a fresh clone gives every file a near-identical, arbitrary mtime
    _note(repo, "2026-07-22.md", "newest", 100)
    _note(repo, "2026-04-22.md", "older", 300)
    assert session.latest_note(repo, today="2026-11-30").name == "2026-07-22.md"


def test_latest_note_skips_today(repo):
    _note(repo, "2026-11-28.md", "older", 100)
    _note(repo, "2026-11-29.md", "yesterday", 200)
    _note(repo, "2026-11-30.md", "today, still being written", 300)
    assert session.latest_note(repo, today="2026-11-30").name == "2026-11-29.md"


def test_latest_note_none(repo):
    assert session.latest_note(repo, today="2026-11-30") is None


def test_note_hook_output(repo, capsys):
    _note(repo, "session-2026-04-22.md", "# Did things", 100)
    assert session.main(["note"]) == 0
    out = json.loads(capsys.readouterr().out)
    ctx = out["hookSpecificOutput"]
    assert ctx["hookEventName"] == "SessionStart"
    assert ctx["additionalContext"].startswith(
        "Last session note (session-2026-04-22.md):"
    )
    assert "# Did things" in ctx["additionalContext"]


def test_note_hook_silent_without_notes(repo, capsys):
    assert session.main(["note"]) == 0
    assert capsys.readouterr().out == ""


def test_dirty_warns_on_uncommitted_changes(repo, capsys):
    (repo / "a.txt").write_text("x")
    assert session.main(["dirty"]) == 0
    assert "uncommitted changes" in json.loads(capsys.readouterr().out)["systemMessage"]


def test_dirty_silent_when_clean(repo, capsys):
    assert session.main(["dirty"]) == 0
    assert capsys.readouterr().out == ""


def test_outside_a_repo_is_silent(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    assert session.main(["note"]) == 0
    assert session.main(["dirty"]) == 0
    assert capsys.readouterr().out == ""


def test_latest_note_skips_today_with_a_prefix(repo):
    _note(repo, "session-2026-11-29.md", "yesterday", 100)
    _note(repo, "session-2026-11-30.md", "today", 200)
    assert session.latest_note(repo, today="2026-11-30").name == "session-2026-11-29.md"


def test_latest_note_compares_dates_across_name_styles(repo):
    # bogo_deals has session-YYYY-MM-DD.md from April and YYYY-MM-DD.md after
    _note(repo, "session-2026-04-22.md", "old style", 300)
    _note(repo, "2026-05-26.md", "newest", 100)
    assert session.latest_note(repo, today="2026-11-30").name == "2026-05-26.md"


def test_latest_note_undated_names_come_first(repo):
    _note(repo, "ideas.md", "not a session note", 300)
    _note(repo, "2026-05-26.md", "dated", 100)
    assert session.latest_note(repo, today="2026-11-30").name == "2026-05-26.md"
