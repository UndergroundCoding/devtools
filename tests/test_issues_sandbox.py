"""The sandbox: Docker networks, images and proxy, and running an agent in it."""

import importlib
import json
import subprocess
from pathlib import Path

import pytest

from sak.issues import sandbox


class FakeDocker:
    """Records docker commands; `fail` lists command prefixes that exit 1."""

    def __init__(self, fail=(), outputs=None):
        self.calls = []
        self.fail = fail
        self.outputs = outputs or {}

    def __call__(self, cmd, **kwargs):
        self.calls.append(cmd)
        key = " ".join(cmd[:3])
        code = 1 if any(" ".join(cmd).startswith(f) for f in self.fail) else 0
        return subprocess.CompletedProcess(cmd, code, self.outputs.get(key, ""), "")

    def ran(self, prefix):
        return [c for c in self.calls if " ".join(c).startswith(prefix)]


class Hanging:
    """A container that never ends; it has to be killed by name."""

    def __init__(self):
        self.calls = []

    def __call__(self, cmd, **kwargs):
        self.calls.append(cmd)
        if cmd[1] == "run":
            raise subprocess.TimeoutExpired(cmd, 1)

    def killed_what_it_started(self):
        start, kill = self.calls
        return kill == ["docker", "kill", start[start.index("--name") + 1]]


@pytest.fixture
def token(tmp_path):
    path = tmp_path / "claude-token"
    path.write_text("t")
    return path


def test_ensure_creates_what_is_missing(token):
    docker = FakeDocker(
        fail=("docker network inspect", "docker image inspect", "docker inspect")
    )
    sandbox.ensure(token_file=token, run=docker)
    [network] = docker.ran("docker network create --internal")
    assert network[-1] == sandbox.NETWORK
    # without this the host's services answer on the network's gateway address
    assert "com.docker.network.bridge.inhibit_ipv4=true" in network
    assert docker.ran(f"docker network create {sandbox.EGRESS}")
    [build] = docker.ran("docker build")
    assert build[build.index("-t") + 1] == sandbox.image()
    [proxy] = docker.ran("docker run -d")
    # the folder, not the file: a token file replaced by rename stays visible
    assert f"{token.parent}:/run/claude:ro" in proxy
    assert proxy[-2:] == ["--token-file", f"/run/claude/{token.name}"]
    assert proxy[proxy.index("--network") + 1] == sandbox.EGRESS
    assert docker.ran(f"docker network connect {sandbox.NETWORK} {sandbox.PROXY}")


def test_ensure_leaves_a_current_setup_alone(token):
    label = sandbox.proxy_label(token)
    docker = FakeDocker(outputs={"docker inspect -f": f"true {label}\n"})
    sandbox.ensure(token_file=token, run=docker)
    assert not docker.ran("docker network create")
    assert not docker.ran("docker build")
    assert not docker.ran("docker run")


def test_ensure_replaces_a_proxy_from_older_code(token):
    docker = FakeDocker(outputs={"docker inspect -f": "true oldlabel\n"})
    sandbox.ensure(token_file=token, run=docker)
    assert docker.ran(f"docker rm -f {sandbox.PROXY}")
    assert docker.ran("docker run -d")


def test_the_image_tag_follows_the_dockerfile():
    assert sandbox.image().startswith("devtools-agent:")
    assert len(sandbox.image().split(":")[1]) == 12


def test_the_proxy_label_follows_its_code_and_token_path(tmp_path, token):
    assert sandbox.proxy_label(token) != sandbox.proxy_label(tmp_path / "other")


def test_the_agent_runs_locked_down(tmp_path):
    cmd = sandbox.agent_command(
        src=tmp_path / "src", inputs=tmp_path / "in", model="sonnet", max_turns=30
    )
    joined = " ".join(cmd)
    assert cmd[:3] == ["docker", "run", "--rm"]
    assert f"--network {sandbox.NETWORK}" in joined
    for flag in ("--read-only", "--cap-drop ALL", "no-new-privileges", "--pids-limit"):
        assert flag in joined
    assert f"{tmp_path / 'src'}:/work:ro" in cmd
    assert f"{tmp_path / 'in'}:/input:ro" in cmd
    assert "CLAUDE_CODE_OAUTH_TOKEN=sandbox" in cmd
    assert f"ANTHROPIC_BASE_URL=http://{sandbox.PROXY}:{sandbox.PROXY_PORT}" in cmd
    assert cmd[cmd.index("--allowedTools") + 1] == "Read,Grep,Glob"
    for tool in ("Bash", "Edit", "Write", "WebFetch", "WebSearch"):
        assert tool in cmd[cmd.index("--disallowedTools") + 1]
    assert cmd[cmd.index("--model") + 1] == "sonnet"
    assert cmd[cmd.index("--max-turns") + 1] == "30"
    assert "-v" not in cmd[cmd.index(sandbox.image()) :]


ENVELOPE = {
    "type": "result",
    "is_error": False,
    "result": "answer text",
    "session_id": "s1",
    "total_cost_usd": 0.12,
    "duration_ms": 3000,
    "num_turns": 4,
    "usage": {
        "input_tokens": 10,
        "output_tokens": 20,
        "cache_creation_input_tokens": 30,
        "cache_read_input_tokens": 40,
    },
    "modelUsage": {"claude-sonnet-x": {}},
}


def test_run_agent_returns_the_answer_and_a_usage_record(tmp_path):
    docker = FakeDocker(outputs={"docker run --rm": json.dumps(ENVELOPE)})
    run = sandbox.run_agent(
        "the prompt",
        src=tmp_path,
        inputs=tmp_path,
        step="triage",
        model="sonnet",
        run=docker,
    )
    assert run.ok
    assert run.text == "answer text"
    [cmd] = docker.calls
    assert cmd[0] == "docker"
    u = run.usage
    assert u["step"] == "triage"
    assert u["call_site"].startswith("tests/test_issues_sandbox.py:")
    assert u["call_site"].endswith(
        ":test_run_agent_returns_the_answer_and_a_usage_record"
    )
    assert u["models"] == ["claude-sonnet-x"]
    assert (u["input_tokens"], u["output_tokens"]) == (10, 20)
    assert (u["cache_creation_input_tokens"], u["cache_read_input_tokens"]) == (30, 40)
    assert (u["cost_usd"], u["duration_ms"], u["turns"]) == (0.12, 3000, 4)
    assert (u["session_id"], u["is_error"]) == ("s1", False)
    assert u["ts"]


def test_run_agent_passes_the_prompt_on_stdin(tmp_path):
    seen = {}

    def docker(cmd, **kwargs):
        seen.update(kwargs)
        return subprocess.CompletedProcess(cmd, 0, json.dumps(ENVELOPE), "")

    sandbox.run_agent("P", src=tmp_path, inputs=tmp_path, step="s", run=docker)
    assert seen["input"] == "P"
    assert seen["timeout"] == sandbox.TIMEOUT


@pytest.mark.parametrize(
    ("code", "stdout", "error"),
    [
        (1, "", "exit 1"),
        (0, "not json", "not JSON"),
        (0, json.dumps(ENVELOPE | {"is_error": True}), "agent error"),
    ],
)
def test_a_failed_run_is_not_ok(tmp_path, code, stdout, error):
    def docker(cmd, **kwargs):
        return subprocess.CompletedProcess(cmd, code, stdout, "boom")

    run = sandbox.run_agent("P", src=tmp_path, inputs=tmp_path, step="s", run=docker)
    assert not run.ok
    assert error in run.error
    assert run.usage["step"] == "s"


def test_a_run_that_times_out_is_not_ok(tmp_path):
    docker = Hanging()
    run = sandbox.run_agent("P", src=tmp_path, inputs=tmp_path, step="s", run=docker)
    assert not run.ok
    assert "timed out" in run.error
    assert docker.killed_what_it_started()


def test_the_dockerfile_pins_the_claude_cli():
    text = Path(sandbox.DOCKERFILE).read_text()
    assert "@anthropic-ai/claude-code@" in text
    assert "USER node" in text


def test_a_caller_outside_devtools_is_named_as_is(tmp_path, monkeypatch):
    (tmp_path / "outside.py").write_text(
        "def call(sandbox, tmp, docker):\n"
        "    return sandbox.run_agent('P', src=tmp, inputs=tmp, step='s', run=docker)\n"
    )
    monkeypatch.syspath_prepend(str(tmp_path))
    outside = importlib.import_module("outside")
    docker = FakeDocker(outputs={"docker run --rm": json.dumps(ENVELOPE)})
    run = outside.call(sandbox, tmp_path, docker)
    assert run.usage["call_site"] == f"{tmp_path / 'outside.py'}:2:call"


def test_the_fix_agent_may_write_and_run_commands_in_its_own_copy(tmp_path):
    cmd = sandbox.agent_command(
        src=tmp_path, inputs=tmp_path, model="m", max_turns=9, write=True, image="img"
    )
    assert f"{tmp_path}:/work" in cmd and f"{tmp_path}:/input:ro" in cmd
    assert "Bash" in cmd[cmd.index("--allowedTools") + 1]
    assert "WebFetch" in cmd[cmd.index("--disallowedTools") + 1]
    assert cmd[cmd.index("--network") + 1] == sandbox.NETWORK
    assert cmd[cmd.index("claude") - 1] == "img"


def test_tests_run_without_any_network(tmp_path):
    docker = FakeDocker(outputs={"docker run --rm": "2 passed\n"})
    ok, output = sandbox.run_tests("pytest", src=tmp_path, image="img", run=docker)
    [cmd] = docker.calls
    assert (ok, output) == (True, "2 passed")
    assert cmd[cmd.index("--network") + 1] == "none"
    assert cmd[-4:] == ["img", "sh", "-c", "pytest"]
    failing = FakeDocker(fail=("docker run",))
    assert not sandbox.run_tests("pytest", src=tmp_path, image="i", run=failing)[0]


def test_tests_that_hang_are_killed(tmp_path):
    docker = Hanging()
    ok, output = sandbox.run_tests("pytest", src=tmp_path, image="img", run=docker)
    assert not ok and "timed out" in output
    assert docker.killed_what_it_started()


def test_a_project_image_is_built_once_per_version_of_its_files(tmp_path):
    (tmp_path / "D").write_text("FROM $AGENT")
    (tmp_path / "req.txt").write_text("a")
    conf = {"dockerfile": "D", "image_files": ["req.txt"]}
    docker = FakeDocker(fail=("docker image inspect",))
    tag = sandbox.project_image("App", tmp_path, conf, run=docker)
    [build] = docker.ran("docker build")
    assert tag in build and f"AGENT={sandbox.image()}" in build
    there = FakeDocker()
    assert sandbox.project_image("App", tmp_path, conf, run=there) == tag
    assert not there.ran("docker build")
    (tmp_path / "req.txt").write_text("b")
    assert sandbox.project_image("App", tmp_path, conf, run=there) != tag


def test_a_project_without_a_dockerfile_uses_the_agent_image(tmp_path):
    assert sandbox.project_image("app", tmp_path, {}) == sandbox.image()
