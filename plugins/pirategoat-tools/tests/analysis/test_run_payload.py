"""The payload assembly driven by a source that reads no session file.

`test_review_transcript.py` proves the assembly through the real Claude
Code source; this proves what a second source relies on: the interface
alone is enough to build the payload, with the same keys, and the
`"missing"` and `"duplicate"` answers and a source's own warning codes
land where the docstring says.
"""

from __future__ import annotations

import sys
from collections import Counter
from pathlib import Path

import pytest

# Imported by name, the way the sources import it: its dataclasses need
# the module registered in sys.modules. The module's own sys.path inserts
# are undone afterwards.
with pytest.MonkeyPatch.context() as mp:
    mp.setattr(sys, "path", sys.path.copy())
    from analysis import run_payload

# The keys `enrich_run_transcript` returned before the assembly moved out.
PAYLOAD_KEYS = {
    "available", "reason", "warnings", "correlation", "agent_data_complete",
    "usage_complete", "completeness", "orchestrator_usage_by_step",
    "orchestrator_usage_by_model", "agent_usage", "usage", "tool_failures",
    "artifact_writes", "observed_reads",
}
MEASURED = "security-reviewer"
MISSING = "patterns-reviewer"
DUPLICATE = "code-reviewer"


def _usage(tokens: int) -> dict[str, int]:
    usage = run_payload._empty_usage()
    usage["input_tokens"] = usage["effective_input_tokens"] = tokens
    return usage


def _analysis(repo: Path, tokens: int) -> dict:
    usage = _usage(tokens)
    return run_payload.analyze_calls(
        [], (usage, {"claude-opus-5": usage}, True, True), repo, []
    )


class FakeSource:
    def __init__(self, repo: Path):
        self.repo = repo

    def main(self, repo_path):
        return run_payload.SessionFacts(
            analysis=_analysis(self.repo, 100),
            parse_gap=False,
            time_gap=False,
            usage_by_step={"unattributed": _usage(0), "1": _usage(100)},
            stage_timeline_complete=True,
        )

    def expected_calls(self, output_dir, recognized):
        return Counter({MEASURED: 1, MISSING: 1, DUPLICATE: 1}), set()

    def dispatches(self, output_dir, recognized):
        return [
            run_payload.Dispatch(agent, f"id-{agent}", None, None, agent)
            for agent in (MEASURED, MISSING, DUPLICATE)
        ]

    def dispatch_facts(self, dispatch, repo_path, scope_paths, patch):
        if dispatch.handle == MISSING:
            return "missing"
        if dispatch.handle == DUPLICATE:
            return "duplicate"
        return run_payload.SessionFacts(
            analysis=_analysis(self.repo, 40),
            parse_gap=False,
            time_gap=False,
            termination={"stop_reasons": {}, "api_errors": [], "last_stop_reason": None},
        )

    def extra_warnings(self):
        return [{"code": "source_specific_code"}]


@pytest.fixture
def payload(tmp_path):
    manifest = {
        "status": "complete",
        "run": {
            "id": "run-1",
            "started_at": "2026-12-01T10:00:00Z",
            "ended_at": "2026-12-01T11:00:00Z",
            "output_dir": str(tmp_path / "run"),
            "repo_path": str(tmp_path),
        },
        "steps": [],
        "agents": {"started": [{"agent": MEASURED}, {"agent": MISSING}, {"agent": DUPLICATE}]},
        "assignment": {"assigned_files_by_agent": {MEASURED: [], MISSING: [], DUPLICATE: []}},
    }
    return run_payload.assemble_run_payload(
        manifest, {MEASURED, MISSING, DUPLICATE}, FakeSource(tmp_path)
    )


def test_a_source_alone_builds_the_payload_with_its_established_keys(payload):
    assert set(payload) == PAYLOAD_KEYS
    assert payload["available"] is True
    assert payload["usage"]["input_tokens"] == 140


def test_a_missing_session_keeps_an_unmeasured_row_and_says_so(payload):
    row = next(row for row in payload["agent_usage"] if row["agent"] == MISSING)

    assert row["available"] is False
    assert all(
        row[key] is None
        for key in ("usage", "usage_by_model", "tool_calls", "repository_reads",
                    "patch_lines", "patch_lines_read", "in_scope_reads", "termination")
    )
    assert {"code": "agent_transcript_missing", "agent": MISSING} in payload["warnings"]


def test_a_duplicate_session_is_ignored_without_a_row(payload):
    assert DUPLICATE not in {row["agent"] for row in payload["agent_usage"]}
    assert {"code": "duplicate_transcript_ignored", "agent": DUPLICATE} in payload["warnings"]


def test_a_sources_own_warning_codes_follow_the_assemblys(payload):
    assert payload["warnings"][-1] == {"code": "source_specific_code"}
