#!/usr/bin/env python3
"""Privacy-preserving enrichment for review pipeline transcripts: the
Claude Code session source.

Everything here knows Claude Code's transcript format: turning entries
into call records (pairing results, result states, failure categories,
structured success shapes), the streamed-response de-duplication by
`message.id`, the human-prompt and run-window bounding of a JSONL file,
dispatch correlation, `_termination`, `ClaudeRunSource` and
`enrich_run_transcript()`, its entry point. The payload itself is built
by `run_payload.assemble_run_payload()`, and the host-neutral analysis
lives in the base modules `run_payload.py`, `shell_reads.py` and
`usage_maps.py` (which `run_payload` imports and re-exports), none of
which imports anything from here. `review_rollout.py` is the Codex
source of the same facts. `usage_summary_for_transcript()` is the
public token-count wrapper.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable, Iterator, Literal

_ANALYSIS_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, _ANALYSIS_DIR)
# The host-neutral base modules, which import nothing from this module.
# Imported by name, each is one module object per name per process, so a
# copy loaded earlier from another directory (another checkout or
# version) would answer here; `_require_sibling` below fails this load
# instead of letting it measure with that copy's semantics.
from run_payload import (  # noqa: E402
    _MAX_API_ERRORS,
    _NON_SCOPE_COMPARABLE_AGENTS,
    _REPO_REVIEWER_INSTANCE_RE,
    _allocates_run,
    _holds_the_run,
    _SAFE_ID,
    Dispatch,
    SessionFacts,
    _aware_timestamp,
    _is_poll_outcome,
    _is_search_miss,
    _operation,
    _repo_relative_cwd,
    _run_window,
    _safe_model,
    _safe_token,
    _session_effort,
    _sum_usage,
    _usage_from_counts,
    _usage_totals,
    analyze_calls,
    assemble_run_payload,
    unavailable,
    usage_by_step,
)
from shell_reads import _UNRESOLVED_PATH  # noqa: E402
# Re-exported: these moved to the base modules, and other modules and
# tests still read them through this one (`cohort.py` reads
# EXPECTED_EXIT_CATEGORIES from the module `contracts._session_source`
# loads for a run's host; `session_analyzer.py` imports
# parse_builder_envelope from here).
from run_payload import (  # noqa: E402,F401
    _SAFE_TOKEN,
    _SCOPE_EXEMPT_REVIEWERS,
    EXPECTED_EXIT_CATEGORIES,
    _file_target,
    _manifest_step_timeline,
    parse_builder_envelope,
)
from shell_reads import _bash_read_paths  # noqa: E402,F401


def _require_sibling(name: str) -> None:
    """Fail this load when module `name` was imported from another directory.

    Directories are compared resolved, so an install whose files are
    symlinks passes; a module with no file fails."""
    path = getattr(sys.modules.get(name), "__file__", None)
    if not path or os.path.realpath(os.path.dirname(os.path.abspath(path))) != os.path.realpath(_ANALYSIS_DIR):
        raise ImportError(f"{name} was loaded from {path}, not from {_ANALYSIS_DIR}")


_require_sibling("run_payload")
_require_sibling("shell_reads")


_USAGE_FIELDS = (
    "input_tokens",
    "cache_creation_input_tokens",
    "cache_read_input_tokens",
    "output_tokens",
)
# The harness appends its trailer as a LINE-ANCHORED
# "agentId: <id> (use SendMessage ...)" near the end of the result text
# (verified against real transcripts). Anchor to line starts and take the
# LAST match: reviewer prose preceding the trailer may mention
# "agentId: <anything>", and a first-match scan would retain that prose
# token in the privacy-reduced report and correlate the wrong transcript.
_LEGACY_AGENT_ID = re.compile(
    r"^agentId\s*:\s*((?:agent-)?[A-Za-z0-9][A-Za-z0-9._:-]*)",
    re.IGNORECASE | re.MULTILINE,
)
_FAILURE_SIGNATURES = (
    ("file has not been read yet", "write_requires_read"),
    ("sibling tool call errored", "sibling_tool_failure"),
    ("<tool_use_error>", "tool_use_error"),
    ("api error", "api_error"),
)
# The harness frames a failed Bash result as `Exit code <n>` on the FIRST
# line, ahead of the command's own output, and gives it a plain-string
# `toolUseResult`; no recorded transcript carries a structured exit code
# for Bash. The code is read from line one, the harness's framing, never
# from the command's output, which is what follows it (`_harness_exit`) —
# and only for a result the harness already flagged.
_HARNESS_EXIT_LINE = re.compile(r"Exit code (\d{1,3})")
_SHELL_OPERATORS = {";", "&", "&&", "|", "||", "<", ">", "<<", ">>"}
# Both current and legacy names of the subagent dispatch tool. Dispatch
# anomalies (dangling, malformed, duplicated calls) are the correlation
# machinery's domain — every unresolved-evidence carve-out must exempt both.
_DISPATCH_TOOL_NAMES = frozenset({"Agent", "Task"})
# The ONLY tools whose results this module mines evidence from, and
# therefore the only ones whose result payload has to be understood rather
# than merely paired. Anchored to what the module actually reads:
# `_tool_shape_succeeded` validates Read/Write/Edit/Grep/Glob payload SHAPE
# (their result text is arbitrary content — file bodies, matched lines,
# filenames — so signature-scanning it would flip successes into failures),
# `_operation` gives Read/Write/Edit/Bash a typed operation and target that
# the failure/recovery taxonomy keys on, `observed_reads` is built from
# successful Read and Bash calls, and `artifact_writes` counts Bash builder
# heredocs. Every other tool — WebSearch, WebFetch, MCP tools, Agent/Task —
# contributes nothing to any of those measurements.
_EVIDENCE_TOOL_NAMES = frozenset(
    {"Read", "Write", "Edit", "Grep", "Glob", "Bash"}
)
# The Read tool's line count when a call names no limit: its documented
# default, the same number bootstrap's BRIEFING_READ_LINE_LIMIT holds.
_READ_TOOL_DEFAULT_LIMIT = 2000


def _read_jsonl(path: str | Path) -> tuple[list[dict[str, Any]], bool]:
    """Read object-valued JSONL records and report damaged lines."""
    entries: list[dict[str, Any]] = []
    parse_gap = False
    try:
        with Path(path).open("rb") as stream:
            for line in stream:
                if not line.strip():
                    continue
                try:
                    value = json.loads(line)
                except (json.JSONDecodeError, UnicodeDecodeError):
                    parse_gap = True
                    continue
                if isinstance(value, dict):
                    entries.append(value)
                else:
                    parse_gap = True
    except OSError:
        parse_gap = True
    return entries, parse_gap


def iter_jsonl(path: str | Path) -> Iterator[dict[str, Any]]:
    """Yield object-valued JSONL records, skipping damaged lines."""
    yield from _read_jsonl(path)[0]


def _bounded_jsonl_entries(
    path: str | Path,
    window: tuple[datetime, datetime | None],
) -> tuple[list[dict[str, Any]], bool, bool]:
    """Load only timestamped records in one inclusive run window.

    Returns entries plus independent malformed-record and timestamp-gap flags.
    Evidence records without a usable timestamp cannot safely be assigned to a
    run. Timestamp-less session metadata is not run evidence and is ignored.

    Both manifest bounds are recorded INSIDE pipeline subprocesses:
    telemetry.start() runs within the Step 1 invocation, so the assistant
    entry that issued that call — the run's opening turn, carrying its
    usage — is timestamped just before ``started_at``; telemetry.finalize()
    likewise precedes the orchestrator's presentation response. The window
    therefore spans whole turns: it opens at the last human prompt at or
    before ``started_at`` (the run's trigger) and closes at the first human
    prompt after ``ended_at``. Foreign work in a reused session usually sits
    on the far side of one of those prompts.

    The exception is a command that chains two runs in one turn:
    `/pr-review-and-test` runs the review and then `/pr-test` with no human
    prompt between them. After ``ended_at`` the window therefore also closes
    at the response that allocates another run (see `_allocates_a_run`),
    keeping the presentation that came before it. Without that bound the
    whole runtime test was counted as the review's orchestrator usage.
    """
    started_at, ended_at = window
    entries: list[dict[str, Any]] = []
    pending: list[dict[str, Any]] = []
    pending_time_gap = False
    pending_parse_gap = False
    pending_has_opening_prompt = False
    in_window = False
    parse_gap = False
    time_gap = False
    try:
        # Binary like _read_jsonl: a bad UTF-8 byte must cost one line
        # (parse_gap), not the run's entire transcript enrichment. Like
        # timestamp gaps, a damaged line belongs to the turn it appears in
        # and is discarded when a later prompt supersedes that turn.
        with Path(path).open("rb") as stream:
            for line in stream:
                if not line.strip():
                    continue
                try:
                    value = json.loads(line)
                except (json.JSONDecodeError, UnicodeDecodeError):
                    if in_window:
                        parse_gap = True
                    else:
                        pending_parse_gap = True
                    continue
                if not isinstance(value, dict):
                    if in_window:
                        parse_gap = True
                    else:
                        pending_parse_gap = True
                    continue
                timestamp = _aware_timestamp(value.get("timestamp"))
                if timestamp is None:
                    if value.get("type") in {"assistant", "user"}:
                        # A gap belongs to the turn it appears in: inside the
                        # window it damages the run's evidence; before the
                        # window it is discarded with its turn if a later
                        # prompt supersedes it.
                        if in_window:
                            time_gap = True
                        else:
                            pending_time_gap = True
                    continue
                if timestamp < started_at:
                    # Buffer the turn in flight at started_at; each earlier
                    # human prompt starts a fresh (discarded) turn buffer.
                    if _is_human_prompt(value):
                        pending = [value]
                        pending_time_gap = False
                        pending_parse_gap = False
                        pending_has_opening_prompt = True
                    else:
                        pending.append(value)
                    continue
                window_was_open = in_window
                opening_prompt_was_buffered = False
                if not in_window:
                    in_window = True
                    opening_prompt_was_buffered = pending_has_opening_prompt
                    entries.extend(pending)
                    pending = []
                    pending_has_opening_prompt = False
                    if pending_time_gap:
                        time_gap = True
                    if pending_parse_gap:
                        parse_gap = True
                if (
                    _is_human_prompt(value)
                    and (
                        (ended_at is not None and timestamp > ended_at)
                        or (
                            ended_at is None
                            and (window_was_open or opening_prompt_was_buffered)
                        )
                    )
                ):
                    # The opening turn may be entirely buffered before
                    # started_at. A live interactive interjection may close
                    # an open run early, but running windows are already
                    # partial evidence and unbounded absorption of foreign
                    # turns is worse.
                    break
                if (
                    ended_at is not None
                    and timestamp > ended_at
                    and _allocates_a_run(value)
                ):
                    # The response is several records sharing one message
                    # id; the ones already taken belong to the next run too.
                    next_run_response = _message_id(value)
                    if next_run_response is not None:
                        entries = [
                            entry
                            for entry in entries
                            if _message_id(entry) != next_run_response
                        ]
                    break
                entries.append(value)
    except OSError:
        parse_gap = True
    return entries, parse_gap, time_gap


def _message_id(entry: dict[str, Any]) -> str | None:
    message = entry.get("message")
    value = message.get("id") if isinstance(message, dict) else None
    return value if isinstance(value, str) else None


def _allocates_a_run(entry: dict[str, Any]) -> bool:
    """Return whether an assistant entry issues a run-allocating command."""
    if entry.get("type") != "assistant":
        return False
    for block in _content_blocks(entry):
        if block.get("type") != "tool_use" or block.get("name") != "Bash":
            continue
        tool_input = block.get("input")
        command = tool_input.get("command") if isinstance(tool_input, dict) else None
        if _allocates_run(command):
            return True
    return False


# User-role text records the harness synthesizes without an isMeta flag:
# <task-notification> when a background agent completes, <session_digest>
# when legacy compaction folds prior context into the log.
_SYNTHETIC_TEXT_PREFIXES = ("<task-notification>", "<session_digest")


def _is_human_prompt(value: dict[str, Any]) -> bool:
    """Return whether an entry is a genuine human prompt.

    User-role entries during an assistant turn carry tool_result blocks,
    harness-injected records (skill content, command caveats, system
    reminders, hook feedback) carry ``isMeta: true``, and task
    notifications and legacy session digests are recognizable only by
    their leading text — none is a human turn, so none may open or close
    a run's transcript window.
    """
    if value.get("type") != "user" or value.get("isMeta") is True:
        return False
    message = value.get("message")
    content = message.get("content") if isinstance(message, dict) else None
    if isinstance(content, str):
        texts = [content]
    elif isinstance(content, list):
        if any(
            isinstance(block, dict) and block.get("type") == "tool_result"
            for block in content
        ):
            return False
        texts = [
            block.get("text")
            for block in content
            if isinstance(block, dict) and block.get("type") == "text"
        ]
    else:
        return False
    return not (
        texts
        and all(
            isinstance(text, str)
            and text.lstrip().startswith(_SYNTHETIC_TEXT_PREFIXES)
            for text in texts
        )
    )


def find_session_file(sessions_root: str | Path, session_id: str) -> str | None:
    """Find one exact main-session JSONL without guessing on ambiguity."""
    if not isinstance(session_id, str) or not _SAFE_ID.fullmatch(session_id):
        return None
    if session_id in {".", ".."} or "/" in session_id or "\\" in session_id:
        return None

    root = Path(sessions_root).expanduser()
    try:
        root = root.resolve()
        children = list(root.iterdir())
    except OSError:
        return None

    candidates: list[Path] = []
    direct = root / f"{session_id}.jsonl"
    if direct.is_file():
        candidates.append(direct)
    for child in children:
        if not child.is_dir():
            continue
        candidate = child / f"{session_id}.jsonl"
        if candidate.is_file():
            candidates.append(candidate)

    unique: list[Path] = []
    for candidate in candidates:
        try:
            resolved = candidate.resolve()
            resolved.relative_to(root)
        except (OSError, ValueError):
            continue
        if resolved not in unique:
            unique.append(resolved)
    return str(unique[0]) if len(unique) == 1 else None


def _content_blocks(entry: dict[str, Any]) -> list[dict[str, Any]]:
    message = entry.get("message")
    if not isinstance(message, dict):
        return []
    content = message.get("content")
    if not isinstance(content, list):
        return []
    return [block for block in content if isinstance(block, dict)]


def _tool_calls(
    entries: Iterable[dict[str, Any]],
) -> tuple[list[dict[str, Any]], int]:
    """Return well-formed tool calls plus the count of malformed ones.

    A tool_use block with a missing or non-string id/name — or a non-object
    input — cannot be paired, classified, or measured, but it was still an
    issued call: callers accounting for evidence completeness must count it
    as unresolved. Malformed Agent dispatch blocks are excluded: dispatch
    anomalies belong to the correlation machinery, which tracks them per
    actor family.
    """
    calls: list[dict[str, Any]] = []
    malformed = 0
    for index, entry in enumerate(entries):
        if entry.get("type") != "assistant":
            continue
        for block in _content_blocks(entry):
            if block.get("type") != "tool_use":
                continue
            tool_id = block.get("id")
            name = block.get("name")
            tool_input = block.get("input")
            # The harness always records ``input`` as an object (0 of
            # 14,889 surveyed real blocks deviate), so a non-dict input is
            # a damaged record like a non-string id/name. Substituting {}
            # would let the call pair and classify as success while its
            # read path or builder command silently vanished from the
            # evidence — missing operation data reported as complete.
            if (
                not isinstance(tool_id, str)
                or not isinstance(name, str)
                or not isinstance(tool_input, dict)
            ):
                if name not in _DISPATCH_TOOL_NAMES:
                    malformed += 1
                continue
            calls.append(
                {
                    "index": index,
                    "id": tool_id,
                    "name": name,
                    "input": tool_input,
                }
            )
    return calls, malformed


def _tool_results(entries: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    for index, entry in enumerate(entries):
        if entry.get("type") != "user":
            continue
        blocks = [
            block
            for block in _content_blocks(entry)
            if block.get("type") == "tool_result"
            and isinstance(block.get("tool_use_id"), str)
        ]
        entry_structured = entry.get("toolUseResult")
        for block in blocks:
            structured = block.get("toolUseResult")
            if not isinstance(structured, (dict, list)) and len(blocks) == 1:
                structured = entry_structured
            results.append(
                {
                    "index": index,
                    "id": block["tool_use_id"],
                    "block": block,
                    "structured": structured,
                }
            )
    return results


def _paired_results(
    calls: Iterable[dict[str, Any]], results: Iterable[dict[str, Any]]
) -> dict[str, dict[str, Any]]:
    """Pair only one call with one later result; ambiguity fails closed."""
    call_list = list(calls)
    result_list = list(results)
    call_counts = Counter(call["id"] for call in call_list)
    result_counts = Counter(result["id"] for result in result_list)
    calls_by_id = {
        call["id"]: call for call in call_list if call_counts[call["id"]] == 1
    }
    paired: dict[str, dict[str, Any]] = {}
    for result in result_list:
        tool_id = result["id"]
        call = calls_by_id.get(tool_id)
        if (
            call is not None
            and result_counts[tool_id] == 1
            and result["index"] > call["index"]
        ):
            paired[tool_id] = result
    return paired


def _result_text(result: dict[str, Any]) -> str:
    """Flatten only for detection; callers must never retain this value."""
    content = result.get("block", {}).get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict) and isinstance(item.get("text"), str):
                parts.append(item["text"])
        return "\n".join(parts)
    return ""


def _shell_output(result: dict[str, Any] | None) -> str | None:
    """A Bash result's text for the read detector's check, or None when the
    result carries none. The harness puts stderr after stdout in this text.
    Like `_result_text`, never retained."""
    if result is None or not isinstance(result.get("block", {}).get("content"), (str, list)):
        return None
    return _result_text(result)


def _structured_failure(structured: object) -> bool:
    if not isinstance(structured, dict):
        return False
    for key in ("exitCode", "exit_code", "returncode"):
        value = structured.get(key)
        if isinstance(value, (int, float)) and not isinstance(value, bool) and value != 0:
            return True
    if structured.get("success") is False or structured.get("interrupted") is True:
        return True
    status = structured.get("status")
    if isinstance(status, str) and status.lower() in {
        "error",
        "failed",
        "failure",
        "interrupted",
    }:
        return True
    error = structured.get("error")
    return error not in (None, "", False, [], {})


def _harness_exit(result: dict[str, Any]) -> tuple[int | None, str | None]:
    """The exit code a failed call reports, and what the command itself
    printed; None for either one the result does not tell apart.

    Two recorded shapes: a structured payload carrying the code, whose
    text is then free-form, so the command's output is None; and the
    harness's own `Exit code <n>` first line on a result it flagged
    `is_error`, followed by the command's stdout and stderr, which is
    everything after that line (`""` when the line stands alone). On the
    last 40 real runs (2026-12-20) all 218 failed Bash results had the
    second shape, and nothing the harness wrote followed the line (no
    persisted-output, truncation or cwd-reset note); were it to append a
    note, the output would read non-empty, which only ever keeps a call
    a failure. The code is never read from the command's output.
    """
    structured = result.get("structured")
    if isinstance(structured, dict):
        for key in ("exitCode", "exit_code", "returncode"):
            value = structured.get(key)
            if isinstance(value, int) and not isinstance(value, bool):
                return value, None
    if result.get("block", {}).get("is_error") is not True:
        return None, None
    first, _, printed = _result_text(result).partition("\n")
    match = _HARNESS_EXIT_LINE.fullmatch(first)
    return (int(match.group(1)), printed) if match else (None, None)


def _structured_success(structured: object) -> bool:
    if not isinstance(structured, dict):
        return False
    for key in ("exitCode", "exit_code", "returncode"):
        value = structured.get(key)
        if isinstance(value, (int, float)) and not isinstance(value, bool) and value == 0:
            return True
    if structured.get("success") is True:
        return True
    status = structured.get("status")
    return isinstance(status, str) and status.lower() in {
        "ok",
        "success",
        "succeeded",
        "complete",
        "completed",
    }


def _structured_nonterminal(structured: object) -> bool:
    if not isinstance(structured, dict):
        return False
    if structured.get("interrupted") is False:
        return True
    status = structured.get("status")
    return isinstance(status, str) and status.lower() in {
        "started",
        "running",
        "pending",
    }


def _safe_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _valid_structured_patch(value: object, *, allow_empty: bool) -> bool:
    if not isinstance(value, list) or (not value and not allow_empty):
        return False
    expected = {"oldStart", "oldLines", "newStart", "newLines", "lines"}
    for item in value:
        if not isinstance(item, dict) or set(item) != expected:
            return False
        if not all(_safe_int(item[key]) for key in expected - {"lines"}):
            return False
        lines = item.get("lines")
        if not isinstance(lines, list) or not all(
            isinstance(line, str) for line in lines
        ):
            return False
    return True


def _read_shape_succeeded(structured: object) -> bool:
    if not isinstance(structured, dict) or set(structured) != {"type", "file"}:
        return False
    file_data = structured.get("file")
    result_type = structured.get("type")
    if result_type == "file_unchanged":
        # Repeated Read of an unchanged file — a current, known non-error
        # variant carrying only the file path.
        return (
            isinstance(file_data, dict)
            and set(file_data) == {"filePath"}
            and isinstance(file_data.get("filePath"), str)
            and bool(file_data["filePath"])
        )
    if result_type == "image":
        # Image reads carry a rendered payload instead of text-file
        # metadata; the {"type": "image", "file": {...}} envelope is the
        # known non-error signal.
        return isinstance(file_data, dict) and bool(file_data)
    required_file = {"content", "filePath", "numLines", "startLine", "totalLines"}
    allowed_file = required_file | {"truncatedByTokenCap"}
    if (
        not isinstance(file_data, dict)
        or not required_file <= set(file_data) <= allowed_file
        or (
            "truncatedByTokenCap" in file_data
            and not isinstance(file_data["truncatedByTokenCap"], bool)
        )
    ):
        return False
    return (
        structured.get("type") == "text"
        and isinstance(file_data.get("content"), str)
        and isinstance(file_data.get("filePath"), str)
        and bool(file_data["filePath"])
        and all(
            _safe_int(file_data.get(key))
            for key in ("numLines", "startLine", "totalLines")
        )
    )


def _write_shape_succeeded(structured: object) -> bool:
    required = {
        "type",
        "content",
        "filePath",
        "originalFile",
        "structuredPatch",
        "userModified",
    }
    # memdirStamped is a known metadata flag current successful Write
    # results carry alongside the normal fields.
    allowed = required | {"memdirStamped"}
    if not isinstance(structured, dict) or not required <= set(structured) <= allowed:
        return False
    if "memdirStamped" in structured and not isinstance(
        structured["memdirStamped"], bool
    ):
        return False
    original = structured.get("originalFile")
    patch = structured.get("structuredPatch")
    common = (
        isinstance(structured.get("content"), str)
        and isinstance(structured.get("filePath"), str)
        and bool(structured["filePath"])
        and isinstance(structured.get("userModified"), bool)
    )
    if not common:
        return False
    result_type = structured.get("type")
    if result_type == "create" and original is None:
        return _valid_structured_patch(patch, allow_empty=True) and not patch
    return (
        result_type == "update"
        and (original is None or isinstance(original, str))
        and _valid_structured_patch(patch, allow_empty=False)
    )


def _edit_shape_succeeded(structured: object) -> bool:
    required = {
        "filePath",
        "oldString",
        "newString",
        "originalFile",
        "replaceAll",
        "structuredPatch",
        "userModified",
    }
    allowed = required | {"staleRecovered"}
    if (
        not isinstance(structured, dict)
        or not required <= set(structured) <= allowed
    ):
        return False
    original = structured.get("originalFile")
    if original is not None and not isinstance(original, str):
        return False
    if "staleRecovered" in structured and not isinstance(
        structured["staleRecovered"], bool
    ):
        return False
    return (
        isinstance(structured.get("filePath"), str)
        and bool(structured["filePath"])
        and isinstance(structured.get("oldString"), str)
        and isinstance(structured.get("newString"), str)
        and isinstance(structured.get("replaceAll"), bool)
        and isinstance(structured.get("userModified"), bool)
        and _valid_structured_patch(
            structured.get("structuredPatch"), allow_empty=False
        )
    )


def _grep_shape_succeeded(structured: object) -> bool:
    # Legacy Grep results omit is_error; the structured payload is the
    # success signal. Key sets are mode-specific: content mode carries the
    # matched text, count mode a match total, files_with_matches only the
    # file list. Zero matches is still a successful call.
    if not isinstance(structured, dict):
        return False
    mode = structured.get("mode")
    base = {"mode", "filenames", "numFiles"}
    if mode == "content":
        required = base | {"content", "numLines"}
        allowed = required | {"appliedLimit", "appliedOffset"}
    elif mode == "count":
        required = allowed = base | {"content", "numMatches"}
    elif mode == "files_with_matches":
        required = allowed = base
    else:
        return False
    if not required <= set(structured) <= allowed:
        return False
    filenames = structured.get("filenames")
    return (
        isinstance(filenames, list)
        and all(isinstance(name, str) for name in filenames)
        and ("content" not in required or isinstance(structured.get("content"), str))
        and all(
            _safe_int(structured[key])
            for key in set(structured)
            & {"numFiles", "numLines", "numMatches", "appliedLimit", "appliedOffset"}
        )
    )


def _glob_shape_succeeded(structured: object) -> bool:
    # Legacy Glob results omit is_error; the structured payload is the
    # success signal. An empty file list is still a successful call.
    expected = {"durationMs", "filenames", "numFiles", "truncated"}
    if not isinstance(structured, dict) or set(structured) != expected:
        return False
    filenames = structured.get("filenames")
    return (
        isinstance(filenames, list)
        and all(isinstance(name, str) for name in filenames)
        and _safe_int(structured.get("numFiles"))
        and _safe_int(structured.get("durationMs"))
        and isinstance(structured.get("truncated"), bool)
    )


def _tool_shape_succeeded(
    structured: object, tool_name: str | None, operation: str | None
) -> bool:
    if tool_name == "Read" and operation == "read":
        return _read_shape_succeeded(structured)
    if tool_name == "Write" and operation == "write":
        return _write_shape_succeeded(structured)
    if tool_name == "Edit" and operation == "edit":
        return _edit_shape_succeeded(structured)
    if tool_name == "Grep" and operation == "grep":
        return _grep_shape_succeeded(structured)
    if tool_name == "Glob" and operation == "glob":
        return _glob_shape_succeeded(structured)
    return False


def _result_state(
    result: dict[str, Any] | None,
    tool_name: str | None = None,
    operation: str | None = None,
) -> tuple[str, str | None, str | None]:
    """Return success/failure/unknown plus safe category and detector.

    ``unknown`` means UNRESOLVED EVIDENCE — the call was issued and nothing
    can be said about what came back. That is a property of the pairing and
    of explicit signals, never of how familiar a payload's shape looks.
    """
    if result is None:
        # No paired tool_result: the transcript ends mid-call. Nothing was
        # ever observed about this call, so its reads, failures, and
        # builder attempts are genuinely missing.
        return "unknown", None, None
    block = result.get("block", {})
    structured = result.get("structured")
    if block.get("is_error") is True or _structured_failure(structured):
        return "failure", "structured_failure", "structured"
    if block.get("is_error") is False or _structured_success(structured):
        return "success", None, None

    if tool_name not in _EVIDENCE_TOOL_NAMES:
        # Nothing downstream mines this call: it yields no read, no builder
        # attempt, and no shape this module validates. The only question
        # ever asked of its result is "did it fail?", and the explicit
        # signals above answered no — so a PAIRED result fully resolves it.
        # Deciding otherwise on the strength of an unfamiliar payload shape
        # reported 15 of 19 reviewers as carrying incomplete evidence on
        # every run that used WebSearch, and made the orchestrator's own
        # MCP-heavy transcript permanently unresolved.
        #
        # The text signature scan below is skipped for the same reason it
        # is skipped for shape-validated tools: these payloads carry
        # arbitrary fetched content, and "api error" appearing inside a web
        # result is not this call failing. A real failure of these tools
        # arrives as `is_error` or a structured error field.
        return "success", None, None

    nonterminal = _structured_nonterminal(structured)
    if not nonterminal and _tool_shape_succeeded(structured, tool_name, operation):
        # A validated success-shaped payload is authoritative. Result text
        # embeds arbitrary content for every one of these tools — Read file
        # bodies, Grep matched lines, Glob filenames, Write/Edit original
        # file text — so signature-scanning it would flip successful calls
        # into failures whenever the CONTENT mentions an error string.
        return "success", None, None

    lowered = _result_text(result).lower()
    for signature, category in _FAILURE_SIGNATURES:
        if signature in lowered:
            return "failure", category, "signature"
    if nonterminal:
        return "unknown", None, None
    if structured is not None:
        # An EVIDENCE tool (see `_EVIDENCE_TOOL_NAMES`) whose payload its own
        # shape validator rejected. Here the shape genuinely is the verdict:
        # this module reads that payload to derive a read, a target, or a
        # builder attempt, and one it cannot vouch for leaves that
        # derivation unmade — unresolved evidence, not a resolved call.
        return "unknown", None, None
    # A paired tool_result is the success signal in legacy/current records
    # that omit both ``is_error`` and structured result data. Known failure
    # fields and allowlisted signatures were exhausted above.
    return "success", None, None


def _shell_tokens(text: object) -> list[str] | None:
    """Tokenize one shell-like string, discarding comments and compounds."""
    if (
        not isinstance(text, str)
        or not text.strip()
        or "\x00" in text
        or "\n" in text
        or "\r" in text
    ):
        return None
    try:
        lexer = shlex.shlex(text, posix=True, punctuation_chars=";&|<>")
        lexer.whitespace_split = True
        lexer.commenters = "#"
        tokens = list(lexer)
    except ValueError:
        return None
    if (
        not tokens
        or any(token in _SHELL_OPERATORS for token in tokens)
        or any(_UNRESOLVED_PATH.search(token) for token in tokens)
    ):
        return None
    return tokens


def _extract_token_option(tokens: list[str], name: str) -> str | None:
    """Extract one literal option from an already validated token list."""
    values: list[str] = []
    for index, token in enumerate(tokens):
        if token == name:
            if index + 1 >= len(tokens) or tokens[index + 1].startswith("--"):
                return None
            values.append(tokens[index + 1])
        elif token.startswith(f"{name}="):
            values.append(token.split("=", 1)[1])
    if len(values) != 1 or not values[0] or _UNRESOLVED_PATH.search(values[0]):
        return None
    return values[0]


def _literal_path_matches(value: object, expected_path: str | Path) -> bool:
    if (
        not isinstance(value, str)
        or not value
        or not str(expected_path)
        or _UNRESOLVED_PATH.search(value)
    ):
        return False
    try:
        actual = Path(value).expanduser().resolve(strict=False)
        expected = Path(expected_path).expanduser().resolve(strict=False)
    except OSError:
        return False
    return actual == expected


def _valid_bootstrap_tokens(tokens: list[str]) -> bool:
    script_indexes = [
        index for index, token in enumerate(tokens) if Path(token).name == "bootstrap.py"
    ]
    if len(script_indexes) != 1:
        return False
    script_index = script_indexes[0]
    if script_index not in {0, 1}:
        return False
    if script_index == 1 and not re.fullmatch(
        r"python(?:\d+(?:\.\d+)*)?", Path(tokens[0]).name
    ):
        return False

    # The base reviewer form plus the adapter ref-mode form step 6 emits for
    # repo-contributed reviewers (pipeline.py cmd_parts). Rejecting the
    # adapter options would leave every repo-reviewer dispatch unrecognized.
    allowed_options = {
        "--agent",
        "--range",
        "--output-dir",
        "--instance-name",
        "--repo-agent-ref",
        "--adapter-label",
        "--execution",
        "--channel",
        "--scope-domains",
        "--model-tier",
    }
    index = script_index + 1
    while index < len(tokens):
        token = tokens[index]
        if token in allowed_options:
            if index + 1 >= len(tokens) or tokens[index + 1].startswith("--"):
                return False
            index += 2
            continue
        if any(token.startswith(f"{option}=") for option in allowed_options):
            index += 1
            continue
        return False
    return True


def _reviewer_bootstrap_tokens(text: object) -> list[str] | None:
    """Extract one standalone pipeline-owned bootstrap command from a prompt."""
    if not isinstance(text, str) or not text.strip() or "\x00" in text:
        return None
    candidates: list[list[str]] = []
    for line in text.splitlines():
        tokens = _shell_tokens(line.strip())
        if tokens is not None and _valid_bootstrap_tokens(tokens):
            candidates.append(tokens)
    return candidates[0] if len(candidates) == 1 else None


def _reviewer_output_path_matches(text: object, expected_path: str | Path) -> bool:
    """Validate the Step 6 bootstrap command and its complete output-dir value."""
    tokens = _reviewer_bootstrap_tokens(text)
    if tokens is None:
        return False
    return _literal_path_matches(
        _extract_token_option(tokens, "--output-dir"), expected_path
    )


def _is_special_agent(agent: str) -> bool:
    return agent in _NON_SCOPE_COMPARABLE_AGENTS


def _labelled_output_path_matches(text: object, expected_path: str | Path) -> bool:
    """Match the exact Output directory label used by synthesis agents."""
    if not isinstance(text, str) or not str(expected_path):
        return False
    pattern = re.compile(
        r"^\s*(?:-\s*)?(?:\*\*)?Output directory(?:\*\*)?\s*:\s*(?:\*\*)?\s*(.*?)\s*$",
        re.IGNORECASE,
    )
    values: list[str] = []
    lines = text.splitlines()
    for index, line in enumerate(lines):
        match = pattern.match(line)
        if match is None:
            continue
        value = match.group(1).strip()
        if not value:
            if index + 1 >= len(lines) or not lines[index + 1].strip():
                return False
            value = lines[index + 1].strip()
        if value.startswith("`") or value.endswith("`"):
            if not (value.startswith("`") and value.endswith("`") and len(value) > 2):
                return False
            value = value[1:-1]
        values.append(value)
    return len(values) == 1 and _literal_path_matches(values[0], expected_path)


def _recognized_identity(
    tool_input: dict[str, Any], recognized_agents: set[str]
) -> str | None:
    prompt = tool_input.get("prompt")
    if not isinstance(prompt, str):
        return None
    bootstrap_tokens = _reviewer_bootstrap_tokens(prompt)
    candidate = (
        _extract_token_option(bootstrap_tokens, "--agent")
        if bootstrap_tokens is not None
        else None
    )
    if candidate is not None:
        # Adapter ref-mode: bootstrap keys ref_mode on --repo-agent-ref,
        # requires --instance-name, and takes its effective identity from it
        # — mirror that exactly, or every repo-contributed reviewer
        # collapses onto the shared template identity while telemetry
        # records instance names. A ref without a valid instance name is
        # malformed producer output: unrecognized, never the template.
        if _extract_token_option(bootstrap_tokens, "--repo-agent-ref") is not None:
            instance = _extract_token_option(bootstrap_tokens, "--instance-name")
            if instance is None or not _REPO_REVIEWER_INSTANCE_RE.fullmatch(
                instance
            ):
                return None
            return instance
        return candidate if candidate in recognized_agents else None

    special_agents = {
        candidate for candidate in recognized_agents if _is_special_agent(candidate)
    }
    for field in ("subagent_type", "description"):
        value = tool_input.get(field)
        if not isinstance(value, str):
            continue
        for candidate in sorted(special_agents):
            if value == candidate or re.search(
                rf"(?<![A-Za-z0-9_-]){re.escape(candidate)}(?![A-Za-z0-9_-])",
                value,
            ):
                return candidate
    return None


def _dispatch_call_blocks(
    entries: Iterable[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Collect recognizable dispatch blocks without requiring a pairable ID.

    ``dispatched_at`` is the entry's own timestamp: when the orchestrator
    actually issued the call. It is the only record of that instant — the
    pipeline scripts write their markers before the orchestrator composes
    the dispatch, and cannot see the call itself. None when the entry
    carries no parseable timestamp, which every consumer reads as
    unmeasured rather than as a zero-length gap.
    """
    calls: list[dict[str, Any]] = []
    for index, entry in enumerate(entries):
        if entry.get("type") != "assistant":
            continue
        dispatched_at = _aware_timestamp(entry.get("timestamp"))
        for block in _content_blocks(entry):
            if (
                block.get("type") != "tool_use"
                or block.get("name") not in _DISPATCH_TOOL_NAMES
            ):
                continue
            tool_input = block.get("input")
            if not isinstance(tool_input, dict):
                continue
            tool_id = block.get("id")
            calls.append(
                {
                    "index": index,
                    "id": tool_id if isinstance(tool_id, str) else None,
                    "id_valid": isinstance(tool_id, str),
                    "name": block["name"],
                    "input": tool_input,
                    "dispatched_at": dispatched_at,
                }
            )
    return calls


def _matching_dispatch_calls(
    entries: Iterable[dict[str, Any]],
    output_dir: str | Path,
    recognized_agents: set[str],
) -> list[dict[str, Any]]:
    """Collect exact run dispatch calls before attempting result correlation."""
    matches: list[dict[str, Any]] = []
    for call in _dispatch_call_blocks(entries):
        prompt = call["input"].get("prompt")
        agent = _recognized_identity(call["input"], recognized_agents)
        if agent is None:
            continue
        path_matches = _reviewer_output_path_matches(prompt, output_dir) or (
            _is_special_agent(agent)
            and _labelled_output_path_matches(prompt, output_dir)
        )
        if path_matches:
            matches.append({"agent": agent, "call": call})
    return matches


def _normalized_agent_id(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    return value if _SAFE_ID.fullmatch(value) else None


def _agent_file_id(agent_id: str) -> str:
    """Return the ID portion used after the fixed ``agent-`` filename prefix."""
    return agent_id[len("agent-") :] if agent_id.startswith("agent-") else agent_id


def _correlate_run_agent_entries(
    entries: Iterable[dict[str, Any]],
    main_session: str | Path,
    output_dir: str | Path,
    recognized_agents: Iterable[str],
) -> list[dict[str, Any]]:
    """Correlate only recognized dispatches belonging to one review run."""
    entries = list(entries)
    calls, _ = _tool_calls(entries)
    results = _tool_results(entries)
    call_counts = Counter(call["id"] for call in calls)
    result_by_id = _paired_results(calls, results)
    recognized = {
        item
        for item in recognized_agents
        if isinstance(item, str) and _SAFE_ID.fullmatch(item)
    }

    candidates: list[dict[str, Any]] = []
    for dispatch_match in _matching_dispatch_calls(entries, output_dir, recognized):
        call = dispatch_match["call"]
        tool_id = call.get("id")
        if not call.get("id_valid") or call_counts[tool_id] != 1:
            continue
        result = result_by_id.get(tool_id)
        if result is None:
            continue

        structured = result.get("structured")
        structured_dict = structured if isinstance(structured, dict) else {}
        agent_id = _normalized_agent_id(structured_dict.get("agentId"))
        if agent_id is None:
            legacy_matches = _LEGACY_AGENT_ID.findall(_result_text(result))
            agent_id = (
                _normalized_agent_id(legacy_matches[-1])
                if legacy_matches
                else None
            )
        if agent_id is None:
            continue
        candidates.append(
            {
                "agent": dispatch_match["agent"],
                "agent_id": agent_id,
                "file_id": _agent_file_id(agent_id),
                "model": _safe_model(structured_dict.get("resolvedModel")),
                "dispatched_at": call.get("dispatched_at"),
            }
        )

    id_counts = Counter(item["file_id"] for item in candidates)
    session = Path(main_session)
    correlated: list[dict[str, Any]] = []
    for item in candidates:
        if id_counts[item["file_id"]] != 1:
            continue
        transcript = (
            session.parent
            / session.stem
            / "subagents"
            / f"agent-{item['file_id']}.jsonl"
        )
        dispatched_at = item["dispatched_at"]
        correlated.append(
            {
                "agent": item["agent"],
                "agent_id": item["agent_id"],
                "model": item["model"],
                "dispatched_at": (
                    dispatched_at.isoformat()
                    if isinstance(dispatched_at, datetime)
                    else None
                ),
                "transcript": str(transcript),
            }
        )
    return correlated


def correlate_run_agents(
    main_session: str | Path,
    output_dir: str | Path,
    recognized_agents: Iterable[str],
) -> list[dict[str, Any]]:
    """Path-based correlation helper for one already-scoped session file."""
    return _correlate_run_agent_entries(
        iter_jsonl(main_session), main_session, output_dir, recognized_agents
    )


# Sentinel distinguishing "entry carries corrupted usage" from "entry has
# no usage" (None) — a fractional, negative, or non-numeric token count is
# damaged evidence, not a value to truncate into a fabricated exact total.
_INVALID_USAGE: dict[str, int] = {}


def _safe_token_count(value: object) -> int | None:
    """Exact nonnegative integer token counts; None marks invalid evidence.

    An absent field is a plain zero, but a fractional, negative, boolean,
    or non-numeric present value is corruption or schema drift — flooring
    it with int() would silently fabricate an exact total.
    """
    if value is None:
        return 0
    if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
        return value
    return None


def _entry_usage(entry: dict[str, Any]) -> dict[str, int] | None:
    """One assistant record's usage map, None when it carries no usage, or
    `_INVALID_USAGE` when a count is damaged.

    The reasoning count is `usage.output_tokens_details.thinking_tokens`,
    a part of `output_tokens` (at most it on 3,734 of 3,734 subagent
    responses checked on 2026-12-21), passed as recorded or as None when
    the record has none (the harness's synthetic API-error entries, and a
    few real responses): `_usage_from_counts` decides what the map
    carries, so a damaged value drops the reasoning count without being
    mistaken for no count, and the other counts stand.
    """
    if entry.get("type") != "assistant":
        return None
    message = entry.get("message")
    nested = message.get("usage") if isinstance(message, dict) else None
    raw = nested if isinstance(nested, dict) else entry.get("usage")
    if not isinstance(raw, dict):
        return None
    counts = {field: _safe_token_count(raw.get(field)) for field in _USAGE_FIELDS}
    if any(count is None for count in counts.values()):
        return _INVALID_USAGE
    details = raw.get("output_tokens_details")
    thinking = details.get("thinking_tokens") if isinstance(details, dict) else None
    return _usage_from_counts(**counts, reasoning_output_tokens=thinking)


def _effort(entries: Iterable[dict[str, Any]]) -> str | None:
    """The session's effort (`run_payload._session_effort`) from the
    top-level `effort` Claude Code writes on each assistant record: what
    the response ran at, which differs from the session's setting for a
    subagent the harness ran at another level."""
    return _session_effort(
        entry.get("effort")
        for entry in entries
        if isinstance(entry, dict) and entry.get("type") == "assistant"
    )


def _termination(entries: Iterable[dict[str, Any]]) -> dict[str, Any]:
    """How the transcript ended, in the harness's own words.

    Three 2026-09-14 critics died on an API error and every telemetry
    surface read them as clean, because failure classification looked at
    tool results only. This reads the two records the harness writes on
    its own: `message.stop_reason` on every assistant entry, and the
    top-level `isApiErrorMessage` entry with its `apiErrorStatus` and
    `error` token. Values are retained raw and counted; nothing here says
    what a value means, so a kind of failure never seen before appears as
    a new value rather than as a clean run. Bounded, because a looping
    error would otherwise grow the manifest without bound.
    """
    stop_reasons: Counter[str] = Counter()
    api_errors: list[dict[str, Any]] = []
    last_stop_reason: str | None = None
    for entry in entries:
        if not isinstance(entry, dict) or entry.get("type") != "assistant":
            continue
        message = entry.get("message")
        reason = _safe_token(message.get("stop_reason")) if isinstance(message, dict) else None
        if reason is not None:
            stop_reasons[reason] += 1
            last_stop_reason = reason
        if entry.get("isApiErrorMessage") is True and len(api_errors) < _MAX_API_ERRORS:
            status = entry.get("apiErrorStatus")
            api_errors.append({
                "status": status if isinstance(status, int) and not isinstance(status, bool) and 100 <= status <= 599 else None,
                "kind": _safe_token(entry.get("error")),
            })
    return {
        "stop_reasons": dict(sorted(stop_reasons.items())),
        "api_errors": api_errors,
        "last_stop_reason": last_stop_reason,
    }


def _usage_summary(
    entries: Iterable[dict[str, Any]],
) -> tuple[dict[str, int], dict[str, dict[str, int]], bool, bool]:
    usage_valid = True
    # One assistant response split across records shares message.id; input and
    # cache fields repeat unchanged while output_tokens grows toward the final
    # cumulative count, so the LAST record per ID is the response's real usage.
    keyed: dict[str, tuple[dict[str, int], str | None]] = {}
    unkeyed: list[tuple[dict[str, int], str | None]] = []
    for entry in entries:
        usage = _entry_usage(entry)
        if usage is None:
            continue
        if usage is _INVALID_USAGE:
            usage_valid = False
            continue
        message = entry.get("message")
        message_id = message.get("id") if isinstance(message, dict) else None
        model = _safe_model(message.get("model") if isinstance(message, dict) else None)
        if isinstance(message_id, str):
            keyed[message_id] = (usage, model)
        else:
            unkeyed.append((usage, model))
    total, by_model = _usage_totals((*keyed.values(), *unkeyed))
    # usage_observed distinguishes a measured total from an absence of
    # evidence: an empty transcript, or one whose assistant records all lack
    # usage payloads, accumulates a "valid" zero that is not a measurement.
    usage_observed = bool(keyed or unkeyed)
    return total, by_model, usage_valid, usage_observed


def usage_summary_for_transcript(path: str | Path) -> dict[str, Any]:
    """Token usage of one transcript, the way the pipeline measures it: one
    assistant response split across records is counted once (last record
    per `message.id`), and a damaged line is a reported gap, not a crash.
    `session_metrics.py` and the session-analysis skill call this instead of
    summing `usage` blocks themselves — that second parser over-counted a
    reviewer by 45–84 % in the run-1 audit.
    """
    entries, parse_gap = _read_jsonl(path)
    total, by_model, usage_valid, usage_observed = _usage_summary(entries)
    return {
        "usage": total,
        "usage_by_model": by_model,
        "usage_valid": usage_valid,
        "usage_observed": usage_observed,
        "parse_gap": parse_gap,
    }


def _entry_cwd(entry: dict[str, Any], repo_root: Path) -> str | None:
    """The shell's directory when this entry's call was issued, as the call
    record's repo-relative `cwd` (`run_payload._repo_relative_cwd`). Every
    transcript entry carries the live shell `cwd`."""
    raw = entry.get("cwd") if isinstance(entry, dict) else None
    return _repo_relative_cwd(raw, repo_root)


def _read_range(tool_input: dict[str, Any]) -> tuple[int, int]:
    """The first line and the line count a Read call asked for: its 1-based
    `offset`, and its `limit` or the tool's default when it names none."""
    offset = tool_input.get("offset")
    limit = tool_input.get("limit")
    start = offset if type(offset) is int and offset > 1 else 1
    count = limit if type(limit) is int and limit > 0 else _READ_TOOL_DEFAULT_LIMIT
    return start, count


def _unmeasured_record(
    name: str = "", tool_input: dict[str, Any] | None = None, dispatch: bool = False
) -> dict[str, Any]:
    """A call record for an issued call that cannot be measured."""
    return {
        "name": name,
        "input": tool_input if tool_input is not None else {},
        "state": "unmeasured",
        "dispatch": dispatch,
        "category": None,
        "detector": None,
        "cwd": None,
        "output": None,
        "read_range": None,
    }


def _call_records(
    entries: list[dict[str, Any]], repo: Path
) -> list[dict[str, Any]]:
    """The entries' tool calls as call records (`run_payload`'s docstring).

    Everything read from a Claude Code result is decided here: the pairing
    of a call with its one result, its state and a failure's category and
    detector (`_result_state`), the poll-outcome and search-miss
    exemptions (`_harness_exit` gives both their exit code), the shell's
    directory from the entry's `cwd`, a Bash call's output text, and the
    lines a Read asked for. `repo` is the resolved repository root.
    """
    calls, malformed_calls = _tool_calls(entries)
    results = _tool_results(entries)
    call_counts = Counter(call["id"] for call in calls)
    result_by_id = _paired_results(calls, results)
    records: list[dict[str, Any]] = []
    for call in calls:
        dispatch = call["name"] in _DISPATCH_TOOL_NAMES
        if call_counts[call["id"]] != 1:
            records.append(_unmeasured_record(call["name"], call["input"], dispatch))
            continue
        operation, _ = _operation(call)
        result = result_by_id.get(call["id"])
        state, category, detector = _result_state(
            result, call["name"], operation
        )
        if state == "failure" and call["name"] == "Bash":
            # A poll saying "still running" is the instrument working, and
            # a search that printed nothing found nothing, not the call
            # failing. Each stays in the list under its own category and
            # out of the counted totals.
            command = call["input"].get("command")
            exit_code, printed = _harness_exit(result)
            if _is_poll_outcome(command, exit_code, _result_text(result)):
                category = "poll_outcome"
            elif _is_search_miss(command, exit_code, printed):
                category = "search_miss"
        bash = call["name"] == "Bash"
        records.append(
            {
                "name": call["name"],
                "input": call["input"],
                # `_result_state` names unresolved evidence "unknown".
                "state": "unresolved" if state == "unknown" else state,
                "dispatch": dispatch,
                "category": category,
                "detector": detector,
                "cwd": _entry_cwd(entries[call["index"]], repo) if bash else None,
                # For the read detector's check only; never returned.
                "output": _shell_output(result) if bash else None,
                "read_range": _read_range(call["input"]) if call["name"] == "Read" else None,
            }
        )
    # Malformed tool_use blocks were issued calls that can never be paired
    # or classified; `_tool_calls` already left out malformed dispatches.
    records.extend(_unmeasured_record() for _ in range(malformed_calls))
    return records


def _analyze_entries(
    entries: Iterable[dict[str, Any]],
    repo_root: str | Path,
    scope_paths: Iterable[str],
    patch: tuple[str, int] | None = None,
) -> dict[str, Any]:
    """Measure transcript entries without retaining prompts, bodies, or commands."""
    entries = list(entries)
    repo = Path(repo_root).expanduser().resolve(strict=False)
    return analyze_calls(
        _call_records(entries, repo),
        _usage_summary(entries),
        repo_root,
        scope_paths,
        patch,
    )


def analyze_subagent(
    path: str | Path,
    repo_root: str | Path,
    scope_paths: Iterable[str],
) -> dict[str, Any]:
    """Measure one exact agent transcript from its path."""
    return _analyze_entries(iter_jsonl(path), repo_root, scope_paths)


def _analyze_orchestrator_entry_steps(
    entries: Iterable[dict[str, Any]], manifest: dict[str, Any]
) -> tuple[dict[str, dict[str, int]], bool]:
    """Attribute bounded main-session usage from manifest step timestamps."""
    records: list[tuple[datetime | None, str | None, dict[str, int] | None]] = []
    for entry in entries:
        usage = _entry_usage(entry)
        # Invalid usage is excluded here exactly as in _usage_summary,
        # keeping per-step totals consistent with the (downgraded) run
        # totals.
        records.append(
            (
                _aware_timestamp(entry.get("timestamp")),
                _message_id(entry),
                None if usage is _INVALID_USAGE else usage,
            )
        )
    return usage_by_step(records, manifest)


def analyze_orchestrator_steps(
    main_session: str | Path, manifest: dict[str, Any]
) -> tuple[dict[str, dict[str, int]], bool]:
    """Path-based stage analysis bounded by one manifest run window."""
    window = _run_window(manifest)
    if window is None:
        return {"unattributed": _sum_usage(())}, False
    entries, parse_gap, time_gap = _bounded_jsonl_entries(main_session, window)
    stages, timeline_complete = _analyze_orchestrator_entry_steps(entries, manifest)
    return stages, timeline_complete and not parse_gap and not time_gap


def _expected_call_counts(
    entries: Iterable[dict[str, Any]],
    output_dir: str | Path,
    recognized_agents: set[str],
) -> tuple[Counter[str], Counter[str]]:
    """Count exact dispatch calls and matching calls with unpairable IDs."""
    matches = _matching_dispatch_calls(entries, output_dir, recognized_agents)
    return (
        Counter(match["agent"] for match in matches),
        Counter(
            match["agent"]
            for match in matches
            if not match["call"].get("id_valid")
        ),
    )


class ClaudeRunSource:
    """The Claude Code session source of one run (`run_payload.RunSource`).

    The main session is the session file the manifest's session id names,
    bounded to the run window (`_bounded_jsonl_entries`). A subagent's
    session is the `subagents/agent-<id>.jsonl` beside it, found through
    the agent id its dispatch's result carries
    (`_correlate_run_agent_entries`) and bounded to the same window; a
    dispatch's handle is that file's path. A path already measured, the
    main session's included, is reported as a duplicate.
    """

    def __init__(
        self,
        manifest: dict[str, Any],
        main_session: str | Path,
        window: tuple[datetime, datetime | None],
    ) -> None:
        self._manifest = manifest
        self._main_session = main_session
        self._window = window
        self._main_entries, self._main_parse_gap, self._main_time_gap = (
            _bounded_jsonl_entries(main_session, window)
        )
        self._seen_paths = {str(Path(main_session).resolve(strict=False))}

    @property
    def holds_the_run(self) -> bool:
        """Whether the main session's window holds the run
        (`run_payload._holds_the_run`)."""
        return _holds_the_run(
            (_aware_timestamp(entry.get("timestamp")) for entry in self._main_entries),
            self._window[0],
        )

    def main(self, repo_path: str) -> SessionFacts:
        stages, timeline_complete = _analyze_orchestrator_entry_steps(
            self._main_entries, self._manifest
        )
        return SessionFacts(
            analysis=_analyze_entries(self._main_entries, repo_path, []),
            parse_gap=self._main_parse_gap,
            time_gap=self._main_time_gap,
            usage_by_step=stages,
            stage_timeline_complete=timeline_complete,
            effort=_effort(self._main_entries),
        )

    def expected_calls(
        self, output_dir: str, recognized: set[str]
    ) -> tuple[Counter[str], set[str]]:
        counts, schema_gaps = _expected_call_counts(
            self._main_entries, output_dir, recognized
        )
        return counts, set(schema_gaps)

    def dispatches(self, output_dir: str, recognized: set[str]) -> list[Dispatch]:
        return [
            Dispatch(
                agent=dispatch["agent"],
                agent_id=dispatch["agent_id"],
                model=dispatch["model"],
                dispatched_at=dispatch["dispatched_at"],
                handle=dispatch["transcript"],
            )
            for dispatch in _correlate_run_agent_entries(
                self._main_entries, self._main_session, output_dir, recognized
            )
        ]

    def dispatch_facts(
        self,
        dispatch: Dispatch,
        repo_path: str,
        scope_paths: list[str],
        patch: tuple[str, int] | None,
    ) -> SessionFacts | Literal["missing", "duplicate"]:
        transcript = Path(dispatch.handle)
        if not transcript.is_file():
            return "missing"
        resolved = str(transcript.resolve(strict=False))
        if resolved in self._seen_paths:
            return "duplicate"
        self._seen_paths.add(resolved)
        # The manifest run window bounds subagent evidence exactly like the
        # orchestrator transcript: a resumed agent appends later turns to the
        # same file, and reading them would let historical run metrics absorb
        # post-run usage, reads, and failures.
        entries, parse_gap, time_gap = _bounded_jsonl_entries(
            transcript, self._window
        )
        return SessionFacts(
            analysis=_analyze_entries(entries, repo_path, scope_paths, patch),
            parse_gap=parse_gap,
            time_gap=time_gap,
            termination=_termination(entries),
            effort=_effort(entries),
        )

    def extra_warnings(self) -> list[dict[str, str]]:
        return []


def enrich_run_transcript(
    manifest: dict[str, Any],
    sessions_root: str | Path,
    recognized_agents: Iterable[str],
) -> dict[str, Any]:
    """Build a safe transcript measurement view for one run manifest.

    Locates the run's Claude Code session and hands a `ClaudeRunSource`
    over it to `run_payload.assemble_run_payload()`.
    """
    run = manifest.get("run") if isinstance(manifest, dict) else None
    run = run if isinstance(run, dict) else {}
    session_id = run.get("session_id")
    if not isinstance(session_id, str) or not session_id:
        return unavailable("missing_session_id")
    main_session = find_session_file(sessions_root, session_id)
    if main_session is None:
        return unavailable("session_not_found_or_ambiguous")
    window = _run_window(manifest)
    if window is None:
        return unavailable("invalid_run_window")
    source = ClaudeRunSource(manifest, main_session, window)
    if not source.holds_the_run:
        return unavailable("invalid_run_window")
    return assemble_run_payload(manifest, recognized_agents, source)
