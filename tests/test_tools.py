import hashlib
import os
import stat

import pytest

from sak import tools


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("DEVTOOLS_TOOLS", str(tmp_path / "t"))
    return tmp_path / "t"


def test_home_defaults_to_xdg_cache_keyed_by_pins(tmp_path, monkeypatch):
    monkeypatch.delenv("DEVTOOLS_TOOLS", raising=False)
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))
    h = tools.home()
    assert h.parent == tmp_path / "devtools"
    assert h.name.startswith("tools-") and len(h.name) == len("tools-") + 12


def test_home_falls_back_to_dot_cache(tmp_path, monkeypatch):
    monkeypatch.delenv("DEVTOOLS_TOOLS", raising=False)
    monkeypatch.delenv("XDG_CACHE_HOME", raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))
    assert tools.home().parent == tmp_path / ".cache" / "devtools"


def test_paths(home):
    assert tools.path("ruff") == home / "venv" / "bin" / "ruff"
    assert tools.path("biome") == home / "bin" / "biome"


def test_unknown_tool(home):
    with pytest.raises(KeyError):
        tools.path("nope")


def test_missing_lists_everything_when_empty(home):
    assert sorted(tools.missing()) == sorted(tools.TOOLS)


class FakeRunner:
    def __init__(self):
        self.calls = []

    def __call__(self, cmd, check):
        assert check is True
        self.calls.append(cmd)
        if cmd[1:3] == ["-m", "venv"]:
            (tools.home() / "venv" / "bin").mkdir(parents=True)
        elif "install" in cmd:
            for name, spec in tools.TOOLS.items():
                if "pip" in spec:
                    tools.path(name).write_text("#!/bin/sh\n")


def fake_fetch(payload):
    return lambda url: payload


def test_install_all(home, monkeypatch):
    payload = b"biome-binary"
    monkeypatch.setitem(
        tools.TOOLS["biome"], "sha256", hashlib.sha256(payload).hexdigest()
    )
    runner = FakeRunner()
    tools.install(runner=runner, fetch=fake_fetch(payload))
    assert tools.missing() == []
    assert runner.calls[0][1:3] == ["-m", "venv"]
    pip = runner.calls[1]
    assert pip[0] == str(home / "venv" / "bin" / "python")
    assert "ruff==0.17.6" in pip
    assert tools.path("biome").read_bytes() == payload
    assert os.stat(tools.path("biome")).st_mode & stat.S_IXUSR


def test_install_skips_what_is_present(home, monkeypatch):
    payload = b"b"
    monkeypatch.setitem(
        tools.TOOLS["biome"], "sha256", hashlib.sha256(payload).hexdigest()
    )
    tools.install(runner=FakeRunner(), fetch=fake_fetch(payload))
    runner = FakeRunner()
    tools.install(runner=runner, fetch=lambda url: pytest.fail("should not download"))
    assert runner.calls == []


def test_install_rejects_bad_checksum(home):
    with pytest.raises(RuntimeError, match="checksum"):
        tools.install(runner=FakeRunner(), fetch=fake_fetch(b"tampered"))
    assert not tools.path("biome").exists()


def test_main_reports_missing(home, capsys):
    assert tools.main([]) == 1
    out = capsys.readouterr().out
    assert "ruff" in out and "missing" in out and "sak doctor --install" in out


def test_main_install(home, monkeypatch, capsys):
    called = []
    monkeypatch.setattr(tools, "install", lambda: called.append(1))
    monkeypatch.setattr(tools, "missing", lambda: [] if called else ["ruff"])
    assert tools.main(["--install"]) == 0
    assert called == [1]
    assert "ok" in capsys.readouterr().out


def test_default_fetch_reads_url(monkeypatch):
    class Resp:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self):
            return b"data"

    seen = []
    monkeypatch.setattr(
        tools.urllib.request, "urlopen", lambda url, timeout: seen.append(url) or Resp()
    )
    assert tools._fetch("https://x") == b"data"
    assert seen == ["https://x"]


def test_install_reuses_existing_venv(home, monkeypatch):
    payload = b"b"
    monkeypatch.setitem(
        tools.TOOLS["biome"], "sha256", hashlib.sha256(payload).hexdigest()
    )
    tools.install(runner=FakeRunner(), fetch=fake_fetch(payload))
    tools.path("ruff").unlink()
    runner = FakeRunner()
    tools.install(runner=runner, fetch=fake_fetch(payload))
    assert len(runner.calls) == 1 and "install" in runner.calls[0]
    assert (
        "ruff==0.17.6" in runner.calls[0]
        and "clang-format==23.1.5" not in runner.calls[0]
    )
