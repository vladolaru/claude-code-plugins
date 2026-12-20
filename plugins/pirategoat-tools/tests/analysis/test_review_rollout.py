"""The Codex source's orchestrator half: a run read from the main thread's
rollout, cut to the run's window and measured through the shared
assembly.

Every rollout here is hand-built under `tmp_path/2026/12/20/`, the way
Codex lays out `~/.codex/sessions`, and named by its thread id, which is
what the manifest's session id holds on Codex.
"""

from __future__ import annotations

import json
import sys

import pytest

from helpers.codex_rollout_lines import (
    event_line,
    item_line,
    meta_line,
    turn_started,
    usage_record,
    write_lines,
)
from review.agents_status import STATUS_ENVELOPE_PREFIX

# Imported by name, the way the sources import their base modules; the
# module's own sys.path inserts are undone afterwards.
with pytest.MonkeyPatch.context() as mp:
    mp.setattr(sys, "path", sys.path.copy())
    from analysis import review_rollout

THREAD = "019b4a5c-0000-7000-8000-00000000abcd"
MODEL = "gpt-6.3-astra"
STARTED_AT = "2026-12-20T10:00:05Z"
ENDED_AT = "2026-12-20T10:30:00Z"
ALLOCATE = "python3 /plugin/scripts/review/run_paths.py allocate --mode pr --pr 7"
# One default record maps to this (`snapshot_usage` of 100 input, 80 cached).
ONE_RESPONSE = {
    "input_tokens": 20,
    "cache_creation_input_tokens": 0,
    "cache_read_input_tokens": 80,
    "effective_input_tokens": 100,
    "output_tokens": 7,
}


def _times(usage, count):
    return {key: value * count for key, value in usage.items()}


def _record(response_id, timestamp, **counters):
    return json.dumps(usage_record(response_id, timestamp=timestamp, model=MODEL, **counters))


def _turn_context(timestamp, multi_agent_version="v2"):
    payload = {"model": MODEL}
    if multi_agent_version is not None:
        payload["multi_agent_version"] = multi_agent_version
    return json.dumps({"timestamp": timestamp, "type": "turn_context", "payload": payload})


def _reasoning(timestamp):
    return json.dumps({"timestamp": timestamp, "type": "response_item", "payload": {"type": "reasoning", "summary": []}})


def _exec_call(timestamp):
    """The `exec` tool call a response issues; its commands complete later."""
    payload = {"type": "custom_tool_call", "name": "exec", "call_id": f"call-{timestamp}", "input": ""}
    return json.dumps({"timestamp": timestamp, "type": "response_item", "payload": payload})


def _command(script, timestamp, exit_code=0, output="", cwd="/work/repo"):
    fields = {"command": ["/bin/zsh", "-lc", script], "cwd": cwd, "aggregated_output": output}
    if exit_code is not None:
        fields["exit_code"] = exit_code
    return item_line("CommandExecution", timestamp=timestamp, **fields)


def _lines(history_mode="paginated", multi_agent_version="v2", records=True):
    """An orchestrator thread: a human turn before the run, then the run's
    own human turn, which opens five seconds before `STARTED_AT` and
    allocates the run's directory before the run starts."""
    record = _record if records else (lambda response_id, timestamp: _reasoning(timestamp))
    return [
        meta_line("2026-12-20T09:00:00.000Z", id=THREAD, session_id=THREAD, history_mode=history_mode),
        _turn_context("2026-12-20T09:00:01.000Z", multi_agent_version),
        turn_started("turn-0", timestamp="2026-12-20T09:00:02.000Z"),
        _reasoning("2026-12-20T09:00:03.000Z"),
        _record("resp-earlier", "2026-12-20T09:00:03.500Z", input_tokens=5000, cached_input_tokens=0),
        event_line("task_complete", timestamp="2026-12-20T09:00:04.000Z", turn_id="turn-0"),
        turn_started("turn-1", timestamp="2026-12-20T10:00:00.000Z"),
        _reasoning("2026-12-20T10:00:01.000Z"),
        record("resp-1", "2026-12-20T10:00:01.500Z"),
        _command(ALLOCATE, "2026-12-20T10:00:02.000Z"),
        _reasoning("2026-12-20T10:10:00.000Z"),
        record("resp-2", "2026-12-20T10:10:00.500Z"),
        _command("git status", "2026-12-20T10:10:01.000Z"),
        event_line("task_complete", timestamp="2026-12-20T10:29:00.000Z", turn_id="turn-1"),
    ]


def _write(tmp_path, lines, tail=""):
    day = tmp_path / "2026" / "12" / "20"
    day.mkdir(parents=True, exist_ok=True)
    path = write_lines(day / f"rollout-2026-12-20T09-00-00-{THREAD}.jsonl", lines)
    if tail:
        with path.open("a") as handle:
            handle.write(tail)
    return path


def _manifest(tmp_path, status="complete", **run_overrides):
    run = {
        "id": "run-1",
        "host": "codex",
        "session_id": THREAD,
        "started_at": STARTED_AT,
        "ended_at": ENDED_AT,
        "repo_path": str(tmp_path / "repo"),
        "output_dir": str(tmp_path / "run"),
    }
    run.update(run_overrides)
    return {"status": status, "run": {k: v for k, v in run.items() if v is not None}, "steps": [], "agents": {"started": []}}


def _measure(tmp_path, lines, tail="", **manifest_overrides):
    (tmp_path / "repo").mkdir(exist_ok=True)
    _write(tmp_path, lines, tail)
    manifest = _manifest(tmp_path, **manifest_overrides)
    return review_rollout.enrich_run_rollout(manifest, tmp_path, {"code-reviewer"})


def _codes(payload):
    return [warning["code"] for warning in payload["warnings"]]


def test_snapshot_usage_maps_codex_counters_to_the_payloads_keys():
    counters = {
        "input_tokens": 100,
        "cached_input_tokens": 80,
        "cache_write_input_tokens": 5,
        "output_tokens": 7,
        "reasoning_output_tokens": 3,
        "total_tokens": 107,
    }

    assert review_rollout.snapshot_usage(counters) == {
        "input_tokens": 15,
        "cache_creation_input_tokens": 5,
        "cache_read_input_tokens": 80,
        "effective_input_tokens": 100,
        "output_tokens": 7,
    }
    assert review_rollout.snapshot_usage({**counters, "cached_input_tokens": 101}) is None


@pytest.mark.parametrize(
    "lines,manifest_overrides,reason",
    [
        pytest.param(_lines(), {"session_id": None}, "missing_session_id", id="no-session-id"),
        pytest.param(_lines(), {"session_id": "../elsewhere"}, "missing_session_id", id="unsafe-session-id"),
        pytest.param(_lines(), {"session_id": "019b4a5c-0000-7000-8000-0000000000ff"}, "rollout_not_found",
                     id="no-rollout-for-the-thread"),
        pytest.param(_lines(), {"started_at": None}, "invalid_run_window", id="no-start"),
        pytest.param(_lines(history_mode="legacy"), {}, "unsupported_history_mode", id="legacy-history"),
        pytest.param(_lines(multi_agent_version="disabled"), {}, "unsupported_multi_agent_version",
                     id="multi-agent-disabled"),
        pytest.param(_lines(multi_agent_version=None), {}, "unsupported_multi_agent_version",
                     id="multi-agent-version-unrecorded"),
        pytest.param(_lines(records=False), {}, "usage_records_absent", id="responses-without-records"),
    ],
)
def test_a_run_the_source_cannot_read_is_unavailable_with_its_reason(tmp_path, lines, manifest_overrides, reason):
    payload = _measure(tmp_path, lines, **manifest_overrides)

    assert (payload["available"], payload["reason"]) == (False, reason)


def test_the_window_opens_at_the_runs_human_turn_and_counts_each_response_once(tmp_path):
    """The earlier human turn's response is not the run's; a response
    recorded twice is one response."""
    lines = _lines()
    lines.insert(9, _record("resp-1", "2026-12-20T10:00:01.600Z"))

    payload = _measure(tmp_path, lines)

    assert payload["available"] is True
    assert payload["usage"] == _times(ONE_RESPONSE, 2)
    assert payload["orchestrator_usage_by_step"]["1"] == _times(ONE_RESPONSE, 2)
    assert payload["orchestrator_usage_by_model"] == {MODEL: _times(ONE_RESPONSE, 2)}
    assert payload["completeness"]["orchestrator_data"] is True


def test_an_agent_started_turn_does_not_close_the_window(tmp_path):
    lines = _lines() + [
        turn_started("turn-2", initiating_agent_path="/root", parent_turn_id="turn-1",
                     timestamp="2026-12-20T10:31:00.000Z"),
        _reasoning("2026-12-20T10:31:01.000Z"),
        _record("resp-3", "2026-12-20T10:31:01.500Z"),
    ]

    assert _measure(tmp_path, lines)["usage"] == _times(ONE_RESPONSE, 3)


def test_the_next_human_turn_after_the_run_closes_the_window(tmp_path):
    lines = _lines() + [
        turn_started("turn-2", timestamp="2026-12-20T10:31:00.000Z"),
        _reasoning("2026-12-20T10:31:01.000Z"),
        _record("resp-3", "2026-12-20T10:31:01.500Z"),
    ]

    assert _measure(tmp_path, lines)["usage"] == _times(ONE_RESPONSE, 2)


# After the run's end: its last response, which issues a command that
# completes after the response's record (failed, so a row shows it kept).
_LAST_RESPONSE = [
    _reasoning("2026-12-20T10:30:30.000Z"),
    _exec_call("2026-12-20T10:30:30.200Z"),
    _record("resp-3", "2026-12-20T10:30:30.500Z"),
    _command("cat kept.txt", "2026-12-20T10:30:31.000Z", exit_code=1),
]
_ALLOCATING_CALL = [_reasoning("2026-12-20T10:31:00.000Z"), _exec_call("2026-12-20T10:31:00.200Z")]
_ALLOCATING_RECORD = _record("resp-next-run", "2026-12-20T10:31:00.500Z")
# The allocating response's commands; the first unresolved, so a warning
# would show it.
_ALLOCATING_COMMANDS = [
    _command("ls dropped", "2026-12-20T10:31:01.000Z", exit_code=None),
    _command(ALLOCATE.replace("allocate", "allocate-pr-test"), "2026-12-20T10:31:02.000Z"),
]
_LATER = [_record("resp-after", "2026-12-20T10:32:00.000Z")]


@pytest.mark.parametrize(
    "after_end,responses,failures",
    [
        pytest.param(
            _LAST_RESPONSE + _ALLOCATING_CALL + [_ALLOCATING_RECORD] + _ALLOCATING_COMMANDS + _LATER,
            3, 1, id="record-before-its-commands",
        ),
        # 97 of 3,001 real command completions came before their response's record.
        pytest.param(
            _LAST_RESPONSE + _ALLOCATING_CALL + _ALLOCATING_COMMANDS
            + [_ALLOCATING_RECORD.replace("10:31:00.500", "10:31:03.000")] + _LATER,
            3, 1, id="record-after-its-commands",
        ),
        # The cut never reaches back past the end: the run's last record,
        # before the end, is the run's.
        pytest.param(_ALLOCATING_COMMANDS[1:] + _LATER, 2, 0, id="no-response-between-the-end-and-the-allocation"),
    ],
)
def test_a_run_allocated_after_the_end_closes_the_window_at_the_response_that_allocated_it(
    tmp_path, after_end, responses, failures
):
    """`/pr-review-and-test` starts `/pr-test` in the same turn; the
    response that issues the allocation is the next run's, and so is
    everything after it. The run's own allocation, before it started,
    closes nothing."""
    payload = _measure(tmp_path, _lines() + after_end)

    assert payload["usage"] == _times(ONE_RESPONSE, responses)
    assert len(payload["tool_failures"]) == failures
    assert "orchestrator_transcript_unresolved_calls" not in _codes(payload)


def test_each_tool_item_is_a_call_and_a_failed_one_a_failure_row(tmp_path):
    poll = "python3 /plugin/scripts/review/agents_status.py --output-dir /run --wait 60"
    lines = _lines()[:-1] + [
        _command("cat missing.txt", "2026-12-20T10:20:00.000Z", exit_code=1, output="cat: missing.txt: No such file\n"),
        _command(poll, "2026-12-20T10:20:01.000Z", exit_code=2, output=f"{STATUS_ENVELOPE_PREFIX}false\n"),
        _command("sleep 600", "2026-12-20T10:20:02.000Z", exit_code=None),
        item_line("FileChange", timestamp="2026-12-20T10:20:03.000Z", status="failed", changes={}),
        item_line("McpToolCall", timestamp="2026-12-20T10:20:04.000Z", status="completed", result={"content": []}),
        event_line("task_complete", timestamp="2026-12-20T10:29:00.000Z", turn_id="turn-1"),
    ]

    payload = _measure(tmp_path, lines)

    assert [(row["tool"], row["category"], row["detector"]) for row in payload["tool_failures"]] == [
        ("Bash", "structured_failure", "structured"),
        ("Bash", "poll_outcome", "structured"),
        ("Other", "structured_failure", "structured"),
    ]
    assert "orchestrator_transcript_unresolved_calls" in _codes(payload)


@pytest.mark.parametrize(
    "change,code,responses",
    [
        pytest.param(lambda lines: lines + [_record("resp-bad", "2026-12-20T10:28:00.000Z", input_tokens=10)],
                     "orchestrator_transcript_parse_gap", 2, id="cached-exceeds-input"),
        pytest.param(lambda lines: lines[:8] + ['{"timestamp": "2026-12-20T10:0'] + lines[8:],
                     "orchestrator_transcript_parse_gap", 2, id="damaged-line-inside-the-window"),
        pytest.param(lambda lines: lines + [json.dumps({"type": "event_msg", "payload": {"type": "token_count"}})],
                     "orchestrator_transcript_time_gap", 2, id="untimestamped-entry-inside-the-window"),
        pytest.param(lambda lines: lines[:6], "orchestrator_transcript_usage_missing", 0,
                     id="thread-ends-before-the-run-starts"),
    ],
)
def test_evidence_the_window_cannot_vouch_for_is_reported(tmp_path, change, code, responses):
    """The totals keep what was readable and leave the rest out."""
    payload = _measure(tmp_path, change(_lines()))

    assert code in _codes(payload)
    assert payload["completeness"]["orchestrator_data"] is False
    assert payload["usage"] == _times(ONE_RESPONSE, responses)


def _unreadable(path, monkeypatch):
    path.chmod(0)


def _unreadable_after_line_one(path, monkeypatch):
    def refuse(_path):
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(review_rollout.codex_rollout, "iter_own_entries", refuse)


@pytest.mark.parametrize(
    "make_unreadable",
    [
        pytest.param(_unreadable, id="unreadable-file"),
        pytest.param(_unreadable_after_line_one, id="unreadable-once-found"),
    ],
)
def test_an_unreadable_rollout_is_not_found(tmp_path, monkeypatch, make_unreadable):
    (tmp_path / "repo").mkdir()
    path = _write(tmp_path, _lines())
    make_unreadable(path, monkeypatch)
    try:
        payload = review_rollout.enrich_run_rollout(_manifest(tmp_path), tmp_path, {"code-reviewer"})
    finally:
        path.chmod(0o600)

    assert (payload["available"], payload["reason"]) == (False, "rollout_not_found")


@pytest.mark.parametrize(
    "status,ended_at,parse_gap",
    [
        pytest.param("running", None, False, id="running-run-still-writing"),
        pytest.param("complete", ENDED_AT, True, id="settled-run"),
    ],
)
def test_a_half_written_last_line_is_a_gap_only_once_the_run_has_settled(tmp_path, status, ended_at, parse_gap):
    payload = _measure(tmp_path, _lines(), tail='{"timestamp": "2026-12-20T10:29:30', status=status,
                       ended_at=ended_at)

    assert ("orchestrator_transcript_parse_gap" in _codes(payload)) is parse_gap
    assert payload["completeness"]["orchestrator_data"] is False
