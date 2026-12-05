"""CLI tests for ecosystem_cache.py."""

import json
import subprocess
import sys
from pathlib import Path

import pytest

from hosts import ecosystem_cache

SCRIPTS = (Path(__file__).parent.parent.parent / "scripts").resolve()


def test_cli_runs_from_absolute_script_path_without_pythonpath(tmp_path, isolated_host_env):
    repo = tmp_path / "repo"
    repo.mkdir()
    result = subprocess.run(
        [
            sys.executable,
            str(SCRIPTS / "hosts" / "ecosystem_cache.py"),
            "--list",
        ],
        capture_output=True, text=True, cwd=repo, env=isolated_host_env, timeout=30,
    )

    assert result.returncode == 0, result.stderr
    payload = json.loads(result.stdout)
    assert payload["action"] == "list"
    assert sorted(payload["hosts"], key=lambda row: row["name"]) == [
        {
            "name": name, "path": str(tmp_path / "xdg/pirategoat/ecosystem" / name / "latest"),
            "present": False, "last_updated": None, "identity": None,
        }
        for name in ("woocommerce", "wordpress")
    ]


def test_verify_runs_without_error(tmp_path, isolated_host_env, cache_clock, capsys):
    wordpress_slot = tmp_path / "xdg/pirategoat/ecosystem/wordpress/latest"
    wordpress_slot.mkdir(parents=True)
    stale_at = cache_clock - 31 * 86400
    (wordpress_slot / ".last_updated").write_text(str(stale_at))

    rc = ecosystem_cache.main(["--verify"])

    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["action"] == "verify"
    assert sorted(payload["hosts"], key=lambda row: row["name"]) == [
        {"name": "woocommerce", "present": False, "stale": False, "last_updated": None},
        {"name": "wordpress", "present": True, "stale": True, "last_updated": stale_at},
    ]


def test_missing_subcommand_errors():
    with pytest.raises(SystemExit) as exc:
        ecosystem_cache.main([])

    assert exc.value.code == 2  # argparse's mutually-exclusive-group error


def test_ecosystem_cache_cli_unknown_host_returns_structured_error(isolated_host_env, capsys):
    rc = ecosystem_cache.main(["--update", "--host", "not-a-real-host"])
    assert rc == 2
    data = json.loads(capsys.readouterr().out)
    assert data["status"] == "error"
    assert "unknown ecosystem host" in data["error"]
    assert "not-a-real-host" in data["error"]
