"""
Shared primitives for reading Codex CLI rollout files.

Codex stores one conversation thread per JSONL file at
~/.codex/sessions/YYYY/MM/DD/rollout-{timestamp}-{thread-id}.jsonl.
Line 1 is a `session_meta` entry carrying the thread's identity, its
working directory, and — for subagents — its position in the thread tree.
Every line is `{"timestamp", "type", "payload"}` plus an integer
`ordinal`, 0-based and equal to the line's index in every rollout
checked (CLI 0.147.0 and later).

This module is the only place that knows the rollout schema, and it
imports nothing from the other analysis modules. Two kinds of caller use
it:

- the session tools (codex_session_analyzer.py, codex_session_metrics.py):
  discovery, `scan_thread()` and `build_tree()`;
- a run measurement, which locates the orchestrator with `find_thread()`
  and each child with `find_child_thread()`, reads one thread's own
  entries (`iter_own_entries()`) and passes them to the readers below it:
  `is_usage_record()`, `response_usage()`, `is_tool_call()` and
  `is_model_output()` per entry, `uncovered_output()`, `own_turns()`,
  `contexts_in_force()` and `multi_agent_version()`,
  `child_spawns()`, `spawn_requests()`, `commands()` and
  `other_tool_items()`. Each reader
  takes any iterable of entries, skips the `None` a parse gap yields, and
  documents the entry types and fields it reads.

Every value in a rollout is host-written, so no reader raises on one: a
line or a field it cannot read is skipped, counted as damaged, or read as
None. A line goes through `_decode()` (a line that is not strict UTF-8,
or nested past the decoder's recursion limit, is damaged, like one that
is not JSON), a timestamp
through `_parse_timestamp()` (UTC, or None), and a working directory
through `_command_cwd()`.

A forked subagent's rollout opens with a copy of its parent's history
(the parent's `session_meta` on line 2, then the parent's turns up to the
spawn, often ending in a `turn_aborted` with the parent's turn id). The
child's own entries start at `subagent_history_start_ordinal`; that is
why the run readers take `iter_own_entries()`'s output, not the raw file.

Spawn requests are readable. A `spawn_agent` call is a `response_item`
of type `function_call` with `name` `spawn_agent` (namespace
`collaboration`) whose `arguments` is a JSON string carrying `task_name`
(99 of 99 calls in the own entries of the 2026-12-20 rollouts; none was
issued from inside an `exec` script). The host's answer is the matching
`function_call_output`: JSON `{"task_name": ...}` for a started child
(96 of the 99), short plain text for a refused one (3), and the parents
hold 96 `SubAgentActivity` `started` items. The call itself records
`status` `completed` either way, so `spawn_requests()` counts what was
asked for and `child_spawns()` what started.
"""

from __future__ import annotations

import json
import os
import shlex
import time
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Iterator, Mapping
from urllib.parse import unquote, urlsplit


def sessions_dir(environ: Mapping[str, str]) -> Path:
    """Where the Codex CLI keeps its rollouts: `$CODEX_HOME/sessions` when
    `CODEX_HOME` is set and not empty, as the CLI resolves its home, else
    `~/.codex/sessions`. Mirrors `review_metrics.contracts._codex_sessions_root`,
    the run measurement's default, which this module cannot import."""
    home = environ.get("CODEX_HOME")
    return (Path(home) if home else Path.home() / ".codex") / "sessions"


DEFAULT_SESSIONS_DIR = sessions_dir(os.environ)

# A rollout touched more recently than this is probably still being written.
# Live rollouts grow while being read, so their numbers cannot be trusted.
ACTIVE_WINDOW_SECONDS = 300

ROOT_AGENT_PATH = "/root"
UNKNOWN_AGENT_ROLE = "unknown"

DEFAULT_SINCE_DAYS = 30
DEFAULT_LIMIT = 20


@dataclass
class ThreadMeta:
    """Identity and tree position of one Codex thread, from its line 1.

    A root's thread id is its session id (2,020 of 2,020 roots on disk at
    2026-12-20), and every subagent carries its root's session_id. A
    continued session appends to the same rollout: the one continued
    thread on disk gained its next turn in place, with no new
    `session_meta`, under a newer CLI, so line 1's `cli_version` need not
    hold for the whole file. The older claim that a resume writes a new
    root rollout under the same session_id matches no rollout on disk
    (0 roots with thread id != session id); `build_tree()` still collapses
    such roots should one appear.

    The three fork and history fields come from line 1's payload:

    - `forked_from_id`: the thread this one was forked from, or None. Set
      only on forked subagents, where it equals the spawning parent.
    - `own_start_ordinal`: `subagent_history_start_ordinal`, the ordinal of
      the thread's first own entry after the copied parent history. 0 for
      a thread that is not forked and records no usable one. None for a
      forked thread that records none, or one that is not a non-negative
      integer: its own entries cannot be told from the copied history, so
      `iter_own_entries()` refuses it and a run measurement does not
      measure it.
    - `history_mode`: `paginated` on every rollout from CLI 0.174 on,
      `legacy` on some older ones; "" when absent. Roots carry it as well
      as subagents (`paginated` on line 1 of 10 of 10 roots and 134 of 134
      subagents on 2026-12-20).

    A thread's multi-agent version is not here: a root's line 1 does not
    carry it, so read it with `multi_agent_version()` from the thread's
    own entries.
    """

    thread_id: str
    session_id: str
    spawn_parent_thread_id: str | None
    resumed_from_thread_id: str | None
    cwd: str
    agent_role: str
    agent_path: str
    depth: int
    cli_version: str
    path: Path
    mtime: float
    forked_from_id: str | None = None
    own_start_ordinal: int | None = 0
    history_mode: str = ""
    is_active: bool = False


def _thread_spawn(payload: dict) -> dict:
    """Extract the thread_spawn block, tolerating every observed source shape.

    `source` is usually a dict, but is sometimes a bare string. Descending
    without type checks raises on roughly 10% of real rollouts.
    """
    source = payload.get("source")
    if not isinstance(source, dict):
        return {}
    subagent = source.get("subagent")
    if not isinstance(subagent, dict):
        return {}
    spawn = subagent.get("thread_spawn")
    return spawn if isinstance(spawn, dict) else {}


def read_thread_meta(path: Path) -> ThreadMeta | None:
    """Read line 1 of a rollout. Returns None if it is not usable session_meta."""
    try:
        with path.open("rb") as handle:
            first_line = handle.readline()
    except OSError:
        return None

    entry = _decode(first_line)
    if not isinstance(entry, dict) or entry.get("type") != "session_meta":
        return None

    payload = entry.get("payload")
    if not isinstance(payload, dict):
        return None

    spawn = _thread_spawn(payload)
    forked_from_id = _text_or_none(payload.get("forked_from_id"))
    own_start = _count_or_none(payload.get("subagent_history_start_ordinal"))
    if own_start is None and forked_from_id is None:
        own_start = 0
    agent_path = spawn.get("agent_path") or ROOT_AGENT_PATH
    # A spawn block frequently carries agent_role: null — 2812 of 5326 sampled
    # subagents. Defaulting those to "root" would claim they ARE the session
    # root, which corrupts role filtering and the by-role rollup, so only a
    # thread that really sits at /root gets that label.
    agent_role = spawn.get("agent_role") or (
        "root" if agent_path == ROOT_AGENT_PATH else UNKNOWN_AGENT_ROLE
    )

    return ThreadMeta(
        thread_id=payload.get("id") or "",
        session_id=payload.get("session_id") or "",
        # Two distinct relations, deliberately not merged. The spawn-block value
        # means "the thread that spawned me". The payload-level value meant
        # "the thread I was resumed from" on the resumed roots older CLIs
        # wrote; today no root carries it, and it sits on spawned subagents
        # (equal to the spawn parent) and on `/review` subagents (their only
        # parent link). Merging the two would still answer "who spawned
        # this?" with a resume pointer on that older data.
        spawn_parent_thread_id=spawn.get("parent_thread_id"),
        resumed_from_thread_id=payload.get("parent_thread_id"),
        cwd=payload.get("cwd") or "",
        agent_role=agent_role,
        agent_path=agent_path,
        depth=spawn.get("depth") or 0,
        cli_version=payload.get("cli_version") or "",
        path=path,
        mtime=path.stat().st_mtime if path.exists() else 0.0,
        forked_from_id=forked_from_id,
        own_start_ordinal=own_start,
        history_mode=_text_or_none(payload.get("history_mode")) or "",
    )


def _decode(line: bytes | str):
    """A line's JSON value, or None when it does not decode: bytes that are
    not strict UTF-8, text that is not JSON, or JSON nested deeper than the
    decoder recurses (`RecursionError`). A reader treats None as it treats
    any value that is not an object.

    Rollout files are read as bytes and every line decoded here, strictly:
    decoding the file with replacement would turn a damaged byte inside a
    JSON string into valid text and the line into a sound entry. No line
    of any rollout on 2026-12-21 failed strict decoding (0 of 2,528,188
    lines in 3,742 files)."""
    try:
        text = line.decode("utf-8") if isinstance(line, bytes) else line
        return json.loads(text)
    except (ValueError, RecursionError):
        return None


def _text_or_none(value) -> str | None:
    """A non-empty string as itself; anything else as None."""
    return value if isinstance(value, str) and value else None


def _count_or_none(value) -> int | None:
    """A non-negative integer as itself; a bool, a float or anything else as None."""
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return None
    return value


def _day_dirs(sessions_dir: Path, since_days: int, today: date) -> Iterator[Path]:
    """Yield the YYYY/MM/DD directories inside the window that actually exist.

    Walking only these keeps discovery proportional to the window rather than
    to the ~10k rollouts a long-running install accumulates.

    Codex names these directories by LOCAL date, not UTC — verified against the
    real tree, where local matched 2039/2075 files against UTC's 1858. Do not
    "fix" this to utcnow().

    The window is inclusive on both ends: since_days=7 yields today plus the
    previous seven days, i.e. eight directories.
    """
    for offset in range(since_days + 1):
        day = today - timedelta(days=offset)
        candidate = sessions_dir / f"{day.year:04d}" / f"{day.month:02d}" / f"{day.day:02d}"
        if candidate.is_dir():
            yield candidate


@dataclass
class DiscoveryStats:
    """What discovery skipped, so a caller can explain an empty or thin result."""

    scanned: int = 0
    skipped_active: int = 0
    active_roots_included: int = 0
    skipped_unreadable: int = 0
    dropped_unrooted_threads: int = 0
    dropped_unrooted_sessions: int = 0

    def notes(self) -> list[str]:
        """Human-readable lines worth printing. Empty when nothing was skipped."""
        lines = []
        if self.skipped_active:
            lines.append(
                f"{self.skipped_active} rollout(s) skipped as still being written; "
                f"pass --include-active to include them (their numbers may be inconsistent)."
            )
        if self.active_roots_included:
            lines.append(
                f"{self.active_roots_included} session(s) are still running. Their main thread is "
                f"included so the session stays whole, but its own totals may be incomplete."
            )
        if self.dropped_unrooted_threads:
            lines.append(
                f"{self.dropped_unrooted_threads} thread(s) from "
                f"{self.dropped_unrooted_sessions} session(s) excluded because the session "
                f"started before the window; widen --since to include them."
            )
        return lines


def discover_threads(
    sessions_dir: Path,
    since_days: int = DEFAULT_SINCE_DAYS,
    cwd: str | None = None,
    agent: str | None = None,
    limit: int | None = DEFAULT_LIMIT,
    include_active: bool = False,
    today: date | None = None,
    now: float | None = None,
    stats: DiscoveryStats | None = None,
) -> list[ThreadMeta]:
    """Find threads belonging to sessions ROOTED in the window, newest first.

    The window selects whole sessions, not individual threads. A session
    qualifies when one of its root rollouts falls inside it; every thread of a
    qualifying session is then included regardless of its own date, and threads
    whose session is not rooted in the window are excluded.

    Filtering threads by their own date instead would cut trees in half: a
    subagent spawned days after its session started would appear without its
    root. That is safe to rely on because a subagent is never dated earlier
    than its session's first root rollout — 0 exceptions in 5248 sampled
    subagents — so a rooted session's whole tree is already inside the window.

    `cwd` and `agent` filter the returned threads; they do not affect which
    sessions qualify, so narrowing by role still yields threads from complete
    sessions. Pass a DiscoveryStats to learn what was skipped.
    """
    sessions_dir = Path(sessions_dir)
    if not sessions_dir.is_dir():
        return []

    today = today or date.today()
    now = now if now is not None else time.time()
    roles = {part.strip() for part in agent.split(",")} if agent else None
    stats = stats if stats is not None else DiscoveryStats()

    in_window: list[ThreadMeta] = []
    rooted_sessions: set[str] = set()
    for day_dir in _day_dirs(sessions_dir, since_days, today):
        for path in day_dir.glob("*.jsonl"):
            stats.scanned += 1
            meta = read_thread_meta(path)
            if meta is None:
                stats.skipped_unreadable += 1
                continue
            meta.is_active = (now - meta.mtime) < ACTIVE_WINDOW_SECONDS
            if meta.agent_path == ROOT_AGENT_PATH:
                # Membership is decided before the active check on purpose. A
                # session whose root is still being written is still a session
                # in this window, and dropping it would discard every finished
                # subagent beneath it — 242 of them in one real case.
                rooted_sessions.add(meta.session_id)
            if meta.is_active and not include_active:
                if meta.agent_path == ROOT_AGENT_PATH:
                    # Keep a live root: without it the session has no tree and
                    # its finished children would be unreachable. Its own
                    # numbers are flagged rather than trusted.
                    stats.active_roots_included += 1
                else:
                    stats.skipped_active += 1
                    continue
            in_window.append(meta)

    dropped_sessions = set()
    found: list[ThreadMeta] = []
    for meta in in_window:
        if meta.session_id not in rooted_sessions:
            stats.dropped_unrooted_threads += 1
            dropped_sessions.add(meta.session_id)
            continue
        if cwd is not None and meta.cwd != cwd:
            continue
        if roles is not None and meta.agent_role not in roles:
            continue
        found.append(meta)
    stats.dropped_unrooted_sessions = len(dropped_sessions)

    found.sort(key=lambda m: m.mtime, reverse=True)
    return found[:limit] if limit is not None else found


ITEM_COMMAND = "CommandExecution"
ITEM_FILE_CHANGE = "FileChange"
ITEM_MESSAGE = "AgentMessage"
ITEM_COMPACTION = "ContextCompaction"


@dataclass
class ThreadScan:
    """Everything one pass over a rollout can tell you about the thread."""

    commands: int = 0
    failed_commands: int = 0
    files_changed: int = 0
    messages: int = 0
    compactions: int = 0
    duration_seconds: float = 0.0
    model: str | None = None
    total_tokens: int = 0
    cached_input_tokens: int = 0
    input_tokens: int = 0
    malformed_lines: int = 0
    items: list[dict] = field(default_factory=list)


def _parse_timestamp(value) -> datetime | None:
    """A host-written timestamp as an instant in UTC, or None when it names
    no instant: not ISO 8601, no UTC offset (a naive time cannot be
    compared with or subtracted from the others), or outside the years a
    `datetime` holds once moved to UTC."""
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.tzinfo is None or parsed.utcoffset() is None:
            return None
        return parsed.astimezone(timezone.utc)
    except (ValueError, OverflowError):
        return None


USAGE_COUNTERS = (
    "input_tokens",
    "cached_input_tokens",
    "cache_write_input_tokens",
    "output_tokens",
    "reasoning_output_tokens",
    "total_tokens",
)
# The one counter a record may leave out, or record as something that is not
# a count, and still be read: it is passed on as recorded, and the usage map
# (`usage_maps._usage_from_counts`) leaves an absent or unusable count out,
# which reads as missing, never as 0. Every record of the three 2026-12-20
# review runs carried it (918 of 918).
OPTIONAL_USAGE_COUNTERS = frozenset({"reasoning_output_tokens"})


@dataclass
class ResponseUsage:
    """One model response's usage, from a `token_usage_record` entry.

    `counters` holds the six `USAGE_COUNTERS` of the record's `usage`
    block, or five when it carries no `reasoning_output_tokens`
    (`OPTIONAL_USAGE_COUNTERS`). The five required counters are
    non-negative integers; `reasoning_output_tokens` is the value as
    recorded, whatever it is. Measured on every record at CLI 0.174 and
    later (51,400 records): `input_tokens` includes `cached_input_tokens`,
    `output_tokens` includes `reasoning_output_tokens` (at most it on 918
    of 918 records of three review runs on 2026-12-20), `total_tokens` is
    input plus output, and `cache_write_input_tokens` is always 0. The sum
    of a thread's `usage` blocks equals its last `thread_token_usage` in
    every rollout checked, a compacted one included; a compaction request
    is a response with its own record.
    """

    response_id: str
    model: str | None
    turn_id: str | None
    timestamp: datetime | None
    counters: dict[str, int]


def is_usage_record(entry) -> bool:
    """Whether the entry is a `token_usage_record`, readable or not.

    `response_usage()` returns None both for another entry and for a
    record it cannot read; this tells the two apart, so a caller can count
    a damaged record as damaged rather than as absent.
    """
    return isinstance(entry, dict) and entry.get("type") == "token_usage_record"


# The `response_item` payload types a model emits in a response, besides an
# assistant `message`: its reasoning, and every tool call (`function_call`,
# `custom_tool_call` and the other `*_call` types). A `*_call_output` is the
# host's answer to a call, and a user or developer `message` is input.
_MODEL_OUTPUT_PAYLOAD_TYPES = frozenset({"reasoning"})
_CALL_SUFFIX = "_call"


def _response_item_type(entry) -> tuple[str, dict] | None:
    """A `response_item` entry's payload type and payload, or None."""
    if not isinstance(entry, dict) or entry.get("type") != "response_item":
        return None
    payload = entry.get("payload")
    if not isinstance(payload, dict) or not isinstance(payload.get("type"), str):
        return None
    return payload["type"], payload


def is_tool_call(entry) -> bool:
    """Whether the entry is a tool call the model emitted: a `response_item`
    whose payload type ends in `_call` (`custom_tool_call` for `exec`,
    `function_call` for `spawn_agent` and the other collaboration tools).

    A call is the only record of which response asked for a command: a
    `CommandExecution` item shares no id with its call or with any
    `token_usage_record` (on the 2026-12-20 root rollouts, 3,001
    commands: their item `id` matched no call's `id` or `call_id`, no
    call field matched a record's `response_id`, and the one id they
    share is the `turn_id`, which spans every response of a turn). A
    response writes its calls before its record, so a call after a
    record belongs to a later response.
    """
    found = _response_item_type(entry)
    return found is not None and found[0].endswith(_CALL_SUFFIX)


def is_model_output(entry) -> bool:
    """Whether the entry is something the model emitted in a response.

    Reads `response_item` entries: a `message` whose `role` is
    `assistant`, a `reasoning` item, or a tool call (`is_tool_call()`). A
    response writes these and then its `token_usage_record` (CLI 0.153.2
    and later; an older CLI writes no record), so a stretch of entries
    holding model output and no record is a stretch whose usage the
    rollout does not hold.
    """
    found = _response_item_type(entry)
    if found is None:
        return False
    kind, payload = found
    if kind == "message":
        return payload.get("role") == "assistant"
    return kind in _MODEL_OUTPUT_PAYLOAD_TYPES or is_tool_call(entry)


# The `event_msg` types that end a turn's responses: its own end, or the
# next turn starting before the current one wrote an end entry.
_TURN_BOUNDARIES = frozenset({"task_started", "task_complete", "turn_aborted"})


def uncovered_output(entries: list) -> tuple[list[int], list[int]]:
    """The positions of model output (`is_model_output()`) that no usage
    record (`is_usage_record()`, readable or not) follows before its turn
    ends, as `(ended, trailing)`.

    A response writes its output and then its `token_usage_record`, so
    output with no record after it before the turn ends is a response
    whose tokens the host never recorded. A turn ends at a
    `task_complete` or `turn_aborted`, or at the next `task_started` when
    it wrote no end entry. `ended` holds such output in a turn that ended;
    `trailing` the output after the last record in a last turn that has no
    end entry, at the end of the entries: a response still being written,
    or one cut off. Output after a turn's end entry, with no turn started
    since, is `ended`. Positions index `entries`, a `None` included, so a
    caller can judge them against a slice of the same list.

    Measured over every rollout on 2026-12-21: a clean closed turn never
    holds such output (0 of 6,487 closed turns of healthy rollouts); the
    14 closed turns that do all ended with an error after a response
    wrote its reasoning (CLI 0.153.4 to 0.173.0).
    """
    ended: list[int] = []
    pending: list[int] = []
    last_boundary = None
    for index, entry in enumerate(entries):
        if is_usage_record(entry):
            pending = []
        elif is_model_output(entry):
            pending.append(index)
        else:
            payload = _event(entry)
            kind = payload.get("type") if payload is not None else None
            if isinstance(kind, str) and kind in _TURN_BOUNDARIES:
                ended.extend(pending)
                pending = []
                last_boundary = kind
    if last_boundary not in (None, "task_started"):
        # Written after the turn's end entry: that turn has ended.
        return ended + pending, []
    return ended, pending


def response_usage(entry: dict) -> ResponseUsage | None:
    """The usage of one response, or None.

    Reads a top-level `token_usage_record` entry: its `timestamp`, and from
    its payload `response_id`, `model`, `turn_id` and the `usage` block
    (not `turn_token_usage` or `thread_token_usage`, which are running
    sums). Returns None for any other entry, and for a record whose
    `response_id` is not a non-empty string or whose `usage` lacks one of
    the counters `OPTIONAL_USAGE_COUNTERS` does not name, or holds one of
    them that is not a non-negative integer, so a caller never sums a
    counter it could not read. The optional reasoning count is passed on
    as recorded, unusable values included, for the usage map to judge; it
    never rejects the record. `model` is set on every
    record from CLI 0.174.0 and on none before it; `turn_id` and `model`
    are None when absent.
    """
    if not is_usage_record(entry):
        return None
    payload = entry.get("payload")
    if not isinstance(payload, dict):
        return None
    response_id = _text_or_none(payload.get("response_id"))
    usage = payload.get("usage")
    if response_id is None or not isinstance(usage, dict):
        return None
    counters = {}
    for name in USAGE_COUNTERS:
        if name in OPTIONAL_USAGE_COUNTERS:
            # As recorded, usable or not: the usage map decides.
            if name in usage:
                counters[name] = usage[name]
            continue
        value = _count_or_none(usage.get(name))
        if value is None:
            return None
        counters[name] = value
    return ResponseUsage(
        response_id=response_id,
        model=_text_or_none(payload.get("model")),
        turn_id=_text_or_none(payload.get("turn_id")),
        timestamp=_parse_timestamp(entry.get("timestamp")),
        counters=counters,
    )


def scan_thread(path: Path, keep_items: bool = False) -> ThreadScan:
    """Walk a rollout once, collecting counts, timing, model, and token totals.

    Token totals are the sum of the per-response `token_usage_record`
    counters (`response_usage()`), each response counted once by its
    `response_id` (a repeat replaces the earlier record; none occurs on
    disk). A record `response_usage()` rejects is counted in
    `malformed_lines`, as a line that does not decode is, and either may
    leave the sum short by a response, so when any line was not read the
    scan takes the last `event_msg/token_count` `total_token_usage`,
    which is cumulative, when its `total_tokens` is larger than the sum's.
    A rollout with no valid record (CLIs before 0.153.2, or a thread that
    never got a response) takes that cumulative count too. It undercounts
    after a compaction: the `token_count` written after one keeps the
    pre-compaction total and leaves out the compaction request (lower than
    the records' sum in 70 of 853 threads at CLI 0.174 and later), which is
    why the sum is preferred whenever every line was read. A rollout with
    records for only some of its responses, all of them readable, totals
    those records alone: possible for a thread started under a CLI before
    0.153.2 and continued in place under a newer one, though no such
    rollout is on disk today.

    Only finished rollouts give trustworthy results; a live file grows while
    being read. discover_threads() filters those out before you get here.
    """
    scan = ThreadScan()
    first_ts: datetime | None = None
    last_ts: datetime | None = None
    last_usage: dict = {}
    responses: dict[str, dict[str, int]] = {}

    with path.open("rb") as handle:
        for line in handle:
            line = line.strip()
            if not line:
                continue
            entry = _decode(line)
            if not isinstance(entry, dict):
                scan.malformed_lines += 1
                continue

            stamp = _parse_timestamp(entry.get("timestamp"))
            if stamp is not None:
                first_ts = first_ts or stamp
                last_ts = stamp

            if is_usage_record(entry):
                usage = response_usage(entry)
                if usage is None:
                    # A record that cannot be read is a damaged line.
                    scan.malformed_lines += 1
                else:
                    responses[usage.response_id] = usage.counters
                continue

            payload = entry.get("payload")
            if not isinstance(payload, dict):
                continue

            if entry.get("type") == "turn_context":
                scan.model = payload.get("model") or scan.model
                continue

            payload_type = payload.get("type")

            if payload_type == "token_count":
                info = payload.get("info")
                if isinstance(info, dict):
                    usage = info.get("total_token_usage")
                    if isinstance(usage, dict):
                        # Cumulative for the thread — last one wins, never sum.
                        last_usage = usage
                continue

            if payload_type != "item_completed":
                continue

            item = payload.get("item")
            if not isinstance(item, dict):
                continue

            item_type = item.get("type")
            if item_type == ITEM_COMMAND:
                scan.commands += 1
                if item.get("exit_code") not in (0, None):
                    scan.failed_commands += 1
            elif item_type == ITEM_FILE_CHANGE:
                # `changes` is a dict keyed by absolute file path. Verified
                # against real rollouts: dict in 405/405 sampled items, never
                # a list. Counting the item instead of its entries undercounts
                # multi-file edits by roughly 13%.
                changes = item.get("changes")
                scan.files_changed += len(changes) if isinstance(changes, (dict, list)) else 1
            elif item_type == ITEM_MESSAGE:
                scan.messages += 1
            elif item_type == ITEM_COMPACTION:
                scan.compactions += 1

            if keep_items:
                scan.items.append(item)

    if first_ts and last_ts:
        scan.duration_seconds = (last_ts - first_ts).total_seconds()

    totals = {
        name: sum(counters[name] for counters in responses.values())
        for name in ("total_tokens", "cached_input_tokens", "input_tokens")
    }
    # The sum is exact only when every line was read: a damaged line may
    # have been a record, and the cumulative count may hold its response.
    cumulative = _count_or_none(last_usage.get("total_tokens"))
    if (not responses or scan.malformed_lines) and cumulative is not None and cumulative > totals["total_tokens"]:
        totals = last_usage
    scan.total_tokens = totals.get("total_tokens", 0)
    scan.cached_input_tokens = totals.get("cached_input_tokens", 0)
    scan.input_tokens = totals.get("input_tokens", 0)
    return scan


def iter_own_entries(path: Path) -> Iterator[dict | None]:
    """The thread's own entries, in file order, as parsed dicts.

    Skips line 1 (the thread's `session_meta`, read by `read_thread_meta()`)
    and every entry whose position is below `ThreadMeta.own_start_ordinal`,
    which drops a forked child's copy of its parent's history (the
    parent's `session_meta`, turns and `turn_aborted`, which holds no usage
    records). An entry's position is its `ordinal` when that is a
    non-negative integer, otherwise its 0-based line index; the two agree
    on every rollout checked. The start is 0 when line 1 cannot be read or
    the thread is not forked and carries none. A forked thread whose start
    is unknown (`own_start_ordinal` None) raises ValueError when iterated:
    reading it whole would hand the parent's history over as the child's.

    Yields None for an own line that does not parse as a JSON object, so a
    caller can tell a parse gap from the end of the file; a None as the
    last item is a half-written last line, normal while the thread is
    still being written. Blank lines are skipped. The file is read lazily
    and stays open until the iterator is exhausted or closed.
    """
    meta = read_thread_meta(path)
    start = meta.own_start_ordinal if meta is not None else 0
    if start is None:
        raise ValueError(f"{path.name}: a fork whose own entries cannot be located")
    with path.open("rb") as handle:
        for index, line in enumerate(handle):
            if index == 0:
                continue
            text = line.strip()
            if not text:
                continue
            entry = _decode(text)
            if not isinstance(entry, dict):
                if index >= start:
                    yield None
                continue
            ordinal = _count_or_none(entry.get("ordinal"))
            if (ordinal if ordinal is not None else index) < start:
                continue
            yield entry


TURN_OPEN = "turn_open"
TURN_COMPLETE = "task_complete"
TURN_ABORTED_PREFIX = "turn_aborted_"
# The token a reader writes for a recorded value it cannot read: an error
# that is present but not in a known shape, an abort with no reason.
UNRECOGNIZED = "unrecognized"


@dataclass
class Turn:
    """One turn of a thread, from its `task_started` and its end entry.

    `ending` is `task_complete`, `turn_aborted_<reason>` or `turn_open`.
    `turn_open` means the entries hold no end entry for the turn, which
    covers two cases: a turn still running, and a turn whose end entry was
    never written (2 files at CLI 0.174 and later stop mid-turn). A caller
    tells them apart from outside the turn list: a `turn_open` turn
    followed by a later turn was never ended, since the thread moved on;
    one that is the last turn is still running only if the thread is still
    being written (the rollout's modification time keeps moving; it tracks
    the last entry within 10 ms in 863 of 866 files); once the file has
    stopped changing, an open last turn was never ended. `error` is the
    failure token of a completed turn, None when the turn recorded no
    error.
    """

    turn_id: str
    started_at: datetime | None
    human: bool
    ending: str
    error: str | None


def _event(entry) -> dict | None:
    """The payload of an `event_msg` entry, or None."""
    if not isinstance(entry, dict) or entry.get("type") != "event_msg":
        return None
    payload = entry.get("payload")
    return payload if isinstance(payload, dict) else None


def _error_token(error) -> str | None:
    """The `codex_error_info` token of a `task_complete.error`.

    The string form (`server_overloaded`, `cyber_policy`, `other` and
    others) is returned as is; the dict form
    (`{"http_connection_failed": {"http_status_code": 401}}`) by its single
    key. An error present in any other shape is UNRECOGNIZED, never None,
    so a failed turn is not read as a clean one.
    """
    if error is None:
        return None
    info = error.get("codex_error_info") if isinstance(error, dict) else None
    if isinstance(info, str) and info:
        return info
    if isinstance(info, dict) and len(info) == 1:
        (key,) = info
        if isinstance(key, str) and key:
            return key
    return UNRECOGNIZED


def own_turns(entries) -> list[Turn]:
    """The turns the entries start, in the order they started.

    Reads `event_msg` entries of type `task_started`, `task_complete` and
    `turn_aborted`, matched by `payload.turn_id`; an entry without a turn
    id, a repeated `task_started` and an end entry for a turn these
    entries did not start are ignored, and a turn's first end entry is its
    ending. Pass `iter_own_entries()`'s output: a forked child's copied
    history holds its parent's turns, often ending in a `turn_aborted`
    with the parent's turn id.

    - `started_at` is the `task_started` entry's timestamp (millisecond
      precision; the payload's own `started_at` is whole epoch seconds).
    - `human` is True when the payload's `turn_attribution` is a dict whose
      `initiating_agent_path` and `parent_turn_id` are both null. An
      agent-started turn has `initiating_agent_path` `/root` and a
      `parent_turn_id`. `turn_trigger` `user` does not mean a human (517
      `user`-triggered turns at CLI 0.174 and later were started by
      `/root`), so it is not read. A turn with no `turn_attribution` (CLIs
      before 0.162.0) is not human, since nothing says who started it.
    - `ending` for an abort is `turn_aborted_` plus its `reason`;
      `interrupted` is the only reason on disk (162 of 162 at 0.174 and
      later), and a missing one reads `turn_aborted_unrecognized`.
    - `error` is `_error_token(task_complete.error)`; a completion's error
      is the only failure record a rollout holds (no error event exists).
    """
    turns: dict[str, Turn] = {}
    for entry in entries:
        payload = _event(entry)
        if payload is None:
            continue
        kind = payload.get("type")
        turn_id = _text_or_none(payload.get("turn_id"))
        if turn_id is None:
            continue
        if kind == "task_started":
            if turn_id in turns:
                continue
            attribution = payload.get("turn_attribution")
            human = (
                isinstance(attribution, dict)
                and attribution.get("initiating_agent_path") is None
                and attribution.get("parent_turn_id") is None
            )
            turns[turn_id] = Turn(
                turn_id=turn_id,
                started_at=_parse_timestamp(entry.get("timestamp")),
                human=human,
                ending=TURN_OPEN,
                error=None,
            )
        elif kind in ("task_complete", "turn_aborted"):
            turn = turns.get(turn_id)
            if turn is None or turn.ending != TURN_OPEN:
                continue
            if kind == "task_complete":
                turn.ending = TURN_COMPLETE
                turn.error = _error_token(payload.get("error"))
            else:
                reason = _text_or_none(payload.get("reason")) or UNRECOGNIZED
                turn.ending = TURN_ABORTED_PREFIX + reason
    return list(turns.values())


def _is_turn_context(entry) -> bool:
    return isinstance(entry, dict) and entry.get("type") == "turn_context"


def multi_agent_version(entries) -> str | None:
    """The multi-agent version these entries ran under, from their
    `turn_context` entries.

    Returns the one `multi_agent_version` (`v2` or `disabled`) the
    entries' `turn_context` entries carry as a non-empty string, or None
    when none carries one or they carry more than one: a mix is no one
    version. `turn_context` is the one place to ask: a root's line 1 does
    not carry the value (0 of 10 roots on 2026-12-20), while every
    `turn_context` does (212 of 212 that day, `v2` on all 10 roots), and
    on all 134 subagents the line-1 value equals the `turn_context` one.
    Every thread on disk holds at most one value (3,408 one, 336 none,
    on 2026-12-21). A run measurement passes `contexts_in_force()`, so it
    reads the version the run's turns ran under, not an earlier turn's.
    """
    values = set()
    for entry in entries:
        if not _is_turn_context(entry):
            continue
        payload = entry.get("payload")
        value = _text_or_none(payload.get("multi_agent_version")) if isinstance(payload, dict) else None
        if value is not None:
            values.add(value)
    return values.pop() if len(values) == 1 else None


def contexts_in_force(entries: list, start: int, end: int) -> list[dict]:
    """The `turn_context` entries in force during `entries[start:end]`: the
    ones inside it and, when its first turn records none of its own, the
    last one before `start`, which was in force when the slice opened.

    A turn writes its `turn_context` after its `task_started` (4,221 of
    the 2026-12-21 rollouts' turn contexts follow it directly, 5,423
    follow the `world_state` the turn writes first). Some turns write
    none: 437 of 7,936 turns in the own entries of the 2026-12-21
    rollouts, all in root threads, from CLI 0.145.0 to 0.177.4; in 54
    root threads such a turn follows one that wrote a context (81
    turns). A turn that records its own context never falls back to an
    earlier one. The slice's first turn runs from `start` to the next
    `task_started` after it.
    """
    inside = [entry for entry in entries[start:end] if _is_turn_context(entry)]
    first_turn_end = next(
        (
            index
            for index in range(start + 1, end)
            if (_event(entries[index]) or {}).get("type") == "task_started"
        ),
        end,
    )
    if any(_is_turn_context(entry) for entry in entries[start:first_turn_end]):
        return inside
    before = next((entry for entry in reversed(entries[:start]) if _is_turn_context(entry)), None)
    return ([before] if before is not None else []) + inside


def turn_efforts(entries) -> list[str | None]:
    """The reasoning effort of each turn that holds a usage record within
    these entries, one value per such turn's `turn_context`, in order: the
    payload's `effort` as a non-empty string, None when it records none.

    Effort and usage describe the same responses, so a turn with no usage
    record (one aborted before any response, or cut off at the slice's
    end) adds no effort: it ran no response at it. A turn runs from its
    `task_started` to the next one (entries before the first are one
    turn) and writes its `turn_context` after its `task_started` (53 of
    53 turns of three review runs on 2026-12-20, orchestrators and
    children, one context per turn), so entries cut at a turn's start
    hold its context. Each response of a turn runs at that turn's effort;
    a child's spawn also names the effort it asked for, which is not
    read, because the turns are what ran. Pass `iter_own_entries()`'s
    output (a None for an unparseable line is skipped), so a fork's
    copied parent history is not read.
    """
    efforts: list[str | None] = []
    turn: list[str | None] = []
    responded = False
    for entry in entries:
        if (_event(entry) or {}).get("type") == "task_started":
            if responded:
                efforts.extend(turn)
            turn, responded = [], False
        elif is_usage_record(entry):
            responded = True
        elif isinstance(entry, dict) and entry.get("type") == "turn_context":
            payload = entry.get("payload")
            turn.append(_text_or_none(payload.get("effort")) if isinstance(payload, dict) else None)
    if responded:
        efforts.extend(turn)
    return efforts


ITEM_MCP = "McpToolCall"
ITEM_EXTENSION = "Extension"
ITEM_SUBAGENT_ACTIVITY = "SubAgentActivity"
EXTENSION_WEB_SEARCH = "web.search"


def _completed_items(entries) -> Iterator[tuple[dict, dict]]:
    """Each `event_msg/item_completed` entry with its `item` dict."""
    for entry in entries:
        payload = _event(entry)
        if payload is None or payload.get("type") != "item_completed":
            continue
        item = payload.get("item")
        if isinstance(item, dict):
            yield entry, item


@dataclass
class ChildSpawn:
    """A subagent the thread started, from its `SubAgentActivity` `started` item."""

    thread_id: str
    agent_path: str
    model: str | None
    started_at: datetime | None


def child_spawns(entries) -> list[ChildSpawn]:
    """The subagents these entries started, in order.

    Reads `item_completed` items of type `SubAgentActivity` and kind
    `started` (one per child, in the parent's rollout): `agent_thread_id`
    as `thread_id`, `agent_path`, and `model`, which is set on `started`
    items only. `started_at` is the entry's timestamp. An item without a
    thread id or an agent path is skipped (none on 2026-12-20: 96 of 96
    carry both). A refused spawn writes no such item; `spawn_requests()`
    sees it.
    """
    spawns = []
    for entry, item in _completed_items(entries):
        if item.get("type") != ITEM_SUBAGENT_ACTIVITY or item.get("kind") != "started":
            continue
        thread_id = _text_or_none(item.get("agent_thread_id"))
        agent_path = _text_or_none(item.get("agent_path"))
        if thread_id is None or agent_path is None:
            continue
        spawns.append(
            ChildSpawn(
                thread_id=thread_id,
                agent_path=agent_path,
                model=_text_or_none(item.get("model")),
                started_at=_parse_timestamp(entry.get("timestamp")),
            )
        )
    return spawns


def spawn_requests(entries) -> list[str]:
    """The `task_name` of each `spawn_agent` call these entries issued, in order.

    Reads `response_item` entries of type `function_call` named
    `spawn_agent` and parses their `arguments` JSON string. A refused spawn
    is included: its call is recorded like an accepted one, and only the
    `function_call_output` text differs (see the module docstring). A call
    whose arguments do not parse to an object with a non-empty string
    `task_name` is skipped (none on 2026-12-20).
    """
    names = []
    for entry in entries:
        if not isinstance(entry, dict) or entry.get("type") != "response_item":
            continue
        payload = entry.get("payload")
        if not isinstance(payload, dict):
            continue
        if payload.get("type") != "function_call" or payload.get("name") != "spawn_agent":
            continue
        arguments = payload.get("arguments")
        parsed = _decode(arguments) if isinstance(arguments, str) else None
        name = _text_or_none(parsed.get("task_name")) if isinstance(parsed, dict) else None
        if name is not None:
            names.append(name)
    return names


# Shells, by file name, whose `-c` option takes a script.
_SHELLS = frozenset({"bash", "sh", "zsh"})


def _script(command) -> str:
    """The shell script a `CommandExecution.command` ran.

    For a shell (`bash`, `sh`, `zsh`, by file name) given a script, the
    script: the word after the first single-dash option word that carries
    `c` (`-c`, `-lc`, `-ic`) among the option words that follow the
    shell. Every local rollout on 2026-12-21 records one of
    two shapes: `[shell, "-lc", script]` (342,621 commands) and
    `[shell, "-c", script]` (151). Any other argv is shell-quoted and
    joined, a bare string is taken as is (older fixtures), and anything
    else is "".
    """
    if isinstance(command, str):
        return command
    if not isinstance(command, list) or not all(isinstance(part, str) for part in command):
        return ""
    if command and os.path.basename(command[0]) in _SHELLS:
        for position in range(1, len(command) - 1):
            option = command[position]
            if not option.startswith("-"):
                break
            if not option.startswith("--") and "c" in option[1:]:
                return command[position + 1]
    return shlex.join(command)


# The host's limit on a CommandExecution's recorded `aggregated_output`, in
# UTF-8 bytes. An output this long has been cut; see `commands()`.
OUTPUT_CAP_BYTES = 65_536


def _int_or_none(value) -> int | None:
    """An integer as itself; a bool or anything else as None."""
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _command_cwd(value) -> str | None:
    """A `CommandExecution.cwd` as an absolute directory, or None.

    The CLI records the directory as a `file://` URI (16,901 of 16,901
    commands on 2026-12-20, CLI 0.179.0), whose path is percent-encoded;
    a bare absolute path (older fixtures) is taken as is. A URI naming
    another host, another scheme, a relative path or anything else is
    None, since it names no directory on this machine, and so is a URI
    `urlsplit` refuses (an unbalanced `[` in its host).
    """
    if not isinstance(value, str) or not value:
        return None
    if value.startswith("/"):
        return value
    try:
        parts = urlsplit(value)
    except ValueError:
        return None
    if parts.scheme != "file" or parts.netloc not in ("", "localhost") or not parts.path.startswith("/"):
        return None
    return unquote(parts.path)


def commands(entries) -> Iterator[dict]:
    """One dict per `CommandExecution` item these entries hold, in order.

    Each is `{"script", "cwd", "exit_code", "output", "timestamp"}`:

    - `script` (str): see `_script()`.
    - `cwd` (str | None): the directory the command ran in, as an
      absolute path decoded from the `file://` URI the item records
      (`_command_cwd`); None when absent or not a directory on this
      machine.
    - `exit_code` (int | None): the item's `exit_code`; None when absent or
      not an integer. `status` `failed` equals a non-zero exit code on
      every item checked (4,269 of 4,269 at CLI 0.174 and later), so the
      status is not read.
    - `output` (str | None): everything the command printed, or None.
      It is the item's `aggregated_output` when that is a string whose
      UTF-8 length is below `OUTPUT_CAP_BYTES`, `""` included (the item
      recording that nothing was printed). None when the item has no
      string output, and None for an output at or above the cap. From CLI
      0.174 `aggregated_output` is the only output field (`stdout`,
      `stderr` and `formatted_output` are absent on 108,413 of 108,413
      items), and it holds both streams: a plain `cat` that failed carries
      `cat: `'s stderr diagnostic in 19 of 19 cases (2026-12-18 to
      2026-12-20). Every such item records `source` `unified_exec_startup`,
      Codex's unified exec, which combines a process's stdout and stderr
      into one output stream.
    - `timestamp` (datetime | None): the entry's timestamp, the moment the
      command completed.

    Why an output at the cap is None: the host cuts a longer output to
    `OUTPUT_CAP_BYTES` by keeping its first and last halves and dropping
    the middle, with no marker. Measured on the rollouts: 2,024 outputs in
    the two months to 2026-12-20 sit at exactly 65,536 bytes (80 on
    2026-12-20 alone, none longer), and of 120 such outputs whose lines
    carry line numbers, the numbers skip forward exactly once, at the
    midpoint, in 102. A cut output is not everything printed, and the
    rollout keeps no full copy. An output that happens to be exactly
    65,536 bytes and complete is also returned as None, so a caller's
    count of commands with output is a lower bound.

    The length is measured with `surrogatepass`, so an output holding a
    lone surrogate (a `\\ud800` escape in a damaged file) is measured
    instead of raising and ending the caller's iteration.
    """
    for entry, item in _completed_items(entries):
        if item.get("type") != ITEM_COMMAND:
            continue
        output = item.get("aggregated_output")
        if not isinstance(output, str) or len(output.encode("utf-8", "surrogatepass")) >= OUTPUT_CAP_BYTES:
            output = None
        yield {
            "script": _script(item.get("command")),
            "cwd": _command_cwd(item.get("cwd")),
            "exit_code": _int_or_none(item.get("exit_code")),
            "output": output,
            "timestamp": _parse_timestamp(entry.get("timestamp")),
        }


def other_tool_items(entries) -> Iterator[dict]:
    """One dict per non-shell tool item these entries hold, in order.

    Each is `{"name", "failed", "timestamp"}`, `timestamp` being the
    entry's. Reads `item_completed` items:

    - `FileChange` is `apply_patch`, failed when its `status` is `failed`
      (`completed` on 5,005 of 5,005 at CLI 0.174 and later).
    - `McpToolCall` is `mcp__<server>__<tool>`, Claude Code's spelling of
      an MCP tool, from the item's `server` and `tool` (both non-empty
      strings on 6,939 of 6,939 items to 2026-12-21), or `mcp` when either
      is missing. It is failed when its `status` is `failed` or its
      `result.isError` is true (both, on 2 of 444 calls at CLI 0.174 and
      later). The name is an identity for telling one tool from another,
      not a value to report: it carries the server's name.
    - `Extension` of kind `web.search` is `web_search`, failed when its
      `status` is `failed`; these items carried no `status` on 2026-12-20,
      so a failed search cannot be seen. Other `Extension` kinds
      (`clock.sleep`) are not tool calls and are skipped.
    """
    for entry, item in _completed_items(entries):
        item_type = item.get("type")
        failed = item.get("status") == "failed"
        if item_type == ITEM_FILE_CHANGE:
            name = "apply_patch"
        elif item_type == ITEM_MCP:
            server, tool = _text_or_none(item.get("server")), _text_or_none(item.get("tool"))
            name = f"mcp__{server}__{tool}" if server and tool else "mcp"
            result = item.get("result")
            failed = failed or (isinstance(result, dict) and result.get("isError") is True)
        elif item_type == ITEM_EXTENSION and item.get("kind") == EXTENSION_WEB_SEARCH:
            name = "web_search"
        else:
            continue
        yield {"name": name, "failed": failed, "timestamp": _parse_timestamp(entry.get("timestamp"))}


def parent_agent_path(agent_path: str) -> str | None:
    """The parent's agent_path, or None for a root thread.

    agent_path encodes tree position literally, so "/root/a/deep" hangs off
    "/root/a". This is the only correlation mechanism the tools implement:
    it needs nothing beyond line 1 of each rollout.
    """
    if "/" not in agent_path:
        return None
    head = agent_path.rsplit("/", 1)[0]
    return head or None


@dataclass
class ThreadTree:
    """Threads grouped into one tree per SESSION.

    Keyed by (session_id, agent_path), because agent_path is scoped to one
    session and is NOT globally unique — every root thread is "/root". Keying
    on the bare path merges every session in the window into one namespace.

    `roots` holds one entry per session, never one per root rollout. Older
    CLIs resumed a session by writing an additional root rollout under the
    same session_id (4920 root rollouts across 631 sessions in a corpus no
    longer on disk); the rollouts on disk at 2026-12-20 hold exactly one
    root per session (see ThreadMeta). A resume is a continuation, not a
    new session, so the session is represented once — by its original root
    where one is present, otherwise its earliest — and any remaining root
    rollouts are available from `resumes_of()`.
    """

    roots: list[ThreadMeta]
    children_by_parent: dict[tuple[str, str], list[ThreadMeta]] = field(default_factory=dict)
    resumes_by_session: dict[str, list[ThreadMeta]] = field(default_factory=dict)

    def children_of(self, meta: ThreadMeta) -> list[ThreadMeta]:
        """Direct children of one thread. Takes the ThreadMeta, not a path.

        A bare path cannot express which session it belongs to, so passing one
        would reintroduce the collision this keying exists to prevent.
        """
        return self.children_by_parent.get((meta.session_id, meta.agent_path), [])

    def resumes_of(self, meta: ThreadMeta) -> list[ThreadMeta]:
        """The session's additional root rollouts, oldest first, excluding `meta`.

        Deliberately NOT summed into the session's totals. A resume rollout
        replays the prior context, so its token count is largely re-sent rather
        than new work — one real session showed six resumes carrying 10-21M
        tokens each while executing zero commands, against the original's 104M
        tokens and 1157 commands. Adding them would inflate the session badly.
        """
        return self.resumes_by_session.get(meta.session_id, [])


def _session_representative(rollouts: list[ThreadMeta]) -> ThreadMeta:
    """The rollout that stands for the session: the original, else the earliest.

    The original is identifiable because Codex gives the first root rollout a
    thread id equal to the session id; resumes keep the session id but take a
    fresh thread id.
    """
    for meta in rollouts:
        if meta.thread_id == meta.session_id:
            return meta
    return min(rollouts, key=lambda m: m.mtime)


def build_tree(metas: list[ThreadMeta]) -> ThreadTree:
    """Group threads into one tree per session, collapsing resumes."""
    known = {(meta.session_id, meta.agent_path) for meta in metas}
    children_by_parent: dict[tuple[str, str], list[ThreadMeta]] = {}
    root_rollouts: dict[str, list[ThreadMeta]] = {}

    for meta in metas:
        parent = parent_agent_path(meta.agent_path)
        if parent is None:
            root_rollouts.setdefault(meta.session_id, []).append(meta)
        elif (meta.session_id, parent) in known:
            children_by_parent.setdefault((meta.session_id, parent), []).append(meta)
        # A thread whose parent is absent is dropped here rather than promoted to
        # a root: discover_threads only returns threads from sessions that are
        # rooted in the window, so this can only be a genuinely broken chain.

    roots: list[ThreadMeta] = []
    resumes_by_session: dict[str, list[ThreadMeta]] = {}
    for session_id, rollouts in root_rollouts.items():
        representative = _session_representative(rollouts)
        roots.append(representative)
        others = sorted((m for m in rollouts if m is not representative), key=lambda m: m.mtime)
        if others:
            resumes_by_session[session_id] = others

    roots.sort(key=lambda m: m.mtime, reverse=True)
    return ThreadTree(
        roots=roots,
        children_by_parent=children_by_parent,
        resumes_by_session=resumes_by_session,
    )

def find_thread(sessions_dir: Path, thread_id: str) -> ThreadMeta | None:
    """Locate one thread anywhere in the archive by id, ignoring any date window.

    The thread id is part of the rollout filename, so this is a filesystem glob
    rather than a scan of file contents — a targeted lookup costs no more than
    listing directories, however far back the session is.
    """
    sessions_dir = Path(sessions_dir)
    if not sessions_dir.is_dir():
        return None
    found = _thread_in(sessions_dir.glob(f"*/*/*/rollout-*{thread_id}*.jsonl"), thread_id)
    if found is not None:
        return found

    # The filename convention is a fast path, not a contract. Fall back to
    # reading line 1 of every rollout so a naming change upstream degrades
    # performance rather than breaking lookup outright.
    return _thread_in(sessions_dir.glob("*/*/*/*.jsonl"), thread_id)


def find_child_thread(sessions_dir: Path, thread_id: str, started_at: datetime | None) -> ThreadMeta | None:
    """Locate a child's rollout from the instant its parent saw it start.

    A child's rollout is written in the day directory of the moment it was
    created, which is within a moment of the `started` item its parent
    records (`child_spawns()`), so only that day's directory and the days
    either side of it are looked in, by Codex's local date (see
    `_day_dirs()`): either side covers a child created just before
    midnight and started just after, in whichever direction. With no
    start instant every day directory is looked in, by file name only.

    Unlike `find_thread()` there is no fallback to reading line 1 of every
    rollout: a run's children are looked up one by one, and that scan
    costs seconds per missing child on a large archive. A child whose
    rollout is not where its start says is not found.
    """
    sessions_dir = Path(sessions_dir)
    if not sessions_dir.is_dir():
        return None
    name = f"rollout-*{thread_id}*.jsonl"
    try:
        day = started_at.astimezone().date() if started_at is not None else None
    except OverflowError:
        # An instant the local calendar cannot hold names no day directory.
        day = None
    if day is None:
        return _thread_in(sessions_dir.glob(f"*/*/*/{name}"), thread_id)
    for offset in (0, -1, 1):
        try:
            candidate = day + timedelta(days=offset)
        except OverflowError:
            continue
        directory = sessions_dir / f"{candidate.year:04d}" / f"{candidate.month:02d}" / f"{candidate.day:02d}"
        found = _thread_in(directory.glob(name), thread_id)
        if found is not None:
            return found
    return None


def _thread_in(paths, thread_id: str) -> ThreadMeta | None:
    """The first of these rollouts, in path order, whose line 1 is thread `thread_id`."""
    for path in sorted(paths):
        meta = read_thread_meta(path)
        if meta is not None and meta.thread_id == thread_id:
            return meta
    return None


def discover_session(
    sessions_dir: Path,
    thread_id: str,
    include_active: bool = False,
    now: float | None = None,
    stats: DiscoveryStats | None = None,
) -> list[ThreadMeta]:
    """Every thread of the session containing `thread_id`, newest first.

    No date window applies. Naming a thread already says which session you
    want, so bounding the answer by a window could only hide part of it. The
    id may be the session's own id, its root thread, or any subagent within it.

    Scanning is bounded by the session's own lifetime: the original root shares
    the session id and so is findable by the same glob, and no subagent is ever
    dated earlier than it, so only the days from the root onward are read.
    """
    sessions_dir = Path(sessions_dir)
    target = find_thread(sessions_dir, thread_id)
    if target is None:
        return []

    session_id = target.session_id
    origin = find_thread(sessions_dir, session_id) or target
    now = now if now is not None else time.time()
    stats = stats if stats is not None else DiscoveryStats()

    # Day directories are named by date, so a lexical compare orders them.
    first_day = "/".join(origin.path.parts[-4:-1])

    found: list[ThreadMeta] = []
    for day_dir in sorted(sessions_dir.glob("*/*/*")):
        if "/".join(day_dir.parts[-3:]) < first_day:
            continue
        for path in day_dir.glob("*.jsonl"):
            stats.scanned += 1
            meta = read_thread_meta(path)
            if meta is None:
                stats.skipped_unreadable += 1
                continue
            if meta.session_id != session_id:
                continue
            meta.is_active = (now - meta.mtime) < ACTIVE_WINDOW_SECONDS
            if meta.is_active and not include_active:
                if meta.agent_path == ROOT_AGENT_PATH:
                    stats.active_roots_included += 1
                else:
                    stats.skipped_active += 1
                    continue
            found.append(meta)

    found.sort(key=lambda m: m.mtime, reverse=True)
    return found
