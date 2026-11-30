"""Run the real shell hooks against throwaway repos."""

import os
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
def repo(tmp_path):
    env = {**os.environ, "HOME": str(tmp_path), "GIT_CONFIG_NOSYSTEM": "1"}
    env.pop("GIT_CONFIG_GLOBAL", None)

    def git(*args, check=True):
        return subprocess.run(
            ["git", *args],
            cwd=tmp_path / "r",
            env=env,
            capture_output=True,
            text=True,
            check=check,
        )

    (tmp_path / "r").mkdir()
    git("init", "-q")
    git("config", "user.email", "t@example.com")
    git("config", "user.name", "t")
    git("config", "core.hooksPath", str(ROOT / "hooks"))
    git.path = tmp_path / "r"
    return git


def test_rejects_bad_message(repo):
    r = repo("commit", "--allow-empty", "-m", "bad message", check=False)
    assert r.returncode != 0 and "known type" in r.stderr


def test_accepts_good_message(repo):
    repo("commit", "--allow-empty", "-m", "feat: good")


def test_chains_repo_local_hook(repo):
    local = repo.path / ".git" / "hooks" / "commit-msg"
    local.write_text("#!/bin/sh\necho local-ran >&2\nexit 3\n")
    local.chmod(0o755)
    r = repo("commit", "--allow-empty", "-m", "feat: good", check=False)
    assert r.returncode != 0 and "local-ran" in r.stderr


def test_pre_commit_skips_repos_not_opted_in(repo):
    (repo.path / "a.py").write_text("x=1\n")
    repo("add", "a.py")
    repo("commit", "-m", "feat: unformatted but not opted in")


def test_pre_commit_lints_opted_in_repo(repo, tmp_path):
    (repo.path / ".devtools").write_text("v1\n")
    (repo.path / "a.py").write_text("x=1\n")
    repo("add", ".")
    # point the tool cache somewhere empty: lint must refuse, naming the fix
    env_tools = tmp_path / "empty-tools"
    r = subprocess.run(
        ["git", "commit", "-m", "feat: x"],
        cwd=repo.path,
        capture_output=True,
        text=True,
        env={**os.environ, "HOME": str(tmp_path), "DEVTOOLS_TOOLS": str(env_tools)},
        check=False,
    )
    assert r.returncode != 0 and "sak doctor --install" in r.stderr


def test_pre_commit_chains_local_hook(repo):
    local = repo.path / ".git" / "hooks" / "pre-commit"
    local.write_text("#!/bin/sh\necho local-pre >&2\nexit 4\n")
    local.chmod(0o755)
    r = repo("commit", "--allow-empty", "-m", "feat: x", check=False)
    assert r.returncode != 0 and "local-pre" in r.stderr
