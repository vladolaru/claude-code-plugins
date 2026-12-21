"""Cohort aggregation across measured runs."""

from __future__ import annotations

import statistics
from collections import Counter
from typing import Any, Iterable

from .contracts import (
    HOST_CLAUDE,
    _ASSIGNED_FILES_FIELD,
    _ASSIGNMENT_COUNTABLE_LIST_FIELDS,
    _AVAILABILITY_FAMILIES,
    _AVAILABILITY_STATES,
    _BASE_FETCH_STATUSES,
    _CRITIC_VERDICT_SKIPPED,
    _CRITIC_VERDICTS,
    _REVIEWABLE_FILES_FIELD,
    _SCOPE_CHECK_STATUSES,
    _run_host,
    _session_source,
)
from .sanitize import _exact_statistic, _nonnegative_int, _safe_wall_time_ms
from .usage import _add_usage, _dispatched_model, _empty_usage
from .load import _is_duplicate_conflict


def _add_preserving_unknown(totals: dict, key, count) -> None:
    """Sum one run's count into ``totals[key]``; a None on either side
    (unmeasured) makes the total None, never a smaller number."""
    if count is None or totals.get(key, 0) is None:
        totals[key] = None
    else:
        totals[key] = totals.get(key, 0) + count


def _availability_counts(runs: list[dict[str, Any]], family: str) -> dict[str, int]:
    counter = Counter()
    for run in runs:
        metrics = run.get("metric_availability")
        state = metrics.get(family) if isinstance(metrics, dict) else None
        counter[state if state in _AVAILABILITY_STATES else "missing"] += 1
    return {
        "available": counter["complete"] + counter["partial"],
        "complete": counter["complete"],
        "partial": counter["partial"],
        "missing": counter["missing"],
        "disabled": counter["disabled"],
    }



def _usage_totals_for_state(
    runs: list[dict[str, Any]], state: str
) -> dict[str, int] | None:
    total = _empty_usage()
    found = False
    for run in runs:
        if run.get("metric_availability", {}).get("usage") != state:
            continue
        transcript = run.get("transcript")
        if isinstance(transcript, dict) and _add_usage(total, transcript.get("usage")):
            found = True
    return total if found else None


# Each usage source has exactly one availability family — deriving it here
# makes a mismatched (source, family) pairing unrepresentable.
_USAGE_FAMILY_BY_SOURCE = {
    "step": "orchestrator_usage",
    "agent": "agent_usage",
    "model": "model_usage",
}


def _group_usage(
    runs: list[dict[str, Any]],
    *,
    state: str,
    source: str,
) -> dict[str, dict[str, int]] | None:
    family = _USAGE_FAMILY_BY_SOURCE[source]
    grouped: dict[str, dict[str, int]] = {}
    for run in runs:
        if run.get("metric_availability", {}).get(family) != state:
            continue
        transcript = run.get("transcript")
        if not isinstance(transcript, dict):
            continue
        if source == "step":
            by_step = transcript.get("orchestrator_usage_by_step")
            if not isinstance(by_step, dict):
                continue
            for name, usage in by_step.items():
                target = grouped.setdefault(str(name), _empty_usage())
                _add_usage(target, usage)
        else:
            entries = transcript.get("agent_usage")
            if not isinstance(entries, list):
                continue
            for entry in entries:
                if not isinstance(entry, dict) or entry.get("available") is not True:
                    continue
                if source == "agent":
                    name = entry.get("agent")
                    if not isinstance(name, str):
                        continue
                    target = grouped.setdefault(name, _empty_usage())
                    _add_usage(target, entry.get("usage"))
                elif source == "model":
                    # Bucket on the DISPATCHED model — `entry["model"]` is
                    # the dispatch result envelope's `resolvedModel`
                    # (`review_transcript.py` sets it there and nowhere
                    # else). That is the one canonical spelling for spend
                    # math: it keeps the priced context-window variant tag
                    # (`claude-opus-5[1m]`), where the per-message
                    # `usage_by_model` keys carry the bare API spelling
                    # (`claude-opus-5`) the tag was stripped from. Two
                    # spellings of one bucketing meant a cohort could blend
                    # differently-priced variants into one row. See
                    # `usage_snapshot.py::_build_snapshot` for the full
                    # rationale, including what this costs (a mid-run model
                    # fallback books entirely to the dispatched model; the
                    # enrichment's per-message `usage_by_model` is the
                    # forensic surface that can still show one).
                    # `measure._model_usage_availability` certifies this
                    # same field through the same `_dispatched_model`
                    # predicate, so a "complete" bucket set is one where
                    # every available entry carried a dispatched model;
                    # "unknown" only ever appears in the partial view.
                    name = _dispatched_model(entry) or "unknown"
                    target = grouped.setdefault(name, _empty_usage())
                    _add_usage(target, entry.get("usage"))
    return dict(sorted(grouped.items())) if grouped else None


# Lifecycle fields accumulated by _aggregate_lifecycle_state and emitted by
# _lifecycle_block, with the transform applied at emission. One entry here
# covers both states (bare and ``partial_observed_``-prefixed keys).
_LIFECYCLE_FIELDS: dict[str, Any] = {
    "started_events": None,
    "completed_events": None,
    "incomplete_identities": sorted,
    "incomplete_count": None,
    "incomplete_by_agent": lambda value: dict(sorted(value.items())),
    "starts_by_agent": lambda value: dict(sorted(value.items())),
    "extra_starts_by_agent": lambda value: dict(sorted(value.items())),
    "retry_overhead": None,
    "completion_gap": None,
}


def _lifecycle_block(totals: dict[str, Any], prefix: str = "") -> dict[str, Any]:
    """Emit one lifecycle state's fields, gated on that state having runs."""
    gate = totals["runs"]
    return {
        f"{prefix}{name}": (
            (transform(totals[name]) if transform else totals[name])
            if gate
            else None
        )
        for name, transform in _LIFECYCLE_FIELDS.items()
    }


def _aggregate_lifecycle_state(
    runs: Iterable[dict[str, Any]], state: str
) -> dict[str, Any]:
    totals: dict[str, Any] = {
        "runs": 0,
        "started_events": 0,
        "completed_events": 0,
        "incomplete_identities": set(),
        "incomplete_count": 0,
        "incomplete_by_agent": Counter(),
        "starts_by_agent": Counter(),
        "extra_starts_by_agent": Counter(),
        "retry_overhead": 0,
        "completion_gap": 0,
    }
    for run in runs:
        if run.get("metric_availability", {}).get("lifecycle") != state:
            continue
        lifecycle = run.get("lifecycle")
        if not isinstance(lifecycle, dict):
            continue
        totals["runs"] += 1
        totals["started_events"] += lifecycle["started_events"]
        totals["completed_events"] += lifecycle["completed_events"]
        totals["incomplete_identities"].update(lifecycle["incomplete_identities"])
        totals["incomplete_count"] += lifecycle["incomplete_count"]
        totals["incomplete_by_agent"].update(lifecycle["incomplete_by_agent"])
        totals["starts_by_agent"].update(lifecycle["starts_by_agent"])
        totals["extra_starts_by_agent"].update(
            lifecycle["extra_starts_by_agent"]
        )
        totals["retry_overhead"] += lifecycle["retry_overhead"]
        totals["completion_gap"] += lifecycle["completion_gap"]
    return totals


def _aggregate_dispatch(
    runs: list[dict[str, Any]], availability: dict[str, dict[str, int]]
) -> dict[str, Any]:
    planner_total = 0
    planner_runs = 0
    actual_total = 0
    actual_runs = 0
    adjustments = Counter()
    by_signal: dict[str, Counter] = {}
    compared_runs = 0
    compared_planner_candidates = 0
    for run in runs:
        dispatch = run.get("dispatch")
        if not isinstance(dispatch, dict):
            continue
        if dispatch.get("planner_baseline_available") is True:
            planner_total += _nonnegative_int(dispatch.get("planner_candidate_count")) or 0
            planner_runs += 1
        if dispatch.get("final_plan_available") is True:
            actual_total += _nonnegative_int(dispatch.get("final_dispatch_count")) or 0
            actual_runs += 1
        if dispatch.get("comparison_available") is True:
            counts = dispatch.get("adjustment_counts")
            if isinstance(counts, dict):
                for name in ("added", "removed", "unchanged"):
                    adjustments[name] += _nonnegative_int(counts.get(name)) or 0
                compared_planner_candidates += (
                    _nonnegative_int(dispatch.get("planner_candidate_count")) or 0
                )
                compared_runs += 1
            agents = dispatch.get("agents") if isinstance(dispatch.get("agents"), dict) else {}
            for decision in agents.values():
                if not isinstance(decision, dict):
                    continue
                signal = decision.get("initial_signal")
                if not isinstance(signal, str):
                    continue
                bucket = by_signal.setdefault(signal, Counter())
                bucket["planned"] += 1
                # An added agent has no initial entry, so only these two
                # changes can carry a planner signal.
                change = decision.get("change")
                if change in ("unchanged", "removed"):
                    bucket[change] += 1
    adjustment_denominator = sum(adjustments.values())
    adjustment_rate = (
        (adjustments["added"] + adjustments["removed"]) / adjustment_denominator
        if compared_runs and adjustment_denominator
        else 0.0 if compared_runs else None
    )
    planner_removal_rate = (
        adjustments["removed"] / compared_planner_candidates
        if compared_runs and compared_planner_candidates
        else 0.0 if compared_runs else None
    )
    return {
        "planner_candidates": planner_total if planner_runs else None,
        "planner_available_runs": planner_runs,
        "actual_dispatches": actual_total if actual_runs else None,
        "final_plan_available_runs": actual_runs,
        "adjustments": (
            {name: adjustments[name] for name in ("added", "removed", "unchanged")}
            if compared_runs else None
        ),
        "compared_runs": compared_runs,
        "adjustment_rate": adjustment_rate,
        "adjustment_rate_semantics": (
            "changed_agents_over_compared_union_agents"
        ),
        "compared_planner_candidates": compared_planner_candidates,
        "planner_removal_rate": planner_removal_rate,
        "by_signal": {
            name: dict(counter) for name, counter in sorted(by_signal.items())
        } or None,
        "availability": availability["dispatch"],
    }


def _aggregate_range_truth(runs: list[dict[str, Any]]) -> dict[str, Any]:
    """Count base-fetch and local/GitHub scope-check outcomes."""
    fetch: Counter = Counter()
    scope: Counter = Counter()
    for run in runs:
        identity = run.get("run") if isinstance(run.get("run"), dict) else {}
        git = identity.get("git") if isinstance(identity.get("git"), dict) else {}
        base_fetch = git.get("base_fetch")
        if (
            isinstance(base_fetch, dict)
            and base_fetch.get("status") in _BASE_FETCH_STATUSES
        ):
            fetch[base_fetch["status"]] += 1
        else:
            fetch["unmeasured"] += 1
        check = git.get("scope_check")
        if (
            isinstance(check, dict)
            and check.get("status") in _SCOPE_CHECK_STATUSES
        ):
            scope[check["status"]] += 1
        else:
            scope["unmeasured"] += 1
    return {"base_fetch": dict(fetch), "scope_check": dict(scope)}


def _aggregate_assignment(
    runs: list[dict[str, Any]], availability: dict[str, dict[str, int]]
) -> dict[str, Any]:
    assignment_counts = Counter()
    assignment_runs = 0
    for run in runs:
        if run.get("metric_availability", {}).get("assignment") != "complete":
            continue
        assignment = run.get("assignment")
        if not isinstance(assignment, dict):
            continue
        for name in _ASSIGNMENT_COUNTABLE_LIST_FIELDS:
            value = assignment.get(name)
            assignment_counts[name] += (
                len(value) if isinstance(value, list) else 0
            )
        assignment_runs += 1
    assignment_rate = (
        assignment_counts[_ASSIGNED_FILES_FIELD]
        / assignment_counts[_REVIEWABLE_FILES_FIELD]
        if assignment_runs and assignment_counts[_REVIEWABLE_FILES_FIELD]
        else None
    )
    return {
        **{
            name: assignment_counts[name] if assignment_runs else None
            for name in _ASSIGNMENT_COUNTABLE_LIST_FIELDS
        },
        "assignment_rate": assignment_rate,
        "available_runs": assignment_runs,
        "semantics": "generated_scope_not_proof_of_model_read",
        "availability": availability["assignment"],
    }


_REVIEWED_FILES_FIELDS = (
    "reviewed_file_claim_count",
    "unclaimed_review_file_count",
)


def _aggregate_reviewed_files(
    runs: list[dict[str, Any]], availability: dict[str, dict[str, int]]
) -> dict[str, Any]:
    """Sum reviewed-file claim counts across measured runs.

    A run whose `reviewed_files_by_agent` is empty has
    no finalized reviewer row to measure. `measured_runs` only counts when
    at least one agent contributed real counts, so missing evidence never
    reads as "measured, zero". `measured_agents`/`unmeasured_agents` make
    that same distinction visible at agent granularity: unmeasured
    agents are those in `review_claimable_file_count_by_agent` (the system saw an
    assignment for them) but absent from
    `reviewed_files_by_agent` (their own review JSON never claimed
    anything) — derived as a set difference, counted whether or not the
    run as a whole clears the measured_runs bar.
    """
    counts = Counter()
    measured_runs = 0
    measured_agents = 0
    unmeasured_agents = 0
    for run in runs:
        if run.get("metric_availability", {}).get("assignment") != "complete":
            continue
        assignment = run.get("assignment")
        if not isinstance(assignment, dict):
            continue
        by_agent = assignment.get("reviewed_files_by_agent")
        if not isinstance(by_agent, dict):
            continue
        claimable_counts = assignment.get(
            "review_claimable_file_count_by_agent"
        )
        claimable_counts = (
            claimable_counts if isinstance(claimable_counts, dict) else {}
        )
        unmeasured_agents += len(set(claimable_counts) - set(by_agent))
        if not by_agent:
            continue
        measured_runs += 1
        measured_agents += len(by_agent)
        for agent_counts in by_agent.values():
            if not isinstance(agent_counts, dict):
                continue
            for name in _REVIEWED_FILES_FIELDS:
                value = agent_counts.get(name)
                if isinstance(value, int) and not isinstance(value, bool):
                    counts[name] += value
    return {
        **{
            name: counts[name] if measured_runs else None
            for name in _REVIEWED_FILES_FIELDS
        },
        "measured_runs": measured_runs,
        "measured_agents": measured_agents,
        "unmeasured_agents": unmeasured_agents,
        "availability": availability["assignment"],
    }


def _aggregate_outcomes(
    runs: list[dict[str, Any]], availability: dict[str, dict[str, int]]
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    raw_total = 0
    raw_runs = 0
    final_total = 0
    final_runs = 0
    critic_verdicts = Counter()
    wall_values: list[int] = []
    for run in runs:
        summary = run.get("outcome", {}).get("summary")
        summary = summary if isinstance(summary, dict) else {}
        if run.get("metric_availability", {}).get("raw_findings") == "complete":
            raw_total += _nonnegative_int(summary.get("total_agent_findings")) or 0
            raw_runs += 1
        if run.get("metric_availability", {}).get("final_findings") == "complete":
            final_total += _nonnegative_int(summary.get("final_finding_count")) or 0
            final_runs += 1
        if run.get("metric_availability", {}).get("critic") == "complete":
            verdict = run.get("outcome", {}).get("critic_verdict")
            if verdict in _CRITIC_VERDICTS:
                critic_verdicts[verdict] += 1
        if run.get("metric_availability", {}).get("wall_time") == "complete":
            wall = _safe_wall_time_ms(run.get("wall_time_ms"))
            if wall is not None:
                wall_values.append(wall)

    outcomes = {
        "raw_findings": raw_total if raw_runs else None,
        "raw_available_runs": raw_runs,
        "final_findings": final_total if final_runs else None,
        "final_available_runs": final_runs,
        "availability": availability["outcomes"],
        "raw_availability": availability["raw_findings"],
        "final_availability": availability["final_findings"],
    }
    critic = {
        "verdicts": dict(sorted(critic_verdicts.items())) if critic_verdicts else None,
        "availability": availability["critic"],
    }
    wall_time = {
        "total_ms": sum(wall_values) if wall_values else None,
        "mean_ms": (
            _exact_statistic(statistics.mean(wall_values))
            if wall_values else None
        ),
        "median_ms": (
            _exact_statistic(statistics.median(wall_values))
            if wall_values else None
        ),
        "availability": availability["wall_time"],
    }
    return outcomes, critic, wall_time


def _aggregate_synthesis_agents(
    runs: list[dict[str, Any]], availability: dict[str, dict[str, int]]
) -> dict[str, Any]:
    """Cross-run duration statistics for the two synthesis agents.

    Keyed by agent, because the reconciliator and the critic are different
    phases with different shapes — the audited 2026-08-19 run spent ~11
    minutes in the critic alone, and averaging that with a fast
    reconciliation would hide exactly the number this family exists to
    surface.

    Runs whose family is "missing" contribute nothing at all: they did not
    measure a zero, they measured nothing. "partial" runs DO contribute
    the durations they have, and their stalls are counted separately —
    dropping them would delete the only record of a hung synthesis agent.

    Current quick-mode skips commit SKIPPED without a dispatch marker, so
    they create no lifecycle row. A dispatched crash or missing verdict is
    stalled/unavailable instead. Historical "SKIPPED" rows remain readable,
    counted, and excluded from the duration average under `skipped_runs`.
    """
    durations: dict[str, list[int]] = {}
    dispatch_lags: dict[str, list[int]] = {}
    stalled: Counter = Counter()
    skipped: Counter = Counter()
    dispatched: Counter = Counter()
    measured_runs = 0
    for run in runs:
        state = run.get("metric_availability", {}).get("synthesis_agents")
        if state not in {"complete", "partial"}:
            continue
        section = run.get("synthesis_agents")
        if not isinstance(section, dict):
            continue
        measured_runs += 1
        rows = section.get("agents")
        for row in rows if isinstance(rows, list) else []:
            if not isinstance(row, dict) or not isinstance(row.get("agent"), str):
                continue
            name = row["agent"]
            dispatched[name] += 1
            # Independent of the duration statistics below: the lag needs a
            # correlated orchestrator transcript, which a stalled or skipped
            # row can still have, and a measured duration can still lack.
            lag = _nonnegative_int(row.get("dispatch_lag_ms"))
            if lag is not None:
                dispatch_lags.setdefault(name, []).append(lag)
            if row.get("stalled") is True:
                stalled[name] += 1
            if row.get("verdict") == _CRITIC_VERDICT_SKIPPED:
                skipped[name] += 1
                continue
            duration = _nonnegative_int(row.get("duration_ms"))
            if duration is not None:
                durations.setdefault(name, []).append(duration)

    by_agent = {}
    for name in sorted(dispatched):
        values = durations.get(name, [])
        lags = dispatch_lags.get(name, [])
        by_agent[name] = {
            "dispatched_runs": dispatched[name],
            # Runs contributing to the statistics below — dispatched
            # minus the stalled and the skipped.
            "measured_runs": len(values),
            "stalled_runs": stalled[name],
            "skipped_runs": skipped[name],
            "total_ms": sum(values) if values else None,
            "mean_ms": (
                _exact_statistic(statistics.mean(values)) if values else None
            ),
            # The orchestrator gap the durations above already include,
            # with its own denominator: it is measured on a different and
            # usually smaller set of runs than `measured_runs`, so a mean
            # without that count would read as covering every run.
            "dispatch_lag_measured_runs": len(lags),
            "dispatch_lag_mean_ms": (
                _exact_statistic(statistics.mean(lags)) if lags else None
            ),
        }
    return {
        "by_agent": by_agent or None,
        "available_runs": measured_runs,
        "availability": availability["synthesis_agents"],
    }


def _aggregate_tool_failures(
    runs: list[dict[str, Any]], availability: dict[str, dict[str, int]]
) -> dict[str, Any]:
    failure_counts = Counter()
    failure_total = 0
    failure_recovered = 0
    partial_failure_total = 0
    for run in runs:
        state = run.get("metric_availability", {}).get("tool_failures")
        transcript = run.get("transcript")
        failures = transcript.get("tool_failures") if isinstance(transcript, dict) else None
        if not isinstance(failures, list):
            continue
        # The session sources own the list of categories that are evidence
        # rather than faults (a status poll reporting "still running").
        # Asked of the run's own host's source, and only once the run
        # carries failures, which proves that source loaded: an unavailable
        # one leaves the list None, so a source that cannot load never
        # fails the cohort of the other host.
        expected_exits = _session_source(
            _run_host(run.get("run"))
        ).EXPECTED_EXIT_CATEGORIES
        counted = [
            failure
            for failure in failures
            if not (
                isinstance(failure, dict)
                and failure.get("category") in expected_exits
            )
        ]
        if state == "complete":
            failure_total += len(counted)
            for failure in failures:
                if not isinstance(failure, dict):
                    continue
                category = failure.get("category")
                if isinstance(category, str):
                    # Every category stays visible, counted or not.
                    failure_counts[category] += 1
            for failure in counted:
                if isinstance(failure, dict) and failure.get("recovered") is True:
                    failure_recovered += 1
        elif state == "partial":
            partial_failure_total += len(counted)
    return {
        "total": failure_total if availability["tool_failures"]["complete"] else None,
        "recovered": failure_recovered if availability["tool_failures"]["complete"] else None,
        "by_category": (
            dict(sorted(failure_counts.items()))
            if availability["tool_failures"]["complete"]
            else None
        ),
        "partial_observed_total": (
            partial_failure_total
            if availability["tool_failures"]["partial"]
            else None
        ),
        "availability": availability["tool_failures"],
    }


# Metrics reported for complete runs (bare keys). Partial runs report the
# superset below under a programmatic ``partial_observed_`` prefix, so adding
# a metric means one counter name here — never twin hand-written key pairs.
_ARTIFACT_COMPLETE_KEYS = (
    "first_builder_attempts",
    "first_builder_successes",
    "first_builder_failures",
    "recoveries",
    "no_builder_attempts",
    "runs_with_builder_attempts",
    "runs_without_builder_attempts",
    "top_only_runs_with_first_builder_success",
    "top_only_runs_with_first_builder_failure",
    "runs_with_builder_recovery",
)
_ARTIFACT_PARTIAL_KEYS = (
    "runs",
    "first_builder_attempts",
    "first_builder_successes",
    "first_builder_failures",
    "unknown_first_results",
    "unclassified_builder_results",
    "recoveries",
    "no_builder_attempts",
    "runs_with_builder_attempts",
    "runs_without_builder_attempts",
    "runs_with_unknown_builder_attempt_state",
    "top_only_runs_with_first_builder_success",
    "top_only_runs_with_first_builder_failure",
    "top_only_runs_with_unknown_first_builder_result",
    "runs_with_builder_recovery",
    "top_only_unclassified_builder_results",
)


def _aggregate_artifact_writes(
    runs: list[dict[str, Any]], availability: dict[str, dict[str, int]]
) -> dict[str, Any]:
    buckets: dict[str, Counter] = {"complete": Counter(), "partial": Counter()}
    for run in runs:
        state = run.get("metric_availability", {}).get("artifact_writes")
        if state not in buckets:
            continue
        transcript = run.get("transcript")
        artifacts = transcript.get("artifact_writes") if isinstance(transcript, dict) else None
        if not isinstance(artifacts, dict):
            continue
        bucket = buckets[state]
        bucket["runs"] += 1
        attempted = artifacts.get("builder_attempted")
        if attempted is True:
            bucket["runs_with_builder_attempts"] += 1
        elif attempted is False:
            bucket["runs_without_builder_attempts"] += 1
        else:
            bucket["runs_with_unknown_builder_attempt_state"] += 1
        # Complete runs count a run-level recovery only under a builder
        # attempt; partial runs count every observed recovery.
        if state == "partial" or attempted is True:
            bucket["runs_with_builder_recovery"] += int(
                artifacts.get("recovered") is True
            )

        by_agent = artifacts.get("by_agent")
        if isinstance(by_agent, list) and by_agent:
            for item in by_agent:
                if not isinstance(item, dict):
                    continue
                if item.get("builder_attempted") is True:
                    bucket["unclassified_builder_results"] += (
                        item.get("builder_attempts", 0)
                        - item.get("builder_successes", 0)
                        - item.get("builder_failures", 0)
                    )
                    first = item.get("first_builder_attempt_succeeded")
                    if isinstance(first, bool):
                        bucket["first_builder_successes"] += int(first)
                        bucket["first_builder_failures"] += int(not first)
                    else:
                        bucket["unknown_first_results"] += 1
                    bucket["recoveries"] += int(item.get("recovered") is True)
                elif item.get("builder_attempted") is False:
                    bucket["no_builder_attempts"] += 1
        elif isinstance(by_agent, list):
            bucket["top_only_unclassified_builder_results"] += (
                artifacts.get("builder_attempts", 0)
                - artifacts.get("builder_successes", 0)
                - artifacts.get("builder_failures", 0)
            )
            first = artifacts.get("first_builder_attempt_succeeded")
            if isinstance(first, bool):
                bucket["top_only_runs_with_first_builder_success"] += int(first)
                bucket["top_only_runs_with_first_builder_failure"] += int(not first)
            elif attempted is True:
                bucket["top_only_runs_with_unknown_first_builder_result"] += 1

    # First attempts are derived: complete runs classify every counted first
    # attempt as success or failure; partial runs also count unknown results.
    buckets["complete"]["first_builder_attempts"] = (
        buckets["complete"]["first_builder_successes"]
        + buckets["complete"]["first_builder_failures"]
    )
    buckets["partial"]["first_builder_attempts"] = (
        buckets["partial"]["first_builder_successes"]
        + buckets["partial"]["first_builder_failures"]
        + buckets["partial"]["unknown_first_results"]
    )

    complete_gate = availability["artifact_writes"]["complete"]
    partial_gate = availability["artifact_writes"]["partial"]
    return {
        **{
            name: buckets["complete"][name] if complete_gate else None
            for name in _ARTIFACT_COMPLETE_KEYS
        },
        **{
            f"partial_observed_{name}": (
                buckets["partial"][name] if partial_gate else None
            )
            for name in _ARTIFACT_PARTIAL_KEYS
        },
        "availability": availability["artifact_writes"],
    }


def _aggregate_observed_reads(
    runs: list[dict[str, Any]], availability: dict[str, dict[str, int]]
) -> dict[str, Any]:
    observed_paths = Counter()
    non_scope_comparable_paths = Counter()
    partial_non_scope_comparable_paths = Counter()
    partial_observed_count = 0
    for run in runs:
        scope_state = run.get("metric_availability", {}).get(
            "scope_comparable_reads"
        )
        non_scope_state = run.get("metric_availability", {}).get(
            "non_scope_comparable_reads"
        )
        transcript = run.get("transcript")
        reads = transcript.get("observed_reads") if isinstance(transcript, dict) else None
        paths = reads.get("out_of_scope") if isinstance(reads, dict) else None
        non_scope_comparable = (
            reads.get("non_scope_comparable")
            if isinstance(reads, dict)
            else None
        )
        if not isinstance(paths, list) or not isinstance(
            non_scope_comparable, list
        ):
            continue
        if scope_state == "complete":
            observed_paths.update(path for path in paths if isinstance(path, str))
        elif scope_state == "partial":
            partial_observed_count += len(paths)
        if non_scope_state == "complete":
            non_scope_comparable_paths.update(
                path for path in non_scope_comparable if isinstance(path, str)
            )
        elif non_scope_state == "partial":
            partial_non_scope_comparable_paths.update(
                path for path in non_scope_comparable if isinstance(path, str)
            )

    return {
        "out_of_scope_count": (
            sum(observed_paths.values())
            if availability["scope_comparable_reads"]["complete"]
            else None
        ),
        "by_path": (
            dict(sorted(observed_paths.items()))
            if availability["scope_comparable_reads"]["complete"]
            else None
        ),
        "partial_observed_out_of_scope_count": (
            partial_observed_count
            if availability["scope_comparable_reads"]["partial"]
            else None
        ),
        "non_scope_comparable_count": (
            sum(non_scope_comparable_paths.values())
            if availability["non_scope_comparable_reads"]["complete"]
            else None
        ),
        "non_scope_comparable_by_path": (
            dict(sorted(non_scope_comparable_paths.items()))
            if availability["non_scope_comparable_reads"]["complete"]
            else None
        ),
        "partial_observed_non_scope_comparable_count": (
            sum(partial_non_scope_comparable_paths.values())
            if availability["non_scope_comparable_reads"]["partial"]
            else None
        ),
        "partial_non_scope_comparable_by_path": (
            dict(sorted(partial_non_scope_comparable_paths.items()))
            if availability["non_scope_comparable_reads"]["partial"]
            else None
        ),
        "exhaustive": False,
        "availability": availability["scope_comparable_reads"],
        "non_scope_comparable_availability": availability[
            "non_scope_comparable_reads"
        ],
        "combined_availability": availability["observed_reads"],
    }


def _survival_row(survival, agent):
    return survival.setdefault(
        agent, {"kept": 0, "dropped": {}, "critic_removed": 0}
    )


def _aggregate_evidence(runs):
    """Count source finding survival and critic outcomes over measured runs."""
    measured = [
        run["evidence"]
        for run in runs
        if run.get("metric_availability", {}).get("evidence")
        in {"complete", "partial"}
        and isinstance(run.get("evidence"), dict)
    ]
    if not measured:
        return None
    survival = {}
    adjustments = {}
    critic_details_available = True
    declared = settled = 0
    lineage_runs = 0
    dropped_check_runs = 0
    note_runs = 0
    dropped_checks = {}
    notes = {}
    for section in measured:
        findings = section["findings"]
        dropped_findings = section["dropped_findings"]
        removed_findings = section.get("findings_removed_by_critic")
        # A source finding ends one of three ways: kept in a final finding,
        # dropped by the reconciliator with a reason, or carried into a
        # finding the critic then removed. The run's lineage is measured
        # only when all three are known.
        if (
            dropped_findings is not None
            and removed_findings is not None
            and all(
                finding["sources"] is not None
                for finding in (*findings, *removed_findings)
            )
        ):
            lineage_runs += 1
            for collection, outcome in ((findings, "kept"), (removed_findings, "critic_removed")):
                # A source finding counts once per run, even if a damaged
                # projection repeats its lineage on more than one finding.
                identities = {
                    (source["agent"], source["id"])
                    for finding in collection
                    for source in finding["sources"]
                }
                for agent, _source_id in sorted(identities):
                    _survival_row(survival, agent)[outcome] += 1
            for row in dropped_findings:
                dropped = _survival_row(survival, row["agent"])["dropped"]
                dropped[row["reason"]] = dropped.get(row["reason"], 0) + 1
        check_drops = section["checks"].get("dropped")
        if check_drops is not None:
            dropped_check_runs += 1
            for reason, count in check_drops.items():
                _add_preserving_unknown(dropped_checks, reason, count)
        run_notes = section["orchestrator_notes"]
        if run_notes is not None:
            note_runs += 1
            for outcome, count in run_notes.items():
                _add_preserving_unknown(notes, outcome, count)
        proposal = (section.get("critic") or {}).get("adjustments")
        if proposal is None:
            critic_details_available = False
        for action, counts in (proposal or {}).items():
            totals = adjustments.setdefault(action, {})
            for outcome, count in counts.items():
                _add_preserving_unknown(totals, outcome, count)
        verify_items = section["verify_items"]
        if verify_items is None or section["undeclared_citations"] is None:
            declared = settled = None
        elif declared is not None:
            declared += len(verify_items)
        if verify_items is None or any(item["settled_by"] is None for item in verify_items):
            settled = None
        elif settled is not None:
            settled += sum(item["settled_by"] > 0 for item in verify_items)
    run_count = len(measured)
    return {
        "survival_by_agent": (
            dict(sorted(survival.items())) if lineage_runs else None
        ),
        "critic_adjustments": (
            dict(sorted(adjustments.items()))
            if critic_details_available
            else None
        ),
        "verify_items": {"declared": declared, "settled": settled},
        "dropped_checks": (
            dict(sorted(dropped_checks.items())) if dropped_check_runs else None
        ),
        "orchestrator_notes": dict(sorted(notes.items())) if note_runs else None,
        "availability": {
            "lineage": {
                "measured_runs": lineage_runs,
                "unavailable_runs": run_count - lineage_runs,
            },
            "dropped_checks": {
                "measured_runs": dropped_check_runs,
                "unavailable_runs": run_count - dropped_check_runs,
            },
            "orchestrator_notes": {
                "measured_runs": note_runs,
                "unavailable_runs": run_count - note_runs,
            },
        },
        "measured_runs": run_count,
    }


def _aggregate_usage_shares(
    runs: list[dict[str, Any]], availability: dict[str, dict[str, int]]
) -> dict[str, Any] | None:
    """Summarize durable subagent-spend shares over measured snapshots."""
    if availability["usage_shares"]["available"] == 0:
        return None
    measured = [
        run["usage_shares"]
        for run in runs
        if run.get("metric_availability", {}).get("usage_shares")
        in {"complete", "partial"}
        and isinstance(run.get("usage_shares"), dict)
    ]
    if not measured:
        return None
    synthesis = [share["synthesis_pct"] for share in measured]
    by_agent: dict[str, list[float]] = {}
    for share in measured:
        for agent, pct in share["by_agent_pct"].items():
            by_agent.setdefault(agent, []).append(pct)
    return {
        "synthesis_pct": {
            "median": statistics.median(synthesis),
            "min": min(synthesis),
            "max": max(synthesis),
            "sample_count": len(synthesis),
        },
        "by_agent_pct": {
            agent: {
                "median": statistics.median(percentages),
                "max": max(percentages),
                "runs": len(percentages),
            }
            for agent, percentages in sorted(by_agent.items())
        },
    }


def _row_host(run: dict[str, Any]) -> str:
    """The host that ran a row: its own `host` (`measure_run`), Claude
    Code for a row without one."""
    return run.get("host", HOST_CLAUDE)


def aggregate_cohort(runs: Iterable[dict[str, Any]]) -> dict[str, Any]:
    """Aggregate a measured cohort without treating unavailable data as zero.

    The rows it counts must be of one host (`_row_host`), because no total
    may add one host's runs to another's; rows of several raise
    `ValueError`, and `aggregate_by_host` is the function for them. A
    duplicate-run-id conflict row is not counted, so its host does not
    matter.
    """
    run_list = [run for run in runs if not _is_duplicate_conflict(run)]
    hosts = sorted({_row_host(run) for run in run_list})
    if len(hosts) > 1:
        raise ValueError(
            f"aggregate_cohort counts one host's runs, got {', '.join(hosts)}; "
            "call aggregate_by_host for runs of several hosts"
        )
    availability = {
        family: _availability_counts(run_list, family)
        for family in _AVAILABILITY_FAMILIES
    }

    lifecycle_complete = _aggregate_lifecycle_state(run_list, "complete")
    lifecycle_partial = _aggregate_lifecycle_state(run_list, "partial")
    complete_usage = _usage_totals_for_state(run_list, "complete")
    partial_usage = _usage_totals_for_state(run_list, "partial")

    dispatch = _aggregate_dispatch(run_list, availability)
    assignment = _aggregate_assignment(run_list, availability)
    reviewed_files = _aggregate_reviewed_files(
        run_list, availability
    )
    outcomes, critic, wall_time = _aggregate_outcomes(run_list, availability)
    synthesis_agents = _aggregate_synthesis_agents(run_list, availability)
    tool_failures = _aggregate_tool_failures(run_list, availability)
    artifact_writes = _aggregate_artifact_writes(run_list, availability)
    observed_reads = _aggregate_observed_reads(run_list, availability)
    usage_shares = _aggregate_usage_shares(run_list, availability)

    aggregate = {
        "runs": len(run_list),
        "transcript_runs": availability["transcript"]["available"],
        "availability": availability,
        "dispatch": dispatch,
        "range_truth": _aggregate_range_truth(run_list),
        "evidence": _aggregate_evidence(run_list),
        "assignment": assignment,
        "reviewed_files": reviewed_files,
        "lifecycle": {
            **_lifecycle_block(lifecycle_complete),
            "partial_observed_runs": (
                lifecycle_partial["runs"] if lifecycle_partial["runs"] else None
            ),
            **_lifecycle_block(lifecycle_partial, "partial_observed_"),
            "availability": availability["lifecycle"],
        },
        "outcomes": outcomes,
        "critic": critic,
        "wall_time": wall_time,
        "synthesis_agents": synthesis_agents,
        "usage_shares": usage_shares,
        "usage": {
            "complete_totals": complete_usage,
            "partial_observed_totals": partial_usage,
            "availability": availability["usage"],
        },
        "orchestrator_usage": {
            "by_step": _group_usage(run_list, state="complete", source="step"),
            "partial_observed_by_step": _group_usage(
                run_list, state="partial", source="step"
            ),
            "availability": availability["orchestrator_usage"],
        },
        "agent_usage": {
            "by_agent": _group_usage(run_list, state="complete", source="agent"),
            "partial_observed_by_agent": _group_usage(
                run_list, state="partial", source="agent"
            ),
            "availability": availability["agent_usage"],
        },
        "model_usage": {
            "by_model": _group_usage(run_list, state="complete", source="model"),
            "partial_observed_by_model": _group_usage(
                run_list, state="partial", source="model"
            ),
            "availability": availability["model_usage"],
        },
        "tool_failures": tool_failures,
        "artifact_writes": artifact_writes,
        "observed_reads": observed_reads,
    }
    return aggregate


def runs_by_host(runs: Iterable[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    """The runs grouped by the host that ran them, hosts in name order,
    each group in the order the runs came.

    The host is the row's own `host` (`_row_host`; a row without one
    reads as Claude Code), so a Codex run made before `run.host` existed
    lands with the Claude Code runs (and is read unmeasured there).

    The hosts are those of the rows a cohort counts. A duplicate-run-id
    conflict row says "these manifests conflict" and measures neither
    host (`aggregate_cohort` drops it), so it never opens a group of its
    own: it joins its host's group when that host has counted runs, and
    otherwise the first group, which is also where a conflict whose
    manifests disagree on the host lands (it reads as Claude Code,
    `load._duplicate_conflict`).
    """
    run_list = list(runs)
    counted = sorted({_row_host(run) for run in run_list if not _is_duplicate_conflict(run)})
    if not counted:
        return {_row_host(run_list[0]): run_list} if run_list else {}
    groups: dict[str, list[dict[str, Any]]] = {name: [] for name in counted}
    for run in run_list:
        name = _row_host(run)
        groups[name if name in groups else counted[0]].append(run)
    return groups


def aggregate_by_host(
    runs: Iterable[dict[str, Any]],
) -> tuple[dict[str, Any] | None, dict[str, dict[str, Any]] | None]:
    """The report's cohorts: `(aggregate, cohorts_by_host)`.

    The hosts' models, token accounting and tools differ, so no figure may
    add one host's runs to another's. A selection whose counted runs are of
    one host (or of none) is one cohort, `(aggregate_cohort(runs), None)`,
    exactly as before hosts were told apart. A selection of several hosts
    has no cohort over all of them: `(None, {host: aggregate_cohort(that
    host's group)})`, the groups of `runs_by_host`.
    """
    run_list = list(runs)
    groups = runs_by_host(run_list)
    if len(groups) < 2:
        return aggregate_cohort(run_list), None
    return None, {host: aggregate_cohort(group) for host, group in groups.items()}
