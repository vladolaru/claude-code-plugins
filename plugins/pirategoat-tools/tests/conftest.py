"""Shared test fixtures and helpers for pirategoat-tools tests."""

import importlib.util
import os
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

TESTS_DIR = Path(__file__).resolve().parent
FIXTURES_DIR = TESTS_DIR / "fixtures"
SCRIPTS_DIR = TESTS_DIR.parent / "scripts"

# Add scripts/ to sys.path so `from review.agent.output import ...` resolves
# to scripts/review/ (not tests/review/). Must happen before test collection
# caches the test package as `review`.
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

# Add tests/ so `from helpers... import ...` resolves for a module collected
# on its own. Pytest loads this conftest before any module under it, so no
# test file needs its own insert; a file that carries one is only masking
# the absence of this line for whichever file is collected first without it.
if str(TESTS_DIR) not in sys.path:
    sys.path.insert(0, str(TESTS_DIR))

PIPELINE_SCRIPT_PATH = Path(__file__).resolve().parent.parent / "scripts" / "review" / "pipeline.py"

# Tests commit in throwaway repositories. A developer's global
# `commit.gpgsign` would route every one of those commits through the
# machine's signer (1Password's `op-ssh-sign` here), which blocks waiting
# for an authorization nobody is present to give and hangs the suite at the
# first commit. Git reads this environment as configuration in front of the
# global file, every subprocess the tests spawn inherits it, and no user
# configuration is touched.
os.environ.setdefault("GIT_CONFIG_COUNT", "1")
os.environ.setdefault("GIT_CONFIG_KEY_0", "commit.gpgsign")
os.environ.setdefault("GIT_CONFIG_VALUE_0", "false")


@pytest.fixture(autouse=True, scope="session")
def _isolate_telemetry_logs(tmp_path_factory):
    """Redirect telemetry logs to a temp dir so tests never pollute ~/.pirategoat-tools/logs/."""
    log_dir = str(tmp_path_factory.mktemp("telemetry-logs"))
    with pytest.MonkeyPatch.context() as mp:
        mp.setenv("PIRATEGOAT_TELEMETRY_LOG_DIR", log_dir)
        yield


def _load_pipeline_module():
    spec = importlib.util.spec_from_file_location("review_pipeline", PIPELINE_SCRIPT_PATH)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture(scope="session")
def pipeline_mod():
    """Load the pipeline compatibility facade shared by all pipeline tests."""
    return _load_pipeline_module()


@pytest.fixture(scope="session")
def orchestration_mod():
    """Session-scoped orchestration module used for caller-local patches."""
    from review import orchestration

    return orchestration


def setup_temp_git_repo(tmp: str, diff_file: Path) -> None:
    """Initialize a caller-owned directory and commit the fixture diff."""
    subprocess.run(["git", "init"], cwd=tmp, capture_output=True, check=True)
    subprocess.run(
        ["git", "config", "user.email", "test@test.com"],
        cwd=tmp, capture_output=True, check=True,
    )
    subprocess.run(
        ["git", "config", "user.name", "Test"],
        cwd=tmp, capture_output=True, check=True,
    )
    subprocess.run(
        ["git", "config", "commit.gpgsign", "false"],
        cwd=tmp, capture_output=True, check=True,
    )

    # Initial commit
    readme = os.path.join(tmp, "README.md")
    with open(readme, "w") as f:
        f.write("# Test Project\n")
    subprocess.run(["git", "add", "."], cwd=tmp, capture_output=True, check=True)
    subprocess.run(
        ["git", "commit", "-m", "initial"],
        cwd=tmp, capture_output=True, check=True,
    )

    # Apply diff
    result = subprocess.run(
        ["git", "apply", str(diff_file)],
        cwd=tmp, capture_output=True, text=True,
    )
    assert result.returncode == 0, (
        f"git apply failed for {diff_file.name}: {result.stderr}"
    )

    subprocess.run(["git", "add", "."], cwd=tmp, capture_output=True, check=True)
    subprocess.run(
        ["git", "commit", "-m", "changes"],
        cwd=tmp, capture_output=True, check=True,
    )


@pytest.fixture(scope="module")
def bootstrap_git_repo():
    """Share one real checkout per diff, including cleanup of failed setups."""
    repos = {}
    with tempfile.TemporaryDirectory(prefix="test-routing-") as root:
        def repo_for_diff(fixture: str | None = None) -> str:
            if fixture is None:
                fixture = "multi-file-realistic.diff"
            if fixture not in repos:
                repo = tempfile.mkdtemp(dir=root)
                setup_temp_git_repo(repo, FIXTURES_DIR / fixture)
                repos[fixture] = repo
            return repos[fixture]

        yield repo_for_diff
