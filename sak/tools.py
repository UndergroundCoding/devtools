"""Pinned lint/format tools, installed per-user so this host and CI run identical versions.

Bumping a pin changes the install directory, so old and new versions never mix.
"""

import hashlib
import json
import os
import subprocess
import sys
import urllib.request
from pathlib import Path

BIOME_VERSION = "2.6.9"
TOOLS = {
    "ruff": {"pip": "ruff==0.17.6"},
    "clang-format": {"pip": "clang-format==23.1.5"},
    "shellcheck": {"pip": "shellcheck-py==0.11.0.1"},
    "shfmt": {"pip": "shfmt-py==4.2.0"},
    "biome": {
        "url": "https://github.com/biomejs/biome/releases/download/"
        f"%40biomejs%2Fbiome%40{BIOME_VERSION}/biome-linux-x64",
        "sha256": "5409e32eb17b47e0d1d9bbf213b749eba1f9c35d8b18fbd2ee55971157918a57",
    },
}


def home() -> Path:
    if os.environ.get("DEVTOOLS_TOOLS"):
        return Path(os.environ["DEVTOOLS_TOOLS"])
    cache = os.environ.get("XDG_CACHE_HOME") or os.path.join(
        os.environ["HOME"], ".cache"
    )
    key = hashlib.sha256(json.dumps(TOOLS, sort_keys=True).encode()).hexdigest()[:12]
    return Path(cache) / "devtools" / f"tools-{key}"


def path(name: str) -> Path:
    spec = TOOLS[name]
    if "pip" in spec:
        return home() / "venv" / "bin" / name
    return home() / "bin" / name


def missing() -> list[str]:
    return [name for name in TOOLS if not path(name).exists()]


def _fetch(url: str) -> bytes:
    with urllib.request.urlopen(url, timeout=60) as resp:
        return resp.read()


def install(runner=subprocess.run, fetch=_fetch) -> None:
    todo = missing()
    pip = [TOOLS[n]["pip"] for n in todo if "pip" in TOOLS[n]]
    if pip:
        venv = home() / "venv"
        if not (venv / "bin").exists():
            runner([sys.executable, "-m", "venv", str(venv)], check=True)
        runner(
            [str(venv / "bin" / "python"), "-m", "pip", "install", "-q", *pip],
            check=True,
        )
    for name in todo:
        spec = TOOLS[name]
        if "url" in spec:
            data = fetch(spec["url"])
            if hashlib.sha256(data).hexdigest() != spec["sha256"]:
                raise RuntimeError(f"{name}: checksum mismatch for {spec['url']}")
            target = path(name)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
            target.chmod(0o755)


def main(argv: list[str]) -> int:
    if "--install" in argv:
        install()
    gaps = missing()
    for name in TOOLS:
        print(f"{name:14} {'missing' if name in gaps else 'ok'}  {path(name)}")
    if gaps:
        print("\nRun: sak doctor --install")
    return 1 if gaps else 0
