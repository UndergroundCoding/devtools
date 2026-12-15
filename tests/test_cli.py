import pytest

from sak import cli


@pytest.mark.parametrize(
    "cmd",
    ["commit-msg", "lint", "doctor", "urls", "ports", "setup", "session", "issues"],
)
def test_dispatch(cmd, monkeypatch):
    seen = []
    module, _fn = cli.COMMANDS[cmd]
    monkeypatch.setitem(cli.COMMANDS, cmd, (module, lambda *a: seen.append(a) or 7))
    assert cli.main([cmd, "x"]) == 7
    assert seen and (seen[0] == (["x"],) or seen[0] == ())


@pytest.mark.parametrize("argv", [[], ["help"], ["-h"], ["nope"]])
def test_help(argv, capsys):
    assert cli.main(argv) == (0 if argv[:1] in ([], ["help"], ["-h"]) else 2)
    assert "commit-msg" in capsys.readouterr().out
