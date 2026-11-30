import subprocess

import pytest

from sak import setup


def _git(repo, *args):
    return subprocess.run(
        ["git", "-C", str(repo), *args], capture_output=True, text=True, check=False
    ).stdout.strip()


@pytest.fixture
def repo(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.delenv("GIT_CONFIG_GLOBAL", raising=False)
    r = tmp_path / "r"
    r.mkdir()
    _git(r, "init", "-q")
    monkeypatch.chdir(r)
    return r


def test_sets_repo_local_hooks(repo, capsys):
    assert setup.main([]) == 0
    assert _git(repo, "config", "--local", "core.hooksPath") == str(setup.HOOKS)
    assert "hooks" in capsys.readouterr().out


def test_leaves_global_hooks_alone(repo, capsys):
    _git(repo, "config", "--global", "core.hooksPath", str(setup.HOOKS))
    assert setup.main([]) == 0
    assert _git(repo, "config", "--local", "core.hooksPath") == ""
    assert "global" in capsys.readouterr().out
