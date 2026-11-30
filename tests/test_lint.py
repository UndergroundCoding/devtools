import subprocess

import pytest

from sak import lint, tools


def _git(repo, *args):
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)


@pytest.fixture
def repo(tmp_path, monkeypatch):
    _git(tmp_path, "init", "-q")
    monkeypatch.chdir(tmp_path)
    return tmp_path


@pytest.mark.parametrize(
    "name, first, group",
    [
        ("a.py", "", "python"),
        ("a.js", "", "biome"),
        ("a.ts", "", "biome"),
        ("a.tsx", "", "biome"),
        ("a.json", "", "biome"),
        ("a.css", "", "biome"),
        ("calendar.ino", "", "cpp"),
        ("a.cpp", "", "cpp"),
        ("a.h", "", "cpp"),
        ("a.sh", "", "shell"),
        ("hooks/pre-commit", "#!/usr/bin/env bash", "shell"),
        ("bin/x", "#!/bin/sh", "shell"),
        ("bin/sak", "#!/usr/bin/env python3", "python"),
        ("bin/n", "#!/usr/bin/env node", None),
        ("README.md", "", None),
        ("Makefile", "all:", None),
        ("package-lock.json", "", None),
        ("app/vendor.min.js", "", None),
        ("a.html", "", None),
    ],
)
def test_classify(repo, name, first, group):
    p = repo / name
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(first + "\n")
    assert lint.classify(name) == group


def test_classify_unreadable_extensionless_file(repo):
    (repo / "blob").write_bytes(b"\xff\xfe\x00")
    assert lint.classify("blob") is None


def test_classify_missing_file(repo):
    assert lint.classify("gone") is None


def test_all_files_respects_lint_attribute(repo):
    (repo / "a.py").write_text("x = 1\n")
    (repo / "EPD.cpp").write_text("int x;\n")
    (repo / ".gitattributes").write_text("EPD* -lint\n")
    _git(repo, "add", ".")
    assert lint.files(staged=False) == [".gitattributes", "a.py"]


def test_staged_files_only(repo):
    (repo / "a.py").write_text("x = 1\n")
    (repo / "b.py").write_text("x = 1\n")
    _git(repo, "add", "a.py")
    assert lint.files(staged=True) == ["a.py"]


def test_no_files(repo):
    assert lint.files(staged=True) == []


def test_commands_check_and_fix():
    r, b, c = tools.path("ruff"), tools.path("biome"), tools.path("clang-format")
    sc, sf = tools.path("shellcheck"), tools.path("shfmt")
    assert lint.commands("python", ["a.py"], fix=False) == [
        [str(r), "check", "a.py"],
        [str(r), "format", "--check", "a.py"],
    ]
    assert lint.commands("python", ["a.py"], fix=True) == [
        [str(r), "check", "--fix", "a.py"],
        [str(r), "format", "a.py"],
    ]
    assert lint.commands("biome", ["a.js"], fix=False) == [[str(b), "check", "a.js"]]
    assert lint.commands("biome", ["a.js"], fix=True) == [
        [str(b), "check", "--write", "a.js"]
    ]
    assert lint.commands("cpp", ["a.ino"], fix=False) == [
        [str(c), "--dry-run", "-Werror", "a.ino"]
    ]
    assert lint.commands("cpp", ["a.ino"], fix=True) == [[str(c), "-i", "a.ino"]]
    assert lint.commands("shell", ["a.sh"], fix=False) == [
        [str(sc), "a.sh"],
        [str(sf), "-d", "a.sh"],
    ]
    assert lint.commands("shell", ["a.sh"], fix=True) == [
        [str(sf), "-w", "a.sh"],
        [str(sc), "a.sh"],
    ]


class Runner:
    def __init__(self, fail=()):
        self.calls, self.fail = [], fail

    def __call__(self, cmd):
        self.calls.append(cmd)
        return 1 if any(f in cmd for f in self.fail) else 0


def _all_tools_present(monkeypatch):
    monkeypatch.setattr(tools, "missing", list)


def test_run_groups_files(repo, monkeypatch):
    _all_tools_present(monkeypatch)
    for n in ("a.py", "b.py", "c.js", "d.md"):
        (repo / n).write_text("\n")
    runner = Runner()
    assert lint.run(["a.py", "b.py", "c.js", "d.md"], fix=False, runner=runner) == 0
    flat = [x for c in runner.calls for x in c]
    assert flat.count("a.py") == 2 and "c.js" in flat and "d.md" not in flat


def test_run_reports_failure_and_hint(repo, monkeypatch, capsys):
    _all_tools_present(monkeypatch)
    (repo / "a.py").write_text("\n")
    (repo / "b.sh").write_text("\n")
    assert lint.run(["a.py", "b.sh"], fix=False, runner=Runner(fail=("a.py",))) == 1
    assert "make fmt" in capsys.readouterr().err


def test_run_nothing_to_do(repo, monkeypatch):
    monkeypatch.setattr(tools, "missing", lambda: pytest.fail("no tools needed"))
    assert lint.run(["README.md"], fix=False, runner=Runner()) == 0


def test_run_missing_tool(repo, monkeypatch, capsys):
    monkeypatch.setattr(tools, "missing", lambda: ["ruff"])
    (repo / "a.py").write_text("\n")
    assert lint.run(["a.py"], fix=False, runner=Runner()) == 1
    assert "sak doctor --install" in capsys.readouterr().err


def test_default_runner(monkeypatch):
    assert lint._run(["true"]) == 0
    assert lint._run(["false"]) == 1


def test_main(repo, monkeypatch):
    seen = []
    monkeypatch.setattr(lint, "files", lambda staged: ["s"] if staged else ["a"])
    monkeypatch.setattr(lint, "run", lambda fs, fix: seen.append((fs, fix)) or 0)
    assert lint.main(["--staged"]) == 0
    assert lint.main(["--all", "--fix"]) == 0
    assert lint.main([]) == 0
    assert seen == [(["s"], False), (["a"], True), (["a"], False)]
