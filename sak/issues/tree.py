"""The fix as files: the agent's edited copy of the source, checked and turned into a
commit by this host. The agent's container never sees a .git folder, and nothing the
agent wrote is run here (design/issue-agent.md, Fix)."""

import contextlib
import os
import re
import shutil
import stat
import subprocess
import tempfile
from pathlib import Path

FILE_MAX = 1_000_000  # bytes; a fix has no reason to add larger files
SAK = Path(__file__).resolve().parents[2] / "bin" / "sak"

_RISKS = [
    ("network call or address", re.compile(r"https?://|urlopen|fetch\(|requests\.|XMLHttpRequest|socket\.")),
    ("reads the environment or a secret", re.compile(r"os\.environ|getenv|process\.env|(?i:secret|token|password|api_?key)")),
    ("runs code or a command", re.compile(r"\beval\(|\bexec\(|subprocess|os\.system|child_process|Function\(")),
    ("writes raw HTML", re.compile(r"innerHTML|insertAdjacentHTML|\|\s*safe\b|Markup\(")),
]  # fmt: skip
_SENSITIVE = re.compile(
    r"(^|/)(\.github/|\.devtools|Makefile$|Dockerfile|docker-compose|requirements[^/]*\.txt$"
    r"|package(-lock)?\.json$|pyproject\.toml$|fly\.toml$|\.gitattributes$|\.gitignore$"
    r"|conftest\.py$|pytest\.ini$|biome\.jsonc?$|[^/]*\.service$)"
)


def git(repo: Path, *args: str, check: bool = True, **kwargs):
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        check=check,
        capture_output=True,
        text=True,
        **kwargs,
    )


def problems(work: Path, src: Path) -> list[str]:
    """What makes the agent's copy unsafe to bring to the host."""
    out = []
    for folder, dirs, files in os.walk(work):
        for name in dirs + files:
            path = Path(folder) / name
            rel = path.relative_to(work)
            mode = path.lstat().st_mode
            if name == ".git":
                out.append(f"{rel}: a .git the agent made")
            elif stat.S_ISLNK(mode):
                known = src / rel
                if not known.is_symlink() or os.readlink(known) != os.readlink(path):
                    out.append(f"{rel}: a new or changed link")
            elif not (stat.S_ISDIR(mode) or stat.S_ISREG(mode)):
                out.append(f"{rel}: not a regular file")
            elif path.stat().st_size > FILE_MAX and not (src / rel).exists():
                out.append(f"{rel}: a new file over {FILE_MAX} bytes")
    return out


@contextlib.contextmanager
def checkout(repo: Path, ref: str):
    """A temporary worktree of `repo` at `ref`, removed afterwards."""
    with tempfile.TemporaryDirectory(prefix="sak-fix-") as tmp:
        tree = Path(tmp) / "tree"
        git(repo, "worktree", "add", "-q", "--detach", str(tree), ref)
        try:
            yield tree
        finally:
            git(repo, "worktree", "remove", "--force", str(tree), check=False)
            git(repo, "worktree", "prune", check=False)


def replace(tree: Path, work: Path) -> None:
    """Make the worktree's files those of `work`, and stage them."""
    for path in tree.iterdir():
        if path.name == ".git":
            continue
        if path.is_dir() and not path.is_symlink():
            shutil.rmtree(path)
        else:
            path.unlink()
    shutil.copytree(work, tree, symlinks=True, dirs_exist_ok=True)
    git(tree, "add", "-A")


def tidy(tree: Path) -> None:
    """Format the staged files as the project's hook will want them."""
    if (tree / ".devtools").exists():
        subprocess.run(
            [str(SAK), "lint", "--staged", "--fix"],
            cwd=tree,
            check=False,
            capture_output=True,
        )
        git(tree, "add", "-A")


def changed(tree: Path) -> list[str]:
    out = git(tree, "diff", "--cached", "--name-only", "--no-renames", "-z").stdout
    return [name for name in out.split("\0") if name]


def diff(tree: Path) -> str:
    return git(tree, "diff", "--cached", "--no-renames", "--no-ext-diff").stdout


def is_test(name: str, tests: list[str]) -> bool:
    return any(name.startswith(t) for t in tests)


@contextlib.contextmanager
def copy(tree: Path, *, keep: list[str] | None = None, base: str = "HEAD"):
    """A plain folder with the staged files, for a container to run tests in. With
    `keep`, only those changes are applied on top of `base`."""
    with tempfile.TemporaryDirectory(prefix="sak-test-") as tmp:
        out = Path(tmp) / "src"
        out.mkdir()
        if keep is None:
            git(tree, "checkout-index", "-a", f"--prefix={out}/")
        else:
            index = {"env": os.environ | {"GIT_INDEX_FILE": str(Path(tmp) / "index")}}
            git(tree, "read-tree", base, **index)
            git(tree, "checkout-index", "-a", f"--prefix={out}/", **index)
            for name in keep:
                (out / name).unlink(missing_ok=True)
                if (tree / name).is_file():
                    (out / name).parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(tree / name, out / name, follow_symlinks=False)
        yield out


def risks(patch: str, files: list[str], suspects: list[str], tests: list[str]):
    """Things in the diff the maintainer should look at, whatever the agents say."""
    out = [f"{name}: changes how the project is built, tested or run"
           for name in files if _SENSITIVE.search(name)]  # fmt: skip
    expected = {s.split(":")[0] for s in suspects}
    if expected:
        out += [
            f"{name}: not one of the files triage pointed at"
            for name in files
            if name not in expected and not is_test(name, tests)
        ]
    name = ""
    for line in patch.splitlines():
        if line.startswith("+++ "):
            name = line[4:].removeprefix("b/")
        elif line.startswith("+") and not is_test(name, tests):
            for what, pattern in _RISKS:
                if pattern.search(line):
                    out.append(f"{name}: {what}: {line[1:].strip()[:120]}")
    return out


def commit(tree: Path, branch: str, message: str) -> tuple[str, str]:
    """Commit what's staged on `branch`, through the project's own hooks. Returns the
    commit, or "" and what the hooks said."""
    git(tree, "checkout", "-q", "-B", branch)
    done = git(tree, "commit", "-q", "-F", "-", input=message, check=False)
    if done.returncode != 0:
        return "", (done.stdout + done.stderr).strip()[-2000:]
    return git(tree, "rev-parse", "HEAD").stdout.strip(), ""
