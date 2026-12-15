"""The agents' sandbox: a container that sees one source tree and its inputs, with no
credentials and no network except a proxy to the Claude API (design/issue-agent.md,
Safety).

    agent container ── devtools-agents (internal, no route out) ──► proxy container
    proxy container ── devtools-agents-egress (only the proxy) ──► api.anthropic.com
"""

import hashlib
import inspect
import json
import os
import subprocess
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
DOCKERFILE = HERE / "agent.Dockerfile"
PROXY_CODE = HERE / "proxy.py"
NETWORK = "devtools-agents"
EGRESS = "devtools-agents-egress"
PROXY = "devtools-agent-proxy"
PROXY_PORT = 8080
PROXY_IMAGE = "python:3.13-slim"
TIMEOUT = 900  # seconds for one agent run
READ_ONLY_TOOLS = "Read,Grep,Glob"
DENIED_TOOLS = "Bash,Edit,Write,NotebookEdit,WebFetch,WebSearch,Task"


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()[:12]


def image() -> str:
    """The agent image's tag: changes whenever the Dockerfile does."""
    return f"devtools-agent:{_sha(DOCKERFILE.read_bytes())}"


def proxy_label(token_file: Path) -> str:
    """Identifies the proxy's code and token path; a running proxy with another label
    is replaced."""
    return _sha(PROXY_CODE.read_bytes() + str(token_file).encode())


def ensure(*, token_file: Path, run=subprocess.run) -> None:
    """Create the networks, image and proxy container that are missing or stale."""

    def ok(*cmd) -> bool:
        return run(list(cmd), capture_output=True, text=True).returncode == 0

    if not ok("docker", "network", "inspect", NETWORK):
        ok("docker", "network", "create", "--internal", NETWORK)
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


def agent_command(*, src: Path, inputs: Path, model: str, max_turns: int) -> list[str]:
    """docker run for one read-only agent: the source tree and its inputs mounted
    read-only, nothing else from the host, the internal network only."""
    return [
        "docker", "run", "--rm", "-i",
        "--network", NETWORK,
        "--read-only", "--tmpfs", "/tmp",
        "--tmpfs", "/home/node:uid=1000,gid=1000",
        "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
        "--pids-limit", "256", "--memory", "2g", "--cpus", "2",
        "-v", f"{src}:/work:ro",
        "-v", f"{inputs}:/input:ro",
        "-e", "HOME=/home/node",
        "-e", "CLAUDE_CODE_OAUTH_TOKEN=sandbox",
        "-e", f"ANTHROPIC_BASE_URL=http://{PROXY}:{PROXY_PORT}",
        "-e", "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1",
        "-e", "DISABLE_AUTOUPDATER=1",
        image(),
        "claude", "-p", "--output-format", "json",
        "--model", model, "--max-turns", str(max_turns),
        "--allowedTools", READ_ONLY_TOOLS,
        "--disallowedTools", DENIED_TOOLS,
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
    cmd = agent_command(src=src, inputs=inputs, model=model, max_turns=max_turns)
    try:
        done = run(cmd, input=prompt, capture_output=True, text=True, timeout=TIMEOUT)
    except subprocess.TimeoutExpired:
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
