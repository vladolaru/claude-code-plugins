"""External contracts, shared constants, and time parsing."""

from __future__ import annotations

import importlib.util
import os
import re
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path
from typing import Mapping


def _load_exact_path_module(name: str, path: Path, unavailable: str):
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise ImportError(unavailable)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@lru_cache(maxsize=None)
def _session_source(host: str):
    """The session source of `host` (`_SESSION_SOURCES`), loaded by exact
    path once per process.

    Lazy, unlike the contracts below: a source is optional evidence, so one
    that cannot load disables transcript metrics for its own host's runs
    (`measure.py` records `transcript_analysis_failed`), never the tool or
    the other host's runs; a failed load is not cached and is retried on
    the next run. Both sources import the host-neutral base modules
    (`run_payload`, `shell_reads`, `usage_maps`) by name, directly or
    through `run_payload`, so a process that measures runs of both hosts
    builds every payload with one `run_payload` module, and each importer
    refuses a base module loaded from another directory with an
    ImportError (`_require_sibling`). So a shared base that cannot load
    (`run_payload`, `shell_reads`) fails both sources, and every host's
    runs read `transcript_analysis_failed`; only a source, or
    `codex_rollout`, which the Codex source alone imports, fails one
    host. `usage_maps` is the exception to the laziness: it is also
    loaded eagerly below, so a `usage_maps.py` that cannot load fails the
    tool.

    By exact path, not an ambient `import review_transcript`, because a
    long-lived process may already hold another checkout's or version's
    module under that name: an incompatible one would disable transcript
    metrics, a compatible stale one would measure with other semantics.
    `measure.py` takes the entry point from here and `cohort.py` a run's
    expected-exit categories, so each reads the same module object, and a
    cohort sweep loads each source once, not once per run.
    """
    module_name = _SESSION_SOURCES[host][0]
    return _load_exact_path_module(
        module_name,
        _ANALYSIS_DIR / f"{module_name}.py",
        f"{host} session source unavailable",
    )


def _codex_sessions_root(environ: Mapping[str, str]) -> Path:
    """Where the Codex CLI keeps its rollouts: `$CODEX_HOME/sessions` when
    `CODEX_HOME` is set and not empty, as the CLI resolves its home, else
    `~/.codex/sessions`.

    Mirrored deliberately by `codex_rollout.sessions_dir`, the session
    tools' default, which cannot import this package;
    `tests/analysis/test_review_run_metrics.py` pins the two together.
    """
    home = environ.get("CODEX_HOME")
    return (Path(home) if home else Path.home() / ".codex") / "sessions"


_ANALYSIS_DIR = Path(__file__).resolve().parents[1]
_REVIEW_DIR = Path(__file__).resolve().parents[2] / "review"
_TELEMETRY_CONTRACT = _load_exact_path_module(
    "review_telemetry_contract",
    _REVIEW_DIR / "telemetry.py",
    "review telemetry contract unavailable",
)
_TELEMETRY_SHARE_CONTRACT = _load_exact_path_module(
    "review.telemetry_share_contract",
    _REVIEW_DIR / "telemetry_share.py",
    "review telemetry sharing contract unavailable",
)
_FINDINGS_LEDGER_CONTRACT = _load_exact_path_module(
    "review_findings_ledger_contract",
    _REVIEW_DIR / "findings_ledger.py",
    "review findings ledger contract unavailable",
)
_DISPATCH_STATUS_CONTRACT = _load_exact_path_module(
    "review_dispatch_status_contract",
    _REVIEW_DIR / "dispatch_status.py",
    "review dispatch status contract unavailable",
)
_CRITIC_CONTRACT = _load_exact_path_module(
    "review_critic_adjustments_contract",
    _REVIEW_DIR / "critic_adjustments.py",
    "review critic adjustments contract unavailable",
)
_REVIEW_DOCUMENT_CONTRACT = _load_exact_path_module(
    "review_document_contract", _REVIEW_DIR / "review_document.py",
    "review document contract unavailable",
)
_SYNTHESIS_CONTRACT = _load_exact_path_module(
    "review_synthesis_lifecycle_contract",
    _REVIEW_DIR / "synthesis_lifecycle.py",
    "review synthesis lifecycle contract unavailable",
)
_ATOMIC_IO_CONTRACT = _load_exact_path_module(
    "review_atomic_io_contract",
    _REVIEW_DIR / "atomic_io.py",
    "review atomic io contract unavailable",
)
_MANIFEST_SECTIONS_CONTRACT = _load_exact_path_module(
    "review_manifest_sections_contract",
    _REVIEW_DIR / "manifest_sections.py",
    "review manifest sections contract unavailable",
)
_RUN_PATHS_CONTRACT = _load_exact_path_module(
    "review_run_paths_contract",
    _REVIEW_DIR / "run_paths.py",
    "review run paths contract unavailable",
)
_GIT_PATHS_CONTRACT = _load_exact_path_module(
    "git_paths_contract",
    _REVIEW_DIR.parent / "git_paths.py",
    "git paths contract unavailable",
)
_REVIEWER_NAMES_CONTRACT = _load_exact_path_module(
    "review_reviewer_names_contract",
    _REVIEW_DIR / "reviewer_names.py",
    "reviewer names contract unavailable",
)
# Loaded under the `review.` package like the sharing contract, so the
# module's relative import of run_paths resolves to the adjacent producer.
_PIPELINE_CONTRACT = _load_exact_path_module(
    "review.pipeline_contract_contract",
    _REVIEW_DIR / "pipeline_contract.py",
    "review pipeline contract unavailable",
)
# What a usage map is and how maps add: the stdlib-only base module the
# session sources reach through `run_payload`. Loaded here eagerly and
# alone, never `run_payload` itself, so any other base or a source that
# cannot load still disables only transcript metrics (`_session_source`);
# this one failing fails the tool, like the contracts above.
_USAGE_MAPS_CONTRACT = _load_exact_path_module(
    "usage_maps_contract",
    _ANALYSIS_DIR / "usage_maps.py",
    "usage maps contract unavailable",
)
FULL_SHA_RE = _GIT_PATHS_CONTRACT.FULL_SHA_RE
DEFAULT_LOG_DIR = Path(_TELEMETRY_CONTRACT.LOG_DIR)
DEFAULT_SESSIONS_ROOT = Path("~/.claude/projects").expanduser()
# Read from the environment of the process that measures, which on the
# Codex host is the one the CLI ran the pipeline's step in.
DEFAULT_CODEX_SESSIONS_ROOT = _codex_sessions_root(os.environ)
HOST_CLAUDE = _PIPELINE_CONTRACT.HOST_CLAUDE
HOST_CODEX = _PIPELINE_CONTRACT.HOST_CODEX
# How the report names each host; a host without a label is named by its
# token (`render.format_table`).
HOST_LABELS = {HOST_CLAUDE: "Claude Code", HOST_CODEX: "Codex"}
# Each host's session source: the adjacent module that reads its session
# files, and the entry point that returns a run's transcript payload.
_SESSION_SOURCES = {
    HOST_CLAUDE: ("review_transcript", "enrich_run_transcript"),
    HOST_CODEX: ("review_rollout", "enrich_run_rollout"),
}
# The host of a (sanitized) run section, by the pipeline's own rule: a run
# that recorded no host, or one this version does not know, is a Claude
# Code run, as `pipeline_contract._host` reads a run's config.
_run_host = _PIPELINE_CONTRACT._host
DEFAULT_REGISTRY = _REVIEW_DIR / "agent_registry.json"
SHARED_LAYOUT_PREFIX = _TELEMETRY_SHARE_CONTRACT.LAYOUT_PREFIX

# The lifecycle projection and incomplete-multiset rule are the producer's
# own implementations — the consumer must mirror them bit-exactly, so it
# calls them instead of re-implementing them.
_project_agent_lifecycle = _TELEMETRY_CONTRACT.project_agent_lifecycle
_incomplete_agent_executions = _TELEMETRY_CONTRACT._incomplete_agent_executions
_agent_name_from_review_stem = (
    _REVIEWER_NAMES_CONTRACT.agent_name_from_review_stem
)
_derive_reviewer_name = _REVIEWER_NAMES_CONTRACT.derive_reviewer_name

# The usage vocabulary, read rather than restated (`usage_maps.py`'s
# docstring is the rule): the five counted keys every usage map carries,
# the optional sixth, the one validity rule of its count, and the one sum,
# which `usage._sum_usage` applies to stored maps.
_USAGE_FIELDS = tuple(_USAGE_MAPS_CONTRACT._empty_usage())
_REASONING_USAGE_FIELD = _USAGE_MAPS_CONTRACT.REASONING_OUTPUT_TOKENS
_reasoning_count = _USAGE_MAPS_CONTRACT._reasoning_count
_sum_usage_maps = _USAGE_MAPS_CONTRACT._sum_usage
_CHANGED_FILES_FIELD = _MANIFEST_SECTIONS_CONTRACT.CHANGED_FILES
_REVIEWABLE_FILES_FIELD = _MANIFEST_SECTIONS_CONTRACT.REVIEWABLE_FILES
_ASSIGNED_FILES_BY_AGENT_FIELD = (
    _MANIFEST_SECTIONS_CONTRACT.ASSIGNED_FILES_BY_AGENT
)
_ASSIGNED_FILES_FIELD = _MANIFEST_SECTIONS_CONTRACT.ASSIGNED_FILES
_FILE_EXCLUSIONS_FIELD = _MANIFEST_SECTIONS_CONTRACT.FILE_EXCLUSIONS
_UNASSIGNED_REVIEWABLE_FILES_FIELD = (
    _MANIFEST_SECTIONS_CONTRACT.UNASSIGNED_REVIEWABLE_FILES
)
_ASSIGNMENT_FIELDS = _MANIFEST_SECTIONS_CONTRACT.ASSIGNMENT_FIELDS
_ASSIGNMENT_PATH_LIST_FIELDS = (
    _MANIFEST_SECTIONS_CONTRACT.ASSIGNMENT_PATH_LIST_FIELDS
)
_ASSIGNMENT_COUNTABLE_LIST_FIELDS = (
    _MANIFEST_SECTIONS_CONTRACT.ASSIGNMENT_COUNTABLE_LIST_FIELDS
)
_ASSIGNMENT_TABLE_FIELDS = (
    _MANIFEST_SECTIONS_CONTRACT.ASSIGNMENT_TABLE_FIELDS
)
# The section-status vocabularies are the producer's own private
# constants — manifest_sections.py has no importable export for most of
# them — reached via the same exact-path contract `_incomplete_agent_executions`
# above uses, instead of restated literals. Widening any vocabulary in
# the producer therefore moves the consumer's fallback set in lockstep;
# see tests/analysis/test_review_run_metrics.py's drift-detection pin.
_WORKTREE_HYGIENE_STATUSES = (
    _MANIFEST_SECTIONS_CONTRACT._WORKTREE_HYGIENE_STATUSES
)
_USAGE_SNAPSHOT_AVAILABILITY_STATES = (
    _MANIFEST_SECTIONS_CONTRACT._USAGE_AVAILABILITY_STATES
)
_DEPENDENCY_REFRESH_STATUSES = (
    _MANIFEST_SECTIONS_CONTRACT._DEPENDENCY_REFRESH_STATUSES
)
_DEPENDENCY_REFRESH_EXIT_STATUSES = (
    _MANIFEST_SECTIONS_CONTRACT._DEPENDENCY_REFRESH_EXIT_STATUSES
)
# Retired producer vocabulary kept only so historical run manifests remain
# measurable. New manifests use dependency_refresh.precheck instead.
_HISTORICAL_DEPENDENCY_REFRESH_SKIP_REASONS = frozenset({
    "dirty_worktree",
    "worktree_status_failed",
})
_MAX_DEPENDENCY_REFRESH_COMMANDS = (
    _MANIFEST_SECTIONS_CONTRACT._MAX_DEPENDENCY_REFRESH_COMMANDS
)
_MAX_DIRTY_FILES = _MANIFEST_SECTIONS_CONTRACT._MAX_DIRTY_FILES
# Shared by reviewer_markdown (step 8's per-reviewer render) and
# findings_markdown (steps 9/11's ledger Markdown render) — one
# producer-side validator (`_sanitize_derived_markdown_outcome`) covers
# both, so one vocabulary covers both here too.
_DERIVED_MARKDOWN_STATUSES = (
    _MANIFEST_SECTIONS_CONTRACT._DERIVED_MARKDOWN_STATUSES
)
_PIPELINE_FAMILIES = (
    "evidence",
    "dispatch",
    "assignment",
    "lifecycle",
    # Distinct from "lifecycle": that family is the REVIEWER lifecycle
    # projected from agent_start/agent_complete events. The reconciliator
    # and the decision critic produce neither, so they are measured as
    # their own family and never move a reviewer count.
    "synthesis_agents",
    "usage_shares",
    "outcomes",
    "raw_findings",
    "final_findings",
    "critic",
    "wall_time",
)
_TRANSCRIPT_FAMILIES = (
    "transcript",
    "usage",
    "orchestrator_usage",
    "agent_usage",
    "model_usage",
    "tool_failures",
    "artifact_writes",
    "scope_comparable_reads",
    "non_scope_comparable_reads",
    "observed_reads",
)
_AVAILABILITY_FAMILIES = _PIPELINE_FAMILIES + _TRANSCRIPT_FAMILIES
_AVAILABILITY_STATES = {"complete", "partial", "missing", "disabled"}
_FIXED_WARNING_CODES = {
    "legacy_log_no_manifest",
    "invalid_manifest_fallback",
    "running_lifecycle_overlay_invalid",
    "invalid_dispatch_projection",
    "duplicate_run_id_conflict",
    "registry_unavailable",
    "orchestrator_transcript_parse_gap",
    "orchestrator_transcript_time_gap",
    "orchestrator_transcript_usage_missing",
    "orchestrator_transcript_unresolved_calls",
    "orchestrator_stage_timeline_invalid",
    "expected_agents_unavailable",
    "expected_agent_identity_invalid",
    "agent_dispatch_schema_gap",
    "expected_agent_uncorrelated",
    "agent_transcript_missing",
    "duplicate_transcript_ignored",
    "agent_transcript_parse_gap",
    "agent_transcript_time_gap",
    "agent_transcript_usage_missing",
    "agent_transcript_unresolved_calls",
    "agent_scope_evidence_missing",
    "inline_diff_empty",
    "synthesis_dispatch_before_marker",
    "agent_api_error",
    "synthesis_redispatch",
    "agent_forked_context",
    "agent_nested_subagent_unmeasured",
}
_SUMMARY_FIELDS = (
    "total_duration_ms",
    "quick_mode",
    "pr_size_category",
    "changed_files_count",
    "commit_count",
    "agents_total",
    "agents_dispatched",
    "agents_skipped",
    "agents_completed",
    "total_agent_findings",
    "final_verdict",
    "final_finding_count",
)
_SEVERITIES = tuple(_TELEMETRY_CONTRACT._SEVERITY_FIELDS)
_BASE_FETCH_STATUSES = _TELEMETRY_CONTRACT._BASE_FETCH_STATUSES
_SCOPE_CHECK_STATUSES = _TELEMETRY_CONTRACT._SCOPE_CHECK_STATUSES
# The ledger's producer owns the reconciliation shape. These fields come from
# that producer; historical agent spelling is projected separately through the
# canonical reviewer-names contract above.
_RECONCILIATION_COUNT_FIELDS = tuple(
    _FINDINGS_LEDGER_CONTRACT.RECONCILIATION_COUNT_FIELDS
)
_RECONCILIATION_AGENT_FIELDS = tuple(
    _FINDINGS_LEDGER_CONTRACT.RECONCILIATION_AGENT_LIST_FIELDS
)
_RECONCILIATION_FIELDS = frozenset(
    _FINDINGS_LEDGER_CONTRACT.RECONCILIATION_FIELDS
)
# Lockstep with review/telemetry.py's EVENT_SCHEMA. Schema 3 requires the
# reviewed-files projection in every assignment section.
_SUPPORTED_MANIFEST_SCHEMA = 3
_OBSERVED_READS_SCHEMA = 2
# `reviewed_files` is the cohort's canonical aggregate of the per-agent
# reviewed-file counts.
_REPORT_SCHEMA = 5
_SUPPORTED_MANIFEST_STATUSES = {"running", "complete"}
_DISPATCHED_STATUSES = _DISPATCH_STATUS_CONTRACT.DISPATCHED_STATUSES
_SUPPORTED_DISPATCH_STATUSES = (
    _DISPATCH_STATUS_CONTRACT.SUPPORTED_DISPATCH_STATUSES
)
_DISPATCH_SIGNALS = frozenset(_DISPATCH_STATUS_CONTRACT.DISPATCH_SIGNALS)
# The path-segment grammar lives in run_paths, the sole authority for
# durable review locations — not in the sharing module, which is only one
# of its consumers.
_SAFE_RUN_ID_RE = _RUN_PATHS_CONTRACT.SAFE_RUN_ID_SEGMENT_RE
_PRODUCER_AGENT_NAME_RE = _DISPATCH_STATUS_CONTRACT.AGENT_NAME_RE
_WINDOWS_DRIVE_RE = re.compile(r"[A-Za-z]:")
_CRITIC_VERDICTS = frozenset(_CRITIC_CONTRACT.CRITIC_VERDICTS)
# Deliberately NOT in _CRITIC_VERDICTS: "SKIPPED" records that no critique
# happened. Current quick-mode skips commit that verdict without a dispatch
# marker and therefore create no lifecycle row; a dispatched crash instead
# has no usable verdict, stalls, and degrades. The aggregate still recognizes
# historical SKIPPED rows so they stay out of critique-duration statistics.
_CRITIC_VERDICT_SKIPPED = _CRITIC_CONTRACT.CRITIC_VERDICT_SKIPPED
# The producer-declared optional-section contract (mirrors the
# ROW_KEYS pattern just below): the telemetry module names which
# availability keys it ever assigns, and the sanitize-layer table-driven
# loop parametrizes over this tuple instead of five bespoke blocks.
_OPTIONAL_SECTION_AVAILABILITY_KEYS = (
    _TELEMETRY_CONTRACT.OPTIONAL_SECTION_AVAILABILITY_KEYS
)
# The synthesis-agent row shape and identities, owned by the producer. The
# consumer mirrors them instead of respelling them, so a renamed agent or
# a new row key breaks this package's tests rather than silently dropping
# a measurement.
_SYNTHESIS_ROW_KEYS = _SYNTHESIS_CONTRACT.ROW_KEYS
_SYNTHESIS_RECONCILIATOR = _SYNTHESIS_CONTRACT.RECONCILIATOR
_SYNTHESIS_DECISION_CRITIC = _SYNTHESIS_CONTRACT.DECISION_CRITIC
_RETAINED_CRITIC_VALUES = _CRITIC_VERDICTS | {"unavailable"}
# The routing condition a run with nothing reviewable records when it skips
# the critic's step (pipeline.py's skipped_steps entries).
_HAS_REVIEWABLE_FILES = _PIPELINE_CONTRACT.HAS_REVIEWABLE_FILES
_TABLE_CELL_LIMIT = 120
_MAX_WALL_TIME_MS = 365 * 24 * 60 * 60 * 1000
_ANSI_ESCAPE_RE = re.compile(
    r"(?:"
    r"\x1b(?:\][^\x07\x1b\x9c]*(?:\x07|\x1b\\|\x9c)"
    r"|\[[0-?]*[ -/]*[@-~]|[@-_])"
    r"|\x9d[^\x07\x1b\x9c]*(?:\x07|\x1b\\|\x9c)"
    r"|\x9b[0-?]*[ -/]*[@-~])"
)



def _parse_time(value: object) -> datetime | None:
    # Keep byte-for-byte aligned with run_payload._aware_timestamp —
    # the standalone transcript readers cannot import this package, so the
    # two bodies are mirrored deliberately. A divergence makes the same
    # boundary timestamp valid evidence in one module and a gap in the other.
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
