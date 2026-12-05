#!/usr/bin/env python3
"""Validate and adjudicate source-bound decision-critic proposals.

The critic authors proposal-only fields through ``critic.py --save``, which
calls :func:`prepare_proposal` for stable adjustment IDs and
:func:`write_critic_verdict`, the one writer of the proposal and of its
digest-bound verdict marker. **The proposal is never rewritten afterwards.**

The orchestrator then submits verified IDs, refuted IDs with reasons and an
optional revised assessment through :func:`adjudicate`, which takes the output
lock once and makes exactly one ledger write — so a second adjudication is
detectable and a partial one impossible. :func:`adjudication_state` reads that
record back for step 11.

This module owns the ledger's read and validation surface —
:func:`validate_findings_document`, :func:`read_findings_file` and
:func:`write_findings`, the one write path for the findings ledger.

This module does not import ``agent.output`` anywhere in the module,
including inside functions: it owns the post-critic ledger schema, while
``agent/output.py`` owns the builder, and ``findings_ledger`` already
bridges the two in the other direction.
"""

import argparse
import collections
import copy
import hashlib
import json
import os
import re
import sys
import uuid
from typing import Callable, Mapping, NamedTuple

try:
    from . import atomic_io
    from .review_document import (
        CHECK_TEXT_FIELDS,
        normalize_verifies,
        OPTIONAL_CHECK_FIELDS,
        RECOMMENDATION_PRIORITIES,
        REQUIRED_CHECK_FIELDS,
        REQUIRED_FINDING_FIELDS,
        normalize_bounded_text,
        validate_finding_content_field,
        validate_ledger_ids,
        validate_review_content,
    )
    from .dispatch_status import AGENT_NAME_RE
    from .findings_ledger import (
        DROP_REASONS_CHECK,
        DROP_REASONS_FINDING,
        LEDGER_SCHEMA,
        NOTE_ID_RE,
        NOTE_OUTCOMES,
        RECONCILIATION_AGENT_LIST_FIELDS,
        RECONCILIATION_COUNT_FIELDS,
        RECONCILIATION_FIELDS,
        SOURCE_ID_RE,
        normalized_sources,
    )
    from .verdict_rules import (
        LEDGER_VERDICTS,
        NOT_APPLICABLE_VERDICT,
        REVIEW_VERDICTS,
        SEVERITY_RANK,
        VERDICT_RANK,
        summary_for,
    )
    from .run_paths import artifact_path
except ImportError:
    _scripts_parent = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    if _scripts_parent not in sys.path:
        sys.path.insert(0, _scripts_parent)
    from review import atomic_io
    from review.review_document import (
        CHECK_TEXT_FIELDS,
        normalize_verifies,
        OPTIONAL_CHECK_FIELDS,
        RECOMMENDATION_PRIORITIES,
        REQUIRED_CHECK_FIELDS,
        REQUIRED_FINDING_FIELDS,
        normalize_bounded_text,
        validate_finding_content_field,
        validate_ledger_ids,
        validate_review_content,
    )
    from review.dispatch_status import AGENT_NAME_RE
    from review.findings_ledger import (
        DROP_REASONS_CHECK,
        DROP_REASONS_FINDING,
        LEDGER_SCHEMA,
        NOTE_ID_RE,
        NOTE_OUTCOMES,
        RECONCILIATION_AGENT_LIST_FIELDS,
        RECONCILIATION_COUNT_FIELDS,
        RECONCILIATION_FIELDS,
        SOURCE_ID_RE,
        normalized_sources,
    )
    from review.verdict_rules import (
        LEDGER_VERDICTS,
        NOT_APPLICABLE_VERDICT,
        REVIEW_VERDICTS,
        SEVERITY_RANK,
        VERDICT_RANK,
        summary_for,
    )
    from review.run_paths import artifact_path

atomic_write_json = atomic_io.atomic_write_json

ACTIONS = ("promote", "demote", "rescope", "correct", "add", "remove")
TARGET_FINDING = "finding"
TARGET_CHECK = "check"
TARGET_KINDS = (TARGET_FINDING, TARGET_CHECK)
# `scope` is deliberately absent: it is derived from `line` to preserve the
# pairing described below, never set by the critic. IDs, provenance, and
# lifecycle fields are absent because they belong to the ledger and script.
FINDING_PATCH_FIELDS = (
    "severity", "title", "description", "recommendation", "file", "line",
    "category", "confidence",
)
CHECK_PATCH_FIELDS = CHECK_TEXT_FIELDS
ADD_REQUIRED_FIELDS = ("severity", "title", "file", "description",
                       "recommendation")
# Script-derived per-entry outcomes from the orchestrator's exact adjudication
# request. The request names only positive verified/refuted claims; every
# committed ID it omits is derived as OUTCOME_NOT_CHECKED. The outcome is
# recorded in the ledger beside the adjustment it belongs to — verified and
# not_checked in APPLIED_IDS_KEY, refuted in REJECTED_ADJUSTMENTS_KEY.
OUTCOME_KEY = "outcome"
OUTCOME_VERIFIED = "verified"
OUTCOME_REFUTED = "refuted"
OUTCOME_NOT_CHECKED = "not_checked"
OUTCOMES = (OUTCOME_VERIFIED, OUTCOME_REFUTED, OUTCOME_NOT_CHECKED)

# The orchestrator's revised ledger prose, submitted with the adjudication
# request. The adjustment vocabulary cannot address the reconciler's
# assessment or recommendations, so an applied batch that moves the ledger
# (`entry_moves_ledger`) invalidates them (see INVALIDATED_ASSESSMENTS_KEY
# below), and without revised text a REVISE run published an Assessment
# section that pointed at prose only a human could read. These keys are that
# prose's machine-readable seat: on apply the revised text BECOMES the
# ledger's, with the invalidation record left intact beside it. A
# wording-only batch leaves the prose standing, so the keys are optional
# there; revised text supplied anyway (a verified correction the prose
# restates) invalidates the prior the same way. Revised text is null or
# content (`prose_is_empty`): an empty value would be a second spelling of
# "not revised", and under a batch that moved nothing it would replace the
# reconciler's prose with nothing.
REVISED_ASSESSMENT_KEY = "revised_assessment"
REVISED_RECOMMENDATIONS_KEY = "revised_recommendations"
INVALIDATED_RECOMMENDATIONS_KEY = "invalidated_recommendations"


def prose_is_empty(value):
    """Whether ledger prose says nothing: a null or blank assessment, or
    recommendations with no entry under any priority.

    The one emptiness rule for the reconciler's prose and the orchestrator's
    revised text: the request validator refuses empty revised text by it,
    `_invalidate_prose` decides by it whether a prior is recorded as text or
    as the field's empty value, and the renderer decides by it whether an
    invalidation lost anything, so the three cannot disagree.
    """
    if isinstance(value, str):
        return not value.strip()
    if isinstance(value, dict):
        return not any(value.values())
    return True


_EMPTY_REVISED_TEXT = (
    "adjudication request: {key!r} names no {noun}; send null, or omit the "
    "key, when you are not revising it"
)

ADJUSTMENTS_FILENAME = artifact_path("", "critic_adjustments").name
FINDINGS_FILENAME = artifact_path("", "review_findings_json").name
CRITIC_VERDICT_FILENAME = artifact_path("", "critic_verdict").name
# One record per applied adjustment: `{"adjustment_id": ..., "outcome": ...}`.
# The id half is what makes a second adjudication of the same proposal
# detectable; the outcome half is the orchestrator's verdict on that decision,
# so the ledger — the artifact bot mode, baselines, and metrics actually
# read — carries what was probed rather than leaving it to the human report.
APPLIED_IDS_KEY = "applied_critic_adjustments"

# Where the ledger's pre-adjustment verdict goes the FIRST time an applying
# batch changes it — the same audit spirit as INVALIDATED_ASSESSMENTS_KEY below.
# First time only: a second round must name what the ledger came in as, not
# what the previous round left behind.
VERDICT_BEFORE_ADJUSTMENTS_KEY = "verdict_before_adjustments"
# The rejection half of the same audit trail: one record per adjustment the
# orchestrator refuted, carrying the refuted entry's action and target plus
# the reason the probe disproved it. The proposal file is never consulted
# downstream, so without this key a refuted decision would leave no trace in
# the findings ledger — the artifact bot mode, baselines, and metrics
# actually read. The shared Markdown renderer projects it alongside the
# applied decisions so the record accounts for every critic decision.
REJECTED_ADJUSTMENTS_KEY = "rejected_critic_adjustments"

# The only `schema` value ADJUSTMENTS_FILENAME is accepted under. A document
# carrying any other value — or none —
# is out of that template and refused whole, the same all-or-nothing way
# an unknown action or an unaddressable id is: a critic decision written
# against a contract this module does not honor must fail loudly rather
# than being silently accepted and possibly misread.
ADJUSTMENTS_SCHEMA = 2
VERDICT_MARKER_SCHEMA = 2
ADJUDICATION_SCHEMA = 2

# The canonical critic verdict vocabulary, owned here because this module is
# what commits it: `write_critic_verdict()` is the one writer of the marker,
# and `verdict_admits_proposal()` is the one rule for what each verdict may
# carry. critic.py, pipeline steps 10 and 11 and the offline metrics consumer
# read these rather than respelling them.
STAND_VERDICT = "STAND"
REVISE_VERDICT = "REVISE"
ESCALATE_VERDICT = "ESCALATE"
CRITIC_VERDICTS = (STAND_VERDICT, REVISE_VERDICT, ESCALATE_VERDICT)
# Deliberately NOT a member of CRITIC_VERDICTS: it is not a critique outcome,
# it is the record that no critique happened — pipeline step 10 commits it
# when quick mode skips the critic. Consumers that measure critique quality
# must exclude it; consumers that measure whether a critic ran must not.
CRITIC_VERDICT_SKIPPED = "SKIPPED"
VALID_CRITIC_VERDICTS = CRITIC_VERDICTS + (CRITIC_VERDICT_SKIPPED,)
# The ledger verdicts quick mode leaves unstressed, derived from the ladder:
# every verdict ranked below request_changes. `quick_mode_skips_critic` is
# the one test, read by step 10's orchestration (which commits
# CRITIC_VERDICT_SKIPPED) and by its briefing (which tells the orchestrator).
QUICK_MODE_SKIP_VERDICTS = tuple(
    verdict for verdict in LEDGER_VERDICTS
    if VERDICT_RANK[verdict] < VERDICT_RANK["request_changes"]
)


def quick_mode_skips_critic(config, ledger_verdict):
    """Whether step 10 skips the decision critic: quick mode is on and the
    reconciled ledger verdict (a validated LEDGER_VERDICTS value, or "" when
    no ledger was read) is one of QUICK_MODE_SKIP_VERDICTS."""
    return bool(config.get("quick")) and ledger_verdict in QUICK_MODE_SKIP_VERDICTS

# The verdicts a proposal may ride: REVISE, which says something the ladder
# reads moved, and a STAND that carries wording corrections. ESCALATE,
# SKIPPED, an unrecognized string and a missing file carry nothing.
PROPOSAL_VERDICTS = (STAND_VERDICT, REVISE_VERDICT)
# What each verdict may commit. A wording correction moves none of
# LEDGER_MOVES, so a batch of them rides STAND and is adjudicated like
# any proposal; REVISE is reserved for a batch that moves something the
# verdict ladder reads. Before this rule the critic could not return STAND
# with a wording correction, and 13 of 13 field runs came back REVISE.
WORDING_ONLY_ACTIONS = frozenset({"correct"})
# A `correct` may patch these, and then it is a scope move, not a wording correction.
_SCOPE_FIELDS = frozenset({"file", "line"})
# The two halves of the verdict rule, in the words every reader of it sees:
# the save channel's rejections, the critic's synthesis guidance, the
# step-10 briefing and decision-reviewer.md, which tests pin to these
# strings. What a REVISE batch moves (`_ledger_move_label` classifies an
# entry), and what a STAND batch may hold. The briefing once drifted to
# "every finding or check adjustment", and the move list was spelled both
# "membership change" and "the finding set".
LEDGER_MOVES = "a severity, a scope, a check or the finding set"
STAND_BATCH_RULE = "finding `correct` entries only, none touching `file` or `line`"


def _ledger_move_label(entry):
    """What one adjustment moves in the ledger, as a rejection message names
    it, or None for a wording correction.

    A move is anything the verdict ladder or the assessment rests on: any
    action but `correct`, a `correct` that touches a finding's file or line,
    or any correction of a check, since the record's verifications are
    evidence the assessment cites.
    """
    if not isinstance(entry, dict):
        return None
    action = entry.get("action")
    if action not in WORDING_ONLY_ACTIONS:
        return str(action)
    target = entry.get("target")
    if isinstance(target, dict) and target.get("kind") == TARGET_CHECK:
        return "correct(check)"
    fields = entry.get("fields")
    if isinstance(fields, dict) and _SCOPE_FIELDS & set(fields):
        return "correct(file/line)"
    return None


def entry_moves_ledger(entry):
    """Whether one adjustment moves something the verdict ladder or the
    assessment rests on (`_ledger_move_label` holds the rule)."""
    return _ledger_move_label(entry) is not None


def verdict_admits_proposal(verdict, proposal, *, strict=True):
    """The one problem with `proposal` under `verdict`, or None.

    Only STAND and REVISE carry a proposal at all. STAND carries wording
    corrections only; `strict` is the rule the critic is held to at its
    save channel: REVISE must move something, and a wording-only batch
    rides STAND. The commit and read sites pass `strict=False` and keep
    only the safety invariant (nothing under any other verdict, wording
    only under STAND), so a proposal committed before the rule — recorded
    run 6e6a is a REVISE of corrections alone — stays readable and
    adjudicable.
    """
    # Tolerant of a malformed document: the shape validator reports those
    # problems itself, and this rule must not turn them into a traceback.
    entries = proposal.get("adjustments") if isinstance(proposal, dict) else None
    if not isinstance(entries, list):
        entries = []
    entries = [entry for entry in entries if isinstance(entry, dict)]
    moving = sorted({
        label for label in map(_ledger_move_label, entries) if label is not None
    })
    if verdict not in PROPOSAL_VERDICTS and entries:
        return (
            f"{verdict} carries no proposal; only {' and '.join(PROPOSAL_VERDICTS)} "
            "commit adjustments, and nothing is adjudicated under any other verdict"
        )
    if verdict == STAND_VERDICT and moving:
        return (
            f"a {STAND_VERDICT} batch holds {STAND_BATCH_RULE}; "
            f"{', '.join(moving)} changes what the verdict ladder or the "
            f"assessment rests on and is a {REVISE_VERDICT}"
        )
    if strict and verdict == REVISE_VERDICT and not entries:
        return f"{REVISE_VERDICT} requires a non-empty adjustments batch"
    if strict and verdict == REVISE_VERDICT and not moving:
        return (
            f"a batch of wording corrections alone rides {STAND_VERDICT}; "
            f"a {REVISE_VERDICT} batch moves {LEDGER_MOVES}"
        )
    return None

_PROPOSAL_TOP_LEVEL_KEYS = frozenset({"schema", "adjustments"})
_PROPOSAL_ENTRY_KEYS = frozenset({"action", "target", "fields", "rationale"})
_PREPARED_ENTRY_KEYS = _PROPOSAL_ENTRY_KEYS | {"adjustment_id"}
_REQUEST_KEYS = frozenset({
    "schema",
    "verified",
    "refuted",
    REVISED_ASSESSMENT_KEY,
    REVISED_RECOMMENDATIONS_KEY,
})
_REFUTED_REQUEST_KEYS = frozenset({"adjustment_id", "rejection_reason"})
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")

# Discriminated outcomes of reading the findings ledger off disk, shared by
# every caller that reads it (see `read_findings_file()`). Absent is separate
# because callers answer it differently — step 11 treats a missing ledger as
# a different degradation from an unusable one — while every way of being
# unusable is one answer: nothing may read this file.
FINDINGS_READ_OK = "ok"
FINDINGS_READ_ABSENT = "absent"
FINDINGS_READ_INVALID = "invalid"

# What `read_findings_file()` hands back: the state above, the parsed object
# (only on FINDINGS_READ_OK), and the exception that produced a failure state
# (None only for OK). Carrying the exception is what lets a caller report the
# defect — a stale verdict, a malformed record — and not just "unreadable".
FindingsRead = collections.namedtuple(
    "FindingsRead", ("status", "findings", "error")
)

# Where an invalidated `assessment` goes. The adjustment vocabulary addresses
# finding fields and the content of recorded checks, but deliberately cannot
# address ledger-level prose. That leaves the
# reconciler's assessment as the one part of the artifact a critic round
# can invalidate but not correct: "one CRITICAL blocker" stays written
# above a list where the critical has just been demoted to low.
#
# The pipeline cannot re-derive that prose (it is LLM output, not a
# projection of the findings), so a batch that moves the ledger, or a
# revised assessment the orchestrator supplies, invalidates it rather than leaving
# it to contradict the ledger it summarizes. Invalidated, not
# deleted: the text moves here beside the ids of the decisions that
# invalidated it, the same way a removed finding moves into
# `findings_removed_by_critic` carrying the action that removed it. Revised
# text over a null assessment records `text: null` the same way, since that
# record is what attributes the standing text (`LEDGER_PROSE`). A list,
# because a second reconciliation-plus-critic round is a second invalidation and
# must not erase the first.
INVALIDATED_ASSESSMENTS_KEY = "invalidated_assessments"
ASSESSMENT_KEY = "assessment"
RECOMMENDATIONS_KEY = "recommendations"


class LedgerProse(NamedTuple):
    """How one piece of ledger prose is invalidated."""

    invalidated_key: str  # the ledger key its invalidation records go under
    record_field: str  # the record field that keeps the prior
    empty: Callable[[], object]  # the field's empty value, fresh on each call
    valid_prior: Callable[[object], bool]  # the shapes a recorded prior may take


def _valid_assessment_prior(prior):
    return prior is None or (isinstance(prior, str) and not prose_is_empty(prior))


def _valid_recommendations_prior(prior):
    return (
        isinstance(prior, dict)
        and set(prior) <= set(RECOMMENDATION_PRIORITIES)
        and all(
            isinstance(entries, list)
            and all(isinstance(entry, str) and entry.strip() for entry in entries)
            for entries in prior.values()
        )
    )


# The two pieces of ledger prose the adjustment vocabulary cannot address,
# in one table so both follow one invalidation rule (`_invalidate_prose`),
# one record validator and one renderer check. A recorded prior is the
# displaced text, or the field's empty value when revised text displaced
# nothing, since that record is what attributes the standing text to the
# orchestrator. The two writers this replaced had drifted: only the
# recommendations recorded an empty prior, so a revised assessment over a
# reconciler that wrote none rendered as reconciler-authored.
LEDGER_PROSE = {
    ASSESSMENT_KEY: LedgerProse(
        INVALIDATED_ASSESSMENTS_KEY, "text", lambda: None, _valid_assessment_prior,
    ),
    RECOMMENDATIONS_KEY: LedgerProse(
        INVALIDATED_RECOMMENDATIONS_KEY, "recommendations",
        lambda: {priority: [] for priority in RECOMMENDATION_PRIORITIES},
        _valid_recommendations_prior,
    ),
}


class AdjustmentValidationError(ValueError):
    """One rejected lifecycle request, carrying every independent problem."""

    def __init__(self, problems):
        self.problems = list(problems)
        super().__init__("\n".join(self.problems))


def _schema_is(value, expected):
    return isinstance(value, int) and not isinstance(value, bool) and value == expected


def _extra_key_problems(value, allowed, label):
    if not isinstance(value, dict):
        return []
    return [
        f"{label}: extra key {key!r} is not allowed"
        for key in sorted(set(value) - set(allowed))
    ]


def _validate_target(target, action, label):
    """Validate one action-discriminated finding/check target."""
    if not isinstance(target, dict):
        return [f"{label}: 'target' must be an object"]
    expected = {"kind"} if action == "add" else {"kind", "id"}
    allowed = expected | ({"id"} if action == "add" else set())
    problems = _extra_key_problems(target, allowed, f"{label}.target")
    if action == "add" and "id" in target:
        problems.append(
            f"{label}.target: add target must not include id; the ledger "
            "allocates it"
        )
    missing = sorted(expected - set(target))
    for key in missing:
        problems.append(f"{label}: missing required target.{key}")
    kind = target.get("kind")
    if kind not in TARGET_KINDS:
        problems.append(
            f"{label}.target: 'kind' must be one of {', '.join(TARGET_KINDS)}"
        )
        return problems
    if action == "add":
        if kind != TARGET_FINDING:
            problems.append(f"{label}: add can target only a finding")
        return problems
    target_id = target.get("id")
    if not isinstance(target_id, str) or not target_id:
        problems.append(f"{label}.target: 'id' must be a non-empty string")
    elif kind == TARGET_FINDING and not re.fullmatch(r"f[1-9][0-9]*", target_id):
        problems.append(f"{label}.target: finding id must use canonical fN form")
    elif kind == TARGET_CHECK and not re.fullmatch(r"c[1-9][0-9]*", target_id):
        problems.append(f"{label}.target: check id must use canonical cN form")
    return problems


def _validate_field_value(key, value, label):
    if key in FINDING_PATCH_FIELDS:
        try:
            validate_finding_content_field(key, value, label)
        except ValueError as error:
            return str(error)
    if key in CHECK_PATCH_FIELDS and (
        not isinstance(value, str) or not value.strip()
    ):
        return f"{label}: {key!r} must be a non-empty string"
    return None


def _validate_fields(fields, allowed_fields, label):
    """Reject anything outside one target kind's adjustable vocabulary."""
    if not isinstance(fields, dict):
        return [f"{label}: 'fields' must be an object"]
    problems = []
    for key, value in fields.items():
        if key not in allowed_fields:
            problems.append(
                f"{label}: field {key!r} is not adjustable "
                f"(allowed: {', '.join(allowed_fields)})"
            )
            continue
        problem = _validate_field_value(key, value, label)
        if problem:
            problems.append(problem)
    return problems


def _validate_proposal_entry(entry, label, *, require_adjustment_id):
    """Validate one proposal entry, before or after ID assignment."""
    if not isinstance(entry, dict):
        return [f"{label} must be an object"]

    allowed = (
        _PREPARED_ENTRY_KEYS if require_adjustment_id else _PROPOSAL_ENTRY_KEYS
    )
    problems = _extra_key_problems(entry, allowed, label)
    action = entry.get("action")
    if action not in ACTIONS:
        problems.append(
            f"{label}: unknown action {action!r} "
            f"(allowed: {', '.join(ACTIONS)})"
        )

    rationale = entry.get("rationale")
    if not isinstance(rationale, str) or not rationale.strip():
        problems.append(f"{label}: 'rationale' must be a non-empty string")

    target = entry.get("target")
    problems.extend(_validate_target(target, action, label))
    kind = target.get("kind") if isinstance(target, dict) else None

    fields = entry.get("fields")
    if fields is None and action == "remove":
        fields = {}
    allowed_fields = (
        CHECK_PATCH_FIELDS if kind == TARGET_CHECK else FINDING_PATCH_FIELDS
    )
    field_problems = _validate_fields(fields, allowed_fields, label)
    problems.extend(field_problems)
    if not field_problems:
        if action in ("promote", "demote") and "severity" not in fields:
            problems.append(
                f"{label}: {action} requires the severity field"
            )
        elif action == "rescope" and set(fields) != {"file", "line"}:
            problems.append(
                f"{label}: rescope requires exactly the file and line fields"
            )
        elif action == "correct" and "severity" in fields:
            problems.append(
                f"{label}: correct may not change severity; use promote or "
                "demote with the required severity field"
            )
        elif action == "correct" and not fields:
            problems.append(
                f"{label}: correct requires at least one field"
            )
        if (
            action in ("promote", "demote", "correct")
            and "file" in fields
            and "line" not in fields
        ):
            problems.append(
                f"{label}: a file change requires the line field as well "
                "(null for a file-scoped finding), so a moved finding never "
                "keeps a stale line"
            )
        if action == "add":
            missing = [key for key in ADD_REQUIRED_FIELDS if key not in fields]
            if missing:
                problems.append(
                    f"{label}: add requires fields {', '.join(missing)}"
                )
        elif action == "remove" and fields:
            problems.append(f"{label}: remove does not accept replacement fields")

    if kind == TARGET_CHECK and action not in ("correct", "remove"):
        problems.append(
            f"{label}: {action!r} is not allowed for check targets"
        )

    if require_adjustment_id:
        adjustment_id = entry.get("adjustment_id")
        if not isinstance(adjustment_id, str) or not adjustment_id:
            problems.append(
                f"{label}: 'adjustment_id' must be a non-empty string"
            )
    return problems


def _validate_proposal_entries(adjustments, *, require_adjustment_id):
    """Validate every entry plus invariants that belong to the whole batch."""
    problems = []
    seen_adjustment_ids = {}
    seen_targets = {}
    for index, entry in enumerate(adjustments):
        label = f"adjustment[{index}]"
        problems.extend(_validate_proposal_entry(
            entry, label, require_adjustment_id=require_adjustment_id
        ))
        if not isinstance(entry, dict):
            continue

        if require_adjustment_id:
            adjustment_id = entry.get("adjustment_id")
            if isinstance(adjustment_id, str) and adjustment_id:
                if adjustment_id in seen_adjustment_ids:
                    problems.append(
                        f"{label}: duplicate adjustment_id {adjustment_id!r} "
                        f"(also adjustment["
                        f"{seen_adjustment_ids[adjustment_id]}])"
                    )
                else:
                    seen_adjustment_ids[adjustment_id] = index

        action = entry.get("action")
        target = entry.get("target")
        target_kind = target.get("kind") if isinstance(target, dict) else None
        target_id = target.get("id") if isinstance(target, dict) else None
        if (
            action not in ACTIONS
            or action == "add"
            or target_kind not in TARGET_KINDS
            or not isinstance(target_id, str)
            or not target_id
        ):
            continue
        target_key = (target_kind, target_id)
        if target_key in seen_targets:
            first_index, first_action = seen_targets[target_key]
            if first_action == "remove":
                problems.append(
                    f"{label}: target {target_kind} {target_id!r} is removed by "
                    f"adjustment[{first_index}] in this batch"
                )
            else:
                problems.append(
                    f"{label}: duplicate target {target_kind} {target_id!r} — "
                    f"merge changes into one entry per target"
                )
        else:
            seen_targets[target_key] = (index, action)
    return problems


def validate_proposal_input(payload: Mapping[str, object]):
    """Return every problem in a critic-authored proposal input."""
    if not isinstance(payload, dict):
        return [f"{ADJUSTMENTS_FILENAME} must be a JSON object"]
    problems = _extra_key_problems(
        payload, _PROPOSAL_TOP_LEVEL_KEYS, ADJUSTMENTS_FILENAME
    )
    schema = payload.get("schema")
    if not _schema_is(schema, ADJUSTMENTS_SCHEMA):
        problems.append(
            f"{ADJUSTMENTS_FILENAME}: 'schema' must be "
            f"{ADJUSTMENTS_SCHEMA}, got {schema!r}"
        )
    adjustments = payload.get("adjustments")
    if not isinstance(adjustments, list):
        problems.append(
            f"{ADJUSTMENTS_FILENAME}: 'adjustments' must be a list"
        )
        return problems
    problems.extend(_validate_proposal_entries(
        adjustments, require_adjustment_id=False
    ))
    return problems


def prepare_proposal(payload: Mapping[str, object]) -> dict[str, object]:
    """Validate critic-authored proposal fields and assign stable IDs."""
    problems = validate_proposal_input(payload)
    if problems:
        raise AdjustmentValidationError(problems)
    document = copy.deepcopy(payload)
    used_ids = set()
    for entry in document["adjustments"]:
        if entry.get("fields") is None and entry.get("action") == "remove":
            entry["fields"] = {}
        adjustment_id = uuid.uuid4().hex
        while adjustment_id in used_ids:
            adjustment_id = uuid.uuid4().hex
        entry["adjustment_id"] = adjustment_id
        used_ids.add(adjustment_id)
    return document


def proposal_digest(document: Mapping[str, object]) -> str:
    """Hash the exact proposal bytes the verdict marker commits."""
    encoded = json.dumps(
        document,
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def validate_adjustments_document(payload):
    """Validate the persisted proposal — entries with their assigned IDs."""
    if not isinstance(payload, dict):
        return [f"{ADJUSTMENTS_FILENAME} must be a JSON object"]
    problems = _extra_key_problems(
        payload, _PROPOSAL_TOP_LEVEL_KEYS, ADJUSTMENTS_FILENAME
    )
    schema = payload.get("schema")
    if not _schema_is(schema, ADJUSTMENTS_SCHEMA):
        problems.append(
            f"{ADJUSTMENTS_FILENAME}: 'schema' must be "
            f"{ADJUSTMENTS_SCHEMA}, got {schema!r}"
        )
    adjustments = payload.get("adjustments")
    if not isinstance(adjustments, list):
        problems.append(
            f"{ADJUSTMENTS_FILENAME}: 'adjustments' must be a list"
        )
        return problems
    problems.extend(_validate_proposal_entries(
        adjustments, require_adjustment_id=True
    ))
    return problems


def empty_proposal():
    """The proposal a verdict with no adjustments commits: ESCALATE, SKIPPED,
    or a STAND with nothing to correct."""
    return {"schema": ADJUSTMENTS_SCHEMA, "adjustments": []}


def _validate_verdict_marker(marker):
    if not isinstance(marker, dict):
        return [f"{CRITIC_VERDICT_FILENAME} must be a JSON object"]
    problems = _extra_key_problems(
        marker,
        {"schema", "verdict", "proposal_digest"},
        CRITIC_VERDICT_FILENAME,
    )
    if not _schema_is(marker.get("schema"), VERDICT_MARKER_SCHEMA):
        problems.append(
            f"{CRITIC_VERDICT_FILENAME}: 'schema' must be "
            f"{VERDICT_MARKER_SCHEMA}"
        )
    verdict = marker.get("verdict")
    if verdict not in VALID_CRITIC_VERDICTS:
        problems.append(
            f"{CRITIC_VERDICT_FILENAME}: unknown verdict {verdict!r}"
        )
    digest = marker.get("proposal_digest")
    if not isinstance(digest, str) or not _SHA256_RE.fullmatch(digest):
        problems.append(
            f"{CRITIC_VERDICT_FILENAME}: 'proposal_digest' must be a sha256"
        )
    return problems


def write_critic_verdict(output_dir, verdict, proposal):
    """The one writer of the proposal file and its verdict marker.

    Called under the caller's lock, with the marker written last so an
    interrupted publication leaves a proposal nothing will read. The proposal
    is never rewritten afterwards: adjudication is recorded in the ledger.
    """
    if verdict not in VALID_CRITIC_VERDICTS:
        raise ValueError(f"unknown critic verdict {verdict!r}")
    problems = validate_adjustments_document(proposal)
    if problems:
        raise AdjustmentValidationError(problems)
    problem = verdict_admits_proposal(verdict, proposal, strict=False)
    if problem:
        raise ValueError(problem)
    digest = proposal_digest(proposal)
    adjustments_path = artifact_path(output_dir, "critic_adjustments")
    verdict_path = artifact_path(output_dir, "critic_verdict")
    adjustments_path.parent.mkdir(exist_ok=True)
    atomic_write_json(adjustments_path, proposal)
    atomic_write_json(
        verdict_path,
        {
            "schema": VERDICT_MARKER_SCHEMA,
            "verdict": verdict,
            "proposal_digest": digest,
        },
    )
    return digest


def read_verdict_marker(output_dir):
    """The validated verdict marker on its own, or a raise.

    The marker is a fact even when the proposal it binds is unreadable —
    the evidence projection reports such a verdict beside `adjustments:
    None` — so the marker has one reader, which `read_committed_proposal`
    calls before it goes on to bind the proposal.
    """
    marker = atomic_io.read_json_object(
        artifact_path(output_dir, "critic_verdict"),
        CRITIC_VERDICT_FILENAME,
    )
    problems = _validate_verdict_marker(marker)
    if problems:
        raise AdjustmentValidationError(problems)
    return marker


def read_committed_proposal(output_dir):
    """Return (verdict, proposal) only when the marker binds the proposal."""
    marker = read_verdict_marker(output_dir)
    proposal = atomic_io.read_json_object(
        artifact_path(output_dir, "critic_adjustments"), ADJUSTMENTS_FILENAME
    )
    problems = validate_adjustments_document(proposal)
    if problems:
        raise AdjustmentValidationError(problems)
    if marker["proposal_digest"] != proposal_digest(proposal):
        raise ValueError(
            "proposal digest mismatch: the proposal changed after its "
            "verdict was committed"
        )
    problem = verdict_admits_proposal(marker["verdict"], proposal, strict=False)
    if problem:
        raise ValueError(problem)
    return marker["verdict"], proposal


def read_critic_verdict(output_dir):
    """Read the verdict from a complete source-bound critic snapshot.

    Returns the validated verdict, or ``None`` when the marker or adjacent
    proposal is absent, malformed, schema-invalid, or digest-mismatched. The
    presentation mapping downstream consumers need instead — ``SKIPPED`` and
    an unusable snapshot both reading as ``unavailable`` — lives next door in
    :func:`critic_verdict_for_state`.
    """
    try:
        verdict, _proposal = read_committed_proposal(output_dir)
    except (OSError, ValueError, json.JSONDecodeError):
        return None
    return verdict


def critic_verdict_for_state(output_dir):
    """Read the critic's verdict the way `state["critic_verdict"]` wants it.

    A thin presentation wrapper around `read_critic_verdict()`: a missing
    or unparseable verdict file and an explicit "SKIPPED" both collapse to
    "unavailable" here, so downstream consumers (pirategoat-bot) correctly
    show "not cross-validated" either way. Named and kept beside the raw
    reader specifically so a future consumer reaches for this one instead
    of re-deriving the same two-way mapping inline — the trap step 11 used
    to fall into before this existed.
    """
    verdict = read_critic_verdict(output_dir)
    return (
        "unavailable"
        if verdict in (None, CRITIC_VERDICT_SKIPPED)
        else verdict
    )


_LEDGER_EXTENSION_FIELDS = frozenset({
    "host_context_banner",
    APPLIED_IDS_KEY,
    VERDICT_BEFORE_ADJUSTMENTS_KEY,
    "findings_removed_by_critic",
    "checks_removed_by_critic",
    REJECTED_ADJUSTMENTS_KEY,
    INVALIDATED_ASSESSMENTS_KEY,
    INVALIDATED_RECOMMENDATIONS_KEY,
    "dropped_findings",
    "dropped_checks",
    "orchestrator_notes",
})
_BASE_FINDING_FIELDS = REQUIRED_FINDING_FIELDS
_OPTIONAL_FINDING_FIELDS = frozenset({
    "severity_floor", "scope", "code_snippet", "references",
    "behavior_evidence", "source_cited", "channel", "critic_adjustment",
    "sources", "severity_note",
})
_CHECK_FIELDS = (
    REQUIRED_CHECK_FIELDS | OPTIONAL_CHECK_FIELDS
    | {"critic_adjustment", "sources"}
)


def _require_nonnegative_integer(value, label):
    if type(value) is not int or value < 0:
        raise ValueError(f"{label} must be a non-negative integer")


def _validate_unique_strings(value, label, *, nullable=False):
    if nullable and value is None:
        return
    if (
        not isinstance(value, list)
        or any(not isinstance(item, str) or not item.strip() for item in value)
        or len(value) != len(set(value))
    ):
        raise ValueError(f"{label} must be a list of unique non-empty strings")


def _is_agent_name(value):
    """The one producer agent-name grammar, shared with dispatch."""
    return (
        isinstance(value, str) and AGENT_NAME_RE.fullmatch(value) is not None
    )


def _validate_agent_names(value, label, *, nullable=False):
    if nullable and value is None:
        return
    if (
        not isinstance(value, list)
        or any(not _is_agent_name(item) for item in value)
        or len(value) != len(set(value))
    ):
        raise ValueError(
            f"{label} must be a list of unique lowercase agent names"
        )


def _validate_reconciliation(value):
    label = f"{FINDINGS_FILENAME}: meta.reconciliation"
    if not isinstance(value, dict) or set(value) != RECONCILIATION_FIELDS:
        raise ValueError(f"{label} must have the exact canonical fields")
    for field in RECONCILIATION_COUNT_FIELDS:
        _require_nonnegative_integer(value[field], f"{label}.{field}")
    judged = (
        value["verified_concern_count"]
        + value["false_positive_concern_count"]
        + value["out_of_scope_concern_count"]
    )
    if judged != value["grouped_concern_count"]:
        raise ValueError(
            f"{label}: classification counts do not partition "
            "grouped_concern_count"
        )
    for field in RECONCILIATION_AGENT_LIST_FIELDS:
        _validate_agent_names(
            value[field],
            f"{label}.{field}",
            nullable=field != "reviewing_agents",
        )
    not_applicable = value["not_applicable_agents"]
    if not isinstance(not_applicable, list):
        raise ValueError(f"{label}.not_applicable_agents must be a list")
    names = []
    for index, agent in enumerate(not_applicable):
        entry = f"{label}.not_applicable_agents[{index}]"
        if not isinstance(agent, dict) or set(agent) != {"name", "skip_reason"}:
            raise ValueError(f"{entry} is malformed")
        if not _is_agent_name(agent["name"]):
            raise ValueError(f"{entry}.name must be a lowercase agent name")
        normalize_bounded_text(agent["skip_reason"], f"{entry}.skip_reason")
        names.append(agent["name"])
    if len(names) != len(set(names)):
        raise ValueError(f"{label}.not_applicable_agents contains duplicates")


def _validate_not_applicable_ledger(reconciliation, extensions):
    """A not_applicable ledger is the pipeline's record that nothing was reviewable.

    No reviewer ran, no reconciliator grouped anything and no critic
    adjusted it, so every count is zero, every agent list is empty and no
    critic or host provenance rides on it. `validate_review_content` has
    already required the `skip_reason` and the empty finding list.
    """
    label = f"{FINDINGS_FILENAME}: not_applicable ledger"
    if any(reconciliation[field] for field in RECONCILIATION_COUNT_FIELDS):
        raise ValueError(f"{label} must carry zero reconciliation counts")
    if (
        any(reconciliation[field] for field in RECONCILIATION_AGENT_LIST_FIELDS)
        or reconciliation["not_applicable_agents"]
    ):
        raise ValueError(f"{label} must name no agents")
    # The builder writes `dropped_findings`, `dropped_checks` and
    # `orchestrator_notes` as empty lists on every ledger; only a populated
    # extension is provenance.
    if any(extensions.values()):
        raise ValueError(f"{label} carries no critic or host provenance")


def _validate_host_context_banner(value):
    label = f"{FINDINGS_FILENAME}: host_context_banner"
    if (
        not isinstance(value, dict)
        or set(value) != {"degraded", "reason", "message", "unresolved"}
        or value.get("degraded") is not True
        or value.get("reason") not in ("partial_unresolved", "fully_unavailable")
        or not isinstance(value.get("message"), str)
        or not value["message"].strip()
        or not isinstance(value.get("unresolved"), list)
    ):
        raise ValueError(f"{label} is malformed")
    for index, unresolved in enumerate(value["unresolved"]):
        if (
            not isinstance(unresolved, dict)
            or not isinstance(unresolved.get("name"), str)
            or not unresolved["name"].strip()
            or not isinstance(unresolved.get("reason"), str)
            or not unresolved["reason"].strip()
            or (
                "source" in unresolved
                and not isinstance(unresolved["source"], str)
            )
        ):
            raise ValueError(f"{label}.unresolved[{index}] is malformed")


def _validate_critic_provenance(value, label, *, removed):
    """Validate one ledger entry's critic_adjustment provenance, if any.

    The applier is the only writer of this block and it writes one shape;
    this boundary checks that shape, not a per-action grammar the applier
    cannot emit. The one action that is not free is `remove`: it belongs to
    an entry parked in a `*_removed_by_critic` list, and to nothing else.
    """
    if value is None and not removed:
        return
    if (
        not isinstance(value, dict)
        or value.get("action") not in ACTIONS
        or (value["action"] == "remove") != removed
        or not isinstance(value.get("rationale"), str)
        or not value["rationale"].strip()
        or ("prior" in value and not isinstance(value["prior"], dict))
        or set(value) - {"action", "rationale", "prior"}
    ):
        raise ValueError(f"{label}: critic_adjustment provenance is malformed")


def _checks_without_sources(checks):
    """Checks as the review-document validators know them: `sources` is a
    ledger extension the document shape does not carry."""
    return [
        {key: value for key, value in check.items() if key != "sources"}
        if isinstance(check, dict) else check
        for check in checks
    ]


def _validate_sources(value, label, *, with_severity):
    """`sources` on a ledger finding or check, in the builder's grammar.

    A finding's entries may carry the source `severity` findings_save.py
    stamps from the context and may cite a confirmed orchestrator note; a
    check's do neither.
    """
    normalized_sources(
        value, label, allow_severity=with_severity, allow_note=with_severity
    )


def _validate_dropped(
    value, label, *, reasons, evidence_optional_for, stamped_fields=frozenset()
):
    """`stamped_fields` are the pipeline-stamped extras this collection
    carries: findings_save.py stamps `scope_status` on a dropped finding
    and nothing on a dropped check."""
    if not isinstance(value, list):
        raise ValueError(f"{label} must be a list")
    seen = set()
    allowed = {"reviewer", "id", "reason", "evidence"} | set(stamped_fields)
    for index, entry in enumerate(value):
        entry_label = f"{label}[{index}]"
        if (
            not isinstance(entry, dict)
            or not {"reviewer", "id", "reason"} <= set(entry)
            or not set(entry) <= allowed
            or not isinstance(entry["reviewer"], str)
            or not entry["reviewer"].strip()
            or not isinstance(entry["id"], str)
            or SOURCE_ID_RE.fullmatch(entry["id"]) is None
            or entry["reason"] not in reasons
        ):
            raise ValueError(f"{entry_label} is malformed")
        if "evidence" in entry or entry["reason"] not in evidence_optional_for:
            normalize_bounded_text(entry.get("evidence"), f"{entry_label}.evidence")
        if "scope_status" in entry and (
            not isinstance(entry["scope_status"], str)
            or not entry["scope_status"].strip()
        ):
            raise ValueError(f"{entry_label}.scope_status is malformed")
        key = (entry["reviewer"], entry["id"])
        if key in seen:
            raise ValueError(f"{entry_label} repeats {key[0]}:{key[1]}")
        seen.add(key)


def _validate_orchestrator_notes(value):
    label = f"{FINDINGS_FILENAME}: orchestrator_notes"
    if not isinstance(value, list):
        raise ValueError(f"{label} must be a list")
    seen = set()
    for index, entry in enumerate(value):
        entry_label = f"{label}[{index}]"
        if (
            not isinstance(entry, dict)
            or not {"id", "outcome", "evidence"} <= set(entry)
            or not set(entry) <= {"id", "outcome", "evidence", "note", "verifies"}
            or not isinstance(entry["id"], str)
            or NOTE_ID_RE.fullmatch(entry["id"]) is None
            or entry["outcome"] not in NOTE_OUTCOMES
        ):
            raise ValueError(f"{entry_label} is malformed")
        normalize_bounded_text(entry["evidence"], f"{entry_label}.evidence")
        if "verifies" in entry:
            # The builder's grammar: a present citation is a non-empty list
            # of distinct canonical ids on a confirmed note, nothing else.
            cited = normalize_verifies(entry["verifies"], entry_label)
            if cited != entry["verifies"] or entry["outcome"] != "confirmed":
                raise ValueError(f"{entry_label}.verifies is malformed")
        if "note" in entry:
            normalize_bounded_text(entry["note"], f"{entry_label}.note")
        if entry["id"] in seen:
            raise ValueError(f"{entry_label} repeats {entry['id']}")
        seen.add(entry["id"])


def _validate_ledger_finding(finding, index, *, removed=False):
    label = (
        f"{FINDINGS_FILENAME}: "
        f"{'findings_removed_by_critic' if removed else 'findings'}[{index}]"
    )
    allowed = _BASE_FINDING_FIELDS | _OPTIONAL_FINDING_FIELDS
    if not isinstance(finding, dict) or not set(finding) <= allowed:
        raise ValueError(f"{label} has unexpected fields")
    line = finding.get("line")
    if line is None and finding.get("scope") != "file":
        raise ValueError(f"{label} file scope is not canonical")
    if line is not None and "scope" in finding:
        raise ValueError(f"{label} line scope is not canonical")
    if finding.get("channel") == "blocking":
        raise ValueError(f"{label}.channel must omit the blocking default")
    if "sources" in finding:
        _validate_sources(finding["sources"], label, with_severity=True)
    if "severity_note" in finding:
        normalize_bounded_text(finding["severity_note"], f"{label}.severity_note")
    _validate_critic_provenance(
        finding.get("critic_adjustment"), label, removed=removed
    )


def _validate_ledger_check(check, index, *, removed=False):
    label = (
        f"{FINDINGS_FILENAME}: "
        f"{'checks_removed_by_critic' if removed else 'checks'}[{index}]"
    )
    if not isinstance(check, dict) or not set(check) <= _CHECK_FIELDS:
        raise ValueError(f"{label} has unexpected fields")
    if "sources" in check:
        _validate_sources(check["sources"], label, with_severity=False)
    _validate_critic_provenance(
        check.get("critic_adjustment"), label, removed=removed
    )


def _validate_invalidation_records(key, value, applied_ids):
    """Validate one ledger prose field's invalidation records (`LEDGER_PROSE`)."""
    prose = LEDGER_PROSE[key]
    label = f"{FINDINGS_FILENAME}: {prose.invalidated_key}"
    if not isinstance(value, list) or not value:
        raise ValueError(f"{label} must be a non-empty list")
    for index, record in enumerate(value):
        if (
            not isinstance(record, dict)
            or set(record) != {
                prose.record_field, "invalidated_by_critic_adjustment_ids",
            }
            or not prose.valid_prior(record[prose.record_field])
        ):
            raise ValueError(f"{label}[{index}] is malformed")
        ids = record["invalidated_by_critic_adjustment_ids"]
        _validate_unique_strings(ids, f"{label}[{index}] adjustment ids")
        if not ids or not set(ids) <= applied_ids:
            raise ValueError(f"{label}[{index}] cites unknown adjustments")


def validate_findings_document(document):
    """Validate one exact canonical post-critic findings ledger.

    This is the single reader-boundary authority for the findings ledger.
    The ledger is review content plus two things a reviewer document does not
    have: the reconciliation block and the critic applier's provenance. The
    content half is delegated to :func:`validate_review_content`; only those
    two extensions are checked here.
    """
    if not isinstance(document, dict):
        raise ValueError(f"{FINDINGS_FILENAME} must be a JSON object")
    # Shallow copies, not a deep one: the only keys removed are top-level
    # and one inside `meta`, and every validator below reads without
    # writing. Deep-copying the whole ledger — findings, removed entries,
    # checks, every prose string — ran on each of the dozen-odd validations
    # a single run performs.
    base = dict(document)
    extensions = {
        field: base.pop(field)
        for field in _LEDGER_EXTENSION_FIELDS
        if field in base
    }
    checks_in = base.get("checks")
    if isinstance(checks_in, list):
        base["checks"] = _checks_without_sources(checks_in)
    meta = base.get("meta")
    reconciliation = None
    if isinstance(meta, dict):
        meta = dict(meta)
        base["meta"] = meta
        reconciliation = meta.pop("reconciliation", None)
    try:
        validate_review_content(base, schema=LEDGER_SCHEMA)
    except ValueError as error:
        raise ValueError(f"{FINDINGS_FILENAME}: {error}") from error
    if document["verdict"] not in REVIEW_VERDICTS:
        raise ValueError(f"{FINDINGS_FILENAME}: ledger verdict is invalid")
    if (
        isinstance(document["assessment"], str)
        and not document["assessment"].strip()
    ):
        raise ValueError(f"{FINDINGS_FILENAME}: assessment must not be blank")
    if reconciliation is None:
        raise ValueError(
            f"{FINDINGS_FILENAME}: meta.reconciliation is required"
        )
    _validate_reconciliation(reconciliation)
    if document["verdict"] == NOT_APPLICABLE_VERDICT:
        _validate_not_applicable_ledger(reconciliation, extensions)
    if "host_context_banner" in extensions:
        _validate_host_context_banner(extensions["host_context_banner"])
    _validate_dropped(
        extensions.get("dropped_findings", []),
        f"{FINDINGS_FILENAME}: dropped_findings",
        reasons=DROP_REASONS_FINDING, evidence_optional_for={"prefiltered"},
        stamped_fields={"scope_status"},
    )
    _validate_dropped(
        extensions.get("dropped_checks", []),
        f"{FINDINGS_FILENAME}: dropped_checks",
        reasons=DROP_REASONS_CHECK, evidence_optional_for=set(),
    )
    _validate_orchestrator_notes(extensions.get("orchestrator_notes", []))

    live_findings = document["findings"]
    live_checks = document["checks"]
    removed_findings = extensions.get("findings_removed_by_critic", [])
    removed_checks = extensions.get("checks_removed_by_critic", [])
    if not isinstance(removed_findings, list) or (
        "findings_removed_by_critic" in extensions and not removed_findings
    ):
        raise ValueError(
            f"{FINDINGS_FILENAME}: findings_removed_by_critic must be a "
            "non-empty list"
        )
    if not isinstance(removed_checks, list) or (
        "checks_removed_by_critic" in extensions and not removed_checks
    ):
        raise ValueError(
            f"{FINDINGS_FILENAME}: checks_removed_by_critic must be a "
            "non-empty list"
        )
    for index, finding in enumerate(live_findings):
        _validate_ledger_finding(finding, index)
    for index, finding in enumerate(removed_findings):
        _validate_ledger_finding(finding, index, removed=True)
    for index, check in enumerate(live_checks):
        _validate_ledger_check(check, index)
    for index, check in enumerate(removed_checks):
        _validate_ledger_check(check, index, removed=True)
    try:
        checks_for_ids = _checks_without_sources(live_checks + removed_checks)
        validate_ledger_ids(
            live_findings + removed_findings,
            checks_for_ids,
            base["meta"]["next_finding_number"],
            base["meta"]["next_check_number"],
        )
    except ValueError as error:
        raise ValueError(f"{FINDINGS_FILENAME}: {error}") from error

    applied_records = _load_recorded_records(document)
    if any(
        record[OUTCOME_KEY] not in (OUTCOME_VERIFIED, OUTCOME_NOT_CHECKED)
        for record in applied_records
    ):
        raise ValueError(f"{FINDINGS_FILENAME}: applied outcomes are invalid")
    applied_by_id = _records_by_adjustment_id(applied_records, APPLIED_IDS_KEY)
    rejected_records = _load_rejected_records(document)
    rejected_by_id = _records_by_adjustment_id(
        rejected_records, REJECTED_ADJUSTMENTS_KEY
    )
    if set(applied_by_id) & set(rejected_by_id):
        raise ValueError(
            f"{FINDINGS_FILENAME}: adjustment ids are both applied and rejected"
        )
    has_adjusted_entries = any(
        item.get("critic_adjustment") is not None
        for item in live_findings + live_checks + removed_findings + removed_checks
    )
    if applied_by_id and not has_adjusted_entries:
        raise ValueError(
            f"{FINDINGS_FILENAME}: applied records have no critic provenance"
        )
    critic_requires_applied = (
        has_adjusted_entries
        or "findings_removed_by_critic" in extensions
        or "checks_removed_by_critic" in extensions
        or VERDICT_BEFORE_ADJUSTMENTS_KEY in extensions
        or INVALIDATED_ASSESSMENTS_KEY in extensions
        or INVALIDATED_RECOMMENDATIONS_KEY in extensions
    )
    if critic_requires_applied and not applied_by_id:
        raise ValueError(
            f"{FINDINGS_FILENAME}: critic provenance has no applied records"
        )
    if APPLIED_IDS_KEY in extensions and not applied_records:
        raise ValueError(f"{FINDINGS_FILENAME}: applied records must not be empty")
    if REJECTED_ADJUSTMENTS_KEY in extensions and not rejected_records:
        raise ValueError(f"{FINDINGS_FILENAME}: rejected records must not be empty")
    if VERDICT_BEFORE_ADJUSTMENTS_KEY in extensions and extensions[
        VERDICT_BEFORE_ADJUSTMENTS_KEY
    ] not in LEDGER_VERDICTS:
        raise ValueError(
            f"{FINDINGS_FILENAME}: verdict_before_adjustments is invalid"
        )
    for key, prose in LEDGER_PROSE.items():
        if prose.invalidated_key in extensions:
            _validate_invalidation_records(
                key, extensions[prose.invalidated_key], set(applied_by_id)
            )
    return document


def read_findings_file(path):
    """Read the findings ledger into a discriminated result.

    ONE spelling of open-parse-shape-check for the ledger, shared by every
    caller: before it existed the call sites opened this file with slightly
    different guards, and the differences between them were accidents rather
    than decisions — one of them even opened the file with the platform's
    locale encoding while the others pinned UTF-8.

    Returns a `FindingsRead`. Only the absent/unusable split is preserved,
    because that is the only distinction a caller acts on; every way of
    being unusable means the same thing to all of them — nothing may read
    this ledger. The originating error travels along so a caller can name
    the defect rather than only the state.
    """
    try:
        with open(path, "r", encoding="utf-8") as f:
            findings = json.load(f)
    except FileNotFoundError as err:
        return FindingsRead(FINDINGS_READ_ABSENT, None, err)
    except (
        OSError, UnicodeDecodeError, json.JSONDecodeError, RecursionError
    ) as err:
        return FindingsRead(FINDINGS_READ_INVALID, None, err)
    try:
        validate_findings_document(findings)
    except (ValueError, RecursionError) as err:
        return FindingsRead(FINDINGS_READ_INVALID, None, err)
    return FindingsRead(FINDINGS_READ_OK, findings, None)


def _unreadable_ledger(read):
    """Name the defect that made the ledger unusable, not just the state.

    Every non-OK read carries the exception that produced it, so the caller
    reports what is actually wrong with the file — the alternative, a bare
    status, sent a reader looking for a defect the module already knew.
    """
    return (
        f"{FINDINGS_FILENAME} is not a readable ledger "
        f"({read.status}): {read.error}"
    )


def write_findings(output_dir, findings):
    """The ONE sanctioned write path for the findings ledger.

    Replaces the file atomically through the shared `atomic_write_json`.

    Addressed by output directory, not by path, like every other public
    entry point in this module (`read_critic_verdict`, `adjudicate`). The
    filename is this module's constant, so a caller cannot point the
    sanctioned writer at the wrong file — which matters most for the one
    writer the pipeline cannot check, the review-reconciliator agent
    following a taught snippet.

    Three callers exist across a run: the review-reconciliator agent's first
    write (taught in `agents/review-reconciliator.md`, via
    `findings_save.py`), the pipeline's own not_applicable ledger at step 5
    (`findings_save.save_not_applicable`) and `adjudicate()` below; the
    abstention is removed only by `retire_not_applicable()` beside it. One
    primitive means one place where the ledger's atomicity and its filename
    are decided; every write is validated before it reaches here, and no
    change to this file is ever a hand edit.
    """
    if not isinstance(findings, dict):
        raise ValueError(f"{FINDINGS_FILENAME} must be a JSON object")
    atomic_write_json(artifact_path(output_dir, "review_findings_json"), findings)


def retire_not_applicable(output_dir):
    """Delete the ledger when it is the pipeline's abstention, and only then.

    Every step-5 attempt calls it first, so no attempt leaves an earlier
    attempt's not_applicable ledger for step 11 to publish, while a
    reconciliator's ledger is never step 5's to delete. The read, the check
    and the delete happen under the output-directory lock, which excludes
    `adjudicate()` only: `write_findings()` and its other callers write
    without it, and it cannot be taken there because the lock is not
    reentrant and `adjudicate()` holds it around that write. No unlocked
    write can race this one: the abstention's own save is step 5's, run in
    sequence, and the reconciliator's save comes after step 6, and once any
    step after 5 has run step 5 is refused (`pipeline.step_refusal`).
    """
    path = artifact_path(output_dir, "review_findings_json")
    with atomic_io.output_dir_lock(output_dir):
        read = read_findings_file(path)
        if (
            read.status == FINDINGS_READ_OK
            and read.findings["verdict"] == NOT_APPLICABLE_VERDICT
        ):
            path.unlink(missing_ok=True)


def _apply_scope_pairing(finding, line_is_null):
    """Keep `scope` and `line` consistent for one finding.

    The contract is a pair, not two independent fields: schemas/
    review-output.ts declares `scope?: 'file'` as "present (with
    line: null) when the finding is file-scoped", and output.py sets
    `finding['scope'] = 'file'` only for file-scoped findings, which its
    Markdown renderer then branches on. A patch that moved `line`
    without moving `scope` would publish a line-anchored finding still
    marked file-scoped, or a null line with no marker at all.
    """
    if line_is_null:
        finding["scope"] = "file"
    else:
        finding.pop("scope", None)


def _recount_summary(review, findings):
    """Project the shared review-state derivation into the ledger summary.

    An out-of-vocabulary severity would silently drop out of
    `by_severity` while still counting in `total_findings`, publishing a
    summary that undercounts its own list. Every write through this
    module is validated, so the only source is a malformed pre-existing
    ledger — which is worth failing on, not smoothing over.

    The block is replaced rather than patched key by key: the canonical
    validator compares `summary` against this exact derivation, so a key
    that survived a recount was already rejected on the next read.

    Returns the complete shared derivation so the caller publishes its
    gating verdict without choosing a population or applying thresholds
    itself.
    """
    try:
        derived = summary_for(findings)
    except ValueError as error:
        raise ValueError(f"{FINDINGS_FILENAME}: {error}") from error
    review["summary"] = derived["summary"]
    return derived


def _applied_record(value):
    """Validate one schema-2 applied adjustment record."""
    if (
        isinstance(value, dict)
        and isinstance(value.get("adjustment_id"), str)
        and value["adjustment_id"]
        and set(value) == {"adjustment_id", OUTCOME_KEY}
        and value.get(OUTCOME_KEY) in OUTCOMES
    ):
        return dict(value)
    return None


def _load_recorded_records(findings):
    """Read the adjustment records the findings file already contains."""
    recorded = findings.get(APPLIED_IDS_KEY)
    if recorded is None:
        return []
    records = [_applied_record(value) for value in recorded] if isinstance(
        recorded, list
    ) else None
    if records is None or None in records:
        raise ValueError(
            f"{FINDINGS_FILENAME}: {APPLIED_IDS_KEY!r} must be a list of "
            f"records carrying a non-empty string 'adjustment_id'"
        )
    return records


def _load_rejected_records(findings):
    """Read complete schema-2 rejection audit records."""
    recorded = findings.get(REJECTED_ADJUSTMENTS_KEY)
    if recorded is None:
        return []
    required = {
        "adjustment_id", "action", "target", OUTCOME_KEY,
        "rejection_reason",
    }
    records = []
    if isinstance(recorded, list):
        for value in recorded:
            if not isinstance(value, dict) or set(value) != required:
                break
            adjustment_id = value.get("adjustment_id")
            action = value.get("action")
            target = value.get("target")
            reason = value.get("rejection_reason")
            outcome = value.get(OUTCOME_KEY)
            if not (
                isinstance(adjustment_id, str)
                and adjustment_id
                and action in ACTIONS
                and isinstance(target, dict)
                and not _validate_target(target, action, "rejection record")
                and not (
                    target.get("kind") == TARGET_CHECK
                    and action not in ("correct", "remove")
                )
                and isinstance(reason, str)
                and reason.strip()
                and outcome == OUTCOME_REFUTED
            ):
                break
            records.append(dict(value))
    if not isinstance(recorded, list) or len(records) != len(recorded):
        raise ValueError(
            f"{FINDINGS_FILENAME}: {REJECTED_ADJUSTMENTS_KEY!r} must be a "
            f"list of complete refuted adjustment records"
        )
    return records


def _records_by_adjustment_id(records, ledger_key):
    """Index one provenance list and reject ambiguous duplicate records."""
    indexed = {}
    for index, record in enumerate(records):
        adjustment_id = record["adjustment_id"]
        if adjustment_id in indexed:
            raise ValueError(
                f"{FINDINGS_FILENAME}: {ledger_key!r} contains duplicate "
                f"adjustment id {adjustment_id!r} at position {index}"
            )
        indexed[adjustment_id] = record
    return indexed


def _validate_adjudication_request(request, known_ids):
    """Validate the orchestrator's claims against the committed proposal."""
    if not isinstance(request, dict):
        return ["adjudication request must be a JSON object"], {}, None, None
    problems = _extra_key_problems(
        request, _REQUEST_KEYS, "adjudication request"
    )
    if not _schema_is(request.get("schema"), ADJUDICATION_SCHEMA):
        problems.append(
            f"adjudication request: 'schema' must be {ADJUDICATION_SCHEMA}"
        )
    revised = request.get(REVISED_ASSESSMENT_KEY)
    normalized_assessment = None
    if revised is not None:
        if not isinstance(revised, str):
            problems.append(
                "adjudication request: 'revised_assessment' must be null or a "
                "string"
            )
        elif prose_is_empty(revised):
            problems.append(_EMPTY_REVISED_TEXT.format(
                key=REVISED_ASSESSMENT_KEY, noun="assessment",
            ))
        else:
            normalized_assessment = revised.strip()

    revised_recs = request.get(REVISED_RECOMMENDATIONS_KEY)
    normalized_recommendations = None
    if revised_recs is not None:
        if (
            not isinstance(revised_recs, dict)
            or not set(revised_recs) <= set(RECOMMENDATION_PRIORITIES)
        ):
            problems.append(
                "adjudication request: 'revised_recommendations' must be null "
                f"or an object with keys among {', '.join(RECOMMENDATION_PRIORITIES)}"
            )
        else:
            normalized_recommendations = {
                priority: [] for priority in RECOMMENDATION_PRIORITIES
            }
            malformed = False
            for priority, entries in revised_recs.items():
                if not isinstance(entries, list) or any(
                    not isinstance(entry, str) or not entry.strip()
                    for entry in entries
                ):
                    problems.append(
                        f"adjudication request: 'revised_recommendations'.{priority} "
                        "must be a list of non-empty strings"
                    )
                    malformed = True
                    continue
                normalized_recommendations[priority] = [
                    entry.strip() for entry in entries
                ]
            if not malformed and prose_is_empty(normalized_recommendations):
                problems.append(_EMPTY_REVISED_TEXT.format(
                    key=REVISED_RECOMMENDATIONS_KEY, noun="recommendation",
                ))

    verified = request.get("verified")
    decisions = {}
    if not isinstance(verified, list):
        problems.append("adjudication request: 'verified' must be a list")
        verified = []
    for index, adjustment_id in enumerate(verified):
        if not isinstance(adjustment_id, str) or not adjustment_id:
            problems.append(
                f"verified[{index}] must be a non-empty string adjustment id"
            )
            continue
        if adjustment_id in decisions:
            problems.append(
                f"verified[{index}]: duplicate adjustment id {adjustment_id!r}"
            )
            continue
        decisions[adjustment_id] = (OUTCOME_VERIFIED, None)

    refuted = request.get("refuted")
    if not isinstance(refuted, list):
        problems.append("adjudication request: 'refuted' must be a list")
        refuted = []
    seen_refuted = set()
    for index, item in enumerate(refuted):
        label = f"refuted[{index}]"
        if not isinstance(item, dict):
            problems.append(f"{label} must be an object")
            continue
        extras = _extra_key_problems(item, _REFUTED_REQUEST_KEYS, label)
        problems.extend(extras)
        adjustment_id = item.get("adjustment_id")
        if not isinstance(adjustment_id, str) or not adjustment_id:
            problems.append(f"{label}: adjustment_id must be a non-empty string")
            continue
        if adjustment_id in seen_refuted:
            problems.append(
                f"{label}: duplicate adjustment id {adjustment_id!r}"
            )
            continue
        seen_refuted.add(adjustment_id)
        reason = item.get("rejection_reason")
        if not isinstance(reason, str) or not reason.strip():
            problems.append(
                f"{label}: rejection_reason must be a non-empty string"
            )
        if adjustment_id in decisions:
            problems.append(
                f"{adjustment_id!r} is both verified and refuted"
            )
            continue
        decisions[adjustment_id] = (OUTCOME_REFUTED, reason)

    for adjustment_id in decisions:
        if adjustment_id not in known_ids:
            problems.append(f"unknown adjustment id {adjustment_id!r}")
    return problems, decisions, normalized_assessment, normalized_recommendations


def _invalidate_prose(ledger, key, recorded_ids, *, displaced):
    """Invalidate one piece of ledger prose (`LEDGER_PROSE`), keeping it
    auditable beside the ids of the decisions that invalidated it.

    Called only when a batch actually applied, for a batch that moves the
    ledger or for revised text, so an adjudication that refuted everything
    leaves the reconciler's prose exactly as written.

    An empty prior (`prose_is_empty`) is recorded, as the field's empty
    value, only when revised text displaces it (`displaced`): that record is
    what tells the renderer the standing text is the orchestrator's, for an
    assessment the reconciler left null as much as for recommendations it
    left empty. A moving batch that clears an empty prior records nothing:
    there is no text to keep, and an entry would claim an invalidation that
    never happened.
    """
    prose = LEDGER_PROSE[key]
    prior = ledger.get(key)
    ledger[key] = prose.empty()
    if prose_is_empty(prior) and not displaced:
        return
    records = ledger.get(prose.invalidated_key)
    if not isinstance(records, list):
        records = []
    records.append({
        prose.record_field: (
            prose.empty() if prose_is_empty(prior) else copy.deepcopy(prior)
        ),
        # The exact decisions that cost the prose its standing, so the
        # invalidation can be read back against the batch that caused it.
        "invalidated_by_critic_adjustment_ids": list(recorded_ids),
    })
    ledger[prose.invalidated_key] = records


def _changed_fields(target, fields):
    return {
        key: value
        for key, value in fields.items()
        if target.get(key) != value
    }


def _validate_pending_mutation(entry, target, label):
    """Validate ledger-dependent action direction and reject no-op patches."""
    action = entry["action"]
    fields = entry.get("fields") or {}
    if action in ("promote", "demote"):
        current = target.get("severity")
        replacement = fields["severity"]
        if replacement == current:
            raise ValueError(
                f"{label}: {action} would not change severity {current!r}"
            )
        current_rank = SEVERITY_RANK[current]
        replacement_rank = SEVERITY_RANK[replacement]
        if action == "promote" and replacement_rank < current_rank:
            raise ValueError(
                f"{label}: promote must increase severity, not change "
                f"{current!r} to {replacement!r}"
            )
        if action == "demote" and replacement_rank > current_rank:
            raise ValueError(
                f"{label}: demote must decrease severity, not change "
                f"{current!r} to {replacement!r}"
            )
    elif action not in ("correct", "rescope"):
        return dict(fields)
    # Companion fields on a promote/demote follow the correct/rescope path:
    # a moved line keeps scope paired, and the change set is what differs.
    changed = _changed_fields(target, fields)
    candidate = copy.deepcopy(target)
    candidate.update(changed)
    if "line" in fields:
        _apply_scope_pairing(candidate, fields["line"] is None)
    if candidate == target:
        raise ValueError(
            f"{label}: {action} would not change the {entry['target']['kind']}"
        )
    return changed


def _apply_proposal(
    proposal, decisions, revised_assessment, revised_recommendations, ledger
):
    """Apply one adjudicated proposal to one validated ledger, in memory.

    Refuted entries are recorded and skipped; every other entry is applied
    carrying its outcome, because an unchecked critic decision is still a
    critic decision the run has no evidence against.
    """
    findings = ledger["findings"]
    checks = ledger["checks"]
    indexes = {
        TARGET_FINDING: {item["id"]: item for item in findings},
        TARGET_CHECK: {item["id"]: item for item in checks},
    }
    applied_records = list(ledger.get(APPLIED_IDS_KEY) or [])
    rejected_records = list(ledger.get(REJECTED_ADJUSTMENTS_KEY) or [])
    batch_ids = []
    refuted_count = 0
    # The assessment and recommendations rest on severities, scope and the
    # finding set; a batch that moves none of them leaves them standing
    # unless the orchestrator replaces them (see REVISED_ASSESSMENT_KEY).
    moved = False
    for index, entry in enumerate(proposal["adjustments"]):
        label = f"adjustment[{index}]"
        outcome, reason = decisions.get(
            entry["adjustment_id"], (OUTCOME_NOT_CHECKED, None)
        )
        if outcome == OUTCOME_REFUTED:
            rejected_records.append({
                "adjustment_id": entry["adjustment_id"],
                "action": entry["action"],
                "target": copy.deepcopy(entry["target"]),
                OUTCOME_KEY: OUTCOME_REFUTED,
                "rejection_reason": reason,
            })
            refuted_count += 1
            continue
        moved = moved or entry_moves_ledger(entry)
        action = entry["action"]
        kind = entry["target"]["kind"]
        provenance = {"action": action, "rationale": entry["rationale"]}
        if action == "add":
            fields = dict(entry.get("fields") or {})
            meta = ledger["meta"]
            finding_id = f"f{meta['next_finding_number']}"
            new_finding = {
                "id": finding_id,
                "category": fields.get("category", "general"),
                "confidence": fields.get("confidence", 0.9),
                "line": fields.get("line"),
                **fields,
                "critic_adjustment": provenance,
            }
            _apply_scope_pairing(new_finding, new_finding.get("line") is None)
            findings.append(new_finding)
            indexes[TARGET_FINDING][finding_id] = new_finding
            meta["next_finding_number"] += 1
        else:
            target = indexes[kind].get(entry["target"]["id"])
            if target is None:
                raise ValueError(
                    f"{label}: no {kind} with id {entry['target']['id']!r} in "
                    f"{FINDINGS_FILENAME}"
                )
            fields = _validate_pending_mutation(entry, target, label)
            if action == "remove":
                removed_key = (
                    "findings_removed_by_critic" if kind == TARGET_FINDING
                    else "checks_removed_by_critic"
                )
                (findings if kind == TARGET_FINDING else checks).remove(target)
                del indexes[kind][target["id"]]
                target["critic_adjustment"] = provenance
                ledger.setdefault(removed_key, []).append(target)
            else:
                provenance["prior"] = {
                    key: target.get(key) for key in fields
                }
                target.update(fields)
                if kind == TARGET_FINDING and "line" in fields:
                    _apply_scope_pairing(target, fields["line"] is None)
                target["critic_adjustment"] = provenance
        applied_records.append({
            "adjustment_id": entry["adjustment_id"], OUTCOME_KEY: outcome,
        })
        batch_ids.append(entry["adjustment_id"])
    if batch_ids:
        derived = _recount_summary(ledger, findings)
        if ledger["verdict"] != derived["verdict"]:
            ledger.setdefault(VERDICT_BEFORE_ADJUSTMENTS_KEY, ledger["verdict"])
            ledger["verdict"] = derived["verdict"]
        ledger[APPLIED_IDS_KEY] = applied_records
        for key, revised in (
            (ASSESSMENT_KEY, revised_assessment),
            (RECOMMENDATIONS_KEY, revised_recommendations),
        ):
            # Revised text invalidates the prior on the record even when
            # nothing moved: installing it over the reconciler's prose would
            # leave that prose unrecoverable and the revised text rendered
            # as the reconciler's.
            if moved or revised is not None:
                _invalidate_prose(
                    ledger, key, batch_ids, displaced=revised is not None
                )
            if revised is not None:
                ledger[key] = revised
    if refuted_count:
        ledger[REJECTED_ADJUSTMENTS_KEY] = rejected_records
    return len(batch_ids), refuted_count


def _recorded_ids(ledger):
    """Every adjustment id this ledger already accounts for."""
    return {
        record["adjustment_id"]
        for record in (ledger.get(APPLIED_IDS_KEY) or [])
    } | {
        record["adjustment_id"]
        for record in (ledger.get(REJECTED_ADJUSTMENTS_KEY) or [])
    }


def adjudicate(output_dir, request):
    """Record the orchestrator's adjudication by applying it to the ledger once.

    One lock, one ledger write. The proposal file is read and never touched,
    so a second adjudication of the same proposal is refused by the ids the
    first one left in the ledger rather than by a flag somebody has to keep
    in sync.
    """
    with atomic_io.output_dir_lock(output_dir):
        verdict, proposal = read_committed_proposal(output_dir)
        if not proposal["adjustments"]:
            raise ValueError(f"nothing to adjudicate under a {verdict} verdict")
        known_ids = {
            entry["adjustment_id"] for entry in proposal["adjustments"]
        }
        problems, decisions, revised, revised_recommendations = (
            _validate_adjudication_request(request, known_ids)
        )
        if problems:
            raise AdjustmentValidationError(problems)
        read = read_findings_file(
            artifact_path(output_dir, "review_findings_json")
        )
        if read.status != FINDINGS_READ_OK:
            raise ValueError(_unreadable_ledger(read))
        ledger = read.findings
        if known_ids & _recorded_ids(ledger):
            raise ValueError("critic proposal is already adjudicated")
        applied, rejected = _apply_proposal(
            proposal, decisions, revised, revised_recommendations, ledger
        )
        validate_findings_document(ledger)
        write_findings(output_dir, ledger)
        counts = {
            OUTCOME_VERIFIED: 0, OUTCOME_REFUTED: 0, OUTCOME_NOT_CHECKED: 0,
        }
        for entry in proposal["adjustments"]:
            outcome, _reason = decisions.get(
                entry["adjustment_id"], (OUTCOME_NOT_CHECKED, None)
            )
            counts[outcome] += 1
        return {
            "counts": counts,
            "applied": applied,
            "rejected": rejected,
            "verdict": ledger["verdict"],
        }


REVISED_NOT_INSTALLED = "not installed (every adjustment refuted)"


def _revised_echo(supplied, applied):
    """`present`, `absent`, or the not-installed note for revised text
    that rode a batch the orchestrator refuted whole."""
    if not supplied:
        return "absent"
    return "present" if applied else REVISED_NOT_INSTALLED


def adjudication_state(output_dir):
    """'empty' (no entries), 'pending' (not in the ledger), or 'adjudicated'."""
    _verdict, proposal = read_committed_proposal(output_dir)
    ids = {entry["adjustment_id"] for entry in proposal["adjustments"]}
    if not ids:
        return "empty"
    read = read_findings_file(artifact_path(output_dir, "review_findings_json"))
    if read.status != FINDINGS_READ_OK:
        raise ValueError(_unreadable_ledger(read))
    return "adjudicated" if ids <= _recorded_ids(read.findings) else "pending"


def main():
    parser = argparse.ArgumentParser(
        description="Adjudicate a committed decision-critic proposal",
        epilog=(
            "Exit codes: 0 = adjudicated; 1 = validation/IO error, with "
            "nothing written."
        ),
    )
    subparsers = parser.add_subparsers(dest="command", required=True)
    adjudicate_parser = subparsers.add_parser(
        "adjudicate",
        help="Apply the orchestrator's adjudication from stdin to the ledger",
    )
    adjudicate_parser.add_argument("--output-dir", required=True)
    args = parser.parse_args()
    try:
        try:
            request = json.load(sys.stdin)
        except json.JSONDecodeError as error:
            raise AdjustmentValidationError([
                f"adjudication request is not valid JSON: {error}"
            ]) from error
        result = adjudicate(args.output_dir, request)
    except AdjustmentValidationError as error:
        for problem in error.problems:
            print(f"REJECTED: {problem}")
        sys.exit(1)
    except (ValueError, OSError, json.JSONDecodeError) as error:
        print(f"REJECTED: {error}")
        sys.exit(1)

    counts = result["counts"]
    print(f"RECORDED ADJUDICATION: {sum(counts.values())}")
    # Where the result now lives, in the ledger's own key names: nothing
    # else records an adjudication, and an orchestrator that does not know
    # this went looking in other runs' artifacts (run B, 2026-09-14).
    print(
        f"RECORDED IN {FINDINGS_FILENAME}: "
        f"{APPLIED_IDS_KEY}, {REJECTED_ADJUSTMENTS_KEY}, "
        f"{INVALIDATED_ASSESSMENTS_KEY}, {INVALIDATED_RECOMMENDATIONS_KEY}"
    )
    print(
        f"VERIFIED: {counts[OUTCOME_VERIFIED]} | "
        f"REFUTED: {counts[OUTCOME_REFUTED]} | "
        f"NOT_CHECKED: {counts[OUTCOME_NOT_CHECKED]}"
    )
    # Echo what the ledger now holds, not what the request carried: revised
    # text rides the applied batch, so a wholly refuted one installs
    # nothing and the reconciler's prose stands.
    for label, key in (
        ("REVISED ASSESSMENT", REVISED_ASSESSMENT_KEY),
        ("REVISED RECOMMENDATIONS", REVISED_RECOMMENDATIONS_KEY),
    ):
        print(f"{label}: " + _revised_echo(
            request.get(key) is not None, result["applied"]
        ))
    print(f"APPLIED: {result['applied']} | REJECTED: {result['rejected']}")
    print(f"LEDGER VERDICT: {result['verdict']}")


if __name__ == "__main__":
    main()
