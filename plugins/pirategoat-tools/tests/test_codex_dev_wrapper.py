"""`scripts/codex-pirategoat-tools-dev`: the working tree in Codex, one session.

Codex loads a plugin only from its cache and only when a config file names
it, so the wrapper writes into the Codex home. These tests hold what makes
that safe: it writes a copy and a profile, never `config.toml`, and a session
started without the profile is told nothing about the copy.

Every test runs the real script against a temporary Codex home, with a
stand-in `codex` on PATH that records how it was called.
"""

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
WRAPPER = REPO_ROOT / "scripts" / "codex-pirategoat-tools-dev"
MARKETPLACE = json.loads(
    (REPO_ROOT / ".claude-plugin" / "marketplace.json").read_text()
)["name"]
VERSION = json.loads(
    (REPO_ROOT / "plugins" / "pirategoat-tools" / ".codex-plugin" / "plugin.json").read_text()
)["version"]
PROFILE = "pirategoat-tools-dev"
USER_CONFIG = 'model = "the-users-own"\n'
RELEASE_CONTENT = "released plugin\n"


def _harness(root, wrapper=WRAPPER):
    """A Codex home under `root`, and a function that runs the wrapper
    against it with a stand-in `codex` that writes its argv to a file."""
    codex_home = root / "codex-home"
    codex_home.mkdir()
    (codex_home / "config.toml").write_text(USER_CONFIG)
    bin_dir = root / "bin"
    bin_dir.mkdir()
    argv_file = root / "codex-argv.json"
    fake = bin_dir / "codex"
    fake.write_text(
        "#!/usr/bin/env python3\n"
        "import json, sys\n"
        f"json.dump(sys.argv[1:], open({str(argv_file)!r}, 'w'))\n"
    )
    fake.chmod(0o755)

    def run(*args):
        result = subprocess.run(
            [str(wrapper), *args],
            cwd=root,
            env={
                **os.environ,
                "CODEX_HOME": str(codex_home),
                "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
            },
            capture_output=True,
            text=True,
            timeout=120,
        )
        argv = json.loads(argv_file.read_text()) if argv_file.exists() else None
        return result, argv

    return codex_home, run


@pytest.fixture
def harness(tmp_path):
    return _harness(tmp_path)


@pytest.fixture
def codex_home(harness):
    return harness[0]


@pytest.fixture
def run_wrapper(harness):
    return harness[1]


@pytest.fixture
def released_file(codex_home):
    cache = codex_home / "plugins" / "cache"
    released_file = cache / MARKETPLACE / "pirategoat-tools" / "1.0.0" / "keep.txt"
    released_file.parent.mkdir(parents=True)
    released_file.write_text(RELEASE_CONTENT)
    return released_file


@pytest.fixture(scope="module")
def dev_checkout(tmp_path_factory):
    """Mirror the wrapper and generator inputs without writing into the worktree."""
    checkout = tmp_path_factory.mktemp("dev-checkout")
    marketplace = Path(".claude-plugin/marketplace.json")
    inputs = [
        WRAPPER.relative_to(REPO_ROOT),
        Path("scripts/generate_codex_compat.py"),
        Path(".agents/plugins/marketplace.json"),
        Path("plugins/pirategoat-tools/scripts/review/pipeline.py"),
        marketplace,
    ]
    for plugin in json.loads((REPO_ROOT / marketplace).read_text())["plugins"]:
        inputs.extend(
            Path(plugin["source"]) / relative
            for relative in (
                ".codex-plugin/plugin.json", "commands", "skills", "codex-skills", "hooks/hooks.json",
            )
        )
    for relative in inputs:
        source = REPO_ROOT / relative
        destination = checkout / relative
        if source.is_symlink() or source.is_file():
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, destination, follow_symlinks=False)
        elif source.is_dir():
            shutil.copytree(
                source, destination, symlinks=True,
                ignore=shutil.ignore_patterns(
                    "__pycache__", ".pytest_cache", ".DS_Store", ".venv", "node_modules", ".git",
                ),
            )

    cache = checkout / "plugins" / "pirategoat-tools" / "scripts" / "__pycache__"
    cache.mkdir()
    (cache / "dev-wrapper-probe.pyc").write_bytes(b"cache entry")
    return checkout


@pytest.fixture(scope="module")
def first_run(tmp_path_factory, dev_checkout):
    """(Codex home, result, argv) of one run into an untouched Codex home,
    shared by the tests that only read what it left: each run copies the
    whole plugin."""
    wrapper = dev_checkout / "scripts" / WRAPPER.name
    codex_home, run = _harness(tmp_path_factory.mktemp("first-run"), wrapper)
    return (codex_home, *run("exec", "review this branch"))


def _copy(codex_home):
    return (
        codex_home / "plugins" / "cache" / f"{MARKETPLACE}-dev" / "pirategoat-tools"
    )


def test_starts_codex_with_the_profile_and_passes_arguments_through(first_run):
    _, result, argv = first_run
    assert result.returncode == 0, result.stderr
    assert argv == [
        "--profile",
        PROFILE,
        "--no-daemon",
        "--dangerously-bypass-approvals-and-sandbox",
        "exec",
        "review this branch",
    ]


def test_the_profile_enables_the_copy_and_disables_the_release(first_run):
    codex_home = first_run[0]
    profile = (codex_home / f"{PROFILE}.config.toml").read_text()
    assert (
        f'[plugins."pirategoat-tools@{MARKETPLACE}-dev"]\nenabled = true' in profile
    )
    assert f'[plugins."pirategoat-tools@{MARKETPLACE}"]\nenabled = false' in profile


def test_the_users_config_is_never_written(first_run):
    """A plain `codex` reads only config.toml. While that file does not name
    the copy, Codex does not count the copy as installed."""
    codex_home = first_run[0]
    assert (codex_home / "config.toml").read_text() == USER_CONFIG


def test_the_copy_is_the_working_tree_under_the_manifests_version(first_run, dev_checkout):
    codex_home = first_run[0]
    copy = _copy(codex_home) / VERSION
    source = dev_checkout / "plugins" / "pirategoat-tools"
    assert (copy / ".codex-plugin" / "plugin.json").is_file()
    assert (copy / "codex-skills" / "pr-review" / "SKILL.md").read_text() == (
        source / "codex-skills" / "pr-review" / "SKILL.md"
    ).read_text()
    assert not list(copy.rglob("__pycache__"))
    assert f"source: {source}" in (copy / ".dev-source").read_text()


def test_a_copy_left_by_another_version_or_run_is_replaced(run_wrapper, codex_home, released_file):
    """Two version directories would give Codex two versions to choose from,
    and a file the working tree no longer has would still be loaded.
    The released install must survive replacing the development copy."""
    older = _copy(codex_home) / "0.0.1"
    older.mkdir(parents=True)
    (older / "left-over.txt").write_text("x")
    removed = _copy(codex_home) / VERSION / "commands" / "removed-command.md"
    removed.parent.mkdir(parents=True)
    removed.write_text("x")

    run_wrapper()

    assert [path.name for path in _copy(codex_home).iterdir()] == [VERSION]
    assert not removed.exists()
    assert released_file.read_text() == RELEASE_CONTENT


def test_a_second_profile_is_refused_before_anything_is_written(run_wrapper, codex_home):
    result, argv = run_wrapper("--profile", "mine")
    assert result.returncode == 1
    assert "takes only one" in result.stderr
    assert argv is None
    assert not (codex_home / f"{PROFILE}.config.toml").exists()
    assert not (codex_home / "plugins").exists()


def test_clean_removes_the_copy_and_the_profile_and_nothing_else(run_wrapper, codex_home, released_file):
    cache = codex_home / "plugins" / "cache"
    dev_cache = cache / f"{MARKETPLACE}-dev"
    installed = dev_cache / "pirategoat-tools" / VERSION
    installed.mkdir(parents=True)
    (installed / ".dev-source").write_text("source: development checkout\n")
    profile = codex_home / f"{PROFILE}.config.toml"
    profile.write_text(f'[plugins."pirategoat-tools@{MARKETPLACE}-dev"]\nenabled = true\n')

    result, argv = run_wrapper("--clean")

    assert result.returncode == 0, result.stderr
    assert argv is None
    assert not dev_cache.exists()
    assert not profile.exists()
    assert released_file.read_text() == RELEASE_CONTENT
    assert (codex_home / "config.toml").read_text() == USER_CONFIG


def test_a_missing_codex_home_is_refused(run_wrapper, codex_home):
    (codex_home / "config.toml").unlink()
    codex_home.rmdir()
    result, argv = run_wrapper()
    assert result.returncode == 1
    assert "no Codex home" in result.stderr
    assert argv is None
