"""Manifest section builders — pure functions over the run's output dir.

They read completed artifacts and build manifest sections, so the
telemetry class stays an event logger. Three projections are the single
one of their kind:

* `summarize_host_context()` and `build_host_context_manifest()` are the
  one path-free projection from local Host Context into run state, the
  review record and telemetry.
* `read_change_purpose()` is the one reader of the parsed change purpose.
* `describe_reconciliation_verification()` is the one sentence the review
  record, the step-9 situation and the critic prompt all carry.
* `recorded_model_tier()` is the one decision of whether a run records a
  Claude model tier for an agent, shared by the `agent_start` event and
  the dispatch section.

`aggregate_file_review()` answers `build_assignment_manifest()`'s question
over a different population; read that builder's DIVERGENCE NOTE before
reconciling the two unscoped/unassigned numbers. See test_telemetry.py.
"""

import json
import os
import re
import sys
from collections import Counter
from typing import Any, Dict, List, Optional, Tuple

try:
    from .agent.review_assignment import ReviewAssignmentError, derive_reviewed_files
    from .review_document import load_review_document
    from .reviewer_names import derive_reviewer_name
    from .reviewer_lifecycle import (
        SCOPE_SUMMARY_SCHEMA,
        is_scope_summary_name,
        review_paths,
    )
    from .change_purpose import parse_change_purpose
    from .pipeline_contract import HOST_CODEX
    from .run_paths import REVIEWERS_SUBDIR, artifact_path
    from .dependency_refresh import (
        EXIT_STATUSES,
        REPORT_STATUSES,
        _MAX_DIRTY_FILES,
        _MAX_DIRTY_FILE_CHARS,
        _MAX_REPORTED_COMMANDS,
        load_dependency_refresh_report,
    )
    from .dispatch_status import (
        load_dispatch_plan,
        AGENT_NAME_RE,
        DISPATCH_OVERRIDE,
        DISPATCH_SIGNALS,
        DISPATCHED_STATUSES,
        SIGNAL_OVERRIDE,
        OVERRIDE_REASON_KEY,
        SKIPPED_OVERRIDE,
        validate_dispatch_plan_agents,
    )
    from .synthesis_lifecycle import (
        LIFECYCLE_SCHEMA as _SUPPORTED_SYNTHESIS_LIFECYCLE_SCHEMA,
        ROW_KEYS as _SYNTHESIS_ROW_KEYS,
    )
except ImportError:
    _scripts_parent = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    if _scripts_parent not in sys.path:
        sys.path.insert(0, _scripts_parent)
    from review.agent.review_assignment import ReviewAssignmentError, derive_reviewed_files
    from review.review_document import load_review_document
    from review.reviewer_names import derive_reviewer_name
    from review.reviewer_lifecycle import (
        SCOPE_SUMMARY_SCHEMA,
        is_scope_summary_name,
        review_paths,
    )
    from review.change_purpose import parse_change_purpose
    from review.pipeline_contract import HOST_CODEX
    from review.run_paths import REVIEWERS_SUBDIR, artifact_path
    from review.dependency_refresh import (
        EXIT_STATUSES,
        REPORT_STATUSES,
        _MAX_DIRTY_FILES,
        _MAX_DIRTY_FILE_CHARS,
        _MAX_REPORTED_COMMANDS,
        load_dependency_refresh_report,
    )
    from review.dispatch_status import (
        load_dispatch_plan,
        AGENT_NAME_RE,
        DISPATCH_OVERRIDE,
        DISPATCH_SIGNALS,
        DISPATCHED_STATUSES,
        SIGNAL_OVERRIDE,
        OVERRIDE_REASON_KEY,
        SKIPPED_OVERRIDE,
        validate_dispatch_plan_agents,
    )
    from review.synthesis_lifecycle import (
        LIFECYCLE_SCHEMA as _SUPPORTED_SYNTHESIS_LIFECYCLE_SCHEMA,
        ROW_KEYS as _SYNTHESIS_ROW_KEYS,
    )

from git_paths import normalize_repo_paths


# The schema-3 manifest assignment field names. They live with the
# builder that emits them: the analysis package reaches them through the
# same exact-path contract module it already loads for this file's
# section-status vocabularies, so the separate no-imports module that
# existed to avoid an import cycle was avoiding a cycle that the contract
# loader had already made impossible.
CHANGED_FILES = "changed_files"
REVIEWABLE_FILES = "reviewable_files"
ASSIGNED_FILES_BY_AGENT = "assigned_files_by_agent"
ASSIGNED_FILES = "assigned_files"
FILE_EXCLUSIONS = "file_exclusions"
UNASSIGNED_REVIEWABLE_FILES = "unassigned_reviewable_files"

ASSIGNMENT_FIELDS = (
    CHANGED_FILES,
    REVIEWABLE_FILES,
    ASSIGNED_FILES_BY_AGENT,
    ASSIGNED_FILES,
    FILE_EXCLUSIONS,
    UNASSIGNED_REVIEWABLE_FILES,
)

ASSIGNMENT_PATH_LIST_FIELDS = (
    CHANGED_FILES,
    REVIEWABLE_FILES,
    ASSIGNED_FILES,
    UNASSIGNED_REVIEWABLE_FILES,
)

ASSIGNMENT_COUNTABLE_LIST_FIELDS = (
    CHANGED_FILES,
    REVIEWABLE_FILES,
    ASSIGNED_FILES,
    FILE_EXCLUSIONS,
    UNASSIGNED_REVIEWABLE_FILES,
)

ASSIGNMENT_TABLE_FIELDS = (
    ASSIGNED_FILES,
    REVIEWABLE_FILES,
    UNASSIGNED_REVIEWABLE_FILES,
)


_DEPENDENCY_REFRESH_STATUSES = frozenset(REPORT_STATUSES)
_DEPENDENCY_REFRESH_EXIT_STATUSES = frozenset(EXIT_STATUSES)
_MAX_DEPENDENCY_REFRESH_COMMANDS = _MAX_REPORTED_COMMANDS
# Shared by both derived-Markdown families (reviewer_markdown, step 8's
# per-reviewer render; findings_markdown, steps 9/11's ledger Markdown
# render) — the same vocabulary `briefings.py`'s
# `_derived_markdown_status_line(key=..., label=...)` already treats as
# one family for its human-facing status line.
_DERIVED_MARKDOWN_STATUSES = frozenset({
    "not_run", "complete", "partial", "failed",
})
_WORKTREE_HYGIENE_STATUSES = frozenset({
    "clean", "changed_during_review", "unknown",
})
_USAGE_AVAILABILITY_STATES = frozenset({"complete", "partial", "missing"})
# The one snapshot schema this projection understands. An artifact
# announcing a different one was written by a producer whose field
# meanings this builder cannot vouch for, so it reads as unmeasured
# rather than being projected on the assumption that the names still
# mean what they mean here — the same rule the metrics consumer
# applies to run manifests via _SUPPORTED_MANIFEST_SCHEMA.
_SUPPORTED_USAGE_SNAPSHOT_SCHEMA = 1
# Mirrors the token-usage vocabulary the analysis package accumulates
# (`usage_maps._empty_usage()`), since this package cannot import it. The
# two halves of a snapshot are summed over the same field set, so a map
# missing any of them is not a usable measurement. This, the reasoning
# key's name and `_safe_usage_map`'s rule for its count are pinned to the
# producer's by `test_usage_fields_extend_transcript_producer_fields` and
# `test_manifest_sections_counts_reasoning_by_the_usage_maps_rule`.
_USAGE_FIELDS = (
    "input_tokens",
    "cache_creation_input_tokens",
    "cache_read_input_tokens",
    "effective_input_tokens",
    "output_tokens",
)
# The optional sixth key (`usage_maps.REASONING_OUTPUT_TOKENS`): the part of
# `output_tokens` spent reasoning, present only when every response summed
# into the map carried a usable count; absent means a response's count is
# missing, never 0.
_REASONING_USAGE_FIELD = "reasoning_output_tokens"
# Mirrors `run_payload._SAFE_TOKEN`, the grammar an effort token passes in
# the analysis package: the manifest is the upload surface, so a snapshot
# value outside it is not projected. Pinned by
# `test_sanitizer_token_grammar_and_error_cap_match_the_transcript_producer`.
_SAFE_TOKEN = re.compile(r"^[a-z][a-z0-9_]{0,39}$")
# The one compound reason a usage snapshot records: `usage_snapshot.main()`'s
# `capture_failed:<exception class name>` for a capture that raised outside
# `measure_run`. A class name is a Python identifier, not a `_SAFE_TOKEN`
# (`KeyError`), so it has a grammar of its own.
_CAPTURE_FAILED_REASON = re.compile(r"^capture_failed:[A-Za-z_][A-Za-z0-9_]{0,63}$")


def safe_usage_reason(value: Any) -> Optional[str]:
    """Why a usage snapshot measured nothing, or None.

    A reason is a code, never text: a `_SAFE_TOKEN` (`rollout_not_found`,
    `manifest_unavailable` and the rest) or a `capture_failed:` reason.
    Judged by grammar, not by a list of reasons, so a new reason a source
    adds passes without a second copy here. Anything else read from a
    snapshot is None: the manifest and the run's own notes are the upload
    surface, and a free-form string would carry whatever it holds there.
    """
    if not isinstance(value, str):
        return None
    if _SAFE_TOKEN.fullmatch(value) or _CAPTURE_FAILED_REASON.fullmatch(value):
        return value
    return None


def _read_json_path(path: str) -> Optional[dict]:
    """Read a JSON object at an authoritative path without raising."""
    try:
        with open(path) as source:
            value = json.load(source)
        return value if isinstance(value, dict) else None
    except (OSError, json.JSONDecodeError, TypeError, ValueError):
        return None


def read_json_file(output_dir: str, name: str) -> Optional[dict]:
    """Read one named run-level JSON object without letting failures escape."""
    return _read_json_path(os.path.join(output_dir, name))


def read_artifact_file(output_dir: str, key: str) -> Optional[dict]:
    """Read one registry-owned run artifact without letting failures escape."""
    return _read_json_path(str(artifact_path(output_dir, key)))


RECONCILIATION_UNVERIFIED_CAVEAT = "no read observed; the read detector is not exhaustive"


def describe_reconciliation_verification(state: dict) -> str:
    """The step-9 measurement in one sentence, the same in the record's run
    notes, the step-9 situation and the critic prompt.

    A measured zero is "no read observed", never "read nothing": the
    transcript read detector recognises the Read tool and literal
    cat/head/tail/wc/sed/grep/rg/nl/git-show commands and is not
    exhaustive.

    An unmeasured count names the usage snapshot's `reason` when step 9
    recorded one, and names nothing otherwise: the cause is not always a
    missing transcript, and a state written before 1.130.0 has no reason.
    """
    verification = state.get("reconciliation_verification")
    if not isinstance(verification, dict):
        return "not measured."
    verified = verification.get("verified_concern_count")
    verified_text = (
        f"{verified} verified concern(s)" if isinstance(verified, int)
        else "verified concern count unknown"
    )
    reads = verification.get("repository_reads")
    status = verification.get("status")
    if status == "unmeasured" or not isinstance(reads, int):
        reason = verification.get("reason")
        cause = f" ({reason})" if isinstance(reason, str) and reason else ""
        return f"{verified_text}, repository reads unmeasured{cause}."
    observed = f"{verified_text}, {reads} repository read(s) observed for the reconciliator"
    if status == "unverified":
        return f"{observed} — UNVERIFIED ({RECONCILIATION_UNVERIFIED_CAVEAT})."
    return f"{observed} — verified."


def read_change_purpose(output_dir: str) -> Optional[dict]:
    """The parsed `change_purpose` artifact, or None when it cannot be read.

    Parsed wherever it is needed rather than cached in state, because the
    orchestrator may edit the file between steps.
    """
    try:
        text = artifact_path(output_dir, "change_purpose").read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        return None
    return parse_change_purpose(text)


def safe_dispatch_string(value: Any) -> Optional[str]:
    """Return a dispatch scalar only when it is a string."""
    return value if isinstance(value, str) else None


def recorded_model_tier(host: Any, tier: Any) -> Any:
    """The model tier a run records for an agent: `tier`, or None on Codex.

    Registry tiers (`sonnet`, `opus`, `haiku`, `inherit`) name Claude Code
    models and never map to another host, so on a Codex run they would say
    a reviewer ran on a model it never touched: a real Codex run recorded
    14 sonnet and 4 opus reviewers while every one ran on a Codex model.
    `host` is the run's recorded host; an unrecorded one (every run before
    1.130.0) reads as Claude Code and keeps its tier.
    """
    return None if host == HOST_CODEX else tier


def safe_dispatch_signal(value: Any) -> Optional[str]:
    """One planner signal from the closed vocabulary, or None."""
    return value if isinstance(value, str) and value in DISPATCH_SIGNALS else None


HOST_CONTEXT_ENTRY_FIELDS = (
    "name", "kind", "source", "version", "commit", "refreshed",
    "declared_minimum",
)
HOST_CONTEXT_UNRESOLVED_FIELDS = ("name", "reason", "version")


def _string_or_none(value: Any) -> Optional[str]:
    """A declared host scalar, or None when the resolver recorded no string."""
    return value if isinstance(value, str) else None


def project_host_entry(entry: dict) -> dict:
    """One resolved host as the declared path-free fields, nothing else.

    The resolver's entry carries a local path and free-form notes; every
    consumer that names the host — the reviewer prompt, the step-3 briefing,
    the record, telemetry — reads this projection so they cannot disagree.
    A branch name is never projected: the commit identifies a checkout, and
    a personal branch's name would otherwise reach the shared manifest.
    """
    notes = entry.get("notes")
    notes = notes if isinstance(notes, dict) else {}
    fields = {
        **{key: entry.get(key) for key in ("name", "kind", "source", "version")},
        "commit": notes.get("commit"),
        "refreshed": entry.get("version_freshness"),
        "declared_minimum": notes.get("declared_minimum"),
    }
    return {
        key: _string_or_none(fields[key])
        for key in HOST_CONTEXT_ENTRY_FIELDS
    }


def host_identity_phrase(entry: dict, quote=str) -> str:
    """The identity a run verified a host against, worded once.

    `entry` is a projected host (`project_host_entry`). An unknown version or
    commit is said to be unknown; a commit is shortened to twelve characters
    and a refresh to its date. `quote` lets a prompt renderer wrap each
    repo-derived value as a JSON string literal.
    """
    parts = [
        f"version {quote(entry['version'])}" if entry.get("version") else "version unknown",
    ]
    if entry.get("commit"):
        parts.append(f"commit {quote(str(entry['commit'])[:12])}")
    else:
        parts.append("commit unknown")
    if entry.get("refreshed"):
        parts.append(f"refreshed {quote(str(entry['refreshed'])[:10])}")
    phrase = ", ".join(parts)
    if entry.get("declared_minimum"):
        phrase += f"; the repository declares it requires {quote(entry['declared_minimum'])}"
    return phrase


def summarize_host_context(manifest: Optional[dict]) -> Optional[dict]:
    """The one path-free projection for the record and telemetry.

    A non-object is unmeasured; an empty object records that nothing was
    resolved. Rebuild only declared scalar fields, never raw resolver notes.
    """
    if not isinstance(manifest, dict):
        return None
    entries = manifest.get("resolved")
    resolved = [
        project_host_entry(entry)
        for entry in (entries if isinstance(entries, list) else [])
        if isinstance(entry, dict)
    ]
    entries = manifest.get("unresolved")
    unresolved = [
        {key: _string_or_none(item.get(key))
         for key in HOST_CONTEXT_UNRESOLVED_FIELDS}
        for item in (entries if isinstance(entries, list) else [])
        if isinstance(item, dict)
    ]
    banner = manifest.get("banner")
    banner = banner if isinstance(banner, dict) else {}
    diagnostics = manifest.get("diagnostics")
    diagnostics = diagnostics if isinstance(diagnostics, dict) else {}
    provided = diagnostics.get("self_provided")
    return {
        "resolved": resolved,
        "unresolved": unresolved,
        "banner_reason": _string_or_none(banner.get("reason")),
        "self_provided": [
            name for name in (provided if isinstance(provided, list) else [])
            if isinstance(name, str)
        ],
        "scan_roots": safe_nonnegative_int(diagnostics.get("scan_roots")),
    }


def build_host_context_manifest(output_dir: str) -> Optional[dict]:
    """Project the review context's host manifest, preserving absence."""
    context = read_artifact_file(output_dir, "review_context") or {}
    return summarize_host_context(context.get("host_context"))


def safe_nonnegative_int(value: Any) -> Optional[int]:
    """One non-negative whole number, or None when it was not measured.

    Shared by every manifest field whose absent-measurement value is None
    rather than 0 — agent totals and millisecond spans alike. This was two
    byte-identical private helpers in this same module, one of them named
    for a count while returning a duration.

    None must survive as itself: a stalled synthesis agent has no
    duration, and substituting 0 would publish "finished instantly" for a
    phase that never finished, exactly as a zeroed agent total would
    publish "measured none" for a run that measured nothing.
    """
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        return None
    return value


def safe_dispatch_strings(value: Any) -> List[str]:
    """Allowlist a list of planner-produced string signals or checks."""
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, str)]


def is_dispatched(status: Any) -> bool:
    """Return whether one supported plan status dispatches an agent."""
    return isinstance(status, str) and status in DISPATCHED_STATUSES


def inspect_dispatch_plan(output_dir: str, artifact_key: str) -> dict:
    """Read a plan into safe list and index views with validity metadata."""
    result = {
        "available": False,
        "plan": {},
        "entries": [],
        "index": {},
        "duplicates": [],
    }
    try:
        plan = load_dispatch_plan(artifact_path(output_dir, artifact_key))
    except (OSError, ValueError):
        return result
    valid_entries = plan["agents"]

    names = []
    for agent in valid_entries:
        name = agent.get("name")
        if not isinstance(name, str) or not AGENT_NAME_RE.fullmatch(name):
            return result
        names.append(name)

    counts = Counter(names)
    duplicates = sorted(name for name, count in counts.items() if count > 1)
    result.update({
        "available": True,
        "plan": plan,
        "entries": valid_entries,
        "index": (
            {}
            if duplicates
            else {agent["name"]: agent for agent in valid_entries}
        ),
        "duplicates": duplicates,
    })
    return result


def registry_dispatch_metadata() -> Dict[str, dict]:
    """Load safe static routing metadata from the adjacent agent registry."""
    path = os.path.join(os.path.dirname(__file__), "agent_registry.json")
    try:
        with open(path) as source:
            registry = json.load(source)
        agents = registry.get("agents", {})
        return agents if isinstance(agents, dict) else {}
    except (OSError, json.JSONDecodeError, TypeError, ValueError):
        return {}


def planner_signals(plan: dict, name: str, agent: dict) -> List[str]:
    """Select deterministic planner signals without copying arbitrary fields."""
    prefix = f"{name}:"
    top_level = plan.get("agent_signals", [])
    if isinstance(top_level, list):
        matched = [
            signal
            for signal in top_level
            if isinstance(signal, str) and signal.startswith(prefix)
        ]
        if matched:
            return matched

    reason = safe_dispatch_string(agent.get("reason"))
    return [reason] if reason else []


def build_dispatch_manifest(
    output_dir: str, final_info: dict, host: Optional[str] = None
) -> dict:
    """Compare the deterministic plan with main-orchestrator adjustments.

    `host` is the run's recorded host; each agent's `model_tier` passes
    through `recorded_model_tier()`.
    """
    initial_info = inspect_dispatch_plan(output_dir, "dispatch_plan_initial")

    initial_available = initial_info["available"]
    final_available = final_info["available"]
    duplicate_names = {}
    invalid_reasons = []
    if not initial_available:
        invalid_reasons.append("planner_baseline_unavailable")
    if not final_available:
        invalid_reasons.append("final_plan_unavailable")
    if initial_info["duplicates"]:
        duplicate_names["planner_baseline"] = initial_info["duplicates"]
        invalid_reasons.append("planner_baseline_duplicate_agents")
    if final_info["duplicates"]:
        duplicate_names["final_plan"] = final_info["duplicates"]
        invalid_reasons.append("final_plan_duplicate_agents")

    agent_sets_match = True
    if (
        initial_available
        and final_available
        and not initial_info["duplicates"]
        and not final_info["duplicates"]
    ):
        agent_sets_match = (
            set(initial_info["index"]) == set(final_info["index"])
        )
        if not agent_sets_match:
            invalid_reasons.append("dispatch_agent_set_mismatch")

    comparison_available = (
        initial_available
        and final_available
        and not initial_info["duplicates"]
        and not final_info["duplicates"]
        and agent_sets_match
    )
    planner_entries = (
        initial_info["entries"]
        if initial_available
        else final_info["entries"] if final_available else []
    )
    result = {
        "planner_baseline_available": initial_available,
        "final_plan_available": final_available,
        "comparison_available": comparison_available,
        "planner_candidate_count": sum(
            is_dispatched(agent.get("status"))
            for agent in planner_entries
        ),
        "final_dispatch_count": sum(
            is_dispatched(agent.get("status"))
            for agent in final_info["entries"]
        ),
        "adjustment_counts": {
            "added": 0,
            "removed": 0,
            "unchanged": 0,
        },
        "invalid_reason_codes": invalid_reasons,
        "agents": {},
    }
    if duplicate_names:
        result["duplicate_agent_names"] = duplicate_names
    if invalid_reasons == ["dispatch_agent_set_mismatch"]:
        result["plan_projections"] = {
            "planner_baseline": {
                name: initial_info["index"][name]["status"]
                for name in sorted(initial_info["index"])
            },
            "final_plan": {
                name: final_info["index"][name]["status"]
                for name in sorted(final_info["index"])
            },
        }

    if (
        not final_available
        or initial_info["duplicates"]
        or final_info["duplicates"]
        or not agent_sets_match
    ):
        return result

    if initial_available:
        initial_plan = initial_info["plan"]
        initial_agents = initial_info["index"]
    else:
        # Required legacy projection: without a usable baseline, show the
        # final plan as unchanged while comparison_available remains false.
        initial_plan = final_info["plan"]
        initial_agents = final_info["index"]
    final_agents = final_info["index"]

    registry = registry_dispatch_metadata()
    decisions = {}

    for name in sorted(set(initial_agents) | set(final_agents)):
        initial = initial_agents.get(name, {})
        final = final_agents.get(name, {})
        initial_status = safe_dispatch_string(initial.get("status"))
        final_status = safe_dispatch_string(final.get("status"))
        initially_dispatched = is_dispatched(initial_status)
        finally_dispatched = is_dispatched(final_status)

        if initially_dispatched == finally_dispatched:
            change = "unchanged"
        elif finally_dispatched:
            change = "added"
        else:
            change = "removed"
        result["adjustment_counts"][change] += 1

        registry_agent = registry.get(name, {})
        if not isinstance(registry_agent, dict):
            registry_agent = {}
        configured_planner_checks = safe_dispatch_strings(
            registry_agent.get("triage_checks")
        )

        decisions[name] = {
            "domain": (
                safe_dispatch_string(initial.get("domain"))
                or safe_dispatch_string(final.get("domain"))
            ),
            "initial_status": initial_status,
            "initial_reason": safe_dispatch_string(initial.get("reason")),
            "final_status": final_status,
            "final_reason": safe_dispatch_string(final.get("reason")),
            "initial_signal": safe_dispatch_signal(initial.get("signal")),
            "final_signal": (
                SIGNAL_OVERRIDE
                if final_status in (DISPATCH_OVERRIDE, SKIPPED_OVERRIDE)
                else safe_dispatch_signal(final.get("signal"))
            ),
            "planner_signals": planner_signals(
                initial_plan, name, initial
            ),
            "configured_planner_checks": configured_planner_checks,
            "model_tier": recorded_model_tier(host, (
                safe_dispatch_string(initial.get("model_tier"))
                or safe_dispatch_string(final.get("model_tier"))
                # Repo-contributed reviewer entries carry their explicit
                # model override under "model" (the adapter dispatch
                # contract step 6 honors) and have no registry entry to
                # fall back to — without this their requested tier is
                # omitted from dispatch telemetry.
                or safe_dispatch_string(initial.get("model"))
                or safe_dispatch_string(final.get("model"))
                or safe_dispatch_string(registry_agent.get("model_tier"))
            )),
            "declared_model": (
                safe_dispatch_string(initial.get("declared_model"))
                or safe_dispatch_string(final.get("declared_model"))
            ),
            "adjustment_reason": safe_dispatch_string(
                final.get(OVERRIDE_REASON_KEY)
            ),
            "change": change,
        }

    result["agents"] = decisions
    return result


def _load_final_review(output_dir: str, agent: str) -> Optional[Dict]:
    """One dispatched agent's finalized review, or None if it has none.

    The document carries `review_claimable_files` itself — finalization
    derived it from this reviewer's own assignment sidecar and
    `_validate_review` compared the two field for field — so a finalized
    agent needs the sidecar opened not at all. Reading both was two opens
    per dispatched agent per manifest build, of two files that a validator
    had already proven to agree.
    """
    reviewer = derive_reviewer_name(agent)
    try:
        return load_review_document(
            review_paths(output_dir, reviewer).final, reviewer
        )
    except ValueError:
        return None


def _load_review_claimable_file_count(
    output_dir: str, agent: str
) -> Optional[int]:
    """Read the authoritative review-claimable file count."""
    reviewer = derive_reviewer_name(agent)
    data = _read_json_path(review_paths(output_dir, reviewer).assignment)
    if data is None:
        return None
    try:
        reviewed_files = derive_reviewed_files(data, [], reviewer=reviewer)
    except ReviewAssignmentError:
        return None
    if reviewed_files.agent_name != agent:
        return None
    return len(reviewed_files.review_claimable_files)


def _load_agent_reviewed_files(
    output_dir: str, agent: str
) -> Optional[Tuple[List[str], List[str]]]:
    """Return (claimed, unclaimed) from one finalized review, or None.

    Finalization already proved these two lists a coherent partition of the
    reviewer's claimable set (`validate_review_document`), so the document
    is read, not re-derived: a second derivation from the assignment
    sidecar could only ever disagree with the artifact it describes.

    `reconciliation_context.load_agent_reviews` reads the same files for
    the findings payload through its own path and failure policy — it
    reports malformed output on stderr and skips it, which is not what
    run-level file review wants.
    """
    data = _load_final_review(output_dir, agent)
    if data is None:
        return None
    return data["reviewed_file_claims"], data["unclaimed_review_files"]


# Every file-carrying list a scope summary sidecar can hold
# (`agent/scope.py::write_scope_summary`). Their union is "every changed
# file that reached at least one reviewer's scope in any form", which is
# what `unscoped_files` is the complement of. Adding a list to the sidecar
# without adding it here would silently reclassify covered files as
# never-scoped.
#
# `routing_files` is the only one written in every scope mode, and it is why
# the union is trustworthy at all: a `--base-ref-only` or `--summary` agent
# (patterns-reviewer by registry config; any reviewer on a 100+-file PR by
# protocol) never fetches a diff, so its other three lists are legitimately
# empty and every file it owned used to look unowned.
_REQUIRED_SCOPE_SUMMARY_LISTS = (
    "inline_diff_files",
    "review_claimable_files",
    "list_only_files",
    "routing_files",
)


def _unscoped_files(
    changed_files: Optional[List[str]],
    scoped_anywhere: set,
) -> Optional[List[str]]:
    """Changed files no reviewer's scope contained, or None if unmeasured.

    Both sides of the subtraction go through
    ``git_paths.normalize_repo_paths`` — the one repo-path grammar the run
    manifest's assignment builder already uses — because the two producers
    quote differently: scope sidecars run ``-c core.quotepath=false`` and
    emit ``src/café.php``, while ``context.py``'s plain
    ``git diff --name-only`` emits ``"src/caf\303\251.php"``. Subtracting
    one alphabet from the other publishes fully reviewed non-ASCII files as
    reviewed by no one, inside a report block the orchestrator is now
    forbidden to correct.

    ``strict=True`` on the changed side: a path this grammar cannot make
    safe leaves the whole population unmeasured (``None``) rather than
    quietly shrinking it, because a shrunken set here reads as a cleaner
    review than the run earned.

    An EMPTY changed-file list is unmeasured too, not measured-and-zero.
    A review of zero changed files does not exist, while a run whose file
    list never reached the builder very much does: orchestration.py always
    passes ``--changed-files`` and passes ``""`` when the review context
    carries no CSV. One rule — no list means nothing was measured — is what
    keeps that failure from publishing ``unscoped_files: []``, a clean
    coverage bill for a population nothing looked at.
    """
    if not changed_files:
        return None
    normalized = normalize_repo_paths(changed_files, strict=True)
    if normalized is None:
        return None
    return sorted(set(normalized) - scoped_anywhere)


def _override_orphaned_files(
    unscoped: Optional[List[str]],
    override_orphans: Optional[Dict[str, List[str]]],
) -> Optional[Dict[str, List[str]]]:
    if unscoped is None or not isinstance(override_orphans, dict):
        return None
    unscoped_set = set(unscoped)
    return {
        path: sorted(agents)
        for path, agents in sorted(override_orphans.items())
        if path in unscoped_set and isinstance(agents, list)
    }


def planner_excluded_files(
    changed: List[str], reviewable: List[str]
) -> Optional[List[str]]:
    """Changed files the planner excluded by design — `agent/scope.py`'s
    NOISE_PATTERNS: lock files, binaries, vendored and generated paths.

    The one subtraction behind both the assignment manifest's
    `file_exclusions` and `file_review`'s `noise_filtered_files`. Both
    inputs are already-normalized repo-relative lists; the dispatch
    plan's `changed_files` is the reviewable set, so an EMPTY list is a
    measured "nothing reviewable". None when the plan list is not a
    subset of the changed list, which means the two inputs did not
    describe the same range and the subtraction would be a lie.
    """
    changed_set = set(changed)
    reviewable_set = set(reviewable)
    if not reviewable_set.issubset(changed_set):
        return None
    return sorted(changed_set - reviewable_set)


def _noise_filtered_files(
    changed_files: Optional[List[str]],
    reviewable_files: Optional[List[str]],
) -> Optional[List[str]]:
    """`planner_excluded_files` over `file_review`'s raw inputs, or None
    when either population was not measured (an absent plan, unlike an
    empty one)."""
    if not changed_files or reviewable_files is None:
        return None
    changed = normalize_repo_paths(changed_files, strict=True)
    reviewable = normalize_repo_paths(reviewable_files, strict=True)
    if changed is None or reviewable is None:
        return None
    return planner_excluded_files(changed, reviewable)


def aggregate_file_review(
    output_dir: str,
    changed_files: Optional[List[str]] = None,
    reviewable_files: Optional[List[str]] = None,
    override_orphans: Optional[Dict[str, List[str]]] = None,
) -> Optional[Dict[str, Any]]:
    """Aggregate per-agent scope summaries into the run-level file review.

    Reads `SCOPE_SUMMARY_SCHEMA` scope sidecars under each reviewer directory, carries inline-diff
    receipt by file, and takes each reviewer's claimed and unclaimed files
    from its finalized review document. An agent that never finalized one
    keeps every review-claimable path its summary reported visible as
    unclaimed. When ``changed_files`` is supplied, ``unscoped_files`` is its
    complement against every path any scope summary mentions; it stays None
    when that population was not measured. When ``reviewable_files`` (the
    dispatch plan's noise-filtered list) is supplied too,
    ``noise_filtered_files`` is the changed files the planner excluded by
    design, so the renderer can keep them out of the gap count; None when
    unmeasured.

    Returns None when no summaries exist (pre-sidecar runs) so callers can
    distinguish "no data" from "no gaps".

    Lives beside `build_assignment_manifest`, which answers the same
    question — which changed files no agent's scope contained — from
    dispatch-time evidence over a different population. See that
    builder's DIVERGENCE NOTE before "reconciling" the two numbers.
    """
    inline: Dict[str, set] = {}
    claimable_by_agent: Dict[str, set] = {}
    # Distinct agent NAMES, not summary files: three reviewers ship a
    # second `-config-ops` sidecar, so counting files reported 22 agents
    # for a 19-agent run. Both of an agent's sidecars derive the same name
    # through the rsplit below, so the set collapses them.
    reporting_agents: set = set()
    # Sidecar paths, normalized through the ONE shared repo-path grammar
    # (`git_paths.normalize_repo_paths`) rather than compared raw. The
    # `unscoped_files` set difference below is subtraction between two
    # producers with different quoting settings — the sidecars run
    # `-c core.quotepath=false`, `context.py` does not — so raw arithmetic
    # reports `"src/caf\303\251.php"` and `src/café.php` as different
    # files and publishes a fully reviewed non-ASCII file as reviewed by
    # nobody. Non-strict here: one junk sidecar entry must not void an
    # agent's whole contribution, and dropping it can only over-report a
    # gap, never hide one.
    scoped_anywhere: set = set()
    reviewers_root = os.path.join(output_dir, REVIEWERS_SUBDIR)
    try:
        reviewer_entries = sorted(os.scandir(reviewers_root), key=lambda e: e.name)
    except OSError:
        return None
    for reviewer_entry in reviewer_entries:
        if not reviewer_entry.is_dir():
            continue
        agent = reviewer_entry.name
        try:
            entries = sorted(os.scandir(reviewer_entry.path), key=lambda e: e.name)
        except OSError:
            continue
        for entry in entries:
            name = entry.name
            if not is_scope_summary_name(name):
                continue
            try:
                with open(entry.path, "r", encoding="utf-8") as f:
                    data = json.load(f)
            except (OSError, json.JSONDecodeError):
                continue
            # The one schema this run's own producer writes. A sidecar at
            # any other is a foreign or stale shape whose lists this
            # function cannot vouch for; skipping it leaves the section
            # unmeasured, which is honest, where reading it would report a
            # coverage number from fields nobody guaranteed.
            if (
                not isinstance(data, dict)
                or data.get("schema") != SCOPE_SUMMARY_SCHEMA
            ):
                continue
            if any(
                not isinstance(data.get(key), list)
                for key in _REQUIRED_SCOPE_SUMMARY_LISTS
            ):
                continue
            reporting_agents.add(agent)
            # `routing_files` is the producer's own union of the other three
            # plus `in_scope_files` (see `agent/scope.py`), so unioning it
            # alone is the same set — the schema gate above already proved all
            # four are lists.
            scoped_anywhere.update(
                normalize_repo_paths(data["routing_files"]) or []
            )
            for f_path in data["inline_diff_files"]:
                if isinstance(f_path, str):
                    inline.setdefault(f_path, set()).add(agent)
            for f_path in data["review_claimable_files"]:
                if isinstance(f_path, str):
                    claimable_by_agent.setdefault(agent, set()).add(f_path)
    if not reporting_agents:
        return None

    claimed: Dict[str, set] = {}
    unclaimed: Dict[str, set] = {}
    for agent in reporting_agents:
        reviewed_files = _load_agent_reviewed_files(output_dir, agent)
        if reviewed_files is None:
            # Same partition the assignment applies
            # (`bootstrap.partition_scope_paths`): a path inline in one
            # domain's sidecar and claimable in another's is inline. Without
            # the subtraction the record lists one reviewer as both having
            # received the file and never having reviewed it.
            inline_here = {
                f_path for f_path, agents in inline.items() if agent in agents
            }
            for f_path in claimable_by_agent.get(agent, set()) - inline_here:
                unclaimed.setdefault(f_path, set()).add(agent)
            continue
        claimed_paths, unclaimed_paths = reviewed_files
        for f_path in claimed_paths:
            claimed.setdefault(f_path, set()).add(agent)
        for f_path in unclaimed_paths:
            unclaimed.setdefault(f_path, set()).add(agent)

    unscoped = _unscoped_files(changed_files, scoped_anywhere)
    return {
        # Distinct reviewers that produced at least one scope summary, not
        # summary files aggregated — an agent with a primary and a
        # secondary-domain sidecar is one agent.
        "scope_reporting_agent_count": len(reporting_agents),
        # Changed files no reviewer's scope contained in any form — see
        # `_unscoped_files` for the subtraction and its path grammar. NOT
        # the same measurement as the run manifest's
        # `assignment.unassigned_reviewable_files`: different population
        # (full changed set vs. noise-filtered `reviewable`) over
        # different evidence (runtime sidecars vs. dispatch-time SCOPE
        # events), so the two numbers legitimately differ. The full
        # divergence note lives at the one other site, this module's
        # `UNASSIGNED_REVIEWABLE_FILES` key; read it before "reconciling"
        # the two.
        "unscoped_files": unscoped,
        # The subset of `unscoped_files` the planner excluded by design.
        # Kept as its own key rather than subtracted: `unscoped_files`
        # keeps meaning "no scope contained it", which every consumer
        # already reads, and the renderer does the split.
        "noise_filtered_files": _noise_filtered_files(
            changed_files, reviewable_files
        ),
        # The subset of `unscoped_files` an orchestrator skip left with no
        # reviewer, each mapped to the skipped agents whose scope alone
        # matched it (`dispatch_adjust.py` measures that at skip time).
        # Restricted to the unscoped population, so a file another
        # reviewer did receive is never reported as orphaned; None when
        # either side is unmeasured.
        "override_orphaned_files": _override_orphaned_files(unscoped, override_orphans),
        "agents_receiving_inline_diff_by_file": {
            f: sorted(a) for f, a in sorted(inline.items())
        },
        "agents_claiming_review_by_file": {
            f: sorted(a) for f, a in sorted(claimed.items())
        },
        "agents_with_unclaimed_review_by_file": {
            f: sorted(a) for f, a in sorted(unclaimed.items())
        },
    }


def build_assignment_manifest(
    output_dir: str,
    events: List[dict],
    context: Optional[dict],
    repo_path: str,
    final_info: dict,
) -> Optional[dict]:
    """Build the descriptive generated-scope assignment from durable inputs."""
    try:
        if not isinstance(context, dict):
            return None
        context_git = context.get("git")
        if not isinstance(context_git, dict):
            return None
        changed = normalize_repo_paths(
            context_git.get("changed_files"),
            repo_path=repo_path,
            strict=True,
        )

        if not final_info["available"] or final_info["duplicates"]:
            return None
        reviewable = normalize_repo_paths(
            final_info["plan"].get("changed_files"),
            repo_path=repo_path,
            strict=True,
        )
        if changed is None or reviewable is None:
            return None

        excluded = planner_excluded_files(changed, reviewable)
        if excluded is None:
            return None
        changed_set = set(changed)
        reviewable_set = set(reviewable)

        final_agents = final_info["index"]
        if any(
            not isinstance(agent.get("status"), str)
            for agent in final_agents.values()
        ):
            return None

        by_agent_sets: Dict[str, set[str]] = {}
        for event in events:
            if event.get("event") != "agent_start":
                continue
            name = event.get("agent")
            final_agent = final_agents.get(name)
            if not final_agent or not is_dispatched(
                final_agent.get("status")
            ):
                continue
            scope = event.get("scope")
            if not isinstance(scope, dict) or not isinstance(
                scope.get("paths"), list
            ):
                return None
            scope_paths = normalize_repo_paths(
                scope["paths"],
                repo_path=repo_path,
                strict=True,
                normalize_backslash_separators=False,
                decode_git_quoted=False,
            )
            if scope_paths is None:
                return None
            by_agent_sets.setdefault(name, set()).update(
                path for path in scope_paths if path in changed_set
            )

        assigned_files_by_agent = {
            name: sorted(paths)
            for name, paths in sorted(by_agent_sets.items())
        }
        assigned_set = reviewable_set.intersection(
            path for paths in by_agent_sets.values() for path in paths
        )

        # Positive-claim/gap populations for review-claimable files. A finalized
        # agent answers both questions from its own review document — the
        # claim counts and the claimable list all come off that one read,
        # because finalization derived the claimable list from the
        # assignment sidecar and validated the two against each other. The
        # sidecar is opened only for an agent with no usable final, which
        # is the one case the document cannot answer. Neither map is
        # derived from the events already folded into by_agent above,
        # which carry generated SCOPE (assigned files), not reviewed
        # files. Both default to {} (measured, zero reviewers), never
        # omitted, once this builder runs at all; only a run whose
        # manifest predates this feature lacks the keys entirely (see
        # `_load_final_review`'s contract).
        reviewed_files_by_agent: Dict[str, Dict[str, int]] = {}
        review_claimable_file_count_by_agent: Dict[str, int] = {}
        for name in sorted(final_agents):
            if not is_dispatched(final_agents[name].get("status")):
                continue
            review = _load_final_review(output_dir, name)
            if review is not None:
                reviewed_files_by_agent[name] = {
                    "reviewed_file_claim_count": len(
                        review["reviewed_file_claims"]
                    ),
                    "unclaimed_review_file_count": len(
                        review["unclaimed_review_files"]
                    ),
                }
                review_claimable_file_count_by_agent[name] = len(
                    review["review_claimable_files"]
                )
                continue
            claimable_count = _load_review_claimable_file_count(
                output_dir, name
            )
            if claimable_count is not None:
                review_claimable_file_count_by_agent[name] = claimable_count

        return {
            CHANGED_FILES: changed,
            REVIEWABLE_FILES: reviewable,
            ASSIGNED_FILES_BY_AGENT: assigned_files_by_agent,
            ASSIGNED_FILES: sorted(assigned_set),
            FILE_EXCLUSIONS: [
                {"path": path, "reason": "noise_filtered"} for path in excluded
            ],
            # DIVERGENCE NOTE — this is NOT the same measurement as the
            # `unscoped_files` that this module's `aggregate_file_review()`
            # publishes into the run's `file_review`, and the two
            # legitimately disagree (a field
            # run read 2 here and 5 there). Both answer "which changed
            # files did no agent's scope contain", from different evidence
            # over different populations:
            #   * here — population `reviewable_files` (`changed_files` MINUS
            #     noise-filtered), evidence the dispatch-time `agent_start`
            #     SCOPE events of agents whose final status is dispatched.
            #     It must exactly partition `reviewable_files` with
            #     `assigned_files` (`sanitize.py` enforces the partition),
            #     so noise-filtered files can never appear here — they are
            #     reported under `file_exclusions` instead.
            #   * there — population the full `changed_files` list,
            #     evidence the runtime reviewer scope sidecars an
            #     agent writes when it actually runs. Noise-filtered and
            #     domain-unmatched files DO appear there, and an agent that
            #     was dispatched but died before writing a sidecar leaves
            #     its files unscoped there while they stay assigned here.
            # Keep both. This one is the plan-vs-changed measurement the
            # metrics partition depends on; that one is the did-anyone-
            # actually-see-it measurement the review report must confess.
            UNASSIGNED_REVIEWABLE_FILES: sorted(
                reviewable_set - assigned_set
            ),
            "reviewed_files_by_agent": reviewed_files_by_agent,
            "review_claimable_file_count_by_agent": (
                review_claimable_file_count_by_agent
            ),
            "semantics": "generated_scope_not_proof_of_model_read",
        }
    except Exception as err:  # noqa: BLE001 — best-effort by design
        # The explicit `return None` paths above are legitimate absence
        # (context/plan shape, subset, agent-status invariants) and stay
        # silent — that is normal operation, not a defect. Only a genuine
        # builder bug reaches here, and it must not be indistinguishable
        # from those legitimate paths, so it is surfaced on stderr before
        # falling back to the same fail-open `None`.
        print(
            f"assignment manifest build failed for {output_dir}: {err}",
            file=sys.stderr,
        )
        return None


def build_dependency_refresh_manifest(output_dir: str):
    """Project request state, precheck refusal, and the canonical report."""
    config = read_artifact_file(output_dir, "run_config") or {}
    requested = config.get("refresh_dependencies") is True
    report = load_dependency_refresh_report(output_dir)
    state = read_artifact_file(output_dir, "pipeline_state") or {}
    precheck = state.get("dependency_refresh_precheck")
    if not requested and report is None and not isinstance(precheck, dict):
        return None
    result = {"requested": requested, "reported": report is not None}

    if isinstance(precheck, dict):
        precheck_dirty = precheck.get("tracked_files_dirty")
        if precheck_dirty is not False:
            dirty_files = precheck.get("dirty_files")
            result["precheck"] = {
                "tracked_files_dirty": (
                    precheck_dirty
                    if isinstance(precheck_dirty, bool) else None
                ),
                "dirty_files": [
                    path[:_MAX_DIRTY_FILE_CHARS]
                    for path in (
                        dirty_files[:_MAX_DIRTY_FILES]
                        if isinstance(dirty_files, list) else []
                    )
                    if isinstance(path, str)
                ],
            }

    if report is not None:
        result.update({
            "status": report["status"],
            "commands": [dict(command) for command in report["commands"]],
            "tracked_files_dirty": report["tracked_files_dirty"],
            "dirty_files": list(report["dirty_files"]),
        })

    return result


def _validated_derived_markdown_outcome(outcome: Any) -> Optional[dict]:
    """Validate one written/expected/status derived-Markdown outcome.

    Shared by `build_reviewer_markdown_manifest` (step 8's per-reviewer
    `reviewers/<reviewer>/review.md`) and `build_findings_markdown_manifest` (steps
    9 and 11's ledger Markdown) — both record the exact same
    ran/written/expected/status shape in pipeline state
    (`_record_findings_markdown` in orchestration.py mirrors the shape
    the reviewer-Markdown seam already used), so one validator covers
    both families instead of restating the same checks twice.
    """
    if not isinstance(outcome, dict):
        return None

    ran = outcome.get("ran")
    written = outcome.get("written")
    expected = outcome.get("expected")
    status = outcome.get("status")
    if (
        not isinstance(ran, bool)
        or not isinstance(written, int)
        or isinstance(written, bool)
        or written < 0
        or not isinstance(expected, int)
        or isinstance(expected, bool)
        or expected < 0
        or status not in _DERIVED_MARKDOWN_STATUSES
        or (ran and status == "not_run")
        or (not ran and status != "not_run")
        or (status == "complete" and written != expected)
    ):
        return None

    return {
        "ran": ran,
        "written": written,
        "expected": expected,
        "status": status,
    }


def build_reviewer_markdown_manifest(output_dir: str) -> Optional[dict]:
    """Project the script-owned reviewer-Markdown outcome into the manifest."""
    state = read_artifact_file(output_dir, "pipeline_state")
    outcome = state.get("reviewer_markdown") if state is not None else None
    return _validated_derived_markdown_outcome(outcome)


def build_findings_markdown_manifest(output_dir: str) -> Optional[dict]:
    """Project the script-owned findings-Markdown outcome into the manifest.

    `reviewer_markdown`'s sibling: `state["findings_markdown"]` records
    steps 9 and 11's render of the ledger Markdown
    (`_record_findings_markdown` in orchestration.py), in the same shape
    this shares a validator with.
    """
    state = read_artifact_file(output_dir, "pipeline_state")
    outcome = state.get("findings_markdown") if state is not None else None
    return _validated_derived_markdown_outcome(outcome)


def build_worktree_hygiene_manifest(output_dir: str) -> Optional[dict]:
    """Project the step-11 worktree-hygiene artifact into the manifest.

    None means the run never measured hygiene — the artifact is absent or
    unreadable, as on an older run or one whose step 11 never reached the
    check. That is a different fact from a measured result whose status is
    itself "unknown" (the check ran but had no verified baseline to compare
    against), which projects as a section like any other outcome.

    The entry lists are the raw porcelain lines the check collected, so
    they are filtered to strings and every field falls back to the
    artifact's own absent-measurement values rather than to a fabricated
    one: an unrecognizable status reads as "unknown", never as "clean".
    """
    data = read_artifact_file(output_dir, "worktree_hygiene")
    if data is None:
        return None

    def entries(key: str) -> List[str]:
        value = data.get(key)
        if not isinstance(value, list):
            return []
        return [entry for entry in value if isinstance(entry, str)]

    status = data.get("status")
    captured_at = data.get("baseline_captured_at")
    return {
        "status": (
            status
            if isinstance(status, str) and status in _WORKTREE_HYGIENE_STATUSES
            else "unknown"
        ),
        "new_files": entries("new_files"),
        "changed_files": entries("changed_files"),
        "probe_residue_removed": entries("probe_residue_removed"),
        "baseline_captured_at": (
            captured_at if isinstance(captured_at, str) else None
        ),
    }


def build_synthesis_agents_manifest(output_dir: str) -> Optional[dict]:
    """Project the reconciliator/critic lifecycle into the manifest.

    A DISTINCT family from the reviewer lifecycle in `manifest["agents"]`,
    deliberately: those two agents are never in the final dispatch plan, never
    run `agent/bootstrap.py`, and never write a reviewer-directory final, so
    folding them into the reviewer projection would corrupt every count
    downstream of it (the 19/19 completion ratio, the incomplete multiset,
    the per-agent dispatch comparison). They are measured beside it.

    None means the run never measured synthesis agents — the artifact is
    absent, unreadable, or announces a schema this builder cannot vouch
    for, as on any run predating this feature. That is a different fact
    from a measured run with an empty `agents` list (finalize looked and
    found no dispatch markers), and a consumer must never be able to read
    the first as a zero-duration phase.

    Every field falls back to the artifact's own absent-measurement value.
    `stalled` in particular is true only when the artifact says exactly
    True: a stall is an accusation against the run, and an unreadable flag
    does not license one.
    """
    data = read_artifact_file(output_dir, "synthesis_agents")
    if data is None:
        return None
    schema = data.get("schema")
    if (
        isinstance(schema, bool)
        or schema != _SUPPORTED_SYNTHESIS_LIFECYCLE_SCHEMA
    ):
        return None

    raw_agents = data.get("agents")
    rows: List[dict] = []
    if isinstance(raw_agents, list):
        for row in raw_agents:
            if not isinstance(row, dict) or not isinstance(
                row.get("agent"), str
            ):
                continue
            rows.append({
                "agent": row["agent"],
                # What the agent concluded. It is what makes the duration
                # beside it interpretable — a critic row reading "SKIPPED"
                # measures dispatch to orchestrator-gave-up, an upper
                # bound on a critique that may never have started, so the
                # cohort counts those apart instead of averaging them into
                # a critique duration.
                "verdict": safe_dispatch_string(row.get("verdict")),
                "started_at": safe_dispatch_string(row.get("started_at")),
                # The completion artifact's mtime — the one clock.
                "completed_at": safe_dispatch_string(row.get("completed_at")),
                "duration_ms": safe_nonnegative_int(row.get("duration_ms")),
                "stalled": row.get("stalled") is True,
            })

    # The projection vouches for the row shape it just built, against the
    # producer's single declaration of it. Three modules write this shape;
    # a key added to the producer alone would otherwise vanish here with
    # every test still green.
    assert all(set(row) == set(_SYNTHESIS_ROW_KEYS) for row in rows), (
        "synthesis row projection drifted from synthesis_lifecycle.ROW_KEYS"
    )

    return {
        "finalized": data.get("finalized") is True,
        "agents": rows,
    }


def _safe_usage_map(value: Any) -> Optional[Dict[str, int]]:
    """Return one complete token-usage map, or None for unusable evidence.

    All-or-nothing on purpose: a map missing a field or carrying a
    non-integer count cannot be summed or compared, and filling the hole
    with a zero would publish a fabricated measurement beside real ones.
    That holds for the five counted keys; the reasoning count is optional
    and kept when it is an integer count from 0 to `output_tokens`
    (`usage_maps._reasoning_count`'s rule, mirrored), otherwise left
    out, which marks the map's count missing; it never invalidates the
    five.
    """
    if not isinstance(value, dict):
        return None
    usage: Dict[str, int] = {}
    for field in _USAGE_FIELDS:
        count = value.get(field)
        if not isinstance(count, int) or isinstance(count, bool) or count < 0:
            return None
        usage[field] = count
    reasoning = value.get(_REASONING_USAGE_FIELD)
    if (
        isinstance(reasoning, int)
        and not isinstance(reasoning, bool)
        and 0 <= reasoning <= usage["output_tokens"]
    ):
        usage[_REASONING_USAGE_FIELD] = reasoning
    return usage


def _safe_effort(value: Any) -> Optional[str]:
    """An effort token (`_SAFE_TOKEN`), or None: absent on a snapshot
    written before efforts were recorded, or not recorded at all."""
    return value if isinstance(value, str) and _SAFE_TOKEN.fullmatch(value) else None


def build_usage_manifest(output_dir: str) -> Optional[dict]:
    """Project the step-11 token-usage snapshot into the manifest.

    None means the run never measured usage — the artifact is absent or
    unreadable, as on an older run, a run whose finalize never reached the
    capture, or one whose capture could not write. That is a different
    fact from a snapshot that ran and found nothing to measure (no session
    file of the run could be found or read), which carries availability
    "missing" and projects as a section like any other outcome.

    The two halves keep separate availability labels because their
    warrants differ: every subagent transcript is closed when the snapshot
    is taken, while the orchestrator is measuring its own still-open
    session. Flattening them would let a structurally partial number be
    read as a complete one.

    `window.closed` rides along because "partial" alone is ambiguous on a
    durable surface: an orchestrator half can be partial because the
    capture substituted its own window bound (the run was still open) or
    because the transcript evidence itself was damaged. The 2026-08-19
    field run is that ambiguity made concrete — a CLOSED window whose
    orchestrator half is still partial, from an unresolved tool call.
    Without the flag a reader cannot tell those two runs apart.

    `reason` is the snapshot's own code for why nothing was measured
    (`manifest_unavailable`, a transcript reason, and so on), None when the
    snapshot measured something, predates the key, or records a string
    that is not a reason code (`safe_usage_reason`).

    `orchestrator_effort` and each row's `effort` are the reasoning effort
    the session's responses ran at: one token, `mixed`, or None when none
    recorded one or the snapshot predates the key.
    """
    data = read_artifact_file(output_dir, "usage_snapshot")
    if data is None:
        return None
    schema = data.get("schema")
    if isinstance(schema, bool) or schema != _SUPPORTED_USAGE_SNAPSHOT_SCHEMA:
        return None

    availability = data.get("availability")
    availability = availability if isinstance(availability, dict) else {}

    def state(name: str) -> str:
        value = availability.get(name)
        if isinstance(value, str) and value in _USAGE_AVAILABILITY_STATES:
            return value
        return "missing"

    by_model_raw = data.get("usage_by_model")
    by_model: Dict[str, Dict[str, int]] = {}
    if isinstance(by_model_raw, dict):
        # Keys need no type guard: this dict came out of a JSON object, and
        # JSON object keys are always strings.
        for model, usage in by_model_raw.items():
            safe = _safe_usage_map(usage)
            if safe is not None:
                by_model[model] = safe

    # Whole or None: a snapshot captured before the map existed, or one with
    # a damaged bucket, says nothing about the orchestrator's models.
    orchestrator_by_model_raw = data.get("orchestrator_usage_by_model")
    orchestrator_by_model: Optional[Dict[str, Dict[str, int]]] = None
    if isinstance(orchestrator_by_model_raw, dict):
        orchestrator_by_model = {
            model: _safe_usage_map(usage)
            for model, usage in orchestrator_by_model_raw.items()
        }
        if None in orchestrator_by_model.values():
            orchestrator_by_model = None

    rows_raw = data.get("subagent_usage")
    rows: List[dict] = []
    if isinstance(rows_raw, list):
        for row in rows_raw:
            if not isinstance(row, dict) or not isinstance(
                row.get("agent"), str
            ):
                continue
            model = row.get("model")
            rows.append({
                "agent": row["agent"],
                "model": model if isinstance(model, str) else None,
                "usage": _safe_usage_map(row.get("usage")),
                "tool_calls": safe_nonnegative_int(row.get("tool_calls")),
                "repository_reads": safe_nonnegative_int(
                    row.get("repository_reads")
                ),
                "patch_lines": safe_nonnegative_int(row.get("patch_lines")),
                "patch_lines_read": safe_nonnegative_int(row.get("patch_lines_read")),
                "in_scope_reads": safe_nonnegative_int(row.get("in_scope_reads")),
                "effort": _safe_effort(row.get("effort")),
            })

    counts = data.get("agents_measured")
    counts = counts if isinstance(counts, dict) else {}
    captured_at = data.get("captured_at")
    reason = data.get("reason")
    window = data.get("window")
    window = window if isinstance(window, dict) else {}

    def bound(name: str) -> Optional[str]:
        value = window.get(name)
        return value if isinstance(value, str) else None

    return {
        "captured_at": captured_at if isinstance(captured_at, str) else None,
        "window": {
            "started_at": bound("started_at"),
            "ended_at": bound("ended_at"),
            # Anything but an explicit True reads as a substituted bound.
            # "closed" is the stronger claim — it says the run's own
            # manifest recorded an end — so an unreadable flag must fall to
            # the weaker one, never license the stronger.
            "closed": window.get("closed") is True,
        },
        "availability": {
            "subagents": state("subagents"),
            "orchestrator": state("orchestrator"),
        },
        "reason": safe_usage_reason(reason),
        "agents_measured": {
            "measured": safe_nonnegative_int(counts.get("measured")),
            "expected": safe_nonnegative_int(counts.get("expected")),
        },
        "subagent_totals": _safe_usage_map(data.get("subagent_totals")),
        "orchestrator_usage": _safe_usage_map(data.get("orchestrator_usage")),
        "orchestrator_usage_by_model": orchestrator_by_model,
        "orchestrator_effort": _safe_effort(data.get("orchestrator_effort")),
        "usage_by_model": by_model,
        "by_agent": rows,
    }


def build_skipped_steps_manifest(output_dir: str) -> Optional[list]:
    """Skip decisions recorded by the step router; None when unmeasured.

    None (state absent/unreadable, or a pre-recording run without the
    key) is distinct from [] — a run whose router measured zero skips.

    Only records carrying a real step number survive; a run that reaches
    this builder without one has no decision to report, and inventing a
    step for it would put a fabricated skip in the ledger the audit
    reconciles against completions and telemetry.

    The ledger is authoritative only on a manifest whose status is
    "complete". Manifests materialize at every step, so a running one may
    carry a partial ledger — an abandoned run publishes whatever it had
    reached, with availability true — and it also lags one invocation,
    because the router records its skips after telemetry has already
    logged that step. Only on a complete manifest do recorded completions
    plus recorded skips account for every step in the contract.
    """
    state = read_artifact_file(output_dir, "pipeline_state")
    # The explicit key check is behaviorally redundant with the isinstance
    # gate below (an absent key reads as None, which is not a list) and is
    # kept as intent: absence and malformation are different facts that
    # happen to share one outcome, so pinning them separately keeps a
    # later "treat garbage as zero" edit from silently promoting a
    # pre-recording run to a measured zero.
    if state is None or "skipped_steps" not in state:
        return None
    skipped = state.get("skipped_steps")
    if not isinstance(skipped, list):
        return None
    projected = []
    for item in skipped:
        if (
            isinstance(item, dict)
            and isinstance(item.get("step"), int)
            and not isinstance(item.get("step"), bool)
        ):
            projected.append({
                "step": item["step"],
                "title": item.get("title") or "",
                "condition": item.get("condition") or "",
            })
    return projected
