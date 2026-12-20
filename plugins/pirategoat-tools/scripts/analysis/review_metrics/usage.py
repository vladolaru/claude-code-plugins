"""Shared token-usage accumulation primitives."""

from __future__ import annotations

from typing import Iterable

from .contracts import (
    _REASONING_USAGE_FIELD,
    _USAGE_FIELDS,
    _reasoning_count,
    _sum_usage_maps,
)
from .sanitize import _nonnegative_int


def _empty_usage() -> dict[str, int]:
    return {field: 0 for field in _USAGE_FIELDS}


def _safe_usage(value: object) -> dict[str, int] | None:
    """A usage map, or None when any of the five counted keys is missing or
    not a count. The reasoning count is kept when the producer's rule
    (`run_payload._reasoning_count`) finds it usable, and otherwise left
    out, which marks the map's count missing: an optional field never
    invalidates the five."""
    if not isinstance(value, dict):
        return None
    result: dict[str, int] = {}
    for field in _USAGE_FIELDS:
        count = _nonnegative_int(value.get(field))
        if count is None:
            return None
        result[field] = count
    reasoning = _reasoning_count(value.get(_REASONING_USAGE_FIELD), result["output_tokens"])
    if reasoning is not None:
        result[_REASONING_USAGE_FIELD] = reasoning
    return result


def _add_usage(target: dict[str, int], value: object) -> bool:
    """Add a valid usage map's five counted keys into `target`: the cohort's
    sums, which carry no reasoning count (no cohort statistic reads one)."""
    usage = _safe_usage(value)
    if usage is None:
        return False
    for field in _USAGE_FIELDS:
        target[field] += usage[field]
    return True


def _sum_usage(values: Iterable[object]) -> dict[str, int] | None:
    """The sum of stored usage maps, or None when there is none or any is
    not a valid map (`_safe_usage`). The summing is the producer's own
    (`run_payload._sum_usage`, through `contracts`), so a stored sum that
    lost its reasoning count makes every sum it enters lose it too."""
    usages = []
    for value in values:
        usage = _safe_usage(value)
        if usage is None:
            return None
        usages.append(usage)
    return _sum_usage_maps(usages) if usages else None


def _dispatched_model(entry: object) -> str | None:
    """The model an agent-usage entry attributes its usage to, or None.

    ONE spelling, deliberately shared. `cohort._group_usage` keys its
    by-model buckets on this and `measure._model_usage_availability`
    certifies it; an entry the gate counted as attributed while the
    grouping dropped it into "unknown" is exactly the divergence that
    consolidating here prevents. Strict on purpose — an empty string
    names no model, so it attributes nothing.
    """
    if not isinstance(entry, dict):
        return None
    model = entry.get("model")
    return model if isinstance(model, str) and model else None

