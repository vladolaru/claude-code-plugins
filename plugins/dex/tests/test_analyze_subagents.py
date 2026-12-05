"""
Tests for the sub-agent behavior analyzer — deterministic, no model calls.

Validates:
- Project directory resolution and hash derivation
- Session discovery and trace file filtering
- JSONL trace parsing (valid, malformed, missing fields)
- Agent type detection from prompt keywords
- Pattern detection for each anti-pattern code
- Duration computation from ISO timestamps
- Output formatting with expected sections and markers
- Integration: subprocess invocation against fixture directory
"""

import importlib.util
import json
import os
import shutil
import subprocess
import sys
from collections import Counter
from pathlib import Path

import pytest

# ---------------------------------------------------------------------------
# Script import via importlib (no package structure)
# ---------------------------------------------------------------------------
TESTS_DIR = Path(__file__).resolve().parent
PLUGIN_ROOT = TESTS_DIR.parent
SCRIPT_PATH = PLUGIN_ROOT / "scripts" / "analyze-subagents.py"
FIXTURES_DIR = TESTS_DIR / "fixtures"

spec = importlib.util.spec_from_file_location("analyze_subagents", str(SCRIPT_PATH))
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)

resolve_project_dir = mod.resolve_project_dir
find_latest_session = mod.find_latest_session
find_subagent_traces = mod.find_subagent_traces
parse_trace = mod.parse_trace
detect_agent_type = mod.detect_agent_type
detect_patterns = mod.detect_patterns
format_output = mod.format_output
_compute_duration_seconds = mod._compute_duration_seconds


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _fixture(name: str) -> Path:
    """Return path to a fixture file."""
    return FIXTURES_DIR / name


# =============================================================================
# TestResolveProjectDir
# =============================================================================


class TestResolveProjectDir:
    """resolve_project_dir derives hash and validates directory."""

    def test_direct_derivation(self, tmp_path, monkeypatch):
        """Hash derived from path should resolve when directory exists."""
        fake_projects = tmp_path / "projects"
        monkeypatch.setattr(mod, "CLAUDE_PROJECTS_DIR", fake_projects)

        # A one-component absolute path has no leading hyphen in its encoded
        # directory name, so it cannot resolve through a suffix match.
        encoded_project = fake_projects / "dex-audit-project"
        encoded_project.mkdir(parents=True)

        assert resolve_project_dir("/dex-audit-project") == encoded_project

    def test_fallback_scan(self, tmp_path, monkeypatch):
        """When direct hash fails, should scan for suffix match."""
        fake_projects = tmp_path / "projects"
        monkeypatch.setattr(mod, "CLAUDE_PROJECTS_DIR", fake_projects)

        fallback_project = fake_projects / "some-prefix-myproject"
        fallback_project.mkdir(parents=True)

        # Project dir that won't match direct hash but has name "myproject"
        project_dir = tmp_path / "other" / "myproject"
        project_dir.mkdir(parents=True)

        assert resolve_project_dir(str(project_dir)) == fallback_project

    def test_nonexistent_exits(self, tmp_path, monkeypatch, capsys):
        """Should exit 1 when no matching directory exists."""
        fake_projects = tmp_path / "projects"
        fake_projects.mkdir()
        monkeypatch.setattr(mod, "CLAUDE_PROJECTS_DIR", fake_projects)

        with pytest.raises(SystemExit) as exc_info:
            resolve_project_dir("/nonexistent/path/to/project")
        assert exc_info.value.code == 1
        assert capsys.readouterr().err == (
            "Error: Could not resolve project dir '/nonexistent/path/to/project' "
            "to a Claude projects directory\n"
        )


# =============================================================================
# TestFindLatestSession
# =============================================================================


class TestFindLatestSession:
    """find_latest_session picks most recent session with subagents."""

    def test_picks_most_recent(self, tmp_path):
        """Should select the session with the newest .jsonl mtime."""
        for session_id, mtime in [("session-old", 1_700_000_000), ("session-new", 1_700_000_100)]:
            session_file = tmp_path / f"{session_id}.jsonl"
            session_file.touch()
            os.utime(session_file, (mtime, mtime))
            subagents_dir = tmp_path / session_id / "subagents"
            subagents_dir.mkdir(parents=True)
            (subagents_dir / "agent-test.jsonl").touch()

        assert find_latest_session(tmp_path) == "session-new"

    def test_requires_subagents_dir(self, tmp_path):
        """Sessions without subagents/ dir should be ignored."""
        project_path = tmp_path
        (project_path / "no-subagents.jsonl").write_text("")

        result = find_latest_session(project_path)
        assert result == ""

    def test_requires_nonempty_subagents(self, tmp_path):
        """Sessions with empty subagents/ dir should be ignored."""
        project_path = tmp_path
        sid = "empty-session"
        (project_path / f"{sid}.jsonl").write_text("")
        (project_path / sid / "subagents").mkdir(parents=True)

        result = find_latest_session(project_path)
        assert result == ""


# =============================================================================
# TestFindSubagentTraces
# =============================================================================


class TestFindSubagentTraces:
    """find_subagent_traces filters compact agents and handles edge cases."""

    def test_filters_compact_agents(self, tmp_path):
        """Return every user trace and count the excluded compact traces."""
        subagents_dir = tmp_path / "test-session" / "subagents"
        subagents_dir.mkdir(parents=True)
        for name in (
            "agent-basic.jsonl",
            "agent-bash-heavy.jsonl",
            "agent-with-errors.jsonl",
            "agent-acompact-test.jsonl",
        ):
            (subagents_dir / name).touch()

        traces, filtered = find_subagent_traces(tmp_path, "test-session")
        assert sorted(trace.name for trace in traces) == [
            "agent-bash-heavy.jsonl",
            "agent-basic.jsonl",
            "agent-with-errors.jsonl",
        ]
        assert filtered == 1

    def test_missing_subagents_dir(self, tmp_path):
        """Missing subagents directory should return empty list."""
        traces, filtered = find_subagent_traces(tmp_path, "nonexistent")
        assert traces == []
        assert filtered == 0

    def test_empty_subagents_dir(self, tmp_path):
        """Empty subagents directory should return empty list."""
        sa_dir = tmp_path / "empty-session" / "subagents"
        sa_dir.mkdir(parents=True)

        traces, filtered = find_subagent_traces(tmp_path, "empty-session")
        assert traces == []
        assert filtered == 0


# =============================================================================
# TestParseTrace
# =============================================================================


class TestParseTrace:
    """parse_trace extracts structured data from JSONL fixtures."""

    def test_basic_trace(self):
        """Basic fixture: extracts prompt, model, tool calls, tokens."""
        data = parse_trace(_fixture("agent-basic.jsonl"))
        assert data["agent_id"] == "basic"
        assert "sonnet" in data["model"]
        assert "Explore" in data["initial_prompt"]
        assert data["tool_calls"]["Read"] == 1
        assert data["total_input_tokens"] == 500
        assert data["total_output_tokens"] == 200
        assert data["first_timestamp"] == "2026-02-14T10:00:00Z"
        assert data["last_timestamp"] == "2026-02-14T10:00:10Z"

    def test_bash_heavy_trace(self):
        """Bash-heavy fixture: 6 Bash calls, no Read/Grep."""
        data = parse_trace(_fixture("agent-bash-heavy.jsonl"))
        assert data["tool_calls"]["Bash"] == 6
        assert "Read" not in data["tool_calls"]
        assert len(data["bash_commands"]) == 6
        assert "find . -name '*.json'" in data["bash_commands"]

    def test_repeated_reads_trace(self):
        """Repeated-reads fixture: same file read 4 times."""
        data = parse_trace(_fixture("agent-repeated-reads.jsonl"))
        assert data["tool_calls"]["Read"] == 4
        assert len(data["read_paths"]) == 4
        assert all(p == "plugins/dex/commands/sharpen.md" for p in data["read_paths"])

    def test_error_trace(self):
        """Error fixture: detects is_error tool results."""
        data = parse_trace(_fixture("agent-with-errors.jsonl"))
        assert data["tool_errors"] == 1
        assert data["tool_calls"]["Bash"] == 1
        assert data["tool_calls"]["Read"] == 1

    def test_malformed_trace(self, capsys):
        """Warn about each malformed line and preserve the valid records."""
        data = parse_trace(_fixture("agent-malformed.jsonl"))
        assert data["agent_id"] == "malformed"
        # Should still get data from valid lines
        assert data["tool_calls"]["Glob"] == 1
        assert data["initial_prompt"] == "Do something"
        assert data["total_input_tokens"] == 300
        assert data["total_output_tokens"] == 100
        assert capsys.readouterr().err.splitlines() == [
            "Warning: Skipping unparseable line 2 in agent-malformed.jsonl",
            "Warning: Skipping unparseable line 4 in agent-malformed.jsonl",
        ]

    def test_empty_file(self, tmp_path):
        """Empty trace file should return default structure."""
        empty = tmp_path / "agent-empty.jsonl"
        empty.write_text("")

        data = parse_trace(empty)
        assert data["agent_id"] == "empty"
        assert sum(data["tool_calls"].values()) == 0
        assert data["initial_prompt"] == ""

    def test_initial_prompt_string_content(self, tmp_path):
        """User message with string content (not list) should be handled."""
        trace = tmp_path / "agent-string.jsonl"
        trace.write_text(json.dumps({
            "type": "message",
            "message": {"role": "user", "content": "plain string prompt"},
        }) + "\n")

        data = parse_trace(trace)
        assert data["initial_prompt"] == "plain string prompt"


# =============================================================================
# TestDetectAgentType
# =============================================================================


class TestDetectAgentType:
    """detect_agent_type uses keyword heuristics."""

    @pytest.mark.parametrize(
        "prompt,expected",
        [
            ("Explore the codebase for Python files", "Explore"),
            ("Review the pull request changes", "Review"),
            ("Plan the implementation strategy", "Plan"),
            ("Search for all imports of utils", "Search"),
            ("Test the authentication module", "Test"),
            ("Debug the failing endpoint", "Debug"),
            ("Fix the null pointer error", "Fix"),
            ("Build the Docker image", "Build"),
            ("Document the API endpoints", "Docs"),
            ("Do something generic", "general"),
            ("", "general"),
        ],
    )
    def test_keyword_detection(self, prompt, expected):
        assert detect_agent_type(prompt) == expected

    def test_case_insensitive(self):
        """Keywords should match regardless of case."""
        assert detect_agent_type("EXPLORE the CODEBASE") == "Explore"
        assert detect_agent_type("REVIEW this PR") == "Review"

    def test_first_keyword_wins(self):
        """When multiple keywords match, the first in priority order wins."""
        result = detect_agent_type("review and explore the code")
        assert result == "Explore"


# =============================================================================
# TestDetectPatterns
# =============================================================================


class TestDetectPatterns:
    """detect_patterns identifies behavioral anti-patterns."""

    def test_bash_for_files(self):
        """BASH_FOR_FILES: Bash commands starting with file-op words."""
        data = parse_trace(_fixture("agent-bash-heavy.jsonl"))
        patterns = detect_patterns(data)
        codes = [p["code"] for p in patterns]
        assert "BASH_FOR_FILES" in codes

        bash_pattern = next(p for p in patterns if p["code"] == "BASH_FOR_FILES")
        assert "find" in bash_pattern["message"]
        assert "cat" in bash_pattern["message"]

    def test_high_tool_count(self):
        """HIGH_TOOL_COUNT: flags when total tool calls exceed threshold."""
        data = {
            "tool_calls": Counter({"Read": 15, "Grep": 8, "Bash": 5}),
            "bash_commands": [],
            "read_paths": [],
            "total_input_tokens": 0,
            "total_output_tokens": 0,
            "tool_errors": 0,
        }
        patterns = detect_patterns(data)
        codes = [p["code"] for p in patterns]
        assert "HIGH_TOOL_COUNT" in codes

    def test_repeated_reads(self):
        """REPEATED_READS: same file read 3+ times."""
        data = parse_trace(_fixture("agent-repeated-reads.jsonl"))
        patterns = detect_patterns(data)
        codes = [p["code"] for p in patterns]
        assert "REPEATED_READS" in codes

        repeated = next(p for p in patterns if p["code"] == "REPEATED_READS")
        assert "sharpen.md" in repeated["message"]

    def test_high_token_usage(self):
        """HIGH_TOKEN_USAGE: flags when total tokens exceed threshold."""
        data = {
            "tool_calls": Counter(),
            "bash_commands": [],
            "read_paths": [],
            "total_input_tokens": 80_000,
            "total_output_tokens": 30_000,
            "tool_errors": 0,
        }
        patterns = detect_patterns(data)
        codes = [p["code"] for p in patterns]
        assert "HIGH_TOKEN_USAGE" in codes

    def test_failed_tools(self):
        """FAILED_TOOLS: flags any tool errors."""
        data = parse_trace(_fixture("agent-with-errors.jsonl"))
        patterns = detect_patterns(data)
        codes = [p["code"] for p in patterns]
        assert "FAILED_TOOLS" in codes

    def test_bash_heavy(self):
        """BASH_HEAVY: Bash > 50% of all tool calls."""
        data = parse_trace(_fixture("agent-bash-heavy.jsonl"))
        patterns = detect_patterns(data)
        codes = [p["code"] for p in patterns]
        assert "BASH_HEAVY" in codes

    def test_clean_agent_no_patterns(self):
        """A well-behaved agent should trigger no patterns."""
        data = {
            "tool_calls": Counter({"Read": 3, "Grep": 2, "Glob": 1}),
            "bash_commands": [],
            "read_paths": ["/a.py", "/b.py", "/c.py"],
            "total_input_tokens": 5_000,
            "total_output_tokens": 2_000,
            "tool_errors": 0,
        }
        patterns = detect_patterns(data)
        assert patterns == []

    def test_bash_heavy_below_threshold(self):
        """Bash at exactly 50% should NOT trigger BASH_HEAVY."""
        data = {
            "tool_calls": Counter({"Bash": 5, "Read": 5}),
            "bash_commands": [],
            "read_paths": [],
            "total_input_tokens": 0,
            "total_output_tokens": 0,
            "tool_errors": 0,
        }
        patterns = detect_patterns(data)
        codes = [p["code"] for p in patterns]
        assert "BASH_HEAVY" not in codes


# =============================================================================
# TestFormatOutput
# =============================================================================


class TestFormatOutput:
    """format_output produces structured text with expected sections."""

    def _make_agent_tuple(self, agent_id="test-1", agent_type="Explore",
                          patterns=None, tool_calls=None, tokens=500):
        """Helper to create an (agent_data, type, patterns) tuple."""
        data = {
            "agent_id": agent_id,
            "model": "claude-sonnet-4-5-20250929",
            "initial_prompt": "Test prompt for agent",
            "first_timestamp": "2026-02-14T10:00:00Z",
            "last_timestamp": "2026-02-14T10:00:30Z",
            "tool_calls": tool_calls or Counter({"Read": 5, "Grep": 3}),
            "tool_errors": 0,
            "read_paths": [],
            "bash_commands": [],
            "total_input_tokens": tokens,
            "total_output_tokens": tokens // 2,
        }
        return (data, agent_type, patterns or [])

    def test_contains_filtered_count(self):
        agents = [self._make_agent_tuple()]
        output = format_output("s1", agents, 3)
        assert "filtered 3 compact/system agents" in output

    def test_contains_tool_usage(self):
        agents = [self._make_agent_tuple()]
        output = format_output("s1", agents, 0).splitlines()
        assert "Tool usage:" in output
        assert "  Read: 5, Grep: 3" in output

    def test_contains_patterns(self):
        patterns = [{"code": "BASH_FOR_FILES", "message": "Used Bash for file ops"}]
        agents = [self._make_agent_tuple(patterns=patterns)]
        output = format_output("s1", agents, 0).splitlines()
        assert "Patterns flagged:" in output
        assert "  [BASH_FOR_FILES] Used Bash for file ops" in output

    def test_contains_aggregate_stats(self):
        agents = [
            self._make_agent_tuple(),
            self._make_agent_tuple(
                agent_id="test-2", tool_calls=Counter({"Bash": 8, "Read": 2}), tokens=900,
            ),
        ]
        output = format_output("s1", agents, 0).splitlines()
        assert "Total sub-agent tokens: 2,100" in output
        assert "Total sub-agent tool calls: 18" in output
        assert "Total sub-agent duration: 60s" in output
        assert "Most-used tools: Bash (8), Read (7), Grep (3)" in output

    def test_prompt_truncation(self):
        """Prompts longer than 100 chars should be truncated."""
        prefix = "0123456789" * 10
        data, agent_type, patterns = self._make_agent_tuple()
        data["initial_prompt"] = prefix + " text beyond the limit"

        output = format_output("s1", [(data, agent_type, patterns)], 0).splitlines()
        assert f"Prompt: {prefix}..." in output


# =============================================================================
# TestComputeDurationSeconds
# =============================================================================


class TestComputeDurationSeconds:
    """_compute_duration_seconds parses ISO timestamps and computes deltas."""

    def test_z_suffix_seconds(self):
        """Standard Z-suffix timestamps without fractional seconds."""
        result = _compute_duration_seconds(
            "2026-02-14T10:00:00Z", "2026-02-14T10:00:30Z"
        )
        assert result == 30.0

    def test_z_suffix_fractional(self):
        """Z-suffix timestamps with fractional seconds."""
        result = _compute_duration_seconds(
            "2026-02-14T10:00:00.000Z", "2026-02-14T10:00:05.500Z"
        )
        assert result == 5.5

    def test_empty_first_returns_zero(self):
        """Empty first timestamp returns 0."""
        assert _compute_duration_seconds("", "2026-02-14T10:00:00Z") == 0.0

    def test_empty_last_returns_zero(self):
        """Empty last timestamp returns 0."""
        assert _compute_duration_seconds("2026-02-14T10:00:00Z", "") == 0.0

    def test_both_empty_returns_zero(self):
        """Both empty returns 0."""
        assert _compute_duration_seconds("", "") == 0.0

    def test_reversed_timestamps_clamped_to_zero(self):
        """When last < first, result is clamped to 0 (not negative)."""
        result = _compute_duration_seconds(
            "2026-02-14T10:00:30Z", "2026-02-14T10:00:00Z"
        )
        assert result == 0.0

    def test_garbage_input_returns_zero(self):
        """Unparseable strings return 0 without raising."""
        assert _compute_duration_seconds("garbage", "also garbage") == 0.0

    def test_large_duration(self):
        """Multi-hour gap computes correctly."""
        result = _compute_duration_seconds(
            "2026-02-14T10:00:00Z", "2026-02-14T12:30:00Z"
        )
        assert result == 9000.0  # 2.5 hours

    def test_same_timestamp_returns_zero(self):
        """Identical timestamps produce 0 duration."""
        ts = "2026-02-14T10:00:00Z"
        assert _compute_duration_seconds(ts, ts) == 0.0


# =============================================================================
# TestIntegration
# =============================================================================


class TestIntegration:
    """End-to-end subprocess tests against fixture directory."""

    @pytest.fixture
    def cli_project(self, tmp_path):
        project_dir = tmp_path / "dex's project"
        project_dir.mkdir()
        home = tmp_path / "home"
        encoded_name = "-".join(project_dir.resolve().parts[1:])
        project_traces = home / ".claude" / "projects" / encoded_name
        project_traces.mkdir(parents=True)
        return home, project_dir, project_traces

    def _run_script(self, *args, expect_exit=0, home=None) -> subprocess.CompletedProcess:
        """Run analyze-subagents.py as subprocess."""
        cmd = [sys.executable, str(SCRIPT_PATH), *args]
        env = dict(os.environ, HOME=str(home)) if home is not None else None
        result = subprocess.run(cmd, capture_output=True, text=True, env=env)
        assert result.returncode == expect_exit, (
            f"Expected exit {expect_exit}, got {result.returncode}.\n"
            f"stdout: {result.stdout}\nstderr: {result.stderr}"
        )
        return result

    def test_exit_2_no_data(self, cli_project):
        """Report exit 2 for an empty project and exit 1 for an unresolved one."""
        home, project_dir, _project_traces = cli_project

        result = self._run_script("--project-dir", str(project_dir), home=home, expect_exit=2)

        assert result.stdout == ""
        assert result.stderr == "No sub-agent data found.\n"

        unresolved_project = project_dir.with_name("unresolved-project")
        result = self._run_script("--project-dir", str(unresolved_project), home=home, expect_exit=1)

        assert result.stdout == ""
        assert result.stderr == (
            f"Error: Could not resolve project dir '{unresolved_project}' "
            "to a Claude projects directory\n"
        )

    def test_exit_0_with_fixtures(self, cli_project):
        """Discover the session and analyze both user traces through the CLI."""
        home, project_dir, project_traces = cli_project
        session_id = "test-session-001"
        (project_traces / f"{session_id}.jsonl").touch()
        subagents_dir = project_traces / session_id / "subagents"
        subagents_dir.mkdir(parents=True)
        for name in ("agent-basic.jsonl", "agent-bash-heavy.jsonl"):
            shutil.copyfile(_fixture(name), subagents_dir / name)

        result = self._run_script("--project-dir", str(project_dir), home=home)

        assert result.stderr == ""
        output = result.stdout.splitlines()
        assert output[:3] == [
            "=== Sub-Agent Behavior Summary ===",
            f"Session: {session_id}",
            "Agents analyzed: 2",
        ]
        assert "filtered" not in result.stdout
        assert "--- Agent bash-heavy (Search, haiku) ---" in output
        assert "--- Agent basic (Explore, sonnet) ---" in output
        assert "  Bash: 6" in output
        assert "  Read: 1" in output
        assert "[BASH_FOR_FILES]" in result.stdout
        assert "=== Aggregate Stats ===" in output

    def test_help_flag(self):
        """--help should exit 0 and show usage."""
        result = self._run_script("--help", expect_exit=0)
        assert "usage" in result.stdout.lower() or "Analyze" in result.stdout
