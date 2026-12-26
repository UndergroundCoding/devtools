"""What the maintainer's Approve does: bring one fix to origin's branch, push it and put
it live (design/issue-agent.md, Approval)."""

import subprocess

from sak.issues import sandbox, tree

LIVE_TIMEOUT = 1200


class Redo(Exception):
    """The fix no longer fits the code; it has to be made again."""


class Failed(Exception):
    """Nothing was published."""


def publish(project, src, conf: dict, status: dict, run_tests) -> str:
    """Push the approved commit. Returns the commit on origin's branch. `src` is the
    export of origin's branch as it is now."""
    commit, head = status["commit"], src.name
    with tree.checkout(project.path, head if head != status["base"] else commit) as t:
        if head != status["base"]:
            picked = tree.git(t, "cherry-pick", commit, check=False)
            if picked.returncode != 0:
                raise Redo("the code it changes was changed since")
            options = conf["fix"]
            image = sandbox.project_image(project.name, src, options)
            with tree.copy(t) as folder:
                passed, output = run_tests(options["test"], src=folder, image=image)
            if not passed:
                raise Redo(f"with the newest code its tests fail:\n{output[-1500:]}")
        done = tree.git(
            t, "push", "-q", "origin", f"HEAD:{project.branch}", check=False
        )
        if done.returncode != 0:
            raise Failed(f"the push was refused: {done.stderr.strip()[-500:]}")
        return tree.git(t, "rev-parse", "HEAD").stdout.strip()


def go_live(project, run=subprocess.run) -> str:
    """Run the host's command that puts the project's branch live. Returns the problem,
    or "" when it worked."""
    try:
        done = run(
            project.live,
            shell=True,
            cwd=project.path,
            capture_output=True,
            text=True,
            timeout=LIVE_TIMEOUT,
        )
    except subprocess.TimeoutExpired:
        return f"timed out after {LIVE_TIMEOUT}s"
    if done.returncode == 0:
        return ""
    return (done.stdout + done.stderr).strip()[-800:] or f"exit {done.returncode}"
