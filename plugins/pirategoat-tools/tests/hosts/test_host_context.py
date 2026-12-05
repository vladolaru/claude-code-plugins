"""Tests for the host_context.py CLI."""

import json
import subprocess
import sys
from pathlib import Path

import pytest

from hosts import host_context

PLUGIN_SCRIPTS = (
    Path(__file__).parent.parent.parent / "scripts"
).resolve()


def test_cli_runs_from_absolute_script_path_without_pythonpath(tmp_path, isolated_host_env):
    """Standalone invocation should work from the repo being reviewed."""
    repo = tmp_path / "repo"
    repo.mkdir()
    outdir = tmp_path / "out"
    assert not outdir.exists()
    result = subprocess.run(
        [
            sys.executable,
            str(PLUGIN_SCRIPTS / "hosts" / "host_context.py"),
            "--repo", str(repo),
            "--output-dir", str(outdir),
        ],
        capture_output=True, text=True, cwd=repo, env=isolated_host_env, timeout=30,
    )

    assert result.returncode == 0, result.stderr
    data = json.loads((outdir / "host-context.json").read_text())
    assert data["version"] == 1
    assert data["resolved"] == []
    assert data["unresolved"] == []
    assert data["banner"] is None
    assert json.loads(result.stdout) == data
    assert json.loads((outdir / "review-context.json").read_text()) == {"host_context": data}


def test_cli_writes_host_context_into_review_context(tmp_path, isolated_host_env):
    repo = tmp_path / "repo"
    repo.mkdir()
    plugin = tmp_path / "woocommerce"
    plugin.mkdir()
    config_dir = repo / ".pirategoat"
    config_dir.mkdir()
    (config_dir / "config.json").write_text(json.dumps({
        "hosts": {
            "runtime": [
                {"name": "woocommerce", "path": "../woocommerce"},
            ],
        },
    }))
    outdir = tmp_path / "out"
    outdir.mkdir()
    (outdir / "review-context.json").write_text(json.dumps({
        "version": 1,
        "git": {"head_ref": "feature"},
    }))

    rc = host_context.main(["--repo", str(repo), "--output-dir", str(outdir)])

    assert rc == 0
    review_context = json.loads((outdir / "review-context.json").read_text())
    assert review_context["git"]["head_ref"] == "feature"
    assert review_context["host_context"]["resolved"][0]["name"] == "woocommerce"
    assert review_context["host_context"]["resolved"][0]["path"] == str(plugin)


def test_cli_missing_args_errors(capsys):
    with pytest.raises(SystemExit) as exc:
        host_context.main([])
    assert exc.value.code == 2  # argparse's required-argument error
    stderr = capsys.readouterr().err
    assert "--repo" in stderr or "required" in stderr.lower()
