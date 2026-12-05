"""Shared fixtures for host-context tests."""

import os
from types import SimpleNamespace

import pytest


@pytest.fixture
def make_repo(tmp_path):
    """Create a repo dir with specified files. Returns the repo path."""
    def _make(files: dict[str, str]):
        repo = tmp_path / "repo"
        repo.mkdir()
        for rel_path, content in files.items():
            full = repo / rel_path
            full.parent.mkdir(parents=True, exist_ok=True)
            full.write_text(content)
        return repo
    return _make


@pytest.fixture
def isolated_host_env(tmp_path, monkeypatch):
    """Keep the CLI's in-process and child lookups inside the test directory."""
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "xdg"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))
    child_env = dict(os.environ)
    child_env.pop("PYTHONPATH", None)
    return child_env


@pytest.fixture
def cache_clock(monkeypatch):
    from hosts.cache import manager

    now = 1_800_000_000
    monkeypatch.setattr(manager, "time", SimpleNamespace(time=lambda: now))
    return now
