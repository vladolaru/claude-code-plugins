"""The Codex source: a run read from the main thread's rollout, cut to the
run's window, and from the rollouts of the children it spawned, measured
through the shared assembly.

Every rollout here is hand-built under `tmp_path/2026/12/20/`, the way
Codex lays out `~/.codex/sessions`, and named by its thread id, which is
what the manifest's session id holds on Codex. Task names are built with
`pipeline_contract._codex_task_name` from the run directory's tag, the
way the Codex briefings build them.
"""

from __future__ import annotations

import json
import os
import sys

import pytest

from helpers.codex_rollout_lines import (
    child_started,
    event_line,
    item_line,
    meta_line,
    spawn_call,
    subagent_source,
    turn_started,
    usage_record,
    write_lines,
)
from review.agents_status import STATUS_ENVELOPE_PREFIX
from review.pipeline_contract import _codex_task_name
from review.reviewer_lifecycle import scoped_diff_path
from review.run_paths import run_tag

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
    "reasoning_output_tokens": 3,
}


def _times(usage, count):
    """`count` responses of `usage`, summed: the sum of none carries a
    reasoning count of 0, since it spent no output."""
    return {key: value * count for key, value in usage.items()}


def _record(response_id, timestamp, **counters):
    return json.dumps(usage_record(response_id, timestamp=timestamp, model=MODEL, **counters))


def _turn_context(timestamp, multi_agent_version="v2", effort=None):
    payload = {"model": MODEL}
    if multi_agent_version is not None:
        payload["multi_agent_version"] = multi_agent_version
    if effort is not None:
        payload["effort"] = effort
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
    allocates the run's directory before the run starts. Each turn writes
    its `turn_context` (line 1, and line 7 for the run's turn)."""
    record = _record if records else (lambda response_id, timestamp: _reasoning(timestamp))
    return [
        meta_line("2026-12-20T09:00:00.000Z", id=THREAD, session_id=THREAD, history_mode=history_mode),
        _turn_context("2026-12-20T09:00:01.000Z", multi_agent_version),
        turn_started("turn-0", timestamp="2026-12-20T09:00:02.000Z"),
        _reasoning("2026-12-20T09:00:03.000Z"),
        _record("resp-earlier", "2026-12-20T09:00:03.500Z", input_tokens=5000, cached_input_tokens=0),
        event_line("task_complete", timestamp="2026-12-20T09:00:04.000Z", turn_id="turn-0"),
        turn_started("turn-1", timestamp="2026-12-20T10:00:00.000Z"),
        _turn_context("2026-12-20T10:00:00.500Z", multi_agent_version),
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
        "reasoning_output_tokens": 3,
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
        # The reviewer's reproduction: a completed 09:00 turn, then an 11:00
        # human turn after the run's end, and nothing of the 10:00 run. The
        # 11:00 entry is past the window's close, so the window holds no
        # entry from the run's start, like a thread that ends before it.
        pytest.param(_lines()[:6] + [turn_started("turn-2", timestamp="2026-12-20T11:00:00.000Z")], {},
                     "invalid_run_window", id="no-entry-from-the-runs-start-in-its-window"),
        # The thread's first human turn comes after the run's end: no turn
        # opens the window, and that turn closes it before any entry.
        pytest.param(_lines(), {"started_at": "2026-12-20T08:00:00+00:00", "ended_at": "2026-12-20T08:30:00+00:00"},
                     "invalid_run_window", id="the-first-human-turn-is-after-the-runs-end"),
        pytest.param(_lines(history_mode="legacy"), {}, "unsupported_history_mode", id="legacy-history"),
        pytest.param([meta_line("2026-12-20T09:00:00.000Z", id=THREAD, session_id=THREAD, history_mode="paginated",
                                forked_from_id="019b4a5c-0000-7000-8000-0000000000ee")] + _lines()[1:],
                     {}, "unsupported_history_mode", id="fork-without-a-start"),
        pytest.param(_lines(multi_agent_version="disabled"), {}, "unsupported_multi_agent_version",
                     id="multi-agent-disabled"),
        pytest.param(_lines(multi_agent_version=None), {}, "unsupported_multi_agent_version",
                     id="multi-agent-version-unrecorded"),
        # The run's own turn ran without multi-agent; an earlier turn's v2 is not the run's.
        pytest.param(_lines()[:7] + [_turn_context("2026-12-20T10:00:00.500Z", "disabled")] + _lines()[8:], {},
                     "unsupported_multi_agent_version", id="the-runs-turn-ran-without-multi-agent"),
        # The run's turn records no context: the earlier one was in force.
        pytest.param(_lines()[:7] + _lines()[8:], {}, None, id="the-runs-turn-under-the-context-in-force"),
        pytest.param(_lines(multi_agent_version="disabled")[:7] + _lines()[8:], {},
                     "unsupported_multi_agent_version", id="the-runs-turn-under-a-disabled-context-in-force"),
        pytest.param(_lines(records=False), {}, "usage_records_absent", id="responses-without-records"),
        pytest.param(_lines(records=False)[:-1] + [_record("resp-bad", "2026-12-20T10:20:00.000Z", input_tokens=-1)]
                     + _lines()[-1:], {}, "usage_records_absent", id="responses-with-only-unreadable-records"),
    ],
)
def test_a_run_the_source_cannot_read_is_unavailable_with_its_reason(tmp_path, lines, manifest_overrides, reason):
    """A run the source can read (`reason` None) is available."""
    payload = _measure(tmp_path, lines, **manifest_overrides)

    assert (payload["available"], payload["reason"]) == (reason is None, reason)


def test_the_window_opens_at_the_runs_human_turn_and_counts_each_response_once(tmp_path):
    """The earlier human turn's response is not the run's; a response
    recorded twice is one response."""
    lines = _lines()
    lines.insert(10, _record("resp-1", "2026-12-20T10:00:01.600Z"))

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


@pytest.mark.parametrize(
    "turn_at,manifest_overrides,responses",
    [
        pytest.param("2026-12-20T10:31:00.000Z", {}, 2, id="after-the-end"),
        # The window is inclusive: a turn at the end itself is the run's.
        pytest.param("2026-12-20T10:30:00.000Z", {}, 3, id="at-the-end"),
        pytest.param("2026-12-20T10:31:00.000Z", {"status": "running", "ended_at": None}, 2,
                     id="run-with-no-end-yet"),
    ],
)
def test_the_next_human_turn_after_the_run_closes_the_window(tmp_path, turn_at, manifest_overrides, responses):
    lines = _lines() + [
        turn_started("turn-2", timestamp=turn_at),
        _reasoning("2026-12-20T10:31:01.000Z"),
        _record("resp-3", "2026-12-20T10:31:01.500Z"),
    ]

    assert _measure(tmp_path, lines, **manifest_overrides)["usage"] == _times(ONE_RESPONSE, responses)


@pytest.mark.parametrize(
    "position,line",
    [
        # Inserted inside the turn before the run.
        pytest.param(4, '{"timestamp": "2026-12-20T09:0', id="damaged-line"),
        pytest.param(4, json.dumps({"type": "event_msg", "payload": {"type": "token_count"}}),
                     id="untimestamped-entry"),
        # Replacing that turn's context: a continued thread whose first turn
        # ran without multi-agent, a version the run did not run under.
        pytest.param(1, _turn_context("2026-12-20T09:00:01.000Z", "disabled"), id="another-multi-agent-version"),
    ],
)
def test_what_a_turn_before_the_run_holds_is_not_the_runs(tmp_path, position, line):
    lines = _lines()
    if position == 1:
        lines[1] = line
    else:
        lines.insert(position, line)

    payload = _measure(tmp_path, lines)

    assert payload["warnings"] == []
    assert payload["completeness"]["orchestrator_data"] is True


def test_a_response_counts_in_the_step_it_began_in_with_its_last_records_usage(tmp_path):
    lines = _lines()
    lines.insert(13, _record("resp-1", "2026-12-20T10:10:00.600Z", output_tokens=9))
    (tmp_path / "repo").mkdir()
    _write(tmp_path, lines)
    manifest = _manifest(tmp_path)
    manifest["steps"] = [{"event": "step", "run_id": "run-1", "step": 2, "timestamp": "2026-12-20T10:05:00Z"}]

    payload = review_rollout.enrich_run_rollout(manifest, tmp_path, {"code-reviewer"})

    assert payload["orchestrator_usage_by_step"] == {
        "unattributed": _times(ONE_RESPONSE, 0),
        "1": {**ONE_RESPONSE, "output_tokens": 9},
        "2": ONE_RESPONSE,
    }


def test_the_orchestrator_model_map_is_withheld_when_a_model_name_is_not_kept(tmp_path):
    lines = _lines()
    lines.insert(13, json.dumps(usage_record("resp-alias", timestamp="2026-12-20T10:10:00.600Z", model="private-alias")))

    payload = _measure(tmp_path, lines)

    assert payload["usage"] == _times(ONE_RESPONSE, 3)
    assert payload["orchestrator_usage_by_model"] is None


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
        _command('rg -n "absent|gone" src', "2026-12-20T10:20:03.000Z", exit_code=1, output=""),
        _command("rg -n absent *.zzz", "2026-12-20T10:20:04.000Z", exit_code=1,
                 output="zsh:1: no matches found: *.zzz\n"),
        item_line("FileChange", timestamp="2026-12-20T10:20:05.000Z", status="failed", changes={}),
        item_line("McpToolCall", timestamp="2026-12-20T10:20:06.000Z", status="completed", result={"content": []}),
        event_line("task_complete", timestamp="2026-12-20T10:29:00.000Z", turn_id="turn-1"),
    ]

    payload = _measure(tmp_path, lines)

    assert [(row["tool"], row["category"], row["detector"]) for row in payload["tool_failures"]] == [
        ("Bash", "structured_failure", "structured"),
        ("Bash", "poll_outcome", "structured"),
        ("Bash", "search_miss", "structured"),
        ("Bash", "structured_failure", "structured"),
        ("Other", "structured_failure", "structured"),
    ]
    assert "orchestrator_transcript_unresolved_calls" in _codes(payload)


@pytest.mark.parametrize(
    "later,recovered",
    [
        pytest.param({"server": "linear", "tool": "get_issue"}, True, id="same-tool"),
        pytest.param({"server": "linear", "tool": "list_issues"}, False, id="another-tool-on-the-same-server"),
        pytest.param({"server": "github", "tool": "get_issue"}, False, id="the-same-tool-name-on-another-server"),
    ],
)
def test_a_later_mcp_call_recovers_a_failure_only_on_the_same_tool(tmp_path, later, recovered):
    """As on Claude Code, where an MCP call's name carries its server and
    tool, which reach no payload."""
    lines = _lines()[:-1] + [
        item_line("McpToolCall", timestamp="2026-12-20T10:20:00.000Z", status="failed",
                  server="linear", tool="get_issue", result={"content": [], "isError": True}),
        item_line("McpToolCall", timestamp="2026-12-20T10:20:01.000Z", status="completed",
                  result={"content": []}, **later),
        event_line("task_complete", timestamp="2026-12-20T10:29:00.000Z", turn_id="turn-1"),
    ]

    payload = _measure(tmp_path, lines)

    [failure] = payload["tool_failures"]
    assert (failure["tool"], failure["recovered"]) == ("Other", recovered)
    assert "linear" not in json.dumps(payload)


@pytest.mark.parametrize(
    "change,code,responses",
    [
        pytest.param(lambda lines: lines + [_record("resp-bad", "2026-12-20T10:28:00.000Z", input_tokens=10)],
                     "orchestrator_transcript_parse_gap", 2, id="cached-exceeds-input"),
        pytest.param(lambda lines: lines + [_record("resp-bad", "2026-12-20T10:28:00.000Z", input_tokens=-1)],
                     "orchestrator_transcript_parse_gap", 2, id="a-counter-that-is-not-a-count"),
        pytest.param(lambda lines: lines[:9] + ['{"timestamp": "2026-12-20T10:0'] + lines[9:],
                     "orchestrator_transcript_parse_gap", 2, id="damaged-line-inside-the-window"),
        pytest.param(lambda lines: lines + [json.dumps({"type": "event_msg", "payload": {"type": "token_count"}})],
                     "orchestrator_transcript_time_gap", 2, id="untimestamped-entry-inside-the-window"),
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


def _end_turn_1_with_an_error_after(*lines):
    """`_lines()` with `lines` before its run turn ends, and that turn
    ended in an error, as a turn whose last response failed is."""
    error = event_line("task_complete", timestamp="2026-12-20T10:29:00.000Z", turn_id="turn-1",
                       error={"codex_error_info": "server_overloaded"})
    return _lines()[:-1] + list(lines) + [error]


@pytest.mark.parametrize(
    "lines,manifest_overrides,flagged,responses",
    [
        # A response wrote its reasoning and the turn failed before any usage
        # record: the host never recorded those tokens (14 closed turns on disk).
        pytest.param(_end_turn_1_with_an_error_after(_reasoning("2026-12-20T10:20:00.000Z")), {}, True, 2,
                     id="closed-with-an-error-after-uncovered-reasoning"),
        pytest.param(_lines(), {}, False, 2, id="clean-closed"),
        # The reviewer's reproduction: a measured response, then a second turn
        # whose response wrote reasoning and no record.
        pytest.param(_lines() + [turn_started("turn-2", initiating_agent_path="/root", parent_turn_id="turn-1",
                                              timestamp="2026-12-20T10:29:30.000Z"),
                                 _reasoning("2026-12-20T10:29:31.000Z"),
                                 event_line("task_complete", timestamp="2026-12-20T10:29:40.000Z", turn_id="turn-2")],
                     {}, True, 2, id="a-later-turn-with-reasoning-and-no-record"),
        # A turn ended by the next one starting, with no end entry of its own.
        pytest.param(_lines()[:-1] + [_reasoning("2026-12-20T10:20:00.000Z"),
                                      turn_started("turn-2", initiating_agent_path="/root", parent_turn_id="turn-1",
                                                   timestamp="2026-12-20T10:21:00.000Z")],
                     {}, True, 2, id="ended-by-the-next-turn-starting"),
        # The response running the capture itself at step 9 or 11: its record
        # is written when it ends, after the capture read the file.
        pytest.param(_lines()[:-1] + [_reasoning("2026-12-20T10:20:00.000Z"), _exec_call("2026-12-20T10:20:00.200Z")],
                     {"status": "running", "ended_at": None}, False, 2, id="orchestrator-response-in-flight"),
        # Once the run has settled no response of it is in flight: a rollout
        # that stops mid-response was cut off.
        pytest.param(_lines()[:-1] + [_reasoning("2026-12-20T10:20:00.000Z"), _exec_call("2026-12-20T10:20:00.200Z")],
                     {}, True, 2, id="settled-run-stops-mid-response"),
        # The allocating response's reasoning is inside this run's window; its
        # record lies past the cut, with the next run.
        pytest.param(_lines() + _LAST_RESPONSE + _ALLOCATING_CALL + [_ALLOCATING_RECORD] + _ALLOCATING_COMMANDS,
                     {}, False, 3, id="covered-by-a-record-past-the-cut"),
    ],
)
def test_model_output_no_usage_record_follows_makes_the_orchestrators_usage_short(
    tmp_path, lines, manifest_overrides, flagged, responses
):
    """Output with no record after it before its turn ends is a response
    the host never recorded: the total keeps what was recorded and is
    marked incomplete."""
    payload = _measure(tmp_path, lines, **manifest_overrides)

    assert ("orchestrator_transcript_parse_gap" in _codes(payload)) is flagged
    assert payload["usage"] == _times(ONE_RESPONSE, responses)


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


# ---------------------------------------------------------------------------
# Subagents: each child is a thread of its own, in its own rollout.

RUN_ID = "20261220T100000Z-2d29"
OTHER_RUN_ID = "20261220T103100Z-9a41"
SPAWN_MODEL = "gpt-6.2-nova"
RECOGNIZED = {"code-reviewer", "security-reviewer", "review-reconciliator", "decision-reviewer", "critic"}


def _child_id(number):
    return f"019b4a5c-0000-7000-8000-0000000c{number:04d}"


def _run_dir(tmp_path, run_id=RUN_ID):
    return tmp_path / "runs" / run_id


def _task(agent, run_id=RUN_ID, attempt=1):
    """The task name a Codex briefing spawns `agent` under in run `run_id`."""
    return _codex_task_name(agent, run_tag(run_id), attempt)


def _agent_path(task_name, parent=review_rollout.codex_rollout.ROOT_AGENT_PATH):
    """Where Codex places a child spawned under `task_name` by `parent`."""
    return f"{parent}/{task_name}"


def _spawn(task_name, thread_id, timestamp, started=True):
    """The orchestrator asking for a child, and the child starting (a
    refused spawn writes no `started` item)."""
    lines = [spawn_call(task_name, timestamp, call_id=f"call-{task_name}")]
    if started:
        lines.append(child_started(thread_id, _agent_path(task_name), SPAWN_MODEL, timestamp))
    return lines


def _orchestrator(spawns, lines=None):
    """An orchestrator thread (`_lines()` by default) with the spawn lines
    inside the run's turn, before its last usage record: a spawning
    response writes its `spawn_agent` calls and then its record, so the
    calls are model output that record covers."""
    lines = _lines() if lines is None else lines
    last_record = max(index for index, line in enumerate(lines) if '"token_usage_record"' in line)
    return lines[:last_record] + spawns + lines[last_record:]


def _child_turn(turn_id, minute, responses=1, body=(), end="task_complete", error=None):
    """One turn of a child, started by `/root` at 10:<minute>: its
    responses, then `body`, then its end (None leaves it open)."""
    def at(second):
        return f"2026-12-20T10:{minute:02d}:{second:02d}.000Z"

    lines = [turn_started(turn_id, initiating_agent_path="/root", parent_turn_id="turn-1", timestamp=at(0))]
    for index in range(responses):
        lines += [_reasoning(at(1)), _record(f"{turn_id}-resp-{index}", at(2))]
    lines += list(body)
    if end == "task_complete":
        fields = {"error": {"codex_error_info": error}} if error else {}
        lines.append(event_line("task_complete", timestamp=at(5), turn_id=turn_id, **fields))
    return lines


_OMITTED = object()


def _write_child(tmp_path, thread_id, task_name, lines, forked=False, start_ordinal=4, history_mode="paginated"):
    """A child's rollout. A forked child opens with three entries of its
    parent's history, one of them a large usage record that is not its own,
    and records where its own entries start (`start_ordinal`, left out
    when `_OMITTED`)."""
    overrides = {"forked_from_id": THREAD} if forked else {}
    if forked and start_ordinal is not _OMITTED:
        overrides["subagent_history_start_ordinal"] = start_ordinal
    meta = meta_line(
        "2026-12-20T10:15:00.000Z", id=thread_id, session_id=THREAD, history_mode=history_mode,
        source=subagent_source(role=None, agent_path=_agent_path(task_name), parent_thread_id=THREAD),
        **overrides,
    )
    inherited = [
        meta_line("2026-12-20T09:00:00.000Z", id=THREAD, session_id=THREAD),
        turn_started("turn-1", timestamp="2026-12-20T10:00:00.000Z"),
        _record("parent-resp", "2026-12-20T10:00:01.500Z", input_tokens=9000, cached_input_tokens=0),
    ] if forked else []
    day = tmp_path / "2026" / "12" / "20"
    day.mkdir(parents=True, exist_ok=True)
    return write_lines(day / f"rollout-2026-12-20T10-15-00-{thread_id}.jsonl", [meta, *inherited, *lines])


def _run_manifest(tmp_path, run_id=RUN_ID, started=(), planned=(), **run_overrides):
    """A manifest for the run in `runs/<run_id>`, with an `agent_start`
    row and scope for each agent in `started`, and a dispatch-plan row for
    each agent in `planned`."""
    manifest = _manifest(tmp_path, output_dir=str(_run_dir(tmp_path, run_id)), **run_overrides)
    manifest["agents"]["started"] = [{"agent": agent, "scope": {"paths": ["src/a.py"]}} for agent in started]
    manifest["dispatch"] = {"agents": {agent: {"final_status": "dispatch"} for agent in planned}}
    return manifest


def _measure_run(tmp_path, orchestrator_lines, run_id=RUN_ID, started=(), planned=(), **run_overrides):
    (tmp_path / "repo").mkdir(exist_ok=True)
    _write(tmp_path, orchestrator_lines)
    manifest = _run_manifest(tmp_path, run_id, started, planned, **run_overrides)
    return review_rollout.enrich_run_rollout(manifest, tmp_path, RECOGNIZED)


def _row(payload, agent):
    [row] = [row for row in payload["agent_usage"] if row["agent"] == agent]
    return row


def test_each_tagged_child_is_its_agents_row_with_the_spawns_model_and_its_own_usage(tmp_path):
    """A child is its agent's by its task name; one that names no agent of
    this run, or that the host refused or the reader cannot name, is not.
    A repo-reviewer instance is an agent of this run when the dispatch
    plan names it, whether or not it reached `agent_start`."""
    children = [("code-reviewer", 1), ("review-reconciliator", 2), ("decision-reviewer", 3), ("repo-acme-reviewer", 1)]
    spawns = []
    for number, (agent, responses) in enumerate(children, 1):
        spawns += _spawn(_task(agent), _child_id(number), f"2026-12-20T10:15:0{number}.000Z")
        _write_child(tmp_path, _child_id(number), _task(agent), _child_turn("child-turn", 16, responses))
    helper = f"helper_{run_tag(RUN_ID)}"
    spawns += _spawn(helper, _child_id(8), "2026-12-20T10:15:08.000Z")
    _write_child(tmp_path, _child_id(8), helper, _child_turn("child-turn", 16))
    spawns += _spawn(_task("security-reviewer"), None, "2026-12-20T10:15:09.000Z", started=False)
    spawns += _spawn(_task("repo-beta-reviewer"), None, "2026-12-20T10:15:09.500Z", started=False)
    spawns += _spawn(_task("critic"), "../outside", "2026-12-20T10:15:10.000Z")

    payload = _measure_run(tmp_path, _orchestrator(spawns), started=["code-reviewer"],
                           planned=["code-reviewer", "repo-acme-reviewer", "repo-beta-reviewer"])

    assert [(row["agent"], row["agent_id"], row["model"], row["usage"], row["dispatched_at"])
            for row in payload["agent_usage"]] == [
        (agent, _child_id(number), SPAWN_MODEL, _times(ONE_RESPONSE, responses),
         f"2026-12-20T10:15:0{number}+00:00")
        for number, (agent, responses) in enumerate(children, 1)
    ]
    assert payload["correlation"]["expected_by_agent"] == {
        "code-reviewer": 1, "critic": 1, "decision-reviewer": 1, "repo-acme-reviewer": 1,
        "repo-beta-reviewer": 1, "review-reconciliator": 1, "security-reviewer": 1,
    }
    assert payload["correlation"]["missing_by_agent"] == {
        "critic": 1, "repo-beta-reviewer": 1, "security-reviewer": 1,
    }
    assert payload["usage"] == _times(ONE_RESPONSE, 2 + 1 + 2 + 3 + 1)
    assert "agent_transcript_missing" not in _codes(payload)


def test_a_spawn_refused_and_then_taken_under_the_same_name_is_one_expected_agent(tmp_path):
    """The host refuses a spawn while its limit of running children is
    reached, and the orchestrator asks again under the same task name once
    one has finished: one dispatch, which ran."""
    task_name = _task("code-reviewer")
    spawns = _spawn(task_name, None, "2026-12-20T10:15:01.000Z", started=False)
    spawns += _spawn(task_name, _child_id(1), "2026-12-20T10:15:02.000Z")
    _write_child(tmp_path, _child_id(1), task_name, _child_turn("child-turn", 16))

    payload = _measure_run(tmp_path, _orchestrator(spawns), started=["code-reviewer"])

    assert payload["correlation"]["expected_by_agent"] == {"code-reviewer": 1}
    assert payload["correlation"]["missing_by_agent"] == {}
    assert payload["completeness"]["agent_data"] is True


def test_a_redispatched_synthesis_agent_is_two_rows_and_its_warnings_once(tmp_path):
    """Both attempts forked: the agent's warnings are raised once each."""
    spawns = []
    for attempt in (1, 2):
        task_name = _task("decision-reviewer", attempt=attempt)
        spawns += _spawn(task_name, _child_id(attempt), f"2026-12-20T10:15:0{attempt}.000Z")
        _write_child(tmp_path, _child_id(attempt), task_name, _child_turn("child-turn", 16), forked=True)

    payload = _measure_run(tmp_path, _orchestrator(spawns))

    assert [row["agent_id"] for row in payload["agent_usage"]] == [_child_id(1), _child_id(2)]
    assert payload["correlation"]["expected_by_agent"] == {"decision-reviewer": 2}
    assert [warning for warning in payload["warnings"] if warning.get("agent") == "decision-reviewer"] == [
        {"code": "synthesis_redispatch", "agent": "decision-reviewer"},
        {"code": "agent_forked_context", "agent": "decision-reviewer"},
    ]


@pytest.mark.parametrize(
    "task_names,missing",
    [
        # One task name is one dispatch however often it was asked for.
        pytest.param([_task("decision-reviewer")] * 2, {"decision-reviewer": 1}, id="one-path-twice"),
        pytest.param([_task("decision-reviewer"), _task("decision-reviewer", attempt=2)], {"decision-reviewer": 2},
                     id="two-attempts"),
        pytest.param([_task("code-reviewer"), _task("decision-reviewer")], {"code-reviewer": 1, "decision-reviewer": 1},
                     id="two-agents"),
    ],
)
def test_one_thread_id_started_twice_is_neither_childs(tmp_path, task_names, missing):
    """Which start the thread is cannot be told, so neither is correlated,
    as on Claude Code. A follow-up to a child writes `interacted`, never a
    second `started`, so a repeated start is not the same child. Two
    starts under one task name are still one expected dispatch."""
    spawns = [line for number, task_name in enumerate(task_names, 1)
              for line in _spawn(task_name, _child_id(1), f"2026-12-20T10:15:0{number}.000Z")]
    _write_child(tmp_path, _child_id(1), task_names[0], _child_turn("child-turn", 16))

    payload = _measure_run(tmp_path, _orchestrator(spawns))

    assert payload["agent_usage"] == []
    assert payload["correlation"]["missing_by_agent"] == missing


def test_a_child_that_is_the_orchestrators_own_thread_is_a_duplicate(tmp_path):
    payload = _measure_run(tmp_path, _orchestrator(_spawn(_task("decision-reviewer"), THREAD,
                                                          "2026-12-20T10:15:01.000Z")))

    assert payload["agent_usage"] == []
    assert {"code": "duplicate_transcript_ignored", "agent": "decision-reviewer"} in payload["warnings"]


@pytest.mark.parametrize(
    "task_name,later_turn,manifest_overrides,responses,endings",
    [
        pytest.param(_task("code-reviewer"), _child_turn("child-turn-2", 20), {}, 2, 2,
                     id="follow-up-in-the-run"),
        # Work asked for after the run ended is not the run's, tagged or bare.
        pytest.param(_task("code-reviewer"), _child_turn("child-turn-2", 31), {}, 1, 1,
                     id="follow-up-after-the-run"),
        pytest.param(_codex_task_name("code-reviewer"), _child_turn("child-turn-2", 31), {}, 1, 1,
                     id="bare-follow-up-after-the-run"),
        # A turn in flight at the end stays whole, its responses after the end included.
        pytest.param(_task("code-reviewer"),
                     _child_turn("child-turn-2", 29, body=[_record("late-resp", "2026-12-20T10:30:30.000Z")]), {}, 3, 2,
                     id="turn-in-flight-at-the-end"),
        # With no end yet, the child is read to its end.
        pytest.param(_task("code-reviewer"), _child_turn("child-turn-2", 31), {"status": "running", "ended_at": None}, 2, 2,
                     id="run-with-no-end-yet"),
    ],
)
def test_a_child_that_received_a_follow_up_is_one_row_holding_the_turns_the_run_asked_for(
    tmp_path, task_name, later_turn, manifest_overrides, responses, endings
):
    _write_child(tmp_path, _child_id(1), task_name, _child_turn("child-turn-1", 16) + later_turn)

    payload = _measure_run(tmp_path, _orchestrator(_spawn(task_name, _child_id(1), "2026-12-20T10:15:01.000Z")),
                           started=["code-reviewer"], **manifest_overrides)

    [row] = payload["agent_usage"]
    assert (row["agent"], row["usage"]) == ("code-reviewer", _times(ONE_RESPONSE, responses))
    assert row["termination"]["stop_reasons"] == {"task_complete": endings}


@pytest.mark.parametrize(
    "lines,termination,api_error",
    [
        pytest.param(
            _child_turn("child-turn", 16, error="usage_limit_exceeded"),
            {"stop_reasons": {"task_complete": 1}, "api_errors": [{"status": None, "kind": "usage_limit_exceeded"}],
             "last_stop_reason": "task_complete"},
            True, id="completed-with-an-error",
        ),
        pytest.param(
            _child_turn("child-turn-1", 16) + _child_turn("child-turn-2", 20, end=None),
            {"stop_reasons": {"task_complete": 1, "turn_open": 1}, "api_errors": [], "last_stop_reason": "turn_open"},
            False, id="last-turn-open",
        ),
        # Nothing says how a child with no turn ended, so nothing is invented.
        pytest.param(
            [_reasoning("2026-12-20T10:16:01.000Z"), _record("child-resp", "2026-12-20T10:16:02.000Z")],
            None, False, id="no-turn",
        ),
        # A token `_safe_token` refuses is not kept: an abort reason, an error kind.
        pytest.param(
            _child_turn("child-turn-1", 16, error="Bad Kind") + _child_turn("child-turn-2", 20, end=None)
            + [event_line("turn_aborted", timestamp="2026-12-20T10:20:05.000Z", turn_id="child-turn-2",
                          reason="Not Safe")],
            {"stop_reasons": {"task_complete": 1}, "api_errors": [{"status": None, "kind": None}],
             "last_stop_reason": None},
            True, id="unsafe-tokens",
        ),
        pytest.param(
            [line for number in range(21) for line in _child_turn(f"child-turn-{number}", 5 + number,
                                                                  error="server_overloaded")],
            {"stop_reasons": {"task_complete": 21}, "api_errors": [{"status": None, "kind": "server_overloaded"}] * 20,
             "last_stop_reason": "task_complete"},
            True, id="errors-bounded",
        ),
    ],
)
def test_a_childs_termination_is_how_its_own_turns_ended(tmp_path, lines, termination, api_error):
    _write_child(tmp_path, _child_id(1), _task("decision-reviewer"), lines)

    payload = _measure_run(tmp_path, _orchestrator(_spawn(_task("decision-reviewer"), _child_id(1),
                                                          "2026-12-20T10:15:01.000Z")))

    assert _row(payload, "decision-reviewer")["termination"] == termination
    assert ("agent_api_error" in _codes(payload)) is api_error


@pytest.mark.parametrize(
    "lines,code",
    [
        pytest.param(_child_turn("t", 16, responses=0), "agent_transcript_usage_missing", id="no-usage-record"),
        pytest.param(_child_turn("t", 16)[:-1] + ['{"timestamp": "2026-12-20T10:1'] + _child_turn("t", 16)[-1:],
                     "agent_transcript_parse_gap", id="damaged-line"),
        pytest.param(_child_turn("t", 16) + [json.dumps({"type": "event_msg", "payload": {"type": "token_count"}})],
                     "agent_transcript_time_gap", id="untimestamped-entry"),
    ],
)
def test_evidence_a_childs_rollout_cannot_vouch_for_leaves_its_reads_and_ending_unmeasured(tmp_path, lines, code):
    _write_child(tmp_path, _child_id(1), _task("review-reconciliator"), lines)

    payload = _measure_run(tmp_path, _orchestrator(_spawn(_task("review-reconciliator"), _child_id(1),
                                                          "2026-12-20T10:15:01.000Z")))

    row = _row(payload, "review-reconciliator")
    assert {"code": code, "agent": "review-reconciliator"} in payload["warnings"]
    assert (row["repository_reads"], row["termination"]) == (None, None)


@pytest.mark.parametrize(
    "lines,flagged",
    [
        pytest.param(_child_turn("t", 16), False, id="clean-closed"),
        # A child is never exempt: its entries stopping mid-response mean it
        # was cut off, and its row says so.
        pytest.param(_child_turn("t", 16, end=None) + [_reasoning("2026-12-20T10:16:04.000Z")], True,
                     id="entries-stop-mid-response"),
        # The reviewer's reproduction: a measured response followed by a turn
        # with reasoning and no record keeps its partial counts. (Output with
        # no usable record at all is an unmeasured row, below.)
        pytest.param(_child_turn("t-1", 16) + _child_turn("t-2", 20, responses=0,
                                                          body=[_reasoning("2026-12-20T10:20:03.000Z")]),
                     True, id="a-later-turn-with-reasoning-and-no-record"),
        # No output and no record spent nothing: its zeros are true.
        pytest.param(_child_turn("t", 16, responses=0), False, id="no-output-and-no-record"),
    ],
)
def test_model_output_no_usage_record_follows_makes_a_childs_usage_short(tmp_path, lines, flagged):
    _write_child(tmp_path, _child_id(1), _task("code-reviewer"), lines)

    payload = _measure_run(tmp_path, _orchestrator(_spawn(_task("code-reviewer"), _child_id(1),
                                                          "2026-12-20T10:15:01.000Z")),
                           started=["code-reviewer"])

    assert ({"code": "agent_transcript_parse_gap", "agent": "code-reviewer"} in payload["warnings"]) is flagged
    if flagged:
        assert payload["completeness"]["agent_data"] is False


_HALF_WRITTEN = '{"timestamp": "2026-12-20T10:1'


_RUNNING = {"status": "running", "ended_at": None}


@pytest.mark.parametrize(
    "lines,run,parse_gap",
    [
        # The child returned: its file is no longer being written, whatever
        # the parent's run is doing.
        pytest.param(_child_turn("t", 16) + [_HALF_WRITTEN], _RUNNING, True, id="child-ended"),
        pytest.param(_child_turn("t", 16, end=None) + [_HALF_WRITTEN], _RUNNING, False, id="child-still-running"),
        # Once the run has settled no child of it is still being written.
        pytest.param(_child_turn("t", 16, end=None) + [_HALF_WRITTEN], {}, True, id="turn-open-in-a-settled-run"),
    ],
)
def test_a_childs_half_written_last_line_is_a_gap_unless_the_child_is_still_running(tmp_path, lines, run, parse_gap):
    _write_child(tmp_path, _child_id(1), _task("code-reviewer"), lines)

    payload = _measure_run(tmp_path, _orchestrator(_spawn(_task("code-reviewer"), _child_id(1),
                                                          "2026-12-20T10:15:01.000Z")),
                           started=["code-reviewer"], **run)

    assert ({"code": "agent_transcript_parse_gap", "agent": "code-reviewer"} in payload["warnings"]) is parse_gap


def test_a_child_whose_start_has_no_timestamp_has_no_dispatch_instant(tmp_path):
    _write_child(tmp_path, _child_id(1), _task("decision-reviewer"), _child_turn("t", 16))
    spawn = [spawn_call(_task("decision-reviewer"), "2026-12-20T10:15:01.000Z"),
             child_started(_child_id(1), _agent_path(_task("decision-reviewer")), SPAWN_MODEL, None)]

    payload = _measure_run(tmp_path, _orchestrator(spawn))

    assert _row(payload, "decision-reviewer")["dispatched_at"] is None


def test_a_childs_commands_are_its_reads_and_its_builder_save(tmp_path):
    """The reconciliator reads repository files, one of them with a
    command that failed; the reviewer reads two ranges of its scoped diff
    and saves through the builder envelope, the second save after the
    first failed."""
    repo = tmp_path / "repo"
    (repo / "src").mkdir(parents=True)
    for name in ("a.py", "b.py", "c.py", "d.py"):
        (repo / "src" / name).write_text("x = 1\n")
    output_dir = str(_run_dir(tmp_path))
    patch = scoped_diff_path(output_dir, "code")
    os.makedirs(os.path.dirname(patch))
    with open(patch, "w") as handle:
        handle.write("".join(f"line {number}\n" for number in range(1, 41)))
    save = (f"PIRATEGOAT_PLUGIN_ROOT=/plugin PIRATEGOAT_OUTPUT_DIR={output_dir} PIRATEGOAT_REVIEWER_NAME=code "
            "PIRATEGOAT_PR_ID=7 python3 - <<'PY'\nprint('saved')\nPY")

    def commands(*scripts):
        # Codex records the directory as a `file://` URI.
        return [_command(script, f"2026-12-20T10:16:03.{index:03d}Z", exit_code=exit_code, cwd=repo.as_uri())
                for index, (script, exit_code) in enumerate(scripts)]

    reconciliator = commands(("cat src/a.py", 0), ("sed -n '1,5p' src/b.py", 0), ("rg -n needle src/c.py", 0),
                             ("cat src/a.py", 0), ("cat src/d.py", 1))
    reviewer = commands((f"sed -n '1,10p' {patch}", 0), (f"sed -n '5,20p' {patch}", 0), (save, 1), (save, 0))
    _write_child(tmp_path, _child_id(1), _task("review-reconciliator"), _child_turn("t", 16, body=reconciliator))
    _write_child(tmp_path, _child_id(2), _task("code-reviewer"), _child_turn("t", 16, body=reviewer))
    spawns = [*_spawn(_task("review-reconciliator"), _child_id(1), "2026-12-20T10:15:01.000Z"),
              *_spawn(_task("code-reviewer"), _child_id(2), "2026-12-20T10:15:02.000Z")]

    payload = _measure_run(tmp_path, _orchestrator(spawns), started=["code-reviewer"])

    assert _row(payload, "review-reconciliator")["repository_reads"] == 3
    reviewer_row = _row(payload, "code-reviewer")
    assert (reviewer_row["patch_lines"], reviewer_row["patch_lines_read"]) == (40, 20)
    [builder] = payload["artifact_writes"]["by_agent"]
    assert (builder["agent"], builder["builder_attempts"], builder["builder_successes"], builder["recovered"]) == (
        "code-reviewer", 2, 1, True)


def _second_run_turn():
    """A later human turn, 10:31, that runs a second review (tag `9a41`)
    with three orchestrator responses, one spawn, and nothing after it."""
    return [
        turn_started("turn-2", timestamp="2026-12-20T10:31:00.000Z"),
        _turn_context("2026-12-20T10:31:00.500Z"),
        *(line for second in (1, 2, 3)
          for line in (_reasoning(f"2026-12-20T10:31:0{second}.000Z"),
                       _record(f"resp-b{second}", f"2026-12-20T10:31:0{second}.500Z"))),
        *_spawn(_task("code-reviewer", OTHER_RUN_ID), _child_id(2), "2026-12-20T10:40:00.000Z"),
        event_line("task_complete", timestamp="2026-12-20T10:59:00.000Z", turn_id="turn-2"),
    ]


_SECOND_RUN = {"started_at": "2026-12-20T10:31:05Z", "ended_at": "2026-12-20T10:59:00Z"}


@pytest.mark.parametrize(
    "run_id,window,child,orchestrator_responses",
    [
        pytest.param(RUN_ID, {}, _child_id(1), 2, id="first-run"),
        pytest.param(OTHER_RUN_ID, _SECOND_RUN, _child_id(2), 3, id="second-run"),
    ],
)
def test_two_runs_in_one_thread_each_hold_only_their_own_children_and_usage(
    tmp_path, run_id, window, child, orchestrator_responses
):
    lines = _orchestrator(_spawn(_task("code-reviewer"), _child_id(1), "2026-12-20T10:15:01.000Z"))
    lines += _second_run_turn()
    _write_child(tmp_path, _child_id(1), _task("code-reviewer"), _child_turn("t", 16))
    _write_child(tmp_path, _child_id(2), _task("code-reviewer", OTHER_RUN_ID), _child_turn("t", 41))

    payload = _measure_run(tmp_path, lines, run_id, started=["code-reviewer"], **window)

    assert [row["agent_id"] for row in payload["agent_usage"]] == [child]
    assert payload["orchestrator_usage_by_model"] == {MODEL: _times(ONE_RESPONSE, orchestrator_responses)}


@pytest.mark.parametrize(
    "run_id,window,child",
    [
        pytest.param(RUN_ID, {"ended_at": "2026-12-20T10:20:00Z"}, _child_id(1), id="first-run"),
        pytest.param(OTHER_RUN_ID, {"started_at": "2026-12-20T10:20:05Z"}, _child_id(2), id="second-run"),
    ],
)
def test_two_runs_whose_spawns_share_one_window_are_told_apart_by_tag(tmp_path, run_id, window, child):
    """Two runs started in one human turn share that turn as their window
    (the module docstring's limit for orchestrator usage); their children
    still belong to the run their task names carry."""
    spawns = [*_spawn(_task("code-reviewer"), _child_id(1), "2026-12-20T10:15:01.000Z"),
              *_spawn(_task("code-reviewer", OTHER_RUN_ID), _child_id(2), "2026-12-20T10:25:01.000Z")]
    _write_child(tmp_path, _child_id(1), _task("code-reviewer"), _child_turn("t", 16))
    _write_child(tmp_path, _child_id(2), _task("code-reviewer", OTHER_RUN_ID), _child_turn("t", 26))

    payload = _measure_run(tmp_path, _orchestrator(spawns), run_id, started=["code-reviewer"], **window)

    assert [row["agent_id"] for row in payload["agent_usage"]] == [child]
    assert payload["correlation"]["expected_by_agent"] == {"code-reviewer": 1}


@pytest.mark.parametrize(
    "child,code",
    [
        pytest.param("forked", "agent_forked_context", id="forked"),
        pytest.param("nested", "agent_nested_subagent_unmeasured", id="nested"),
    ],
)
def test_a_child_the_reader_cannot_fully_measure_is_measured_from_its_own_entries_and_warns(tmp_path, child, code):
    """A fork's copy of its parent's history is not its own usage; a
    child's own children are not read."""
    grandchild = child_started(_child_id(9), _agent_path(_codex_task_name("helper"), _agent_path(_task("code-reviewer"))),
                               SPAWN_MODEL, "2026-12-20T10:16:03.000Z")
    _write_child(tmp_path, _child_id(1), _task("code-reviewer"),
                 _child_turn("t", 16, body=[grandchild] if child == "nested" else ()), forked=child == "forked")

    payload = _measure_run(tmp_path, _orchestrator(_spawn(_task("code-reviewer"), _child_id(1),
                                                          "2026-12-20T10:15:01.000Z")),
                           started=["code-reviewer"])

    assert _row(payload, "code-reviewer")["usage"] == ONE_RESPONSE
    agent_warnings = [warning["code"] for warning in payload["warnings"] if warning.get("agent") == "code-reviewer"]
    assert agent_warnings == [code]


def _no_rollout(tmp_path, monkeypatch):
    pass


def _rollout_unreadable_once_found(tmp_path, monkeypatch):
    path = _write_child(tmp_path, _child_id(1), _task("code-reviewer"), _child_turn("t", 16))
    own_entries = review_rollout.codex_rollout.iter_own_entries

    def refuse_the_child(candidate):
        if candidate == path:
            raise PermissionError(13, "Permission denied")
        return own_entries(candidate)

    monkeypatch.setattr(review_rollout.codex_rollout, "iter_own_entries", refuse_the_child)


@pytest.mark.parametrize(
    "make_missing",
    [
        pytest.param(_no_rollout, id="no-rollout"),
        pytest.param(_rollout_unreadable_once_found, id="unreadable-once-found"),
    ],
)
def test_a_child_whose_rollout_is_gone_is_an_unmeasured_row(tmp_path, monkeypatch, make_missing):
    make_missing(tmp_path, monkeypatch)

    payload = _measure_run(tmp_path, _orchestrator(_spawn(_task("code-reviewer"), _child_id(1),
                                                          "2026-12-20T10:15:01.000Z")),
                           started=["code-reviewer"])

    row = _row(payload, "code-reviewer")
    assert row["available"] is False
    assert [row[key] for key in ("usage", "tool_calls", "repository_reads", "termination")] == [None] * 4
    assert {"code": "agent_transcript_missing", "agent": "code-reviewer"} in payload["warnings"]


@pytest.mark.parametrize(
    "child,lines",
    [
        # Where a fork's own entries start is unknown, so the copied history,
        # the parent's usage included, cannot be told from its own.
        pytest.param({"forked": True, "start_ordinal": _OMITTED}, None, id="fork-without-a-start"),
        pytest.param({"forked": True, "start_ordinal": "4"}, None, id="fork-with-a-start-that-is-not-a-count"),
        pytest.param({"forked": True, "start_ordinal": -1}, None, id="fork-with-a-negative-start"),
        pytest.param({"history_mode": "legacy"}, None, id="history-mode-the-readers-were-not-checked-against"),
        # The child spent tokens and no record says how many: zeros would be
        # a measured zero (the reviewer's reproduction read 2/2 measured).
        pytest.param({}, _child_turn("t", 16, responses=0, body=[_reasoning("2026-12-20T10:16:03.000Z")]),
                     id="output-and-no-record"),
        pytest.param({}, _child_turn("t", 16, responses=0, body=[
            _reasoning("2026-12-20T10:16:03.000Z"), _record("t-resp", "2026-12-20T10:16:04.000Z", input_tokens=-1)]),
                     id="output-and-only-unreadable-records"),
        # It parses, but its cached input exceeds its input: it produces no usage map.
        pytest.param({}, _child_turn("t", 16, responses=0, body=[
            _reasoning("2026-12-20T10:16:03.000Z"),
            _record("t-resp", "2026-12-20T10:16:04.000Z", input_tokens=10, cached_input_tokens=80)]),
                     id="output-and-only-contradictory-records"),
        # A record is evidence a response ran, with or without its output.
        pytest.param({}, _child_turn("t", 16, responses=0, body=[
            _record("t-resp", "2026-12-20T10:16:04.000Z", input_tokens=100, cached_input_tokens=101)]),
                     id="only-a-contradictory-record"),
        # A damaged line may have held a record: no record read is not zero spent.
        pytest.param({}, _child_turn("t", 16, responses=0, body=['{"timestamp": "2026-12-20T10:16:0']),
                     id="a-damaged-line-and-no-record"),
    ],
)
def test_a_child_the_reader_cannot_measure_is_an_unmeasured_row(tmp_path, child, lines):
    _write_child(tmp_path, _child_id(1), _task("code-reviewer"), lines or _child_turn("t", 16), **child)

    payload = _measure_run(tmp_path, _orchestrator(_spawn(_task("code-reviewer"), _child_id(1),
                                                          "2026-12-20T10:15:01.000Z")),
                           started=["code-reviewer"])

    row = _row(payload, "code-reviewer")
    assert (row["available"], row["usage"]) == (False, None)
    assert {"code": "agent_transcript_missing", "agent": "code-reviewer"} in payload["warnings"]
    assert payload["completeness"]["agent_data"] is False
    assert payload["usage"] == _times(ONE_RESPONSE, 2)


# The allocating response asks for a child before its usage record; the
# record and the child's start then come before or after the allocation.
_ALLOCATING_SPAWN = [_reasoning("2026-12-20T10:31:00.000Z"),
                     spawn_call(_codex_task_name("code-reviewer"), "2026-12-20T10:31:00.100Z"),
                     _exec_call("2026-12-20T10:31:00.200Z")]
_ALLOCATING_START = child_started(_child_id(1), _agent_path(_codex_task_name("code-reviewer")), SPAWN_MODEL,
                                  "2026-12-20T10:31:00.600Z")


@pytest.mark.parametrize(
    "allocating_response",
    [
        pytest.param(_ALLOCATING_SPAWN + [_ALLOCATING_RECORD, _ALLOCATING_START] + _ALLOCATING_COMMANDS[1:],
                     id="record-before-its-commands"),
        pytest.param(_ALLOCATING_SPAWN + [_ALLOCATING_START] + _ALLOCATING_COMMANDS[1:]
                     + [_ALLOCATING_RECORD.replace("10:31:00.500", "10:31:03.000")],
                     id="record-after-its-commands"),
    ],
)
def test_a_spawn_by_the_response_that_allocates_the_next_run_is_not_the_runs(tmp_path, allocating_response):
    """A bare task name names no run, so only the window keeps the next
    run's spawn out, in either order of the record."""
    _write_child(tmp_path, _child_id(1), _codex_task_name("code-reviewer"), _child_turn("t", 32))

    payload = _measure_run(tmp_path, _lines() + _LAST_RESPONSE + allocating_response)

    assert payload["usage"] == _times(ONE_RESPONSE, 3)
    assert (payload["agent_usage"], payload["correlation"]["expected_by_agent"]) == ([], {})


# A turn aborted before any response: no output, no usage record.
_NO_RESPONSE = object()


def _turn_at(turn_id, minute, effort, reasoning):
    """One child turn started by `/root` at 10:<minute>, its context
    recording `effort` (None records none), and one response of 20 output
    tokens whose record carries `reasoning` of them (None leaves it out);
    with `_NO_RESPONSE`, a turn aborted before any response."""
    def at(second):
        return f"2026-12-20T10:{minute:02d}:{second:02d}.000Z"

    if reasoning is _NO_RESPONSE:
        body, end = [], "turn_aborted"
    else:
        body, end = [_record(f"{turn_id}-resp", at(2), output_tokens=20, reasoning_output_tokens=reasoning)], "task_complete"
    return [
        turn_started(turn_id, initiating_agent_path="/root", parent_turn_id="turn-1", timestamp=at(0)),
        _turn_context(at(0), effort=effort),
        *body,
        event_line(end, timestamp=at(5), turn_id=turn_id),
    ]


@pytest.mark.parametrize(
    "turns,effort,reasoning",
    [
        pytest.param([("high", 10), ("high", 0), ("high", 5)], "high", 15, id="one-effort-and-every-count"),
        pytest.param([("high", 10), ("high", None), ("high", 5)], "high", None, id="a-response-without-a-count"),
        pytest.param([("high", 10), ("high", -1), ("high", 5)], "high", None, id="a-response-with-an-unusable-count"),
        pytest.param([("high", 1), ("medium", 1)], "mixed", 2, id="two-efforts"),
        pytest.param([(None, 1), (None, 1)], None, 2, id="no-effort-recorded"),
        pytest.param([("High; rm -rf", 1)], None, 1, id="an-effort-that-is-not-a-safe-token"),
        # A turn that ran no response ran nothing at its effort.
        pytest.param([("high", 1), ("low", _NO_RESPONSE)], "high", 1, id="a-turn-with-no-response"),
        pytest.param([("low", _NO_RESPONSE)], None, 0, id="only-a-turn-with-no-response"),
    ],
)
def test_a_childs_effort_and_reasoning_count_are_read_from_its_turns(tmp_path, turns, effort, reasoning):
    """The effort is what the child's own turns ran at, one value or
    `mixed`; the reasoning count is a part of `output_tokens`, kept only
    when every record carried one, in the row and the run's total alike.
    The orchestrator's effort is its window's: the turn before the run ran
    at another effort and is not counted."""
    child_lines = []
    for index, (value, count) in enumerate(turns):
        child_lines += _turn_at(f"child-turn-{index}", 16 + index, value, count)
    _write_child(tmp_path, _child_id(1), _task("code-reviewer"), child_lines)
    lines = _lines()
    lines[1] = _turn_context("2026-12-20T09:00:01.000Z", effort="low")
    lines[7] = _turn_context("2026-12-20T10:00:00.500Z", effort="high")
    spawns = _spawn(_task("code-reviewer"), _child_id(1), "2026-12-20T10:15:01.000Z")

    payload = _measure_run(tmp_path, _orchestrator(spawns, lines), started=["code-reviewer"])

    row = _row(payload, "code-reviewer")
    assert row["effort"] == effort
    assert payload["orchestrator_effort"] == "high"
    assert row["usage"]["output_tokens"] == 20 * sum(count is not _NO_RESPONSE for _, count in turns)
    assert row["usage"].get("reasoning_output_tokens") == reasoning
    orchestrator_reasoning = 2 * ONE_RESPONSE["reasoning_output_tokens"]
    assert payload["usage"].get("reasoning_output_tokens") == (
        None if reasoning is None else reasoning + orchestrator_reasoning
    )
    assert ("reasoning_output_tokens" in payload["usage"]) is (reasoning is not None)
