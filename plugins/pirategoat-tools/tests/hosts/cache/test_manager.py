"""Tests for ecosystem cache manager."""

import os
import subprocess
from pathlib import Path
from unittest import mock

import pytest

from hosts.cache import manager
from hosts.cache.manager import (
    cache_dir_for, update_host, list_hosts,
)


@pytest.fixture
def wordpress_slot(tmp_path, monkeypatch):
    cache_home = tmp_path / "xdg-cache"
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_CACHE_HOME", str(cache_home))
    return cache_home / "pirategoat" / "ecosystem" / "wordpress" / "latest"


def _commit_all(slot: Path, message: str) -> str:
    """Commit everything in the slot; returns the new HEAD sha."""
    subprocess.run(["git", "-C", str(slot), "add", "."], check=True)
    subprocess.run(
        ["git", "-C", str(slot), "-c", "user.email=test@example.com", "-c", "user.name=Test",
         "commit", "-q", "-m", message],
        check=True,
    )
    return subprocess.run(
        ["git", "-C", str(slot), "rev-parse", "HEAD"], check=True, capture_output=True, text=True,
    ).stdout.strip()


def _init_slot(slot: Path, version_file: str, content: str) -> str:
    """A real git repo in the slot with the version file committed; returns its HEAD sha."""
    slot.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", "-b", "trunk", str(slot)], check=True)
    (slot / version_file).parent.mkdir(parents=True, exist_ok=True)
    (slot / version_file).write_text(content)
    (slot / ".last_updated").write_text("1788552248")
    return _commit_all(slot, "seed")


def test_slot_identity_reads_commit_version_and_refresh(isolated_host_env, monkeypatch):
    from hosts.cache.manager import slot_identity

    monkeypatch.setenv("GIT_AUTHOR_DATE", "2026-09-04T18:35:44Z")
    monkeypatch.setenv("GIT_COMMITTER_DATE", "2026-09-04T18:35:44Z")
    slot = cache_dir_for("wordpress")
    sha = _init_slot(slot, "src/wp-includes/version.php", "<?php\n$wp_version = '7.2-alpha-63166-src';\n")

    identity = slot_identity("wordpress")

    assert identity["present"] is True
    assert identity["commit"] == sha
    assert "branch" not in identity
    assert identity["commit_date"] == "2026-09-04T18:35:44Z"
    assert identity["version"] == "7.2-alpha-63166-src"
    assert identity["refreshed"] == "2026-09-04T20:04:08Z"


def test_slot_identity_reads_version_from_the_captured_commit_during_a_refresh(isolated_host_env, monkeypatch):
    from hosts.cache import manager

    slot = cache_dir_for("wordpress")
    first_sha = _init_slot(slot, "src/wp-includes/version.php", "<?php\n$wp_version = '7.2-alpha-a';\n")
    (slot / "src/wp-includes/version.php").write_text("<?php\n$wp_version = '7.2-alpha-b';\n")
    refreshed_sha = _commit_all(slot, "refresh")
    subprocess.run(["git", "-C", str(slot), "reset", "--hard", "-q", first_sha], check=True)

    from hosts import identity as identity_module

    real_git_read = identity_module.git_read

    def read_and_refresh(target, *args):
        value = real_git_read(target, *args)
        if args[0] == "log":  # the commit was just captured; the refresh lands now
            subprocess.run(["git", "-C", str(slot), "reset", "--hard", "-q", refreshed_sha], check=True)
        return value

    monkeypatch.setattr(identity_module, "git_read", read_and_refresh)

    identity = manager.slot_identity("wordpress")

    assert identity["commit"] == first_sha
    assert identity["version"] == "7.2-alpha-a"


def test_slot_identity_ignores_an_uncommitted_version_change(isolated_host_env):
    from hosts.cache import manager

    slot = cache_dir_for("wordpress")
    _init_slot(slot, "src/wp-includes/version.php", "<?php\n$wp_version = '7.2-alpha-a';\n")
    (slot / "src/wp-includes/version.php").write_text("<?php\n$wp_version = '7.2-alpha-b';\n")

    identity = manager.slot_identity("wordpress")

    assert identity["version"] == "7.2-alpha-a"


def test_slot_identity_is_all_none_when_nothing_can_be_read(isolated_host_env):
    from hosts.cache.manager import slot_identity

    assert slot_identity("wordpress") == {
        "present": False,
        "commit": None,
        "commit_date": None,
        "version": None,
        "refreshed": None,
    }

    slot = cache_dir_for("wordpress")
    slot.mkdir(parents=True)
    identity = slot_identity("wordpress")

    assert identity["present"] is True
    assert identity["commit"] is None
    assert identity["version"] is None


def test_slot_identity_reads_a_version_file_with_invalid_utf8(isolated_host_env):
    """git prints the file's bytes as they are; a stray byte elsewhere in the
    file must not hide the version."""
    from hosts.cache.manager import slot_identity

    slot = cache_dir_for("wordpress")
    _init_slot(slot, "src/wp-includes/version.php", "<?php\n$wp_version = '6.9';\n")
    (slot / "src/wp-includes/version.php").write_bytes(b"<?php\n$wp_version = '6.9';\n// \xff\n")
    _commit_all(slot, "bytes")

    assert slot_identity("wordpress")["version"] == "6.9"


def test_slot_identity_reports_no_refresh_without_a_readable_marker(wordpress_slot, cache_clock):
    """Identity needs a marker, while the freshness check can use the slot's mtime."""
    wordpress_slot.mkdir(parents=True)
    assert manager.slot_identity("wordpress")["refreshed"] is None

    # Reading a directory as a file fails even for a privileged runner.
    marker = wordpress_slot / ".last_updated"
    marker.mkdir()
    assert manager.slot_identity("wordpress")["refreshed"] is None

    slot_mtime = cache_clock - 1800
    marker_mtime = cache_clock - 2 * 86400
    os.utime(wordpress_slot, (slot_mtime, slot_mtime))
    os.utime(marker, (marker_mtime, marker_mtime))
    with mock.patch("hosts.cache.manager.subprocess.run") as git:
        result = manager.ensure_fresh("wordpress")

    assert result["action"] == "fresh"
    assert result["ok"] is True
    git.assert_not_called()


def test_list_hosts_carries_the_identity(isolated_host_env):
    sha = _init_slot(cache_dir_for("wordpress"), "src/wp-includes/version.php", "<?php\n$wp_version = '7.2';\n")

    rows = {row["name"]: row for row in list_hosts()}

    assert rows["wordpress"]["identity"]["commit"] == sha
    assert rows["woocommerce"]["identity"] is None
    assert rows["wordpress"]["present"] is True
    assert rows["woocommerce"]["present"] is False


def test_cache_dir_uses_ecosystem_namespace(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("XDG_CACHE_HOME", raising=False)
    d = cache_dir_for("wordpress")
    assert str(d).endswith(".cache/pirategoat/ecosystem/wordpress/latest")


def test_cache_dir_honors_xdg_cache_home(tmp_path, monkeypatch):
    xdg_root = tmp_path / "xdg-cache"
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_CACHE_HOME", str(xdg_root))
    d = cache_dir_for("wordpress")
    assert d == xdg_root / "pirategoat" / "ecosystem" / "wordpress" / "latest"


def test_update_host_clones_when_missing(wordpress_slot, cache_clock):
    with mock.patch("hosts.cache.manager.subprocess.run") as m_run:
        m_run.return_value = subprocess.CompletedProcess(args=[], returncode=0, stdout="", stderr="")
        result = update_host("wordpress")
    assert result["action"] == "cloned"
    # First positional arg of subprocess.run is the cmd list
    cmd = m_run.call_args[0][0]
    assert cmd[0] == "git"
    assert "clone" in cmd
    assert cmd[-1] == str(wordpress_slot)
    assert (wordpress_slot / ".last_updated").read_text() == str(cache_clock)


def test_update_host_pulls_when_present(wordpress_slot, cache_clock):
    (wordpress_slot / ".git").mkdir(parents=True)
    with mock.patch("hosts.cache.manager.subprocess.run") as m_run:
        m_run.return_value = subprocess.CompletedProcess(args=[], returncode=0, stdout="", stderr="")
        result = update_host("wordpress")
    assert result["action"] == "pulled"


def test_update_host_handles_git_timeout(monkeypatch, tmp_path):
    from hosts.cache import manager

    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))

    def fake_run(*args, **kwargs):
        raise subprocess.TimeoutExpired(cmd=args[0], timeout=kwargs.get("timeout"))

    monkeypatch.setattr(manager.subprocess, "run", fake_run)
    result = manager.update_host("wordpress")
    assert result["ok"] is False
    assert "timed out" in result["stderr"].lower() or "timeout" in result["stderr"].lower()


def test_update_host_handles_git_not_found(monkeypatch, tmp_path):
    from hosts.cache import manager

    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))

    def fake_run(*args, **kwargs):
        raise FileNotFoundError("No such file or directory: 'git'")

    monkeypatch.setattr(manager.subprocess, "run", fake_run)
    result = manager.update_host("wordpress")
    assert result["ok"] is False
    assert "git" in result["stderr"].lower() or "not found" in result["stderr"].lower()


def test_ensure_fresh_no_op_when_within_window(wordpress_slot, cache_clock):
    """Slot exists with recent .last_updated marker → no git call."""
    wordpress_slot.mkdir(parents=True)
    (wordpress_slot / ".last_updated").write_text(str(cache_clock - 1800))

    with mock.patch("hosts.cache.manager.subprocess.run") as git:
        result = manager.ensure_fresh("wordpress")

    assert result["action"] == "fresh"
    assert result["ok"] is True
    git.assert_not_called()


def test_ensure_fresh_calls_update_when_slot_missing(tmp_path, monkeypatch):
    """Slot doesn't exist → ensure_fresh calls update_host."""
    from hosts.cache import manager

    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))
    update_calls = []

    def fake_update(name):
        update_calls.append(name)
        return {"name": name, "action": "cloned", "ok": True, "stderr": ""}

    monkeypatch.setattr(manager, "update_host", fake_update)
    result = manager.ensure_fresh("wordpress")
    assert update_calls == ["wordpress"]
    assert result["action"] == "cloned"


def test_ensure_fresh_calls_update_when_slot_stale(wordpress_slot, cache_clock):
    """Refresh after the caller's one-hour TTL even within the default day."""
    (wordpress_slot / ".git").mkdir(parents=True)
    marker = wordpress_slot / ".last_updated"
    marker.write_text(str(cache_clock - 7200))

    with mock.patch("hosts.cache.manager.subprocess.run") as git:
        git.return_value = subprocess.CompletedProcess(args=[], returncode=0, stdout="", stderr="")
        result = manager.ensure_fresh("wordpress", max_age_seconds=3600)

    assert result["action"] == "pulled"
    assert marker.read_text() == str(cache_clock)


