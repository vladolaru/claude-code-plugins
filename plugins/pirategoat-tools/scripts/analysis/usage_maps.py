"""What a token-usage map is: its keys, how one is built, and how maps add.

A usage map is a plain dict of integers. Every map has the five counted
keys of `_empty_usage()`:

- `input_tokens`: input neither served from nor written to the cache;
- `cache_creation_input_tokens`: input written to the cache;
- `cache_read_input_tokens`: input served from the cache;
- `effective_input_tokens`, derived: input + cache creation + cache read,
  every input token the response processed;
- `output_tokens`: all output, reasoning included.

The sixth key, `reasoning_output_tokens` (`REASONING_OUTPUT_TOKENS`), is
how many of `output_tokens` the model spent reasoning: a part of the
output, never added to it or to any total. Its presence is the whole
rule, so a map needs no marker beside it:

- A response's map (`_usage_from_counts`) carries a recorded count that
  is usable (`_reasoning_count`: an exact integer from 0 to the
  response's output). A response with no output and no recorded count
  carries 0, because the count is a part of the output and nothing of
  nothing is exactly 0; Claude Code's synthetic API-error entries are
  such responses (65 of 65 in 40 main sessions on 2026-12-21 recorded no
  output and no count). A response leaves the key out when it recorded
  a value that is not a usable count, or recorded none and has output:
  its count is missing. Claude Code recorded a count above the output
  for 2 of 82,503 main-session responses on 2026-12-21, one whose last
  record reset `output_tokens` to 0 and one that recorded 0 throughout.
- A sum (`_sum_usage`) carries the key only when every map summed
  carries a usable one, because a sum that left out one response's count
  would read as a measured total that is short: missing, never short. A
  sum that lost the key is itself a map without it, so the loss carries
  through every sum of sums, a stored one read back included. The sum of
  no map carries 0: a step or a session with no response spent no
  output, so none of it was reasoning.

The session sources build and sum maps through `run_payload`, which
imports this module by name and re-exports what they use.
`review_metrics/contracts.py` loads it by exact path for the stored-map
readers, so it imports nothing but the standard library, defines no
dataclass, and does nothing at import. `manifest_sections`, which cannot
import the analysis package, mirrors the keys and `_reasoning_count`,
pinned by `test_usage_fields_extend_transcript_producer_fields` and
`test_manifest_sections_counts_reasoning_by_the_usage_maps_rule`.
"""

from __future__ import annotations

from typing import Iterable

REASONING_OUTPUT_TOKENS = "reasoning_output_tokens"


def _empty_usage() -> dict[str, int]:
    """A zero map of the five counted keys, in the key order the payload
    carries: the keys every usage map has, and the accumulator
    `_sum_usage` starts from. Not the sum of no response, which is
    `_sum_usage(())` and also carries a reasoning count of 0."""
    return {
        "input_tokens": 0,
        "cache_creation_input_tokens": 0,
        "cache_read_input_tokens": 0,
        "effective_input_tokens": 0,
        "output_tokens": 0,
    }


def _reasoning_count(value: object, output_tokens: object) -> int | None:
    """`value` when it is a usable reasoning count of a map whose output is
    `output_tokens`: an exact integer from 0 to that output (a part larger
    than its whole is not a count). None otherwise, absent included."""
    if type(value) is not int or type(output_tokens) is not int:
        return None
    return value if 0 <= value <= output_tokens else None


def _usage_from_counts(
    input_tokens: int,
    cache_creation_input_tokens: int,
    cache_read_input_tokens: int,
    output_tokens: int,
    reasoning_output_tokens: object = None,
) -> dict[str, int]:
    """One response's usage map from its token counts, by the rule in this
    module's docstring. A source passes the reasoning value the host
    recorded, whatever it is, or None when the host recorded none, never a
    substitute zero.

    Each of the four counts is an exact non-negative integer. A source
    that finds one it cannot read as one reports the response's usage
    invalid (`usage_valid` false) instead of calling this.
    """
    usage = {
        "input_tokens": input_tokens,
        "cache_creation_input_tokens": cache_creation_input_tokens,
        "cache_read_input_tokens": cache_read_input_tokens,
        "output_tokens": output_tokens,
        "effective_input_tokens": (
            input_tokens + cache_creation_input_tokens + cache_read_input_tokens
        ),
    }
    if reasoning_output_tokens is None and output_tokens == 0:
        usage[REASONING_OUTPUT_TOKENS] = 0
    elif (count := _reasoning_count(reasoning_output_tokens, output_tokens)) is not None:
        usage[REASONING_OUTPUT_TOKENS] = count
    return usage


def _sum_usage(usages: Iterable[dict[str, int]]) -> dict[str, int]:
    """The sum of usage maps, response maps and stored sums alike: the one
    way any two are added. The five counted keys add; the reasoning count
    follows this module's docstring."""
    total = _empty_usage()
    reasoning: int | None = 0
    for usage in usages:
        for key in total:
            total[key] += usage[key]
        count = _reasoning_count(usage.get(REASONING_OUTPUT_TOKENS), usage["output_tokens"])
        reasoning = None if reasoning is None or count is None else reasoning + count
    if reasoning is not None:
        total[REASONING_OUTPUT_TOKENS] = reasoning
    return total


def _usage_totals(
    responses: Iterable[tuple[dict[str, int], str | None]],
) -> tuple[dict[str, int], dict[str, dict[str, int]]]:
    """A session's total and per-model usage from its responses.

    `responses` holds one `(usage, model)` per response, already keyed by
    the source so each response appears once: its `_usage_from_counts()`
    map, and its model as the source's model grammar returned it (None
    leaves the response in the total and in no bucket). The per-model map
    is sorted by model name. Each is a `_sum_usage()`, so a bucket keeps
    its reasoning count when a response in another one lacks it.
    """
    responses = list(responses)
    grouped: dict[str, list[dict[str, int]]] = {}
    for usage, model in responses:
        if model:
            grouped.setdefault(model, []).append(usage)
    return (
        _sum_usage(usage for usage, _ in responses),
        {model: _sum_usage(grouped[model]) for model in sorted(grouped)},
    )
