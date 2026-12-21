"""The host-neutral half of a review run's transcript measurement.

A run is measured from its sessions: the main session that drove the
pipeline, and one session per dispatched subagent. Every host records
those sessions in its own format, so a *source* reads one host's records
and hands this module facts, and `assemble_run_payload()` builds the one
payload `review_metrics/measure.py`, `usage_snapshot.py` and step 9
consume. `review_transcript.ClaudeRunSource` is the Claude Code source,
`review_rollout.CodexRunSource` the Codex one.

This module, `shell_reads.py` and `usage_maps.py` are the base modules:
they import nothing from a source module, so a source imports what it
needs from them and never from another source. Everything here is pure
apart from `_reviewer_patch`, which reads the reviewer's scoped diff from
the run directory, and the read detector's directory checks. Import it by
name, as the sources do: its dataclasses need the module registered in
`sys.modules`, which a bare exact-path load does not do. Nothing loads it
by exact path; `review_metrics/contracts.py` loads only `usage_maps.py`
that way, so this module or `shell_reads.py` failing to load disables
transcript metrics, never the metrics tool, while `usage_maps.py`
failing fails the tool.

For the author of a second source:

- Import the base modules by name, then check each with the four-line
  `_require_sibling` (`review_transcript.py` has one; copy it into the
  source rather than borrow it, because a module cannot vouch for
  itself), so a copy another checkout loaded fails the load instead of
  measuring.
- The model-name grammar is `_SAFE_MODEL` here, and it is a privacy
  gate (see the constant): a source for another host widens it here,
  never in a copy of its own, and only to that host's public model
  family. The base does not apply it: a source passes every model name
  it emits through `_safe_model`, and leaves a name it rejects out of
  `usage_by_model` and `Dispatch.model`.
- The source de-duplicates usage. It hands `analyze_calls()` a finished
  `usage` tuple: one `_usage_from_counts()` map per response (a response
  recorded several times counted once, by its last record), summed by
  `_usage_totals()` into the totals, overall and per model. The keying is
  the source's; the summing is not.
  `usage_by_step()` is the exception: it takes the raw per-record
  triples and de-duplicates by response id itself.
- The source passes `_usage_from_counts()` a response's reasoning count
  as its host recorded it, unusable values included, and None when the
  host recorded none; it never substitutes a zero. What a usage map
  carries, and how maps add, is `usage_maps.py`'s docstring.
- The source reads each response's reasoning effort, as its host recorded
  it, over the same entries its usage is read from, and hands the values
  to `_session_effort()` for `SessionFacts.effort`.

What this module owns:

- the interface: `SessionFacts`, `Dispatch`, `RunSource`, and the call
  record below;
- `analyze_calls()`, which measures one session's call records, with
  what it calls: the operation class and target hash (`_operation`,
  `_file_target`, `_opaque_target`), the builder envelope
  (`parse_builder_envelope`), recovery and the failure rows, artifact
  writes, observed reads and their in-scope split
  (`_normalize_repo_path`), and patch lines read (`_patch_lines_read`);
- the expected-exit recognisers (`_is_poll_outcome`, `_is_search_miss`)
  and `EXPECTED_EXIT_CATEGORIES`;
- the run window (`_run_window`, `_aware_timestamp`), whether the run is
  over (`_run_settled`), the run-allocation
  rule (`_allocates_run`), the shell's repository-relative directory
  (`_repo_relative_cwd`), the step timeline (`_manifest_step_timeline`,
  `usage_by_step()`);
- usage: the per-step attribution (`usage_by_step()`) and the model-name
  grammar per-model keys pass (`_safe_model`). The usage map itself, its
  builder, its sum and a session's totals (`_usage_from_counts`,
  `_sum_usage`, `_usage_totals` and the rest) are `usage_maps.py`'s,
  re-exported here for the sources;
- effort: a session's effort from its responses' recorded values
  (`_session_effort`, `MIXED_EFFORT`);
- the retained-token grammar (`_SAFE_ID`, `_SAFE_TOKEN`, `_safe_token`,
  `_MAX_API_ERRORS`), the agent families
  (`_NON_SCOPE_COMPARABLE_AGENTS`, `_SCOPE_EXEMPT_REVIEWERS`,
  `_NON_SCOPE_COMPARABLE_READ_AGENTS`, `_is_recognized_reviewer`);
- what the assembly reads from the manifest and the run directory
  (`_expected_agents`, `_scope_for_agent`, `_reviewer_patch`), and
  `assemble_run_payload()` and `unavailable()`.

## The call record

A source turns each tool call a session issued into one dict, and
`analyze_calls()` measures the list. The list is in the order the
session issued the calls, except `"unmeasured"` records, which carry no
position and may sit anywhere. Three results read the order: a call's
later success on the same target marks an earlier failure recovered;
`first_builder_attempt_succeeded` is the state of the first builder
attempt in the list; and the `tool_failures` rows reach the report in
list order. Every record carries every key:

- `name` (str): the tool's name in the payload's own vocabulary, which
  is Claude Code's. A shell command is `"Bash"` on every host; the file
  tools are `"Read"`, `"Write"` and `"Edit"`; `"Grep"`, `"Glob"`,
  `"Agent"` and `"Task"` are known names. Any other tool (a patch tool,
  an MCP call, a web search) takes a name of the source's choosing: it
  counts in `tool_calls`, is measured as operation class `other` with no
  target, and its failure row's tool reads `"Other"`, so the name itself
  reaches no payload. With no target, the name is the whole identity
  recovery matches on: a later success under the same name recovers an
  earlier failure. So a source names each tool its host tells apart
  distinctly, an MCP tool as `mcp__<server>__<tool>` (Claude Code's own
  spelling, which the Codex source builds from the item's server and
  tool), never one name for every tool of a kind.
  `_operation` turns the name into the operation class: `read`, `write`
  and `edit` target the file in `input["file_path"]`; a `Bash` call is
  `builder_output_attempt` when its command carries the builder envelope
  and `bash` otherwise, and targets a hash of the command; a known name
  is its own lowercased name, with no target.
- `input` (dict): the call's arguments. Only `input["command"]` (Bash),
  the whole script as one string as the shell received it (never an
  argv list), and `input["file_path"]` (Read, Write, Edit) are read.
- `state` (str), one of:
  - `"success"`: the call certainly ended well. Its reads count, and it
    recovers an earlier failure on the same target.
  - `"failure"`: the call failed. It becomes one failure row.
  - `"unresolved"`: the call was issued, but what came back is unknown:
    no result, or one the source cannot vouch for. It counts in
    `tool_calls`, in `unresolved_calls` unless it is a dispatch, and as
    a builder attempt when it carries the envelope, never as a read or a
    failure.
  - `"unmeasured"`: the call was issued, but it cannot be told apart
    from another (a repeated call id) or the source could not read it at
    all (a malformed record). It counts in `tool_calls`, and in
    `unresolved_calls` unless it is a dispatch; no other key of it is
    read.
- `dispatch` (bool): the call dispatches a subagent. Dispatch anomalies
  are the correlation's to account for (expected and correlated counts,
  dispatch warnings), so a dispatch is never counted unresolved.
- `category` (str | None): for a failure, a short lowercase identifier
  naming its kind; None for any other state. The Claude source writes
  `structured_failure` (the host flagged the call failed),
  `write_requires_read`, `sibling_tool_failure`, `tool_use_error`,
  `api_error`, `poll_outcome` and `search_miss`. A category reaches the
  report as written, and this module reads only whether it is in
  `EXPECTED_EXIT_CATEGORIES`: such a failure is listed but not counted a
  fault, and has no recovery. Two are. A source sets `"poll_outcome"`
  for a failed `Bash` call when `_is_poll_outcome(command, exit_code,
  text)` says so, and otherwise `"search_miss"` when
  `_is_search_miss(command, exit_code, output)` does; the exit code, the
  result text and the command's own output are those recognisers'
  arguments, not record keys.
- `detector` (str | None): for a failure, which kind of evidence decided
  it: `structured` when the host's own record flags the call failed,
  `signature` when the source matched an error text. None for any other
  state. A source that knows only "this call failed" writes
  `category="structured_failure"` and `detector="structured"`.
- `cwd` (str | None): for a `Bash` call, the shell's directory when the
  call was issued, relative to the repository, as `_repo_relative_cwd`
  derives it from an absolute directory: `""` is the root, a relative
  path a directory under it, None unknown or outside it. The read
  detector resolves relative operands against it. None for any other
  tool.
- `output` (str | None): for a `Bash` call, everything the call printed,
  its stdout and stderr together, or None when the source does not have
  both. `""` is available output (the call printed nothing) and
  certifies a short piped read, which None never does; a source that
  holds stdout alone passes None, because a reader's diagnostic goes to
  stderr and its absence from stdout proves nothing. It is read only to
  certify a short piped read (`shell_reads._short_pipe_read`) and is
  never returned, logged or written. None for any other tool.
- `read_range` (tuple[int, int] | None): for a `Read` call, the 1-based
  first line and the line count the call asked for, with the tool's
  default resolved by the source. It is the call's coverage of the
  scoped diff. None for any other tool.

`analyze_calls(calls, usage, repo_root, scope_paths, patch)` passes the
`usage` tuple through as `usage`, `usage_by_model`, `usage_valid`,
`usage_observed`: the session's total, its per-model totals keyed by a
name `_safe_model` accepts (a response whose model it rejects is in the
total and in no bucket), whether every usage record was valid, and
whether any was seen. Each response is counted once: a response the
host records as several records sharing one response id is counted by
its last record, which replaces the earlier ones rather than adding to
them. A usage dict is defined in `usage_maps.py`'s docstring. The
rest of the result is `tool_calls`, `unresolved_calls`, `tool_failures`
(one row per failure), `artifact_writes` (the builder attempts),
`observed_reads` (`all`, `in_scope`, `out_of_scope`, `exhaustive`) and
`patch_lines_read`.

## The source interface

`assemble_run_payload(manifest, recognized_agents, source)` calls its
`RunSource` in this order, each method once unless noted:

1. `main(repo_path)`: the main session, bounded to the run window, as
   `SessionFacts` with `analysis` (`analyze_calls()` with no scope and
   no patch), `parse_gap`, `time_gap`, `usage_by_step` and
   `stage_timeline_complete` (what `usage_by_step()` returns), `effort`,
   and `termination` None.
2. `expected_calls(output_dir, recognized)`: the dispatch calls the main
   session issued for this run's output directory, counted per
   recognized agent, and the set of agents with such a call the source
   could not pair with its result.
3. `dispatches(output_dir, recognized)`: the dispatches the source tied
   to exactly one subagent session, in order, as `Dispatch` records. An
   agent counted in `expected_calls` and missing here is reported
   uncorrelated.
4. `dispatch_facts(dispatch, repo_path, scope_paths, patch)`, once per
   dispatch, in order, with the agent's assigned files and its scoped
   diff (`_reviewer_patch`: the path and its line count, or None) as the
   assembly computed them: `"missing"` when the session it points to
   does not exist, `"duplicate"` when it points to a session already
   measured (the main session's included), or `SessionFacts` with
   `analysis` (`analyze_calls()` with these `scope_paths` and `patch`),
   `parse_gap`, `time_gap`, `termination`, `effort` and
   `unmeasured_subagents`, bounded to the run window.
5. `extra_warnings()`: the source's own warning codes, as `{"code": str}`
   or `{"code": str, "agent": str}` dicts, appended after every code
   the assembly raised. A new code must also be added to the
   sanitizer's allowlist in `review_metrics/contracts.py`, or it is
   dropped from the report.

`termination` is `{"stop_reasons": {token: count}, "api_errors":
[{"status": int | None, "kind": token | None}], "last_stop_reason":
token | None}`: how the session ended in its host's own words, each
token kept only when `_safe_token` accepts it, and at most
`_MAX_API_ERRORS` errors. It is None for a dispatch whose source cannot
tell how it ended; the row then carries None and raises no
`agent_api_error`. The assembly also drops it from a row whose session
had a parse or time gap, since a cut-off record would read as a clean
ending.

`effort` is the reasoning effort the session's responses ran at, over the
same entries its usage is read from: the one value they recorded, when
they recorded one (`low`, `medium`, `high`, `xhigh` and the like, each
kept only when `_safe_token` accepts it); `MIXED_EFFORT` when they
recorded more than one; None when none recorded one. A response that
recorded none does not count toward either. It is the effort the
responses ran at, not the one a dispatch asked for: the two differ when
the host overrides a request. The assembly carries it as the row's
`effort` and, for the main session, as the payload's
`orchestrator_effort`.

A parse gap is a damaged record; a time gap is a record with no usable
timestamp, which cannot be placed in the window. Either one makes the
session's reads and termination incomplete, and the assembly says so.

What a dispatch's usage covers is the source's to say, and the assembly
counts any shortfall as incomplete agent data (`agent_data_complete`,
hence `usage_complete` and every family that depends on it), so a short
total never enters a complete cohort:

- A usage record the source could not read is `usage_valid` false,
  which the assembly reports as a parse gap.
- A session with no usage record at all is `usage_observed` false,
  reported as `agent_transcript_usage_missing`.
- A session that spawned sessions of its own the source does not read
  (a Codex child's own children) is `unmeasured_subagents` true: its
  usage, and its reads, miss theirs. The assembly raises
  `agent_nested_subagent_unmeasured` for the agent and leaves the
  agent's reads unmeasured; its usage and termination stand as read.

`usage_snapshot.py` reads the same facts through those warning codes,
so the snapshot's subagent half and the payload's completeness agree.
"""

from __future__ import annotations

import hashlib
import os
import re
import shlex
import sys
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Literal, Protocol

_ANALYSIS_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, _ANALYSIS_DIR)
# Sibling package in scripts/review — the poll program declares the line
# its status render always carries, so a reformat there cannot silently
# turn every contractual poll back into a recorded tool failure.
sys.path.insert(0, os.path.dirname(_ANALYSIS_DIR))
from review.agents_status import STATUS_ENVELOPE_PREFIX  # noqa: E402
from review.reviewer_lifecycle import scoped_diff_path  # noqa: E402
from review.reviewer_names import derive_reviewer_name  # noqa: E402
from containment import contains  # noqa: E402
# Imported by name: one module object per name per process, so a copy
# loaded earlier from another directory would answer here, and
# `_require_sibling` fails this load instead.
from shell_reads import (  # noqa: E402
    _bash_read_line_ranges,
    _bash_read_paths,
    _sole_simple_command,
)
# Re-exported: the sources build and sum usage maps through this module.
from usage_maps import (  # noqa: E402,F401
    REASONING_OUTPUT_TOKENS,
    _empty_usage,
    _reasoning_count,
    _sum_usage,
    _usage_from_counts,
    _usage_totals,
)


def _require_sibling(name: str) -> None:
    """Fail this load when module `name` was imported from another directory.

    Directories are compared resolved, so an install whose files are
    symlinks passes; a module with no file fails."""
    path = getattr(sys.modules.get(name), "__file__", None)
    if not path or os.path.realpath(os.path.dirname(os.path.abspath(path))) != os.path.realpath(_ANALYSIS_DIR):
        raise ImportError(f"{name} was loaded from {path}, not from {_ANALYSIS_DIR}")


_require_sibling("shell_reads")
_require_sibling("usage_maps")


@dataclass(frozen=True)
class SessionFacts:
    """What a source knows about one session (this module's docstring)."""

    analysis: dict[str, Any]
    parse_gap: bool
    time_gap: bool
    # The main session only.
    usage_by_step: dict[str, dict[str, int]] | None = None
    stage_timeline_complete: bool = False
    # Subagent sessions only.
    termination: dict[str, Any] | None = None
    unmeasured_subagents: bool = False
    # Every session: `_session_effort()` of its responses.
    effort: str | None = None


@dataclass(frozen=True)
class Dispatch:
    """One dispatch the source tied to one subagent session.

    `agent` is the recognized agent identity, `agent_id` the host's id
    for the subagent, `model` the model it was dispatched with (a safe
    model name, or None), and `dispatched_at` the ISO-8601 instant the
    main session issued the dispatch, or None. `handle` is the source's
    own pointer to the session; only the source reads it. How a source
    recognises which agent a dispatch belongs to is its own business.
    """

    agent: str
    agent_id: str | None
    model: str | None
    dispatched_at: str | None
    handle: object


class RunSource(Protocol):
    """The facts one host's sessions supply (this module's docstring)."""

    def main(self, repo_path: str) -> SessionFacts: ...

    def expected_calls(
        self, output_dir: str, recognized: set[str]
    ) -> tuple[Counter[str], set[str]]: ...

    def dispatches(self, output_dir: str, recognized: set[str]) -> list[Dispatch]: ...

    def dispatch_facts(
        self,
        dispatch: Dispatch,
        repo_path: str,
        scope_paths: list[str],
        patch: tuple[str, int] | None,
    ) -> SessionFacts | Literal["missing", "duplicate"]: ...

    def extra_warnings(self) -> list[dict[str, str]]: ...


_SAFE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,255}$")
# A gate, not a format check: model names reach the opt-in shared
# telemetry upload unchanged (`review_metrics/sanitize.py` and
# `review/telemetry_share.py` pass them through), so this grammar is what
# keeps a private deployment or gateway alias out of it. It admits the
# two hosts' public model families, Claude Code's `claude-*` and the
# Codex CLI's `gpt-*` (all nine models its picker listed on 2026-12-20;
# one hidden entry of its model cache is named `codex-*` and would be
# dropped), and nothing else; a name outside them leaves its bucket
# unmeasured, as a Claude Code gateway alias already does.
# Widening it is a privacy decision, not a formatting one.
#
# Claude Code reports context-window variants with a bracketed suffix
# (e.g. "claude-opus-5[1m]"), verified against real transcripts. Admit ONE
# optional tag of safe characters and keep it: the tag names a distinct
# variant the API actually resolved, so stripping it would misreport
# attribution. Rejecting it nulled the model for every Opus-tier dispatch.
_SAFE_MODEL = re.compile(r"^(claude|gpt)-[a-z0-9][a-z0-9._-]{0,119}(\[[a-z0-9._-]{1,16}\])?$")


# Raw harness tokens retained verbatim: a stop reason or an API error kind
# is a short lowercase identifier the harness writes; anything else is not
# retained, never "cleaned". Grouping by these values is the reader's job.
_SAFE_TOKEN = re.compile(r"^[a-z][a-z0-9_]{0,39}$")
_MAX_API_ERRORS = 20


# Categories a call is LISTED under but never counted a fault: a non-zero
# exit that is the program's documented answer, not breakage. A poll of
# the pipeline's own instrument reporting "still running"
# (`_is_poll_outcome`), and a shell search that found nothing
# (`_is_search_miss`). This module owns the list; `review_metrics/cohort.py`
# reads it to keep those entries out of its failure totals, so a reader
# still sees them by category without mistaking them for breakage.
EXPECTED_EXIT_CATEGORIES = frozenset({"poll_outcome", "search_miss"})
# `agents_status.py` exits 2 for "some agents still running or not
# dispatched" and 3 for "--wait expired" by contract (its docstring, which
# the step-7 briefing and the Codex adapter read); 0 is ALL_DONE and 1 is
# a real error. The harness marks EVERY non-zero Bash exit `is_error`, so
# before this every poll in a waiting window was recorded as a tool
# failure — 23 of the 31 failures the two 2026-09-10 field runs recorded.
# The name and the code alone do not settle it: argparse and the Python
# launcher both answer a broken invocation of this same program with 2,
# so the exemption also requires the status render itself.
_POLL_PROGRAM = "agents_status.py"
_POLL_OUTCOME_EXIT_CODES = frozenset({2, 3})
_PYTHON_PROGRAMS = frozenset({"python", "python3"})
# The searches whose exit 1 means "no line selected" and whose errors exit
# 2 or higher with a message (`_is_search_miss`). `git grep` is `git`
# followed, after any `-C <dir>` pairs, by `grep`.
_SEARCH_PROGRAMS = frozenset({"grep", "egrep", "fgrep", "rg"})
_SEARCH_MISS_EXIT_CODE = 1
# What `shlex` with `punctuation_chars=True` splits out of unquoted text
# as operator tokens: a token made only of these is a pipe, list,
# background, group, subshell or redirection.
_SHELL_OPERATOR_CHARS = frozenset("();<>|&")


_SAFE_TOOL_NAMES = {
    "Agent",
    "Task",
    "Bash",
    "Read",
    "Write",
    "Edit",
    "Glob",
    "Grep",
}


# The canonical one-shot builder envelope bootstrap mandates: these
# assignments, in any order, before `python3 <<PY` on the first line. The
# four required names are the envelope's stable identity — every generation
# of bootstrap has emitted all of them. The optional names are historical
# measurement only: transcripts are immutable, and a reader that stops
# recognizing a recorded generation reports a measured false for a save that
# demonstrably happened.
_BUILDER_ENV_REQUIRED = frozenset({
    "PIRATEGOAT_PLUGIN_ROOT",
    "PIRATEGOAT_OUTPUT_DIR",
    "PIRATEGOAT_REVIEWER_NAME",
    "PIRATEGOAT_PR_ID",
})
_BUILDER_ENV_OPTIONAL = frozenset({
    "PIRATEGOAT_PLUGIN_VERSION",
    "PIRATEGOAT_REVIEW_BUDGET",
})
_BUILDER_ENV_NAMES = _BUILDER_ENV_REQUIRED | _BUILDER_ENV_OPTIONAL
# A shell variable assignment, as opposed to a token that merely contains "=".
_ENV_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


_NON_SCOPE_COMPARABLE_AGENTS = frozenset(
    {"review-reconciliator", "decision-reviewer", "critic"}
)
# Regular reviewers with no registry domain: they discover their own scope
# (mutation testing), so their reads have no in/out-of-scope partition to
# compare against — but they remain regular reviewers for builder metrics
# and the regular evidence-completeness family.
_SCOPE_EXEMPT_REVIEWERS = frozenset({"tests-mutation-reviewer"})
# Producer-defined identity shape for repo-contributed reviewer instances:
# plan_dispatch names every synthetic adapter dispatch f"repo-{id}-reviewer"
# with a lowercase-ASCII-kebab id (review_config._valid_id — the same
# producer agent-name contract telemetry and the metrics sanitizers
# enforce), and the "-reviewer" suffix is load-bearing. Instances are
# dynamic, so they can never appear in the static registry set —
# recognition is by this shape. The template "repo-reviewer-adapter"
# itself never acts as a reviewer.
_REPO_REVIEWER_INSTANCE_RE = re.compile(r"repo-[a-z0-9-]+-reviewer")


def _is_recognized_reviewer(name: str, recognized_agents: set[str]) -> bool:
    """Registry/synthesis identity, or a valid repo-reviewer instance."""
    return name in recognized_agents or bool(
        _REPO_REVIEWER_INSTANCE_RE.fullmatch(name)
    )


# The reads partition routes by THIS set, not by synthesis identity alone:
# scope-exempt reviewers' self-discovered reads land in the
# non-scope-comparable bucket. Read-family completeness must use the same
# set as the routing, or a damaged scope-exempt transcript degrades the
# scope-comparable family while its own bucket reports complete.
_NON_SCOPE_COMPARABLE_READ_AGENTS = (
    _NON_SCOPE_COMPARABLE_AGENTS | _SCOPE_EXEMPT_REVIEWERS
)
_OBSERVED_READS_SCHEMA = 2


def _aware_timestamp(value: object) -> datetime | None:
    """Parse one timezone-aware ISO timestamp into UTC.

    Claude Code writes "Z"-suffixed timestamps, which fromisoformat() only
    accepts from Python 3.11 — normalize like the metrics contract parser
    so 3.10 does not discard every timestamped record as a gap.

    Keep byte-for-byte aligned with review_metrics.contracts._parse_time —
    this standalone module cannot import that package, so the two bodies
    are mirrored deliberately. A divergence makes the same boundary
    timestamp valid evidence in one module and a gap in the other.
    """
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        return None
    try:
        return parsed.astimezone(timezone.utc)
    except (OverflowError, ValueError):
        return None


def _run_window(
    manifest: dict[str, Any],
) -> tuple[datetime, datetime | None] | None:
    """Return the manifest's valid inclusive run window."""
    run = manifest.get("run") if isinstance(manifest, dict) else None
    if not isinstance(run, dict):
        return None
    started_at = _aware_timestamp(run.get("started_at"))
    raw_end = run.get("ended_at")
    ended_at = None if raw_end is None else _aware_timestamp(raw_end)
    if started_at is None or (raw_end is not None and ended_at is None):
        return None
    if ended_at is not None and ended_at < started_at:
        return None
    return started_at, ended_at


def _holds_the_run(timestamps: Iterable[datetime | None], started_at: datetime) -> bool:
    """Whether a main session's selected window holds the run: one of its
    entries, by the timestamps given, is at or after `started_at`.

    One rule for both sources, judged over the window each cut, never the
    whole file. The window opens at the human turn before the run's start
    and closes at the first human turn after its end, so a session that
    never held the run still yields one: its last turn before the start,
    closed by the next human turn. Neither source counts anything from it;
    each reports the run `invalid_run_window`. A real run always has an
    entry after its start: the step-1 call that recorded `started_at`
    completes after it."""
    return any(stamp is not None and stamp >= started_at for stamp in timestamps)


def _run_settled(manifest: dict[str, Any]) -> bool:
    """Whether the run is over: a valid window with an end, and a manifest
    no longer `running`. A run that is not settled is still writing its
    main session, so that session's last line may be half-written and no
    family may claim completeness."""
    window = _run_window(manifest)
    return (
        window is not None
        and window[1] is not None
        and manifest.get("status") != "running"
    )


# Every pirategoat run (a review, a branch review, an iterative review, a
# runtime test) gets its directory from one of `run_paths.py`'s
# subcommands, issued by the orchestrator before the run's first step
# (`_allocates_run`). Its parser has three: `allocate` (a review),
# `allocate-pr-test` (a `/pr-test` run) and `latest`, which only finds an
# existing directory and so allocates nothing.
_ALLOCATOR = "run_paths.py"
_ALLOCATE_SUBCOMMANDS = frozenset({"allocate", "allocate-pr-test"})
# The text match `_allocates_run` keeps for a command it cannot tokenize.
_RUN_ALLOCATION = re.compile(r"run_paths\.py[\"']?\s+allocate(?:-pr-test)?(?![\w-])")
# How deep `_shell_words` reads scripts nested in one word.
_MAX_SUBSTITUTION_DEPTH = 4
# Shells, by file name, whose `-c` option takes a script (`bash -lc '...'`).
_SHELLS = frozenset({"bash", "sh", "zsh"})


def _shell_script(words: list[str], index: int) -> int | None:
    """Where the script a shell at `words[index]` is given with `-c` sits:
    the word after the first single-dash option word that carries `c`
    (`-c`, `-lc`, `-ic`) among the option words that follow the shell;
    None when there is none. `codex_rollout._script` reads a Codex
    command's argv the same way; that module imports nothing from this
    one, so the definition is stated in both."""
    for position in range(index + 1, len(words)):
        option = words[position]
        if not option.startswith("-"):
            return None
        if not option.startswith("--") and "c" in option[1:]:
            return position + 1 if position + 1 < len(words) else None
    return None


def _literal_substitutions_masked(command: str) -> str:
    """`command` with each `$(` inside a single-quoted span written `$[`,
    so the tokens it yields hold `$(` only where the shell runs one.

    Single quotes keep everything literal; double quotes do not, so a
    `$(` inside double quotes stays a substitution. A backslash outside
    single quotes escapes the next character. The length is unchanged, so
    a masked token and the token of the unmasked command line up."""
    masked = list(command)
    quote = None
    index = 0
    while index < len(command):
        char = command[index]
        if quote == "'":
            if char == "'":
                quote = None
            elif command.startswith("$(", index):
                masked[index + 1] = "["
        elif char == "\\":
            index += 1
        elif quote == '"':
            if char == '"':
                quote = None
        elif char in "'\"":
            quote = char
        index += 1
    return "".join(masked)


def _tokens(command: str) -> list[str] | None:
    """`command`'s tokens as `_is_search_miss` reads them, or None."""
    lexer = shlex.shlex(command, posix=True, punctuation_chars=True)
    lexer.commenters = ""
    try:
        return list(lexer)
    except ValueError:
        return None


def _shell_words(command: str, depth: int = 0) -> list[str] | None:
    """The command's shell words, or None when `shlex` cannot read it.

    Tokenized as `_is_search_miss` tokenizes, `shlex` in POSIX mode with
    `punctuation_chars=True` and no comment character, so an unquoted
    `$(` splits off and the substitution's words are words of their own.
    Two kinds of script stay inside one quoted word and are read again,
    their words following that word, up to `_MAX_SUBSTITUTION_DEPTH`
    levels: the text after a `$(` in a word that the shell runs, one not
    inside single quotes (`"$(python3 ...)"`, but not
    `'OUTPUT_DIR=$(python3 ...)'`; `_literal_substitutions_masked`), and
    the script a shell named by file name in `_SHELLS` is given with its
    `-c` option (`bash -lc 'python3 ...'`, `_shell_script`). Nothing more
    general is read (`eval`, `ssh`, `docker exec`). A nested text that
    cannot be read adds nothing."""
    tokens = _tokens(command)
    if tokens is None or depth >= _MAX_SUBSTITUTION_DEPTH:
        return tokens
    # Only characters inside single quotes differ, so the two token lists
    # line up one to one.
    masked = _tokens(_literal_substitutions_masked(command))
    scripts = {
        _shell_script(tokens, index)
        for index, token in enumerate(tokens)
        if os.path.basename(token) in _SHELLS
    }
    words: list[str] = []
    for index, token in enumerate(tokens):
        words.append(token)
        if index in scripts:
            words.extend(_shell_words(token, depth + 1) or [])
        substitution = masked[index].find("$(")
        if substitution != -1:
            words.extend(_shell_words(token[substitution + 2:], depth + 1) or [])
    return words


def _allocates_run(command: object) -> bool:
    """Whether a shell command allocates a pirategoat run directory.

    One rule for both sources: among the command's shell words
    (`_shell_words`), a word whose file name is `run_paths.py` is followed
    at once by the word `allocate` or `allocate-pr-test`. Every form the
    commands and skills document matches, the usual one inside a command
    substitution (`OUTPUT_DIR=$(python3 .../run_paths.py allocate ...)`);
    a quoted mention (`rg 'run_paths.py allocate' README.md`) is one word
    and does not, so searching for the allocator never closes a window,
    while a script handed to a shell (`bash -lc 'python3 .../run_paths.py
    allocate-pr-test ...'`) is read as words and does.
    A command `shlex` cannot read keeps the text match (`_RUN_ALLOCATION`):
    a window cut too early loses less than one that swallows the next run.

    Limits, not built for:
    - A here-document body is read as words of the command, so an
      allocation written in one, run or not, counts.
    - A backslash-escaped quote inside an ANSI-C string (`$'it\\'s'`) can
      put the single-quote reading out of step, as it does for
      `_is_search_miss`.
    - A backtick substitution is not read.
    """
    if not isinstance(command, str):
        return False
    words = _shell_words(command)
    if words is None:
        return _RUN_ALLOCATION.search(command) is not None
    return any(
        os.path.basename(word) == _ALLOCATOR and following in _ALLOCATE_SUBCOMMANDS
        for word, following in zip(words, words[1:])
    )


# A session whose responses recorded more than one effort.
MIXED_EFFORT = "mixed"


def _safe_token(value: object) -> str | None:
    return value if isinstance(value, str) and _SAFE_TOKEN.fullmatch(value) else None


def _safe_model(value: object) -> str | None:
    return value if isinstance(value, str) and _SAFE_MODEL.fullmatch(value) else None


def _session_effort(values: Iterable[object]) -> str | None:
    """A session's effort from the efforts its responses recorded, one value
    per response (None for one that recorded none): the one value they
    recorded, `MIXED_EFFORT` when they recorded more than one, None when
    none recorded one. A value `_safe_token` rejects counts as none
    recorded, so it is neither kept nor able to make a session mixed."""
    recorded = {token for value in values if (token := _safe_token(value)) is not None}
    if not recorded:
        return None
    return recorded.pop() if len(recorded) == 1 else MIXED_EFFORT


def _opaque_target(value: object) -> str:
    if not isinstance(value, str) or not value:
        return "none"
    digest = hashlib.sha256(value.encode("utf-8", errors="replace")).hexdigest()[:16]
    return f"opaque:{digest}"


def parse_builder_envelope(command: object) -> dict[str, str] | None:
    """Return the artifact identity a pipeline-owned builder save declares.

    The envelope's assignments are the whole recognition. The program they
    prefix is the reviewer's own — a heredoc, a scratch file written a line
    earlier in the same command, `-` on stdin — and session analysis reads
    the artifact the envelope names rather than inferring what the program
    would have written, so nothing here has to model Python or care which
    line the reviewer ran it on. Only the shape is fixed: a run of
    `NAME=VALUE` assignments carrying every required name and no foreign
    one, immediately followed by `python3`.
    """
    if not isinstance(command, str):
        return None
    for line in command.splitlines():
        try:
            tokens = shlex.split(line)
        except ValueError:
            continue
        env: dict[str, str] = {}
        for token in tokens:
            name, separator, value = token.partition("=")
            if separator == "=" and _ENV_NAME.fullmatch(name):
                if name in env:
                    env = {}
                    break
                env[name] = value
                continue
            if (
                token == "python3"
                and env
                and _BUILDER_ENV_REQUIRED <= set(env) <= _BUILDER_ENV_NAMES
            ):
                return {
                    "output_dir": env["PIRATEGOAT_OUTPUT_DIR"],
                    "reviewer": env["PIRATEGOAT_REVIEWER_NAME"],
                }
            env = {}
    return None


def _file_target(value: object, repo_root: str | Path) -> str:
    """Hash a file path in canonical repo-relative form when possible.

    A failed operation on a repo-relative path and its successful retry on
    the equivalent absolute path (or "./"-prefixed form) must hash to the
    same opaque target, or the recovery scan reports the failure as
    unrecovered.
    """
    if isinstance(value, str) and value and "\x00" not in value:
        candidate = os.path.normpath(value)
        root = os.path.normpath(str(repo_root)) if str(repo_root) else ""
        if root and os.path.isabs(candidate):
            if candidate == root:
                candidate = "."
            elif candidate.startswith(root + os.sep):
                candidate = os.path.relpath(candidate, root)
        return _opaque_target(candidate)
    return _opaque_target(value)


def _operation(
    call: dict[str, Any], repo_root: str | Path = ""
) -> tuple[str, str]:
    name = call["name"]
    tool_input = call["input"]
    if name == "Write":
        return "write", _file_target(tool_input.get("file_path"), repo_root)
    if name == "Read":
        return "read", _file_target(tool_input.get("file_path"), repo_root)
    if name == "Edit":
        return "edit", _file_target(tool_input.get("file_path"), repo_root)
    if name == "Bash":
        command = tool_input.get("command")
        return (
            (
                "builder_output_attempt"
                if parse_builder_envelope(command) is not None
                else "bash"
            ),
            _opaque_target(command),
        )
    safe_name = name.lower() if name in _SAFE_TOOL_NAMES else "other"
    return safe_name, "none"


def _normalize_repo_path(path: object, repo_root: Path) -> str | None:
    if not isinstance(path, str) or not path or "\x00" in path:
        return None
    candidate = Path(path).expanduser()
    candidate = candidate if candidate.is_absolute() else repo_root / candidate
    try:
        resolved = candidate.resolve(strict=False)
        relative = resolved.relative_to(repo_root.resolve(strict=False))
    except (OSError, ValueError):
        return None
    if not relative.parts or any(part in {".", ".."} for part in relative.parts):
        return None
    if resolved.is_dir():
        # A directory is never a file read: `rg pattern src/` walks it.
        return None
    return relative.as_posix()


def _names_poll_program(tokens: list[str]) -> bool:
    """Whether these tokens run `agents_status.py`, directly or via Python."""
    if os.path.basename(tokens[0]) == _POLL_PROGRAM:
        return True
    return (
        os.path.basename(tokens[0]) in _PYTHON_PROGRAMS
        and len(tokens) > 1
        and os.path.basename(tokens[1]) == _POLL_PROGRAM
    )


def _is_poll_outcome(command: object, exit_code: int | None, text: str) -> bool:
    """Whether a failed Bash call is one of `agents_status.py`'s
    contractual non-zero outcomes rather than a fault.

    Recognition is the named program, the exit codes its docstring
    defines, AND the status envelope it prints — the way
    `parse_builder_envelope` recognizes the builder by its envelope rather
    than by prose. The envelope is load-bearing, not belt-and-braces: a
    misspelled flag and a missing script path both exit 2 from this very
    program, and exempting those would report a broken invocation as zero
    failures. Every 0/2/3 exit renders the status first, so its presence
    is what separates "it polled and said so" from "it never ran".

    `exit_code` is the exit code the failed call reports (None when it
    reports none) and `text` the call's whole result text; a source reads
    both from its own records.
    """
    if exit_code not in _POLL_OUTCOME_EXIT_CODES:
        return False
    tokens = _sole_simple_command(command)
    if tokens is None or not _names_poll_program(tokens):
        return False
    return STATUS_ENVELOPE_PREFIX in text


def _names_search_program(tokens: list[str]) -> bool:
    """Whether the first tokens name a search program, by exact name."""
    if tokens[0] in _SEARCH_PROGRAMS:
        return True
    if tokens[0] != "git":
        return False
    index = 1
    while index + 1 < len(tokens) and tokens[index] == "-C":
        index += 2
    return index < len(tokens) and tokens[index] == "grep"


def _is_search_miss(command: object, exit_code: int | None, output: str | None) -> bool:
    """Whether a failed Bash call is a shell search that found nothing
    rather than a fault.

    All of these hold:

    - The exit code is exactly 1: the documented "no line selected" status
      of `grep`, `egrep`, `fgrep`, `rg` and `git grep`, whose errors exit 2
      or higher. `grep -q` and `rg -q` also exit 1 only on no match.
    - `output`, everything the command printed (stdout and stderr), is
      available and empty once stripped. This is the evidence that the
      search printed nothing, and it refuses every other way to exit 1:
      a missing file or a bad option prints a message, and so does zsh
      when an unquoted glob matches nothing (`no matches found`, exit 1,
      the search never ran). None (not recorded, or cut at the host's
      cap) is never a miss.
    - The command is one command and nothing else, as the standard
      library's quote-aware tokenizer reads it: `shlex` in POSIX mode
      with `punctuation_chars=True` and no comment character. Verified
      behaviour, and why each construct is refused or allowed:
      - A newline or carriage return anywhere is refused before
        tokenizing: a second line is a second command.
      - A command holding both `$'` and `\\'` is refused before
        tokenizing: it may hold an ANSI-C string with an escaped quote,
        whose end the tokenizer misreads. `shlex` reads `$'...'` as `$`
        and a plain single-quoted string, which ends at the first `'`;
        the shell ends it at the first `'` not escaped by a backslash.
        The two agree unless a backslash stands right before a quote, so
        `grep $'\\'' a.txt | false #'` reads as one command while the
        shell runs a pipeline, but `rg $'a\\tb' src` and a single-quoted
        pattern ending in `$` (`rg 'cost$' src`) are read alike by both
        and allowed.
      - An unbalanced quote or a trailing backslash raises `ValueError`:
        refused, the command is not readable.
      - Unquoted `|`, `;`, `&`, `&&`, `||`, `;;`, `|&`, `(`, `)`, `<`,
        `>`, `2>/dev/null`, `<(...)` and `$((...))` come out as tokens
        made only of `_SHELL_OPERATOR_CHARS`: a pipe, list, background,
        group, subshell or redirection, refused. A redirection could not
        change the status, but it can hide the output this rule needs.
      - Quoted text is one word: `"a|b"` and `'foo(bar)'` are a pattern,
        allowed. A backslash-escaped `\\;` or `\\&\\&` is part of its word,
        as the shell also reads it.
      - A token holding a backtick or `$(` is a command substitution,
        refused: unquoted backticks come out as their own tokens, and
        `"$(...)"` or "`...`" inside double quotes stay inside one word, so
        the operator check alone lets them through. A substitution is a
        second command, even though its status would not replace the
        search's. `$(` unquoted is already refused by its `(`.
      - With no comment character, `#` is a token of its own; the shell
        ignores the rest of the line as a comment, still one command.
      - `$`, `{`, `}` and `,` pass as ordinary characters, so brace,
        tilde and parameter expansion (`${PATTERN}`, `~/src/{a,b}`) are
        allowed: none can start a command without `$(` or a backtick.
    - The first token is `grep`, `egrep`, `fgrep` or `rg`, or `git`
      followed, after any `-C <dir>` pairs, by `grep`
      (`_names_search_program`). Exact names: a path, an environment
      assignment (`LC_ALL=C grep`) or a wrapper (`time`, `command`, `!`)
      is not recognised.

    `shell_reads._sole_simple_command`, which `_is_poll_outcome` uses, is
    not used here because it drops redirections, and a redirection can
    hide the message that tells an error from a miss, so this rule
    refuses it.

    Certainty over coverage, so the count of search misses is a lower
    bound: a miss that prints something (`grep -c` prints `0`), a search
    inside a compound script, behind an assignment or a wrapper, a
    quoted pattern that is exactly an operator (`rg "|" src` unquotes to
    a `|` token), a pattern holding a literal `$(` or backtick, and a
    command holding both `$'` and `\\'` (a rare single-quoted pattern
    ending in `$` beside an escaped quote elsewhere, such as
    `rg 'a$' 'it'\\''s' src`) all stay failures.

    `output` is the command's own output as the source knows it, which
    for a failed call need not be the call record's `output`; a source
    passes None when it cannot separate it from its host's own text.
    """
    if exit_code != _SEARCH_MISS_EXIT_CODE or not isinstance(output, str) or output.strip():
        return False
    if not isinstance(command, str) or "\n" in command or "\r" in command:
        return False
    if "$'" in command and "\\'" in command:
        return False
    lexer = shlex.shlex(command, posix=True, punctuation_chars=True)
    lexer.commenters = ""
    try:
        tokens = list(lexer)
    except ValueError:
        return False
    if not tokens or any(
        (token and set(token) <= _SHELL_OPERATOR_CHARS) or "`" in token or "$(" in token
        for token in tokens
    ):
        return False
    return _names_search_program(tokens)


def _repo_relative_cwd(raw: object, repo_root: Path) -> str | None:
    """An absolute working directory as the call record's `cwd`: relative
    to `repo_root`, the resolved repository root.

    "" is the repository root, a relative path is a directory under it,
    None is absent, relative (a relative spelling would be resolved
    against this analyzer process's own working directory, not the
    shell's, so the read detector would join relative reads to a
    directory the shell was never in and count reads that did not
    happen), or outside the repository (a read there is not a repository
    read, and a guess would count files that do not exist under the
    root). Containment is
    `containment.contains`, the repository's single repo-boundary
    authority; only once it has passed is the repo-relative spelling
    derived from both sides' realpaths.
    """
    if not isinstance(raw, str) or not raw or not os.path.isabs(raw):
        return None
    root = str(repo_root)
    if not contains(root, raw):
        return None
    relative = os.path.relpath(os.path.realpath(raw), os.path.realpath(root))
    text = Path(relative).as_posix()
    return "" if text == "." else text


def _reviewer_patch(output_dir: str, agent: str) -> tuple[str, int] | None:
    """The reviewer's scoped-diff file and its line count as the Read tool
    numbers lines, or None when it has none: no output directory, an agent
    with no scope of its own, or a scope that fetched no diff."""
    if not output_dir or agent in _NON_SCOPE_COMPARABLE_READ_AGENTS:
        return None
    path = os.path.abspath(scoped_diff_path(output_dir, derive_reviewer_name(agent)))
    try:
        text = Path(path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    lines = text.split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    return path, len(lines)


def _patch_lines_read(
    analyzed_calls: list[dict[str, Any]],
    repo: Path,
    patch: tuple[str, int] | None,
) -> int | None:
    """How many of the scoped diff's lines the agent's successful reads
    covered, by any route.

    A Read call covers the lines its record's `read_range` names (the
    source resolves the tool's default for a call that names no limit). A
    certified shell read of the file (the read detector's
    `_bash_read_paths`, including a short pipe its output certifies) covers
    the line range it names (`_bash_read_line_ranges`), clipped to the
    file, and all of it when it names none or the command is not fully
    recognised. A Read that came back partial is counted in full: the
    ranges bootstrap names are sized to come back whole.
    """
    if patch is None:
        return None
    path, line_count = patch
    target = os.path.realpath(path)
    covered: set[int] = set()
    for item in analyzed_calls:
        if item["state"] != "success":
            continue
        call = item["call"]
        if call["name"] == "Read":
            file_path = call["input"].get("file_path")
            if not isinstance(file_path, str) or os.path.realpath(file_path) != target:
                continue
            start, count = call["read_range"]
            covered.update(range(start, min(start + count, line_count + 1)))
        elif call["name"] == "Bash":
            ranges = _bash_read_line_ranges(
                call["input"].get("command"),
                repo,
                call["cwd"],
                call["output"],
            )
            # The detector returns absolute and `~/` operands unchanged
            # and a relative one against the shell's repo-relative cwd, so
            # each resolves the way `_normalize_repo_path` resolves a Read's
            # own candidates. Run directories live under $HOME
            # (~/.pirategoat-tools), outside the repo: the absolute path the
            # briefing names, or its `~/` spelling, is the route that
            # matters; a relative operand matches only a patch inside the
            # repo, and a `cd` into the run directory is not followed.
            for operand, line_ranges in ranges.items():
                operand = os.path.expanduser(operand)
                resolved = os.path.realpath(
                    operand if os.path.isabs(operand) else repo / operand
                )
                if resolved != target:
                    continue
                for start, end in line_ranges or [(1, None)]:
                    last = line_count if end is None else min(end, line_count)
                    covered.update(range(start, last + 1))
    return len(covered)


def _normalize_run_identity(value: object) -> tuple[str | None, bool]:
    """Normalize valid run identity or legacy absence, rejecting other shapes."""
    if value is None:
        return None, True
    if not isinstance(value, str):
        return None, False
    if value == "":
        return None, True
    if not _SAFE_ID.fullmatch(value):
        return None, False
    return value, True


def _manifest_step_timeline(
    manifest: dict[str, Any],
) -> tuple[list[tuple[datetime, str]], bool]:
    """Validate the append-ordered manifest transitions for stage attribution."""
    window = _run_window(manifest)
    run = manifest.get("run") if isinstance(manifest, dict) else None
    manifest_run_id, manifest_run_id_valid = _normalize_run_identity(
        run.get("id") if isinstance(run, dict) else None
    )
    steps = manifest.get("steps") if isinstance(manifest, dict) else None
    if (
        window is None
        or not isinstance(steps, list)
        or not manifest_run_id_valid
    ):
        return [], False
    started_at, ended_at = window
    transitions: list[tuple[datetime, str]] = [(started_at, "1")]
    previous = started_at
    for event in steps:
        if not isinstance(event, dict) or event.get("event") != "step":
            return [], False
        event_run_id, event_run_id_valid = _normalize_run_identity(
            event.get("run_id")
        )
        if not event_run_id_valid or event_run_id != manifest_run_id:
            return [], False
        step = event.get("step")
        timestamp = _aware_timestamp(event.get("timestamp"))
        if (
            not isinstance(step, int)
            or isinstance(step, bool)
            or step < 1
            or timestamp is None
            or timestamp < previous
            or timestamp < started_at
            or (ended_at is not None and timestamp > ended_at)
        ):
            return [], False
        transitions.append((timestamp, str(step)))
        previous = timestamp
    return transitions, True


def analyze_calls(
    calls: list[dict[str, Any]],
    usage: tuple[dict[str, int], dict[str, dict[str, int]], bool, bool],
    repo_root: str | Path,
    scope_paths: Iterable[str],
    patch: tuple[str, int] | None = None,
) -> dict[str, Any]:
    """Measure one session's call records without retaining prompts,
    bodies, or commands.

    `calls` are call records (this module's docstring) in the order the
    session issued them. `usage` is the session's `(total, by_model,
    usage_valid, usage_observed)`, passed through to the result.
    `scope_paths` are the agent's assigned files, and `patch` its scoped
    diff and line count (`_reviewer_patch`), or None.
    """
    usage, usage_by_model, usage_valid, usage_observed = usage
    analyzed_calls: list[dict[str, Any]] = []
    # Malformed tool_use blocks were issued calls that can never be paired
    # or classified — unresolved evidence from the start.
    # Agent dispatch calls are carved out of every unresolved bucket: their
    # anomalies (dangling, malformed, duplicated dispatches) are the
    # correlation machinery's domain, tracked per actor family through
    # expected/missing counts and dispatch warnings. Counting them here too
    # would collapse that per-family isolation into whole-run degradation.
    unresolved_calls = 0
    for call in calls:
        if call["state"] == "unmeasured":
            # A repeated tool-use ID makes call/result pairing ambiguous:
            # these calls are skipped, so their reads, failures, and builder
            # attempts vanish — that is unresolved evidence, not a
            # complete-looking transcript. A malformed record is skipped
            # the same way.
            if not call["dispatch"]:
                unresolved_calls += 1
            continue
        operation, target = _operation(call, repo_root)
        if call["state"] == "unresolved" and not call["dispatch"]:
            # The call resolves to neither success nor failure — the
            # transcript ends mid-call (no tool_result), or an evidence
            # tool's paired payload matches no recognized schema. Either way
            # the call vanishes from read and failure metrics, so the
            # evidence is incomplete. A tool this module mines nothing from
            # never lands here on shape alone; see
            # `review_transcript._result_state`.
            unresolved_calls += 1
        analyzed_calls.append(
            {
                "call": call,
                "operation": operation,
                "target": target,
                "state": call["state"],
                "category": call["category"],
                "detector": call["detector"],
            }
        )

    failures: list[dict[str, Any]] = []
    success_keys: set[tuple[str, str, str]] = set()
    success_name_ops: set[tuple[str, str]] = set()
    for item in reversed(analyzed_calls):
        name = item["call"]["name"]
        operation = item["operation"]
        target = item["target"]
        key = (name, operation, target)
        name_op = (name, operation)
        # At each item, these sets contain strictly later successes.
        if item["state"] == "failure":
            # An expected instrument exit has nothing to recover from: the
            # ALL_DONE poll that ends a waiting window is the same
            # instrument reporting a later state, not a retry that worked.
            # It never enters `success_keys` either, so it cannot mark a
            # genuine failure of the same command recovered.
            expected_exit = item["category"] in EXPECTED_EXIT_CATEGORIES
            recovered = not expected_exit and (
                key in success_keys
                or (
                    operation == "builder_output_attempt"
                    and name_op in success_name_ops
                )
            )
            failures.append(
                {
                    "category": item["category"],
                    "detector": item["detector"],
                    "tool": name if name in _SAFE_TOOL_NAMES else "Other",
                    "operation_class": operation,
                    "normalized_target": target,
                    "recovered": recovered,
                    "recovery": (
                        "not_applicable"
                        if expected_exit
                        else "later_success" if recovered else "none"
                    ),
                }
            )
        elif item["state"] == "success":
            success_keys.add(key)
            success_name_ops.add(name_op)
    failures.reverse()

    builder = [
        item
        for item in analyzed_calls
        if item["operation"] == "builder_output_attempt"
    ]
    builder_successes = sum(item["state"] == "success" for item in builder)
    builder_failures = sum(item["state"] == "failure" for item in builder)
    first_state = builder[0]["state"] if builder else None
    artifact_writes = {
        "builder_attempted": bool(builder),
        "builder_attempts": len(builder),
        "builder_successes": builder_successes,
        "builder_failures": builder_failures,
        "first_builder_attempt_succeeded": (
            first_state == "success" if first_state in {"success", "failure"} else None
        ),
        "recovered": any(
            failure["operation_class"] == "builder_output_attempt"
            and failure["recovered"]
            for failure in failures
        ),
    }

    repo = Path(repo_root).expanduser().resolve(strict=False)
    normalized_scope = {
        normalized
        for scope_path in scope_paths
        if (normalized := _normalize_repo_path(scope_path, repo)) is not None
    }
    reads: set[str] = set()
    for item in analyzed_calls:
        if item["state"] != "success":
            continue
        call = item["call"]
        candidates: list[object] = []
        if call["name"] == "Read":
            candidates = [call["input"].get("file_path")]
        elif call["name"] == "Bash":
            candidates = _bash_read_paths(
                call["input"].get("command"),
                repo,
                call["cwd"],
                call["output"],
            )
        for candidate in candidates:
            normalized = _normalize_repo_path(candidate, repo)
            if normalized is not None:
                reads.add(normalized)

    sorted_reads = sorted(reads)
    observed_reads = {
        "all": sorted_reads,
        "in_scope": sorted(reads & normalized_scope),
        "out_of_scope": sorted(reads - normalized_scope),
        "exhaustive": False,
    }
    return {
        "usage": usage,
        "usage_by_model": usage_by_model,
        "usage_valid": usage_valid,
        "usage_observed": usage_observed,
        # Budget-utilization numerator: every issued call, including
        # duplicated-id, malformed, and unresolved ones — each spent budget.
        "tool_calls": len(calls),
        "unresolved_calls": unresolved_calls,
        "tool_failures": failures,
        "artifact_writes": artifact_writes,
        "observed_reads": observed_reads,
        "patch_lines_read": _patch_lines_read(analyzed_calls, repo, patch),
    }


def usage_by_step(
    records: Iterable[tuple[datetime | None, str | None, dict[str, int] | None]],
    manifest: dict[str, Any],
) -> tuple[dict[str, dict[str, int]], bool]:
    """Attribute bounded main-session usage from manifest step timestamps.

    `records` are the session's records in order, one `(timestamp,
    response_id, usage)` each: the record's time (None when it has none),
    the id of the response it belongs to (None when it names none, which
    makes it a response of its own), and its usage (None when it carries
    no valid usage). A later record with the same response id replaces
    the earlier one's usage rather than adding to it, and the response
    stays with the step its first record fell in. Every timestamped
    record moves the active step, usage-bearing or not, so a step the
    session passed through without spending tokens still has its bucket.
    """
    transitions, timeline_complete = _manifest_step_timeline(manifest)
    # Each step's responses, summed once at the end (`_sum_usage`), so a
    # step that spent no tokens is the empty sum.
    stages: dict[str, list[dict[str, int]]] = {"unattributed": []}
    # With a complete timeline the bounded window opens at the run's
    # triggering turn, whose entries precede started_at — that opening
    # work is Step 1's, not unattributed.
    active = "1" if timeline_complete else "unattributed"
    stages.setdefault(active, [])
    # Same repeated-message.id contract as _usage_summary: the last record per
    # ID carries the response's final cumulative usage. The response is
    # attributed to the stage active at its FIRST record (where it began), so
    # per-step totals stay consistent with total and per-model usage.
    keyed: dict[str, tuple[str, dict[str, int]]] = {}
    unkeyed: list[tuple[str, dict[str, int]]] = []
    transition_index = 0
    for timestamp, response_id, usage in records:
        if timeline_complete and timestamp is not None:
            while (
                transition_index < len(transitions)
                and transitions[transition_index][0] <= timestamp
            ):
                active = transitions[transition_index][1]
                stages.setdefault(active, [])
                transition_index += 1
        if usage is None:
            continue
        if response_id is not None:
            stage = keyed[response_id][0] if response_id in keyed else active
            keyed[response_id] = (stage, usage)
        else:
            unkeyed.append((active, usage))
    for stage, usage in (*keyed.values(), *unkeyed):
        stages.setdefault(stage, []).append(usage)
    return {stage: _sum_usage(usages) for stage, usages in stages.items()}, timeline_complete


def unavailable(reason: str) -> dict[str, Any]:
    """The payload of a run whose transcripts cannot be read; `reason`
    says why."""
    return {
        "available": False,
        "reason": reason,
        "warnings": [],
        "orchestrator_usage_by_step": None,
        "orchestrator_usage_by_model": None,
        "orchestrator_effort": None,
        "agent_usage": None,
        "usage": None,
        "tool_failures": None,
        "artifact_writes": None,
        "observed_reads": None,
    }


def _scope_for_agent(manifest: dict[str, Any], agent: str) -> list[str] | None:
    """Return the agent's authoritative scope mapping, or None without one.

    A settled manifest's `assignment` section is authoritative. A running
    manifest has none: it is built only at settlement, while the usage
    snapshot measures the run at step 11. There the scope comes from the
    agent's `agent_start` rows under `agents.started` (`scope.paths`,
    unioned across retries), the input the settled section is built from.

    An absent mapping (no assignment entry for the agent, no started row
    carrying paths) is NOT an empty scope: classifying reads against it would
    report every read as out-of-scope while claiming completeness. The key
    is manifest_sections.ASSIGNED_FILES_BY_AGENT — the producer's spelling.
    """
    assignment = manifest.get("assignment")
    if isinstance(assignment, dict):
        by_agent = assignment.get("assigned_files_by_agent")
        paths = by_agent.get(agent) if isinstance(by_agent, dict) else None
        if not isinstance(paths, list):
            return None
        return [path for path in paths if isinstance(path, str)]

    agents = manifest.get("agents")
    started = agents.get("started") if isinstance(agents, dict) else None
    scope_paths: set[str] | None = None
    for row in started if isinstance(started, list) else []:
        if not isinstance(row, dict) or row.get("agent") != agent:
            continue
        scope = row.get("scope")
        paths = scope.get("paths") if isinstance(scope, dict) else None
        if isinstance(paths, list):
            scope_paths = (scope_paths or set()) | {
                path for path in paths if isinstance(path, str)
            }
    return sorted(scope_paths) if scope_paths is not None else None


def _expected_agents(
    manifest: dict[str, Any], recognized_agents: set[str]
) -> tuple[bool, Counter[str], bool]:
    """Return availability, safe manifest execution counts, and invalid state."""
    agents = manifest.get("agents")
    started = agents.get("started") if isinstance(agents, dict) else None
    if not isinstance(started, list):
        return False, Counter(), False
    expected: Counter[str] = Counter()
    invalid = False
    for event in started:
        name = event.get("agent") if isinstance(event, dict) else None
        if (
            not isinstance(name, str)
            or not _SAFE_ID.fullmatch(name)
            or not _is_recognized_reviewer(name, recognized_agents)
        ):
            invalid = True
            continue
        expected[name] += 1
    return True, expected, invalid


def _sorted_counts(counts: Counter[str]) -> dict[str, int]:
    return {agent: counts[agent] for agent in sorted(counts) if counts[agent] > 0}


def assemble_run_payload(
    manifest: dict[str, Any],
    recognized_agents: Iterable[str],
    source: RunSource,
) -> dict[str, Any]:
    """Build a safe transcript measurement view for one run manifest from
    the facts a session source supplies (`RunSource`, this module's
    docstring).

    The caller has located the run's sessions; it returns `unavailable()`
    itself when it cannot. A manifest with no valid run window is
    unavailable here too, so no source can report a settled run on one.
    """
    run = manifest.get("run") if isinstance(manifest, dict) else None
    run = run if isinstance(run, dict) else {}
    window = _run_window(manifest)
    if window is None:
        return unavailable("invalid_run_window")
    output_dir = run.get("output_dir")
    output_dir = output_dir if isinstance(output_dir, str) else ""
    repo_path = run.get("repo_path")
    repo_path = repo_path if isinstance(repo_path, str) and repo_path else "."

    recognized = {
        item
        for item in recognized_agents
        if isinstance(item, str) and _SAFE_ID.fullmatch(item)
    }
    manifest_expected_available, manifest_expected, expected_invalid = _expected_agents(
        manifest, recognized
    )
    warnings: list[dict[str, str]] = []
    main = source.main(repo_path)
    main_analysis = main.analysis
    main_parse_gap = main.parse_gap
    main_time_gap = main.time_gap
    if not main_analysis["usage_valid"]:
        # Corrupted token counts are damaged records — same channel as
        # undecodable lines.
        main_parse_gap = True
    # A running manifest's window is still open: its transcript keeps
    # growing through later steps, completions, and resume turns, so no
    # observed family may claim completeness until the run settles.
    run_settled = _run_settled(manifest)
    # The main session drove the pipeline, so its bounded window must
    # contain usage-bearing assistant responses. An empty located file or
    # usage-less records is absent evidence — reporting it complete would
    # put exact zero-token totals into complete-cohort denominators.
    main_usage_missing = (
        main_analysis["usage_valid"] and not main_analysis["usage_observed"]
    )
    main_data_complete = (
        not main_parse_gap
        and not main_time_gap
        and not main_analysis["unresolved_calls"]
        and not main_usage_missing
        and run_settled
    )
    expected_available = manifest_expected_available and main_data_complete
    if main_parse_gap:
        warnings.append({"code": "orchestrator_transcript_parse_gap"})
    if main_time_gap:
        warnings.append({"code": "orchestrator_transcript_time_gap"})
    if run_settled and main_usage_missing and not main_parse_gap:
        # Suppressed under a parse gap — damaged lines already explain the
        # absence. Unsettled runs may simply not have assistant turns yet.
        warnings.append({"code": "orchestrator_transcript_usage_missing"})
    if main_analysis["unresolved_calls"]:
        # Same contract as subagents: a call resolving to neither success
        # nor failure is incomplete evidence, not a complete transcript.
        warnings.append({"code": "orchestrator_transcript_unresolved_calls"})
    if not manifest_expected_available:
        warnings.append({"code": "expected_agents_unavailable"})
    elif expected_invalid:
        warnings.append({"code": "expected_agent_identity_invalid"})
    orchestrator_usage_by_step = main.usage_by_step
    stage_timeline_complete = main.stage_timeline_complete
    if not stage_timeline_complete:
        warnings.append({"code": "orchestrator_stage_timeline_invalid"})
    # Every session's usage, summed once the last is read (`_sum_usage`).
    session_usages = [main_analysis["usage"]]
    failures = [
        {"actor": "orchestrator", **failure}
        for failure in main_analysis["tool_failures"]
    ]
    artifact_by_agent: list[dict[str, Any]] = []
    # Observed-read scope measures correlated reviewer and synthesis agents.
    # Main-session reads belong to orchestration and have no generated reviewer
    # scope, so including them would turn ordinary planning reads into apparent
    # reviewer fallbacks and out-of-scope accesses.
    read_all: set[str] = set()
    read_in_scope: set[str] = set()
    read_non_scope_comparable: set[str] = set()
    agent_usage: list[dict[str, Any]] = []
    missing_transcripts: set[str] = set()
    api_error_agents: set[str] = set()
    agent_transcript_parse_gaps: set[str] = set()
    unresolved_evidence: set[str] = set()
    nested_unmeasured: set[str] = set()
    missing_scope_evidence: set[str] = set()

    call_expected, dispatch_schema_gaps = source.expected_calls(
        output_dir, recognized
    )
    for agent in sorted(dispatch_schema_gaps):
        warnings.append({"code": "agent_dispatch_schema_gap", "agent": agent})
    # The two ledgers observe the same executions without a shared dispatch ID.
    # Their per-agent multiset union is therefore the larger observed count,
    # not the sum; synthesis-only calls and retries remain visible.
    expected_counts = Counter(
        {
            agent: max(manifest_expected[agent], call_expected[agent])
            for agent in manifest_expected.keys() | call_expected.keys()
        }
    )
    correlated = source.dispatches(output_dir, recognized)
    correlated_counts = Counter(dispatch.agent for dispatch in correlated)
    missing_counts = Counter(
        {
            agent: expected_counts[agent] - correlated_counts[agent]
            for agent in expected_counts
            if expected_counts[agent] > correlated_counts[agent]
        }
    )
    expected = sorted(expected_counts)
    correlated_names = sorted(correlated_counts)
    missing = sorted(missing_counts)
    for agent in missing:
        warnings.append({"code": "expected_agent_uncorrelated", "agent": agent})
    for agent in sorted(correlated_counts):
        if agent in _NON_SCOPE_COMPARABLE_AGENTS and correlated_counts[agent] > 1:
            # The synthesis lifecycle row measures one dispatch; a second
            # Agent call for the same identity is only visible here.
            warnings.append({"code": "synthesis_redispatch", "agent": agent})
    for dispatch in correlated:
        metadata = {
            "agent": dispatch.agent,
            "agent_id": dispatch.agent_id,
            "model": dispatch.model,
            # When the orchestrator issued the Agent call, which the
            # pipeline's own step markers are written too early to see.
            "dispatched_at": dispatch.dispatched_at,
        }
        agent_scope = _scope_for_agent(manifest, dispatch.agent)
        patch = _reviewer_patch(output_dir, dispatch.agent)
        facts = source.dispatch_facts(
            dispatch, repo_path, agent_scope or [], patch
        )
        if facts == "missing":
            missing_transcripts.add(dispatch.agent)
            warnings.append(
                {"code": "agent_transcript_missing", "agent": dispatch.agent}
            )
            agent_usage.append(
                {
                    **metadata,
                    "available": False,
                    "usage": None,
                    "usage_by_model": None,
                    "tool_calls": None,
                    "repository_reads": None,
                    "patch_lines": None,
                    "patch_lines_read": None,
                    "in_scope_reads": None,
                    "termination": None,
                    "effort": None,
                }
            )
            continue
        if facts == "duplicate":
            missing_transcripts.add(dispatch.agent)
            warnings.append(
                {"code": "duplicate_transcript_ignored", "agent": dispatch.agent}
            )
            continue
        if facts.parse_gap:
            agent_transcript_parse_gaps.add(dispatch.agent)
            warnings.append(
                {"code": "agent_transcript_parse_gap", "agent": dispatch.agent}
            )
        if facts.time_gap:
            agent_transcript_parse_gaps.add(dispatch.agent)
            warnings.append(
                {"code": "agent_transcript_time_gap", "agent": dispatch.agent}
            )

        if (
            agent_scope is None
            and dispatch.agent not in _NON_SCOPE_COMPARABLE_READ_AGENTS
        ):
            missing_scope_evidence.add(dispatch.agent)
            warnings.append(
                {
                    "code": "agent_scope_evidence_missing",
                    "agent": dispatch.agent,
                }
            )
        analysis = facts.analysis
        if not analysis["usage_valid"] and dispatch.agent not in (
            agent_transcript_parse_gaps
        ):
            # Corrupted token counts are damaged records — same channel as
            # undecodable lines.
            agent_transcript_parse_gaps.add(dispatch.agent)
            warnings.append(
                {
                    "code": "agent_transcript_parse_gap",
                    "agent": dispatch.agent,
                }
            )
        if (
            analysis["usage_valid"]
            and not analysis["usage_observed"]
            and dispatch.agent not in agent_transcript_parse_gaps
        ):
            # An expected agent transcript with zero usage-bearing assistant
            # responses is absent evidence, not a measured zero-token run.
            agent_transcript_parse_gaps.add(dispatch.agent)
            warnings.append(
                {
                    "code": "agent_transcript_usage_missing",
                    "agent": dispatch.agent,
                }
            )
        if analysis["unresolved_calls"]:
            unresolved_evidence.add(dispatch.agent)
            warnings.append(
                {
                    "code": "agent_transcript_unresolved_calls",
                    "agent": dispatch.agent,
                }
            )
        if facts.unmeasured_subagents and dispatch.agent not in nested_unmeasured:
            # Its own children's usage and reads are in no row, so neither
            # its total nor the run's is complete.
            nested_unmeasured.add(dispatch.agent)
            warnings.append(
                {
                    "code": "agent_nested_subagent_unmeasured",
                    "agent": dispatch.agent,
                }
            )
        session_usages.append(analysis["usage"])
        termination = facts.termination
        agent_usage.append(
            {
                **metadata,
                "available": True,
                "usage": analysis["usage"],
                "usage_by_model": analysis["usage_by_model"],
                "tool_calls": analysis["tool_calls"],
                # Count distinct repository files in normalized read evidence.
                "repository_reads": len(analysis["observed_reads"]["all"]),
                "patch_lines": patch[1] if patch else None,
                "patch_lines_read": analysis["patch_lines_read"],
                "in_scope_reads": (
                    None
                    if agent_scope is None
                    or dispatch.agent in _NON_SCOPE_COMPARABLE_READ_AGENTS
                    else len(analysis["observed_reads"]["in_scope"])
                ),
                "termination": termination,
                "effort": facts.effort,
            }
        )
        # A source that cannot tell how a session ended gives None: the row
        # says so, and there is no API error to report.
        if (
            termination is not None
            and termination["api_errors"]
            and dispatch.agent not in api_error_agents
        ):
            api_error_agents.add(dispatch.agent)
            warnings.append({"code": "agent_api_error", "agent": dispatch.agent})
        failures.extend(
            {"actor": dispatch.agent, **failure}
            for failure in analysis["tool_failures"]
        )
        # Only regular reviewers are subject to the bootstrap builder-envelope
        # contract; synthesis agents (reconciliator, decision-reviewer,
        # critic) save through other mechanisms, and counting their normal
        # builder_attempted=false entries would inflate the reviewer
        # noncompliance denominator.
        if dispatch.agent not in _NON_SCOPE_COMPARABLE_AGENTS:
            artifact_by_agent.append(
                {"agent": dispatch.agent, **analysis["artifact_writes"]}
            )
        if dispatch.agent in _NON_SCOPE_COMPARABLE_READ_AGENTS:
            # Scope-exempt reviewers have no scope to compare against —
            # partitioning their self-discovered reads would report every
            # legitimate read as out-of-scope.
            read_non_scope_comparable.update(
                analysis["observed_reads"]["all"]
            )
        else:
            read_all.update(analysis["observed_reads"]["all"])
            read_in_scope.update(analysis["observed_reads"]["in_scope"])

    # A source's own warning codes follow every code raised above.
    warnings.extend(source.extra_warnings())
    incomplete_read_agents = (
        set(missing_counts)
        | missing_transcripts
        | agent_transcript_parse_gaps
        | unresolved_evidence
        | nested_unmeasured
    )
    # A partial actor transcript cannot establish an exact read count, even
    # zero. Preserve its usable token usage and other actors' complete counts.
    for row in agent_usage:
        if row["agent"] in incomplete_read_agents:
            row["repository_reads"] = None
            row["patch_lines_read"] = None
            row["in_scope_reads"] = None
    # A row's termination was computed from the same bounded entry stream a
    # parse gap or a timestamp gap truncated (agent_transcript_parse_gaps
    # covers both — on Claude Code, _bounded_jsonl_entries drops an
    # undecodable line and an untimestamped assistant/user turn alike). An
    # empty api_errors list from a cut-off stream reads as a clean ending,
    # so the record itself is dropped rather than kept half-true.
    # missing_counts and unresolved_evidence do not drop entries from what
    # was already read, so they leave termination alone. A real API error
    # observed before the gap already raised agent_api_error above; only
    # the row's own record stops claiming completeness.
    for row in agent_usage:
        if row["agent"] in agent_transcript_parse_gaps:
            row["termination"] = None
    # Two independent completeness axes: whether every expected transcript
    # was observed and classified (per actor family), and — for the reads
    # partition only — whether an authoritative scope mapping backed the
    # in/out-of-scope classification of each regular reviewer.
    #
    # Two family partitions of the same incomplete set, because scope-exempt
    # reviewers straddle them: for builder/artifact metrics they are regular
    # reviewers (synthesis identity is the split), while their reads route
    # to the non-scope-comparable bucket (the read routing set is the
    # split). Each completeness flag must partition by the same set its
    # metric routes by.
    evidence_observed = expected_available and not expected_invalid
    regular_transcripts_complete = evidence_observed and not (
        incomplete_read_agents - _NON_SCOPE_COMPARABLE_AGENTS
    )
    synthesis_transcripts_complete = evidence_observed and not (
        incomplete_read_agents & _NON_SCOPE_COMPARABLE_AGENTS
    )
    scope_comparable_reads_complete = (
        evidence_observed
        and not (incomplete_read_agents - _NON_SCOPE_COMPARABLE_READ_AGENTS)
        and not missing_scope_evidence
    )
    non_scope_comparable_reads_complete = evidence_observed and not (
        incomplete_read_agents & _NON_SCOPE_COMPARABLE_READ_AGENTS
    )
    agent_data_complete = (
        regular_transcripts_complete and synthesis_transcripts_complete
    )
    usage_complete = main_data_complete and agent_data_complete
    correlation = {
        "expected_available": expected_available,
        "expected": expected,
        "expected_by_agent": _sorted_counts(expected_counts),
        "correlated": correlated_names,
        "correlated_by_agent": _sorted_counts(correlated_counts),
        "missing": missing,
        "missing_by_agent": _sorted_counts(missing_counts),
        "missing_transcripts": sorted(missing_transcripts),
        "expected_count": sum(expected_counts.values()),
        "correlated_count": sum(correlated_counts.values()),
        "missing_count": sum(missing_counts.values()),
        "complete": agent_data_complete,
    }
    builder_observed = any(
        item["builder_attempted"] for item in artifact_by_agent
    )
    # Builder metrics measure regular reviewers only — a complete run whose
    # expected agents are all synthesis identities has nothing to observe
    # and is available-and-empty, not missing.
    expected_regular_reviewers = [
        agent
        for agent in expected_counts
        if agent not in _NON_SCOPE_COMPARABLE_AGENTS
    ]
    # Builder compliance is regular-reviewer evidence only — a missing
    # synthesis transcript must not downgrade fully observed reviewer data.
    artifact_available = bool(artifact_by_agent) or (
        regular_transcripts_complete and not expected_regular_reviewers
    )
    artifact_writes = {
        "available": artifact_available,
        "complete": regular_transcripts_complete,
        "builder_attempted": (
            True
            if builder_observed
            else (False if regular_transcripts_complete else None)
        ),
        "builder_attempts": sum(
            item["builder_attempts"] for item in artifact_by_agent
        ),
        "builder_successes": sum(
            item["builder_successes"] for item in artifact_by_agent
        ),
        "builder_failures": sum(
            item["builder_failures"] for item in artifact_by_agent
        ),
        "recovered": any(item["recovered"] for item in artifact_by_agent),
        "by_agent": artifact_by_agent,
    }
    observed_reads = {
        "schema": _OBSERVED_READS_SCHEMA,
        "all": sorted(read_all),
        "in_scope": sorted(read_in_scope),
        "out_of_scope": sorted(read_all - read_in_scope),
        "non_scope_comparable": sorted(read_non_scope_comparable),
        "exhaustive": False,
        "scope_comparable_transcript_data_complete": (
            scope_comparable_reads_complete
        ),
        "non_scope_comparable_transcript_data_complete": (
            non_scope_comparable_reads_complete
        ),
        "transcript_data_complete": (
            usage_complete and scope_comparable_reads_complete
        ),
    }
    # Keyed by the model each response reports. The orchestrator is not
    # dispatched, so this per-message spelling is the only record of its
    # model; it drops the context-window variant tag a dispatch carries.
    # Whole or None: a response whose model `_safe_model` rejects is in the
    # total and in no bucket, and a map that cannot account for the total
    # would be priced as if it could.
    # The five counted keys decide it: the reasoning count is each map's
    # own (a bucket keeps it when a response in no bucket lacked one).
    orchestrator_usage_by_model = main_analysis["usage_by_model"] or None
    if orchestrator_usage_by_model is not None:
        accounted = _sum_usage(orchestrator_usage_by_model.values())
        if any(accounted[key] != main_analysis["usage"][key] for key in _empty_usage()):
            orchestrator_usage_by_model = None
    completeness = {
        "orchestrator_data": main_data_complete and stage_timeline_complete,
        "agent_data": agent_data_complete,
        "usage": usage_complete,
        "tool_failures": usage_complete,
        "artifact_writes": regular_transcripts_complete,
        "scope_comparable_reads": scope_comparable_reads_complete,
        "non_scope_comparable_reads": non_scope_comparable_reads_complete,
        "observed_reads": usage_complete and scope_comparable_reads_complete,
    }
    return {
        "available": True,
        "reason": None,
        "warnings": warnings,
        "correlation": correlation,
        "agent_data_complete": agent_data_complete,
        "usage_complete": usage_complete,
        "completeness": completeness,
        "orchestrator_usage_by_step": orchestrator_usage_by_step,
        "orchestrator_usage_by_model": orchestrator_usage_by_model,
        "orchestrator_effort": main.effort,
        "agent_usage": agent_usage,
        "usage": _sum_usage(session_usages),
        "tool_failures": failures,
        "artifact_writes": artifact_writes,
        "observed_reads": observed_reads,
    }
