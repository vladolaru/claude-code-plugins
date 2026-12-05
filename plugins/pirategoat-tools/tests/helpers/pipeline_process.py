"""Shared helper for invoking review/pipeline.py as a subprocess in tests.

Isolation is load-bearing, not cosmetic. review/pipeline.py --step 2 shells
out to review/workspace_setup.py, which runs `git stash push -u` against
whatever it finds dirty in `cwd`. A test that forgets to isolate `cwd` runs
that against the pytest process's ambient working directory — the real repo
checkout, when pytest is invoked from the repo root. See
.claude/docs/learnings/2026-03-19-isolate-subprocess-tests-from-real-repo.md
for the incident this guards against: uncommitted edits were silently
stashed away by a test that never isolated its subprocess's cwd.

`run_pipeline`'s `cwd` parameter has NO default for exactly this reason:
omitting it must be a TypeError, never a silent fall-through to the real
repo. Every caller MUST supply an isolated tmp git repo — see `init_repo`.
"""

import os
import subprocess
import sys
from contextlib import nullcontext
from pathlib import Path
from tempfile import TemporaryDirectory

PIPELINE_SCRIPT_PATH = Path(__file__).resolve().parents[2] / "scripts" / "review" / "pipeline.py"


def run_pipeline(*args, cwd, env=None):
    """Invoke review/pipeline.py as a subprocess, isolated to `cwd`.

    By default the CLI reads an empty personal config directory. Tests
    that exercise settings such as telemetry consent pass an explicit env.
    """
    cmd = [sys.executable, str(PIPELINE_SCRIPT_PATH), *args]
    config_dir = TemporaryDirectory(prefix="pipeline-config-") if env is None else nullcontext()
    with config_dir as config_home:
        return subprocess.run(
            cmd, capture_output=True, text=True, cwd=str(cwd),
            env=hermetic_env(config_home) if config_home is not None else env,
        )


def init_repo(path, branch=None):
    """Initialize a minimal git repo for isolated pipeline CLI subprocess tests.

    One commit on the initial branch (`branch` names it). Returns `path`.
    """
    path = Path(path)
    path.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        ["git", "init", *(["-b", branch] if branch else [])],
        cwd=path, capture_output=True, check=True,
    )
    subprocess.run(
        ["git", "config", "user.email", "test@example.com"],
        cwd=path, capture_output=True, check=True,
    )
    subprocess.run(
        ["git", "config", "user.name", "Test"],
        cwd=path, capture_output=True, check=True,
    )
    (path / "README.md").write_text("# Test\n")
    subprocess.run(["git", "add", "README.md"], cwd=path, capture_output=True, check=True)
    subprocess.run(
        ["git", "commit", "-m", "Initial commit"],
        cwd=path, capture_output=True, check=True,
    )
    return path


def add_origin(path, url):
    """Point a repo's `origin` at `url`.

    Repository identity is derived from `origin`, so this is the one spelling
    of that setup — six suites hand-rolled it before. Returns `path`.
    """
    subprocess.run(
        ["git", "remote", "add", "origin", url],
        cwd=str(path), capture_output=True, check=True,
    )
    return path


def init_bare_repo(path, origin=None):
    """Initialize an empty git repo (no commit) with an optional `origin`.

    Identity tests only ever read `git remote get-url origin`, so they skip
    `init_repo`'s commit and config work. Returns `path`.
    """
    path = Path(path)
    path.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init"], cwd=str(path), capture_output=True, check=True)
    if origin is not None:
        add_origin(path, origin)
    return path


def add_commit(path, filename="second.txt"):
    """Add one more commit on top of `init_repo` so ranges like HEAD~1..HEAD
    resolve. Returns `path`."""
    (path / filename).write_text("more\n")
    subprocess.run(["git", "add", filename], cwd=path, capture_output=True, check=True)
    subprocess.run(
        ["git", "commit", "-m", f"Add {filename}"],
        cwd=path, capture_output=True, check=True,
    )
    return path


def hermetic_env(config_home, **overrides):
    """Use a fixture-owned config directory and optional caller overrides."""
    return {**os.environ, "XDG_CONFIG_HOME": str(config_home), **overrides}
