"""The agents' sandbox: a container that sees one source tree and its inputs, with no
credentials and no network except a proxy to the Claude API (design/issue-agent.md,
Safety).

    agent container ── devtools-agents-sealed (no route out, nor to this host) ──► proxy container
    proxy container ── devtools-agents-egress (only the proxy) ──► api.anthropic.com
"""

import hashlib
import inspect
import json
import os
import subprocess
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
DOCKERFILE = HERE / "agent.Dockerfile"
PROXY_CODE = HERE / "proxy.py"
# Sealed: internal, and this host has no address on it. On a plain internal network the
# host's services (SSH, every app here) answer on the bridge's gateway address.
NETWORK = "devtools-agents-sealed"
SUBNET = "10.213.77.0/24"  # fixed: Docker's own address pools can run out
EGRESS = "devtools-agents-egress"
PROXY = "devtools-agent-proxy"
PROXY_PORT = 8080
PROXY_IMAGE = "python:3.13-slim"
TIMEOUT = 900  # seconds for one agent run
READ_ONLY_TOOLS = "Read,Grep,Glob"
DENIED_TOOLS = "Bash,Edit,Write,NotebookEdit,WebFetch,WebSearch,Task"
WRITE_TOOLS = "Read,Grep,Glob,Edit,Write,Bash"
WRITE_DENIED = "NotebookEdit,WebFetch,WebSearch,Task"
TEST_OUTPUT = 6000  # characters of a test run kept, from its end


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()[:12]


def image() -> str:
    """The agent image's tag: changes whenever the Dockerfile does."""
    return f"devtools-agent:{_sha(DOCKERFILE.read_bytes())}"


_agent_image = image  # for functions with an `image` parameter


def proxy_label(token_file: Path) -> str:
    """Identifies the proxy's code and token path; a running proxy with another label
    is replaced."""
    return _sha(PROXY_CODE.read_bytes() + f"{token_file} {NETWORK}".encode())


def ensure(*, token_file: Path, run=subprocess.run) -> None:
    """Create the networks, image and proxy container that are missing or stale."""

    def ok(*cmd) -> bool:
        return run(list(cmd), capture_output=True, text=True).returncode == 0

    if not ok("docker", "network", "inspect", NETWORK):
        run(
            [
                "docker", "network", "create", "--internal", "--subnet", SUBNET,
                "-o", "com.docker.network.bridge.inhibit_ipv4=true", NETWORK,
            ],
            check=True,
            capture_output=True,
        )  # fmt: skip
    if not ok("docker", "network", "inspect", EGRESS):
        ok("docker", "network", "create", EGRESS)
    if not ok("docker", "image", "inspect", image()):
        run(
            ["docker", "build", "-q", "-t", image(), "-f", str(DOCKERFILE), str(HERE)],
            check=True,
            capture_output=True,
        )
    label = proxy_label(token_file)
    fmt = '{{.State.Running}} {{index .Config.Labels "sak.label"}}'
    state = run(["docker", "inspect", "-f", fmt, PROXY], capture_output=True, text=True)
    if state.returncode == 0 and state.stdout.split() == ["true", label]:
        return
    ok("docker", "rm", "-f", PROXY)
    run(
        [
            "docker", "run", "-d", "--name", PROXY, "--restart", "unless-stopped",
            "--network", EGRESS, "--label", f"sak.label={label}",
            "--user", f"{os.getuid()}:{os.getgid()}",
            "--read-only", "--cap-drop", "ALL",
            "--security-opt", "no-new-privileges",
            "-v", f"{PROXY_CODE}:/proxy.py:ro",
            "-v", f"{token_file.parent}:/run/claude:ro",
            PROXY_IMAGE, "python", "-I", "/proxy.py",
            "--port", str(PROXY_PORT),
            "--token-file", f"/run/claude/{token_file.name}",
        ],
        check=True,
        capture_output=True,
    )  # fmt: skip
    run(["docker", "network", "connect", NETWORK, PROXY], check=True)


def project_image(name: str, src: Path, conf: dict, run=subprocess.run) -> str:
    """The image a project's fixes and tests run in: the agent image plus what its own
    Dockerfile installs. Built from origin's branch, never from an agent's files."""
    if "dockerfile" not in conf:
        return image()
    files = [conf["dockerfile"], *conf.get("image_files", [])]
    key = _sha(image().encode() + b"".join((src / f).read_bytes() for f in files))
    tag = f"devtools-agent-{name.lower()}:{key}"
    found = run(["docker", "image", "inspect", tag], capture_output=True, text=True)
    if found.returncode != 0:
        run(
            [
                "docker", "build", "-q", "-t", tag, "--build-arg", f"AGENT={image()}",
                "-f", str(src / conf["dockerfile"]), str(src),
            ],
            check=True,
            capture_output=True,
        )  # fmt: skip
    return tag


def run_tests(command: str, *, src: Path, image: str, run=subprocess.run):
    """Run a project's tests on `src` with no network at all. Returns whether they
    passed and the end of their output."""
    name = f"devtools-test-{uuid.uuid4().hex[:12]}"
    cmd = [
        "docker", "run", "--rm", "--name", name, "--network", "none",
        "--read-only", "--tmpfs", "/tmp",
        "--tmpfs", "/home/node:uid=1000,gid=1000",
        "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
        "--pids-limit", "512", "--memory", "3g", "--cpus", "4",
        "-v", f"{src}:/work", "-e", "HOME=/home/node",
        "-e", "PYTHONDONTWRITEBYTECODE=1",
        image, "sh", "-c", command,
    ]  # fmt: skip
    try:
        done = run(cmd, capture_output=True, text=True, timeout=TIMEOUT)
    except subprocess.TimeoutExpired:
        run(["docker", "kill", name], capture_output=True)
        return False, f"timed out after {TIMEOUT}s"
    return done.returncode == 0, (done.stdout + done.stderr).strip()[-TEST_OUTPUT:]


def agent_command(
    *,
    src: Path,
    inputs: Path,
    model: str,
    max_turns: int,
    name: str = "devtools-agent",
    write: bool = False,
    image: str = "",
) -> list[str]:
    """docker run for one agent: the source tree and its inputs, nothing else from the
    host, the sealed network only. `write` is for the fix agent: it may change its own
    copy of the source and run commands in the container."""
    return [
        "docker", "run", "--rm", "-i", "--name", name,
        "--network", NETWORK,
        "--read-only", "--tmpfs", "/tmp",
        "--tmpfs", "/home/node:uid=1000,gid=1000",
        "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
        "--pids-limit", "256", "--memory", "2g", "--cpus", "2",
        "-v", f"{src}:/work" + ("" if write else ":ro"),
        "-v", f"{inputs}:/input:ro",
        "-e", "HOME=/home/node",
        "-e", "CLAUDE_CODE_OAUTH_TOKEN=sandbox",
        "-e", f"ANTHROPIC_BASE_URL=http://{PROXY}:{PROXY_PORT}",
        "-e", "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1",
        "-e", "DISABLE_AUTOUPDATER=1",
        "-e", "PYTHONDONTWRITEBYTECODE=1",
        image or _agent_image(),
        "claude", "-p", "--output-format", "json",
        "--model", model, "--max-turns", str(max_turns),
        "--allowedTools", WRITE_TOOLS if write else READ_ONLY_TOOLS,
        "--disallowedTools", WRITE_DENIED if write else DENIED_TOOLS,
    ]  # fmt: skip


@dataclass
class Run:
    ok: bool
    text: str = ""
    error: str = ""
    usage: dict = field(default_factory=dict)


def run_agent(
    prompt: str,
    *,
    src: Path,
    inputs: Path,
    step: str,
    model: str = "sonnet",
    max_turns: int = 40,
    write: bool = False,
    image: str = "",
    run=subprocess.run,
) -> Run:
    """Run one agent in the sandbox. Returns its answer and a usage record that names
    the step and the code that asked for it (design/issue-agent.md, Usage)."""
    caller = inspect.stack()[1]
    try:
        where = Path(caller.filename).resolve().relative_to(ROOT)
    except ValueError:  # a caller outside devtools, e.g. python -c
        where = Path(caller.filename)
    call_site = f"{where}:{caller.lineno}:{caller.function}"
    name = f"devtools-agent-{uuid.uuid4().hex[:12]}"
    cmd = agent_command(
        src=src,
        inputs=inputs,
        model=model,
        max_turns=max_turns,
        name=name,
        write=write,
        image=image,
    )
    try:
        done = run(cmd, input=prompt, capture_output=True, text=True, timeout=TIMEOUT)
    except subprocess.TimeoutExpired:
        run(["docker", "kill", name], capture_output=True)  # it outlives its client
        return Run(
            False,
            error=f"timed out after {TIMEOUT}s",
            usage=_usage({}, step, call_site),
        )
    envelope, error = {}, ""
    if done.returncode != 0 and not done.stdout:
        error = f"exit {done.returncode}: {done.stderr.strip()[-500:]}"
    else:
        try:
            envelope = json.loads(done.stdout)
        except json.JSONDecodeError:
            error = f"output is not JSON: {done.stdout[:200]!r}"
        else:
            if envelope.get("is_error"):
                error = f"agent error: {str(envelope.get('result'))[:500]}"
    usage = _usage(envelope, step, call_site)
    return Run(not error, envelope.get("result", "") if not error else "", error, usage)


def _usage(envelope: dict, step: str, call_site: str) -> dict:
    tokens = envelope.get("usage", {})
    return {
        "ts": datetime.now(UTC).isoformat(timespec="seconds"),
        "step": step,
        "call_site": call_site,
        "models": sorted(envelope.get("modelUsage", {})),
        **{
            k: tokens.get(k, 0)
            for k in (
                "input_tokens",
                "output_tokens",
                "cache_creation_input_tokens",
                "cache_read_input_tokens",
            )
        },
        "cost_usd": envelope.get("total_cost_usd"),
        "duration_ms": envelope.get("duration_ms"),
        "turns": envelope.get("num_turns"),
        "session_id": envelope.get("session_id"),
        "is_error": bool(envelope.get("is_error", not envelope)),
    }
