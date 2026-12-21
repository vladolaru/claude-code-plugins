#!/usr/bin/env python3
"""The Codex session source: a review run measured from Codex rollouts.

`review_transcript.ClaudeRunSource` reads a run from Claude Code's
session files; this module reads the same facts from the Codex CLI's
and hands them to `run_payload.assemble_run_payload()`, which builds the
one payload both hosts share. Everything that knows the rollout schema
is in `codex_rollout.py`; this module only cuts and counts what its
readers return.

## A Codex run's sessions

Codex writes one thread per rollout file,
`~/.codex/sessions/YYYY/MM/DD/rollout-<time>-<thread id>.jsonl`. The
orchestrator is the root thread the review command ran in; each
subagent it spawns is a thread of its own, in its own rollout, pointing
back at it. On Codex the manifest's `run.session_id` is the
orchestrator's thread id: the Codex adapters pass `--session-id
"${CODEX_THREAD_ID}"` to step 1 (`generate_codex_compat.py`), and a
root's thread id is its session id. `codex_rollout.find_thread()`
locates the rollout by that id, and `codex_rollout.find_child_thread()`
each child's, by the thread id its parent recorded, in the day
directories around the instant the child started.

## A run's children

The Codex briefings spawn each reviewer, the reconciliator and the
decision critic under a task name `pipeline_contract._codex_task_name()`
builds: the agent's name, then the run's tag (`run_paths.run_tag()` of
the output directory: the whole run id for a run directory, such as
`20261220t141858z_2d29`), then `_<attempt>` from the second attempt on.
Codex places the child at the agent path `/root/<task name>`.

- `expected_calls()` counts the task names the `spawn_agent` calls in
  the orchestrator's window asked for (`codex_rollout.spawn_requests()`)
  that `pipeline_contract.codex_task_attempt()` assigns to an agent with
  this run's tag, each name once. A task name is one dispatch: the host
  refuses a second spawn under a name a child already took, so a name is
  asked for again only after a refusal ("agent thread limit reached",
  the host's limit on running children; 3 refusals in 2 runs on
  2026-12-21, each taken on the second request). A spawn the host
  refused and the orchestrator never repeated stays expected, and no
  child correlates it. The schema-gap set
  is empty: a call carries its task name in its own arguments, and a
  call whose arguments do not parse to one is skipped by
  `spawn_requests()`, so it is not expected and raises nothing; if it
  started a child, the child's `started` item still correlates it
  (none such on 2026-12-20).
- `dispatches()` takes the children that started in the window
  (`codex_rollout.child_spawns()`) at `/root/<task name>` with such a
  name: the dispatch's agent is that agent, its `agent_id` the child's
  thread id, its model the spawn's (through `_safe_model`), and
  `dispatched_at` the instant the child started (its `started` item).
  `run_payload.Dispatch` defines that field as the instant the main
  session issued the dispatch; here it is later than the `spawn_agent`
  call by the time the host took to start the child. The agents a name may
  be are the recognized ones and the repo-reviewer instances the run
  planned (the manifest's `dispatch.agents`) or started, so a spawn for
  a planned instance that never reached `agent_start` is expected and
  uncorrelated, as on Claude Code; a manifest that could not record the
  plan names only the instances that started. A name of no agent of this run (another run's tag, a
  helper the orchestrator spawned), a deeper path, or a thread id that is
  not a safe id is not a dispatch. A thread id that started more than
  once is no dispatch at all, as a Claude Code agent id two dispatches
  resolve to is not: which start it is cannot be told. It is not a
  follow-up either, since a message to an existing child (`followup_task`,
  `send_message`) writes an `interacted` item, never a second `started`
  (on 2026-12-20: 4 of 4 and 297 of 297 calls; 0 of 98 started threads
  started twice). Dispatches are in entry order, which is `dispatched_at`
  order in a well-formed rollout.
- `codex_task_attempt()` also accepts the bare agent name, which runs
  before task names carried the tag (1.128.1) spawned under. A bare name
  says nothing about which run spawned it, so the window alone keeps it
  to this run; Codex refuses a second spawn under one task name in a
  thread, so a bare name is spawned once per thread at most.
- `dispatch_facts()` reads the child's own entries
  (`codex_rollout.iter_own_entries()`) up to the first of its turns that
  started after `run.ended_at` (`_child_end`), tagged or bare: work the
  orchestrator asked for after the run delivered is not the run's, as a
  later prompt closes a Claude Code subagent's window. A turn in flight
  at the end stays whole, and a run with no end yet reads the child to
  its end. The tag decides which run a child belongs to, not how much of
  it is read. The calls, the usage (each
  response once, as for the orchestrator) and the gaps are read as for
  the orchestrator. `termination` comes from the child's own turns
  (`_termination`): each turn's ending is a stop reason
  (`task_complete`, `turn_aborted_<reason>`, or `turn_open` for a turn
  whose end was never written or that is still running), the last
  turn's is `last_stop_reason`, and each completed turn's error token is
  an API error with no status, since Codex records none. A child with no
  turn has no termination. A child whose rollout is not found or cannot
  be read is `"missing"`, and so is one whose own entries these readers
  cannot tell (`_history_readable`): a `history_mode` other than
  `paginated`, or a fork whose line 1 records no usable
  `subagent_history_start_ordinal`, whose copied parent history would
  otherwise be counted as its own. So is a child whose usage is not
  measured (`_usage_measured`, the rule the orchestrator's
  `usage_records_absent` also applies): a row of zeros would claim a
  measured zero the entries cannot support. Each is an unmeasured row
  with `agent_transcript_missing`, expected and not measured. A child
  read in full with no model output and no record spent nothing and
  keeps its zeros. A thread already read, the orchestrator's included,
  is `"duplicate"`.

`extra_warnings()` adds one code, once per agent:
`agent_forked_context`, when the child was forked from the orchestrator
(`forked_from_id` set), so it started with the orchestrator's history
instead of a clean context. It is still measured from its own entries;
the copied history is the parent's and is not counted.

A child that spawned children of its own is `unmeasured_subagents`
(`run_payload`'s docstring): their rollouts are not read, so its usage
and the run's miss theirs. The assembly raises
`agent_nested_subagent_unmeasured` and counts the run's agent data
incomplete, and `usage_snapshot.py` reads the subagent half `partial`.

## The run's window

One thread can hold several runs, and other work besides: a session
reused for a second review, or `/pr-review-and-test`, which starts a
`/pr-test` in the same turn as the review. So the run is cut out of the
thread by position, with the manifest's bounds deciding where:

- It opens at the `task_started` of the last human turn that started at
  or before `run.started_at`. Both manifest bounds are written inside
  pipeline subprocesses, so the turn that triggered the run, and the
  run-directory allocation it issued, come a little before
  `started_at`. With no such turn it opens at the thread's first entry,
  unless the thread's first turn is a human turn after the run's end:
  that thread holds none of the run (`invalid_run_window`).
- It closes at the `task_started` of the first human turn that started
  after `run.ended_at` (after `started_at` while the run has no end).
  A turn an agent started (a subagent's notification, `initiating_agent_path`
  `/root`) is part of the run and closes nothing.
- After `run.ended_at` it also closes at a command that allocates
  another run (`run_payload._allocates_run`), and earlier still, at the
  first tool call of the response that issued that command
  (`_allocating_response_start`), since that response is the next run's.
  No field ties a command to its response (`codex_rollout.is_tool_call`
  has the measurement), so the response is found by position. A
  response writes its tool calls, then its `token_usage_record`, and
  its commands usually complete after the record; on the 2026-12-20
  root rollouts 97 of 3,001 command completions came before their
  response's record. So when a tool call follows the last record before
  the allocating command, that call is the allocating response's first,
  and the record and its response's later commands stay with this run;
  otherwise the last record is the allocating response's own, and the
  cut is at the first call between the record before it and it. Either
  way the allocating response's calls, its `spawn_agent` calls among
  them, and its record are the next run's. What it wrote before its
  first call, its reasoning entries, stays inside this run's window;
  nothing is counted from them. The cut never reaches back past the last
  entry at or before `run.ended_at`.
- A window with no entry at or after `run.started_at` does not hold the
  run (`run_payload._holds_the_run`), even when a later entry of the
  thread is: the run is `invalid_run_window`.

Whole turns, not timestamps, because the run's opening turn starts
before `started_at` and its presentation ends after `ended_at`. This is
the window `review_transcript._bounded_jsonl_entries` cuts on Claude
Code, with two differences: with no `run.ended_at` and no human turn
before `started_at`, the first human turn closes this window but not the
Claude Code one; and an entry without a timestamp is kept here and
flagged for every entry type, where the Claude Code source drops it and
flags only assistant and user records. One limit both hosts share: two
runs started within one human turn share that turn as their opening, so
the second run's window holds the first run's orchestrator usage and
calls (not seen in real runs). Their tagged children are still told
apart, by the tag in their task names; a bare-named child is counted in
every run whose window holds its start.

## What is counted

- Usage: each `token_usage_record` in the window, mapped with
  `snapshot_usage()`, counted once by its `response_id` (a repeat
  replaces the earlier record), totalled overall, per model (the
  record's `model`, through `run_payload._safe_model`) and per step
  (`run_payload.usage_by_step()`). A record whose five required counters
  cannot be read or map to a negative count makes the usage invalid,
  which the assembly reports as a parse gap. A record's
  `reasoning_output_tokens` is passed, as recorded, to
  `usage_maps._usage_from_counts`, which decides what the response's map
  carries; an unusable one leaves the count out and the record counted.
- Usage the host never recorded: a response writes its output and then
  its record, so model output that no record follows before its turn
  ends (at `task_complete`, `turn_aborted`, the next `task_started`, or
  the end of the entries) is a response whose tokens are in no record
  (`codex_rollout.uncovered_output`; on disk, always a turn that ended in
  an error after a response wrote its reasoning). It makes the usage
  invalid, a parse gap, for the orchestrator's window and a child alike:
  the total keeps what was recorded and is marked incomplete. A session
  with no usable record at all is not measured instead
  (`_usage_measured`): the orchestrator's `usage_records_absent`, a
  child's unmeasured row (children, above). Coverage is
  judged over the whole thread, so output inside the window whose record
  lies past its cut (the allocating response's reasoning) is covered. A
  child whose entries stop mid-response was cut off and is flagged. The
  orchestrator's response in flight at capture time (its last turn still
  open at the end of the rollout while the run is not settled, the
  response running the step-9 or step-11 capture) has no usage record
  yet and is not counted. A later measurement of the same run, by the
  cohort tool, finds its record and counts it; once the run has settled
  no response of it is in flight, so a rollout that stops mid-response
  is flagged.
- Effort: the `effort` of each `turn_context` of a turn that holds a
  usage record in the entries the usage is read from
  (`codex_rollout.turn_efforts()`), the orchestrator's window or a
  child's entries up to its end, so the effort and the usage describe
  the same responses (`run_payload._session_effort`); a turn with no
  response adds no effort. A
  child's is what its turns ran at, not the effort its spawn asked for.
- Calls: each `CommandExecution` in the window is a `Bash` call record
  (`run_payload`'s docstring) carrying its script, its exit code's state
  (0 success; non-zero a `structured_failure`, or `poll_outcome` when
  `run_payload._is_poll_outcome` recognises it, or `search_miss` when
  `run_payload._is_search_miss` does on the item's output; none
  unresolved), its repository-relative directory and its output. Each other tool item
  (`apply_patch`, `mcp__<server>__<tool>`, `web_search`) is a call under
  that name with an empty input, reported as `Other` in a failure row, as
  an MCP call is on Claude Code; the name is what a later success must
  share to recover a failure (`run_payload`'s call record), so one MCP
  tool never recovers another's failure. Calls are in the order their items completed, which is
  the order they were issued except for commands that ran side by side.
  A child's calls are read the same way.
- Not counted: a spawn or other collaboration call (`spawn_agent`,
  `wait_agent`) as a call record, and the usage of a child's own
  children (`agent_nested_subagent_unmeasured`).

A damaged line inside the window is a parse gap, except a half-written
last line of a thread still being written: the orchestrator's while the
run is not settled (`run_payload._run_settled`), a child's while the run
is not settled and the child's own last turn has no end entry. A child
that returned is not being written, so its damaged last line is a gap
even while the parent's run is open; in a settled run every child's is.
The Claude Code source reports that line as a parse gap either way. An entry inside the window
without a usable timestamp is a time gap. Entries outside the window
are not read for either.

## Unavailable reasons

`enrich_run_rollout()` returns `run_payload.unavailable(reason)` when it
cannot measure the run:

- `missing_session_id`: the manifest has no `run.session_id`, or one
  that is not a safe id (`run_payload._SAFE_ID`).
- `rollout_not_found`: no readable rollout under the sessions root
  holds the thread with that id.
- `invalid_run_window`: the manifest's `run.started_at` and
  `run.ended_at` are not a valid window (`run_payload._run_window`), or
  the window cut from the thread holds no entry at or after the start
  (`run_payload._holds_the_run`).
- `unsupported_history_mode`: the thread's `history_mode` is not
  `paginated`, the only mode these readers were checked against (every
  rollout from CLI 0.174 on), or the thread is a fork that records no
  usable start of its own entries.
- `unsupported_multi_agent_version`: the multi-agent version in force
  during the run's window is not `v2`; the spawn and child records these
  readers rely on are v2's. That version is read from the `turn_context`
  entries inside the window and, when the window's first turn records
  none of its own, from the last one before it, in force when the
  window opened (`codex_rollout.contexts_in_force`,
  `codex_rollout.multi_agent_version`). A turn that records its own
  context does not fall back, so an earlier turn's version is not the
  run's. More than one value, or none inside the window and none
  before, is no known version and is refused the same way, as an
  unrecorded version always was.
- `usage_records_absent`: the window's usage is not measured
  (`_usage_measured`): it holds no usable `token_usage_record` (a CLI
  before 0.153.2 writes none) and either shows a response ran (model
  output, or a record that produces no usage map) or holds a damaged
  line, so a zero total would be a measured zero for tokens that may
  have been spent.
"""

from __future__ import annotations

import os
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable, Literal

_ANALYSIS_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, _ANALYSIS_DIR)
# Sibling package in scripts/review: the task names the Codex briefings
# spawn children under, and the run tag they carry.
sys.path.insert(0, os.path.dirname(_ANALYSIS_DIR))
# The host-neutral base module and the rollout reader, imported by name;
# `_require_sibling` below fails this load when a copy from another
# directory answered instead.
import codex_rollout  # noqa: E402
from review.pipeline_contract import codex_task_attempt  # noqa: E402
from review.run_paths import run_tag  # noqa: E402
from run_payload import (  # noqa: E402
    _MAX_API_ERRORS,
    _allocates_run,
    _holds_the_run,
    _SAFE_ID,
    Dispatch,
    SessionFacts,
    _aware_timestamp,
    _expected_agents,
    _is_poll_outcome,
    _is_recognized_reviewer,
    _is_search_miss,
    _repo_relative_cwd,
    _run_settled,
    _run_window,
    _safe_model,
    _safe_token,
    _session_effort,
    _usage_from_counts,
    _usage_totals,
    analyze_calls,
    assemble_run_payload,
    unavailable,
    usage_by_step,
)
# Re-exported: `cohort.py` reads the expected-exit categories from the
# module `contracts._session_source` loaded for a run's host.
from run_payload import EXPECTED_EXIT_CATEGORIES  # noqa: E402,F401


def _require_sibling(name: str) -> None:
    """Fail this load when module `name` was imported from another directory.

    Directories are compared resolved, so an install whose files are
    symlinks passes; a module with no file fails."""
    path = getattr(sys.modules.get(name), "__file__", None)
    if not path or os.path.realpath(os.path.dirname(os.path.abspath(path))) != os.path.realpath(_ANALYSIS_DIR):
        raise ImportError(f"{name} was loaded from {path}, not from {_ANALYSIS_DIR}")


_require_sibling("run_payload")
_require_sibling("codex_rollout")


SUPPORTED_HISTORY_MODE = "paginated"
SUPPORTED_MULTI_AGENT_VERSION = "v2"


def _history_readable(thread: codex_rollout.ThreadMeta) -> bool:
    """Whether these readers can tell the thread's own entries: its history
    is `paginated`, the one mode they were checked against, and, for a
    fork, line 1 says where its own entries start."""
    return thread.history_mode == SUPPORTED_HISTORY_MODE and thread.own_start_ordinal is not None


def snapshot_usage(counters: dict[str, int]) -> dict[str, int] | None:
    """One response's usage map (`usage_maps._usage_from_counts`) from the
    counters `codex_rollout.response_usage()` reads.

    Codex's `input_tokens` includes the cached input and the input written
    to the cache, so the non-cached input is what is left after both;
    `cached_input_tokens` is the cache read and `cache_write_input_tokens`
    the cache creation. `output_tokens` already includes the reasoning
    tokens, which are not added again: `reasoning_output_tokens` is passed
    as recorded, or None when the record carries none, and
    `_usage_from_counts` decides what the map carries. None when
    the non-cached input would be negative: counters that contradict each
    other are not a count.
    """
    non_cached = (
        counters["input_tokens"]
        - counters["cached_input_tokens"]
        - counters["cache_write_input_tokens"]
    )
    if non_cached < 0:
        return None
    return _usage_from_counts(
        input_tokens=non_cached,
        cache_creation_input_tokens=counters["cache_write_input_tokens"],
        cache_read_input_tokens=counters["cached_input_tokens"],
        output_tokens=counters["output_tokens"],
        reasoning_output_tokens=counters.get("reasoning_output_tokens"),
    )


def _timestamp(entry: dict[str, Any]) -> datetime | None:
    """The entry's timestamp in UTC, or None when it has no usable one."""
    return _aware_timestamp(entry.get("timestamp"))


def _starts_a_human_turn(entry: dict[str, Any]) -> bool:
    turns = codex_rollout.own_turns([entry])
    return bool(turns) and turns[0].human


def _allocates_a_run(entry: dict[str, Any]) -> bool:
    return any(
        _allocates_run(command["script"])
        for command in codex_rollout.commands([entry])
    )


def _window_bounds(
    entries: list[dict[str, Any] | None],
    window: tuple[datetime, datetime | None],
) -> tuple[int, int]:
    """The run's entries as the slice `[start, end)` of the thread's own
    entries (this module's docstring, "The run's window")."""
    started_at, ended_at = window
    stamped = [
        (index, entry, _timestamp(entry))
        for index, entry in enumerate(entries)
        if entry is not None
    ]
    opening = None
    for index, entry, ts in stamped:
        if ts is not None and ts <= started_at and _starts_a_human_turn(entry):
            opening = index
    # With no human turn at or before the run's start (a CLI before 0.162.0
    # attributes no turn) the window opens at the thread's first entry.
    start = opening if opening is not None else 0
    closes_after = ended_at if ended_at is not None else started_at
    # The last entry at or before the run's end: an allocation's cut never
    # reaches back past it.
    floor = start
    for index, entry, ts in stamped:
        if (opening is not None and index <= opening) or ts is None:
            continue
        if ts > closes_after and _starts_a_human_turn(entry):
            if opening is None and not codex_rollout.own_turns(entries[:index]):
                # The thread's first turn is a human turn after the run's
                # end: it holds none of the run, not even its metadata line.
                return start, start
            return start, index
        if ended_at is not None and ts <= ended_at:
            floor = index
        if ended_at is not None and ts > ended_at and _allocates_a_run(entry):
            return start, _allocating_response_start(entries, floor, index)
    return start, len(entries)


def _allocating_response_start(
    entries: list[dict[str, Any] | None], floor: int, command: int
) -> int:
    """Where the allocating response's first tool call is, for the
    allocating command at `command`, searched only after `floor` (this
    module's docstring, "The run's window").

    No field ties a command to its response, so this goes by position. A
    response writes its tool calls, then its usage record, and its
    commands usually complete after the record. So when a tool call
    follows the last record before the command, the allocating response
    has no record yet and that call is its first (the record, and the
    commands after it, are the previous response's). Otherwise the last
    record is the allocating response's own, and its calls are the ones
    between the record before it and it: the cut is at the first of them,
    or at the record when there is none. With no record or call after
    `floor` the cut is at the command itself.
    """
    record = _last_usage_record(entries, floor, command)
    call = _first_tool_call(entries, record if record is not None else floor, command)
    if call is not None:
        return call
    if record is None:
        return command
    previous = _last_usage_record(entries, floor, record)
    own_call = _first_tool_call(entries, previous if previous is not None else floor, record)
    return own_call if own_call is not None else record


def _last_usage_record(entries: list[dict[str, Any] | None], after: int, before: int) -> int | None:
    """The index of the last usage record strictly between `after` and `before`."""
    return next(
        (
            index
            for index in range(before - 1, after, -1)
            if codex_rollout.is_usage_record(entries[index])
        ),
        None,
    )


def _first_tool_call(entries: list[dict[str, Any] | None], after: int, before: int) -> int | None:
    """The index of the first tool call strictly between `after` and `before`."""
    return next(
        (
            index
            for index in range(after + 1, before)
            if codex_rollout.is_tool_call(entries[index])
        ),
        None,
    )


def _usable_record(entry: dict[str, Any] | None) -> tuple[Any, dict[str, int]] | None:
    """A usage record and the usage map it produces, or None when the entry
    is no usage record or its record produces no map
    (`codex_rollout.response_usage`, then `snapshot_usage`). The one test
    of a usable record, which `_usage` and `_usage_measured` share."""
    if not codex_rollout.is_usage_record(entry):
        return None
    record = codex_rollout.response_usage(entry)
    mapped = snapshot_usage(record.counters) if record is not None else None
    return (record, mapped) if mapped is not None else None


def _usage_measured(entries: list[dict[str, Any]], parse_gap: bool) -> bool:
    """A session is measured when it has at least one usable usage record
    (`_usable_record`), or when its entries are complete (no `parse_gap`)
    and show no sign of a response (no model output, no usage record);
    otherwise it is unmeasured. Zeros then only ever mean "read in full,
    nothing ran"."""
    if any(_usable_record(entry) is not None for entry in entries):
        return True
    return not parse_gap and not any(
        codex_rollout.is_model_output(entry) or codex_rollout.is_usage_record(entry)
        for entry in entries
    )


def _usage_short(
    entries: list[dict[str, Any] | None], start: int, end: int, in_flight_exempt: bool
) -> bool:
    """Whether the entries `[start, end)` of a thread hold model output no
    usage record covers (`codex_rollout.uncovered_output`, over the whole
    thread, so output whose record lies past `end` is covered). With
    `in_flight_exempt`, output still pending at the thread's end is not
    counted (this module's docstring, "What is counted")."""
    ended, trailing = codex_rollout.uncovered_output(entries)
    positions = ended if in_flight_exempt else ended + trailing
    return any(start <= position < end for position in positions)


def _slice(
    entries: list[dict[str, Any] | None], start: int, end: int, still_written: bool
) -> tuple[list[dict[str, Any]], bool, bool]:
    """The entries `[start, end)` of a thread, and whether they held a
    damaged line or an entry with no usable timestamp.

    A damaged last line of the thread is forgiven only while the thread
    is `still_written`, because then it is the line being written: the
    orchestrator's rollout while the run is not settled, a child's while
    the run is not settled AND its own last turn has no end entry
    (`_child_still_running`). Once the run has settled no child of it is
    still being written, and a child that ended is not being written
    whatever its parent's run is doing; either way its damaged last line
    is a gap (this module's docstring, "What is counted")."""
    last = len(entries) - 1
    parse_gap = any(
        entries[index] is None and (not still_written or index != last)
        for index in range(start, end)
    )
    bounded = [entry for entry in entries[start:end] if entry is not None]
    time_gap = any(_timestamp(entry) is None for entry in bounded)
    return bounded, parse_gap, time_gap


def _usage(
    entries: list[dict[str, Any]],
    short: bool,
) -> tuple[
    tuple[dict[str, int], dict[str, dict[str, int]], bool, bool],
    list[tuple[datetime | None, str | None, dict[str, int] | None]],
]:
    """The entries' usage as `analyze_calls()` takes it, and the per-entry
    records `usage_by_step()` takes. `short` (`_usage_short`) makes the
    usage not valid: some response's tokens were never recorded."""
    keyed: dict[str, tuple[dict[str, int], str | None]] = {}
    usage_valid = True
    step_records: list[tuple[datetime | None, str | None, dict[str, int] | None]] = []
    for entry in entries:
        response_id = None
        mapped = None
        if codex_rollout.is_usage_record(entry):
            usable = _usable_record(entry)
            if usable is None:
                usage_valid = False
            else:
                record, mapped = usable
                response_id = record.response_id
                keyed[response_id] = (mapped, _safe_model(record.model))
        step_records.append((_timestamp(entry), response_id, mapped))
    total, by_model = _usage_totals(keyed.values())
    return (total, by_model, usage_valid and not short, bool(keyed)), step_records


def _failure(category: str) -> tuple[str, str, str]:
    return "failure", category, "structured"


def _command_record(command: dict[str, Any], repo: Path) -> dict[str, Any]:
    """One `codex_rollout.commands()` item as a `Bash` call record."""
    exit_code = command["exit_code"]
    script = command["script"]
    if exit_code == 0:
        state, category, detector = "success", None, None
    elif exit_code is None:
        state, category, detector = "unresolved", None, None
    elif _is_poll_outcome(script, exit_code, command["output"] or ""):
        # A poll saying "still running" is the instrument working.
        state, category, detector = _failure("poll_outcome")
    elif _is_search_miss(script, exit_code, command["output"]):
        # A search that printed nothing found nothing.
        state, category, detector = _failure("search_miss")
    else:
        state, category, detector = _failure("structured_failure")
    return {
        "name": "Bash",
        "input": {"command": script},
        "state": state,
        "dispatch": False,
        "category": category,
        "detector": detector,
        "cwd": _repo_relative_cwd(command["cwd"], repo),
        # For the read detector's check only; never returned.
        "output": command["output"],
        "read_range": None,
    }


def _tool_record(item: dict[str, Any]) -> dict[str, Any]:
    """One `codex_rollout.other_tool_items()` item as a call record."""
    state, category, detector = (
        _failure("structured_failure") if item["failed"] else ("success", None, None)
    )
    return {
        "name": item["name"],
        "input": {},
        "state": state,
        "dispatch": False,
        "category": category,
        "detector": detector,
        "cwd": None,
        "output": None,
        "read_range": None,
    }


def _call_records(entries: list[dict[str, Any]], repo: Path) -> list[dict[str, Any]]:
    """The entries' tool items as call records, in the order they completed."""
    records: list[dict[str, Any]] = []
    for entry in entries:
        records.extend(_command_record(command, repo) for command in codex_rollout.commands([entry]))
        records.extend(_tool_record(item) for item in codex_rollout.other_tool_items([entry]))
    return records


def _task_agent(task_name: str, candidates: list[str], tag: str) -> str | None:
    """The agent a child's task name is, in the run tagged `tag`, or None.

    `codex_task_attempt` is the one inverse of the names the briefings
    build: the tagged name of any attempt, or the bare name."""
    return next(
        (agent for agent in candidates if codex_task_attempt(task_name, agent, tag) is not None),
        None,
    )


def _child_end(entries: list[dict[str, Any] | None], ended_at: datetime | None) -> int:
    """Where a child's part in the run ends: at the first of its turns that
    started after `ended_at`, so a turn in flight at the end stays whole;
    the whole thread while the run has no end. Every turn of a child is
    started by its parent, so a turn started after the end is work asked
    for after the run delivered, the way a later prompt is on Claude Code.
    A turn with no usable timestamp cannot be placed after the end, so it
    closes nothing; it is kept and flagged as a time gap."""
    if ended_at is None:
        return len(entries)
    for index, entry in enumerate(entries):
        if entry is None or not codex_rollout.own_turns([entry]):
            continue
        ts = _timestamp(entry)
        if ts is not None and ts > ended_at:
            return index
    return len(entries)


def _child_still_running(entries: list[dict[str, Any] | None]) -> bool:
    """Whether a child's rollout is still being written: its last own turn
    has no end entry. A child with no turn is not running."""
    turns = codex_rollout.own_turns(entries)
    return bool(turns) and turns[-1].ending == codex_rollout.TURN_OPEN


def _termination(entries: list[dict[str, Any]]) -> dict[str, Any] | None:
    """How a child ended, from its own turns (`run_payload`'s docstring,
    `termination`): each turn's ending counted as a stop reason, the last
    turn's as `last_stop_reason`, and each completed turn's error as an API
    error whose status Codex does not record. None for a child with no
    turn, since nothing says how it ended."""
    turns = codex_rollout.own_turns(entries)
    if not turns:
        return None
    endings = [_safe_token(turn.ending) for turn in turns]
    stop_reasons = Counter(ending for ending in endings if ending is not None)
    api_errors = [
        {"status": None, "kind": _safe_token(turn.error)}
        for turn in turns
        if turn.error is not None
    ][:_MAX_API_ERRORS]
    return {
        "stop_reasons": dict(sorted(stop_reasons.items())),
        "api_errors": api_errors,
        "last_stop_reason": endings[-1],
    }


class CodexRunSource:
    """The Codex session source of one run (`run_payload.RunSource`).

    `thread` is the orchestrator's rollout (`codex_rollout.ThreadMeta`).
    Its own entries are read once, here, and cut to the run's window
    (this module's docstring). A child's rollout is looked up under
    `sessions_root` by thread id near the day it started
    (`codex_rollout.find_child_thread`); a dispatch's handle is `(thread
    id, start instant)`. A thread already read,
    the orchestrator's included, is reported as a duplicate.
    """

    def __init__(
        self,
        manifest: dict[str, Any],
        thread: codex_rollout.ThreadMeta,
        window: tuple[datetime, datetime | None],
        sessions_root: Path,
    ) -> None:
        self._manifest = manifest
        self._window = window
        self._settled = _run_settled(manifest)
        self._sessions_root = sessions_root
        self._read_threads = {thread.thread_id}
        self._warnings: list[dict[str, str]] = []
        entries = list(codex_rollout.iter_own_entries(thread.path))
        start, end = _window_bounds(entries, window)
        # While the run is not settled the rollout is still being written,
        # and its last response may be the one running a step-9 or step-11
        # capture, which has no record yet. Once settled, neither holds.
        self._entries, self._parse_gap, self._time_gap = _slice(
            entries, start, end, still_written=not self._settled
        )
        self._usage_short = _usage_short(entries, start, end, in_flight_exempt=not self._settled)
        # The version in force during the run's window, not an earlier turn's.
        self.multi_agent_version = codex_rollout.multi_agent_version(
            codex_rollout.contexts_in_force(entries, start, end)
        )

    def _candidates(self, recognized: set[str]) -> list[str]:
        """The agents a child may be: the recognized ones, and the
        repo-reviewer instances the run planned or started, whose names no
        registry holds. The plan's rows (the manifest's `dispatch.agents`,
        built from the dispatch plan on a running manifest too) name an
        instance before its `agent_start`, so a spawn for one that never
        started is still expected, as its dispatch is on Claude Code."""
        _, started, _ = _expected_agents(self._manifest, recognized)
        dispatch = self._manifest.get("dispatch")
        planned = dispatch.get("agents") if isinstance(dispatch, dict) else None
        planned_names = {
            name
            for name in (planned if isinstance(planned, dict) else {})
            if isinstance(name, str)
            and _SAFE_ID.fullmatch(name)
            and _is_recognized_reviewer(name, recognized)
        }
        return sorted(recognized | set(started) | planned_names)

    @property
    def holds_the_run(self) -> bool:
        """Whether the run's window holds the run
        (`run_payload._holds_the_run`)."""
        return _holds_the_run((_timestamp(entry) for entry in self._entries), self._window[0])

    @property
    def usage_records_absent(self) -> bool:
        """Whether the window's usage is not measured (`_usage_measured`)."""
        return not _usage_measured(self._entries, self._parse_gap)

    def main(self, repo_path: str) -> SessionFacts:
        repo = Path(repo_path).expanduser().resolve(strict=False)
        usage, step_records = _usage(self._entries, self._usage_short)
        stages, timeline_complete = usage_by_step(step_records, self._manifest)
        return SessionFacts(
            analysis=analyze_calls(
                _call_records(self._entries, repo), usage, repo_path, []
            ),
            parse_gap=self._parse_gap,
            time_gap=self._time_gap,
            usage_by_step=stages,
            stage_timeline_complete=timeline_complete,
            effort=_session_effort(codex_rollout.turn_efforts(self._entries)),
        )

    def expected_calls(
        self, output_dir: str, recognized: set[str]
    ) -> tuple[Counter[str], set[str]]:
        """The task names the window's `spawn_agent` calls asked for, per
        agent each name is, a name counted once however often it was asked
        for and a refused spawn included (this module's docstring). A call
        whose arguments name no task is skipped by `spawn_requests()`."""
        candidates = self._candidates(recognized)
        tag = run_tag(output_dir)
        counts = Counter(
            agent
            for task_name in dict.fromkeys(codex_rollout.spawn_requests(self._entries))
            if (agent := _task_agent(task_name, candidates, tag)) is not None
        )
        return counts, set()

    def dispatches(self, output_dir: str, recognized: set[str]) -> list[Dispatch]:
        """The children that started in the window, under `/root/<task
        name>` with a task name of an agent of this run, in entry order
        (the order their `started` items were written, which is the order
        of `dispatched_at` in a well-formed rollout). A child whose thread
        id is not a safe id is left out, and so is every start of a thread
        id that started more than once (this module's docstring)."""
        candidates = self._candidates(recognized)
        tag = run_tag(output_dir)
        found: list[Dispatch] = []
        for spawn in codex_rollout.child_spawns(self._entries):
            if codex_rollout.parent_agent_path(spawn.agent_path) != codex_rollout.ROOT_AGENT_PATH:
                continue
            task_name = spawn.agent_path.rsplit("/", 1)[1]
            agent = _task_agent(task_name, candidates, tag)
            if agent is None or not _SAFE_ID.fullmatch(spawn.thread_id):
                continue
            found.append(
                Dispatch(
                    agent=agent,
                    agent_id=spawn.thread_id,
                    model=_safe_model(spawn.model),
                    dispatched_at=(
                        spawn.started_at.isoformat() if spawn.started_at is not None else None
                    ),
                    handle=(spawn.thread_id, spawn.started_at),
                )
            )
        # Which of two starts one thread is cannot be told apart.
        starts = Counter(dispatch.agent_id for dispatch in found)
        return [dispatch for dispatch in found if starts[dispatch.agent_id] == 1]

    def dispatch_facts(
        self,
        dispatch: Dispatch,
        repo_path: str,
        scope_paths: list[str],
        patch: tuple[str, int] | None,
    ) -> SessionFacts | Literal["missing", "duplicate"]:
        thread_id, started_at = dispatch.handle
        if thread_id in self._read_threads:
            return "duplicate"
        child = codex_rollout.find_child_thread(self._sessions_root, thread_id, started_at)
        if child is None or not _history_readable(child):
            # Measured whole, a history the readers cannot cut would count
            # the parent's copied turns as the child's.
            return "missing"
        try:
            entries = list(codex_rollout.iter_own_entries(child.path))
        except OSError:
            return "missing"
        self._read_threads.add(thread_id)
        end = _child_end(entries, self._window[1])
        bounded, parse_gap, time_gap = _slice(
            entries, 0, end, still_written=not self._settled and _child_still_running(entries)
        )
        if not _usage_measured(bounded, parse_gap):
            # The child-level `usage_records_absent`: no row, not a zero one.
            return "missing"
        if child.forked_from_id is not None:
            self._warn({"code": "agent_forked_context", "agent": dispatch.agent})
        # Never exempt: a child's entries stopping mid-response were cut off.
        usage, _ = _usage(bounded, _usage_short(entries, 0, end, in_flight_exempt=False))
        repo = Path(repo_path).expanduser().resolve(strict=False)
        return SessionFacts(
            analysis=analyze_calls(
                _call_records(bounded, repo), usage, repo_path, scope_paths, patch
            ),
            parse_gap=parse_gap,
            time_gap=time_gap,
            termination=_termination(bounded),
            effort=_session_effort(codex_rollout.turn_efforts(bounded)),
            # Its own children's rollouts are not read.
            unmeasured_subagents=bool(codex_rollout.child_spawns(bounded)),
        )

    def _warn(self, warning: dict[str, str]) -> None:
        """Keep a warning once per agent, as the assembly's own are."""
        if warning not in self._warnings:
            self._warnings.append(warning)

    def extra_warnings(self) -> list[dict[str, str]]:
        return list(self._warnings)


def enrich_run_rollout(
    manifest: dict[str, Any],
    sessions_root: str | Path,
    recognized_agents: Iterable[str],
) -> dict[str, Any]:
    """Build a safe measurement view of one Codex run from its rollouts.

    Locates the orchestrator's rollout under `sessions_root` (Codex's
    `~/.codex/sessions`) and hands a `CodexRunSource` over it to
    `run_payload.assemble_run_payload()`, or returns `unavailable()` with
    one of the reasons this module's docstring lists.
    """
    run = manifest.get("run") if isinstance(manifest, dict) else None
    run = run if isinstance(run, dict) else {}
    session_id = run.get("session_id")
    if not isinstance(session_id, str) or not _SAFE_ID.fullmatch(session_id):
        return unavailable("missing_session_id")
    thread = codex_rollout.find_thread(Path(sessions_root).expanduser(), session_id)
    if thread is None:
        return unavailable("rollout_not_found")
    window = _run_window(manifest)
    if window is None:
        return unavailable("invalid_run_window")
    if not _history_readable(thread):
        return unavailable("unsupported_history_mode")
    try:
        source = CodexRunSource(manifest, thread, window, Path(sessions_root).expanduser())
    except OSError:
        # Line 1 was read a moment ago; the file went away or stopped
        # being readable since.
        return unavailable("rollout_not_found")
    if not source.holds_the_run:
        return unavailable("invalid_run_window")
    if source.multi_agent_version != SUPPORTED_MULTI_AGENT_VERSION:
        return unavailable("unsupported_multi_agent_version")
    if source.usage_records_absent:
        return unavailable("usage_records_absent")
    return assemble_run_payload(manifest, recognized_agents, source)
