"""Shared pytest fixtures and helpers for the yoloing-safe test suite."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path

import pytest


SCRIPT = str(Path(__file__).resolve().parent.parent / "scripts" / "pre-tool-use-safety.py")
REPO_ROOT = Path(__file__).resolve().parents[3]
SCENARIOS_DIR = Path(__file__).resolve().parent / "scenarios"


@pytest.fixture
def hook(monkeypatch):
    """Import the hook script with defaults for direct detector assertions."""
    monkeypatch.setenv("YOLOING_SAFE_CONFIG_PATH", os.devnull)
    spec = spec_from_file_location("safety_hook", SCRIPT)
    mod = module_from_spec(spec)
    with monkeypatch.context() as import_paths:
        import_paths.setenv("YOLOING_SAFE_PROFILE", "0")
        import_paths.syspath_prepend(str(Path(SCRIPT).parent))
        spec.loader.exec_module(mod)
    return mod


def get_detect(hook, rule_id):
    """Get the resolved detector function for a rule."""
    return hook.RULES[rule_id]["_detect"]


def run_hook(tool_name, tool_input, *, config_path=os.devnull, turn_id=None):
    """Run the real hook with an inert tool request as JSON."""
    payload = {"tool_name": tool_name, "tool_input": tool_input}
    if turn_id is not None:
        payload["turn_id"] = turn_id
    return run_hook_input(json.dumps(payload), config_path=config_path)


def run_hook_input(stdin_text, *, config_path=os.devnull):
    """Run the real hook with controlled defaults, including for invalid input."""
    return subprocess.run(
        [sys.executable, SCRIPT],
        input=stdin_text,
        capture_output=True,
        text=True,
        timeout=5,
        cwd=REPO_ROOT,
        env={
            **os.environ,
            "YOLOING_SAFE_CONFIG_PATH": str(config_path),
            "YOLOING_SAFE_PROFILE": "0",
        },
    )


def assert_hook_allowed(result, description):
    """A silent exit zero is the hook's allow response."""
    assert result.returncode == 0, f"{description}: exit {result.returncode}, stderr: {result.stderr}"
    assert not result.stdout.strip(), f"{description}: unexpected stdout: {result.stdout}"
    assert not result.stderr.strip(), f"{description}: unexpected stderr: {result.stderr}"


def assert_hook_asked(result, description):
    """A confirmation exits zero and returns permissionDecision: ask."""
    assert result.returncode == 0, f"{description}: exit {result.returncode}, stderr: {result.stderr}"
    try:
        decision = json.loads(result.stdout)["hookSpecificOutput"]["permissionDecision"]
    except (ValueError, KeyError, TypeError):
        pytest.fail(f"{description}: malformed confirmation output: {result.stdout!r}")
    assert decision == "ask", f"{description}: expected permissionDecision: ask, got {decision!r}"


def load_scenarios(filename):
    """Load one JSON scenario file from the test scenario directory."""
    return json.loads((SCENARIOS_DIR / filename).read_text())
