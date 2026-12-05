#!/usr/bin/env python3
"""Channel-aware review verdict derivation, in one place.

``verdict_for_counts()`` is the ONE place the severity-to-verdict
thresholds live, and ``derive_review_state()`` owns the finding-population
policy shared by both writers: complete counts, advisory exclusion from
gating, and advisory suppression measurement. Both callers —
`agent/output.py` publishing a review and `critic_adjustments.py`
recomputing an already-published ledger — read the ladder from here, so it
can never drift into two copies.

No file access or write-boundary policy lives here.
"""

VALID_SEVERITIES = ("critical", "high", "medium", "low", "info")
VERDICT_RANK = {
    "approve": 0,
    "comment": 1,
    "request_changes": 2,
    "block": 3,
}

# Severity order, derived from the vocabulary rather than restated beside
# it. Two hand-copies of this table existed — `agent/output.py` used it to
# promote a finding to its `severity_floor`, `analysis/session_analyzer.py`
# to reconstruct what the builder would have saved — and neither was
# sourced from the other, so a severity added here reached one of them.
SEVERITY_RANK = {
    severity: rank
    for rank, severity in enumerate(reversed(VALID_SEVERITIES))
}

# The three verdict layers, narrowest first.
#
# LEDGER_VERDICTS is what `verdict_for_counts` computes and what a
# reconciled findings ledger may carry. REVIEW_VERDICTS adds the one
# verdict no ladder produces: a reviewer with nothing in scope abstains,
# and abstention is not a threshold outcome. PIPELINE_VERDICTS is the
# uppercase layer a reviewer echoes in its return signal; `publish_verdict`
# maps onto the three of them the terminal result can rank, plus
# PUBLISHED_NOT_APPLICABLE for a run's abstention, and BLOCK is in the
# tuple for the return signal alone.
LEDGER_VERDICTS = tuple(VERDICT_RANK)
# The abstention, spelled once: the builder, the review validator, the
# reconciliator's save gate, bootstrap's empty-scope return signal and the
# session-metrics reader of that signal all use it.
NOT_APPLICABLE_VERDICT = "not_applicable"
REVIEW_VERDICTS = LEDGER_VERDICTS + (NOT_APPLICABLE_VERDICT,)
PIPELINE_VERDICTS = ("APPROVE", "COMMENT", "REQUEST_CHANGES", "BLOCK")
# A findings ledger may also carry NOT_APPLICABLE_VERDICT: the pipeline
# writes it at step 5 when no changed file is reviewable, so the run
# abstains the way an out-of-scope reviewer does. It publishes as
# PUBLISHED_NOT_APPLICABLE, which neither approves nor asks for changes
# and therefore has no rank among PUBLISHED_VERDICTS.
PUBLISHED_NOT_APPLICABLE = NOT_APPLICABLE_VERDICT.upper()

_PUBLISHED_BY_LEDGER_VERDICT = {
    "approve": "APPROVE",
    "comment": "COMMENT",
    "request_changes": "REQUEST_CHANGES",
    "block": "REQUEST_CHANGES",
}
# The ranked verdicts publish_verdict() can return, in ascending strictness.
# It also returns PUBLISHED_NOT_APPLICABLE, which has no rank.
PUBLISHED_VERDICTS = tuple(dict.fromkeys(_PUBLISHED_BY_LEDGER_VERDICT.values()))


def publish_verdict(ledger_verdict) -> str:
    """Map one ledger verdict onto the verdict the pipeline publishes.

    The one place the two layers meet. `block` is real — any critical
    finding, or three highs — and publishes REQUEST_CHANGES because GitHub
    has no stronger action; dropping it would publish COMMENT over a
    critical finding, which is the exact failure deriving the published
    verdict from the ledger exists to kill. `not_applicable` is the run's
    abstention when no changed file was reviewable and publishes as
    PUBLISHED_NOT_APPLICABLE.

    Strict about everything else. Both callers read a ledger that passed
    `validate_findings_document()`, so the verdict is already lowercase and
    in vocabulary — a value outside it is a defect to name, not a case to
    fall back from.
    """
    if ledger_verdict == NOT_APPLICABLE_VERDICT:
        return PUBLISHED_NOT_APPLICABLE
    try:
        return _PUBLISHED_BY_LEDGER_VERDICT[ledger_verdict]
    except (KeyError, TypeError):
        raise ValueError(
            f"{ledger_verdict!r} is not a ledger verdict "
            f"(allowed: {', '.join(REVIEW_VERDICTS)})"
        ) from None


def summary_for(findings) -> dict:
    """The verdict and summary block one finding list justifies.

    Returns ``{"verdict": ..., "summary": {...}}``. The summary block is
    exactly what ``validate_review_content()`` reconstructs and compares
    against, so a writer that builds it here cannot publish a summary its
    own validator rejects. The verdict travels alongside because it cannot
    be recovered from the block: ``by_severity`` counts advisory findings
    and the gating verdict excludes them.

    Both writers of a review's summary call this — ``to_dict()`` when a
    reviewer or the reconciliator publishes, ``_recount_summary()`` when an
    applying critic batch changes severities under a published ledger.
    """
    derived = derive_review_state(findings)
    summary = {
        "total_findings": len(findings),
        "by_severity": derived["counts"],
    }
    summary.update(derived["advisory"])
    return {"verdict": derived["verdict"], "summary": summary}


def verdict_for_counts(counts) -> str:
    """Map severity counts onto the findings verdict vocabulary.

    `counts` is any mapping from severity name to count; missing keys read
    as zero, so a caller may pass a full `summary.by_severity` block or just
    the three gating severities.

    Returns one of `block`, `request_changes`, `comment`, `approve` — the
    lowercase per-review vocabulary of `schemas/review-output.ts`, NOT the
    outer-pipeline `APPROVE`/`COMMENT`/`REQUEST_CHANGES` values
    the terminal pipeline result publishes. `orchestration.py` owns the mapping
    between the two layers.
    """
    critical = counts.get("critical", 0)
    high = counts.get("high", 0)
    medium = counts.get("medium", 0)

    if critical > 0:
        return "block"
    if high >= 3:
        return "block"
    if high > 0 or medium >= 5:
        return "request_changes"
    if medium > 0:
        return "comment"
    return "approve"


def derive_review_state(findings):
    """Derive counts, gating verdict, and advisory measurement from findings.

    Every finding must be a dictionary carrying one severity from
    ``VALID_SEVERITIES``. Advisory findings remain in the complete counts but
    are excluded from the counts that gate the verdict. The counterfactual
    verdict over the full population is exposed only when advisory
    suppression actually softened the gating verdict.
    """
    counts = {severity: 0 for severity in VALID_SEVERITIES}
    blocking_counts = {severity: 0 for severity in VALID_SEVERITIES}
    suppressed_advisory_finding_count = 0

    for index, finding in enumerate(findings):
        if not isinstance(finding, dict):
            raise ValueError(f"finding at position {index} is not an object")
        severity = finding.get("severity")
        if severity not in counts:
            raise ValueError(
                f"finding {finding.get('id')!r} has severity {severity!r} "
                f"outside the vocabulary "
                f"(allowed: {', '.join(VALID_SEVERITIES)})"
            )
        counts[severity] += 1
        if finding.get("channel") == "advisory":
            suppressed_advisory_finding_count += 1
        else:
            blocking_counts[severity] += 1

    verdict = verdict_for_counts(blocking_counts)
    verdict_without_advisory = verdict_for_counts(counts)
    advisory = {
        "suppressed_advisory_finding_count": (
            suppressed_advisory_finding_count
        )
    }
    if VERDICT_RANK[verdict_without_advisory] > VERDICT_RANK[verdict]:
        advisory["verdict_without_advisory"] = verdict_without_advisory

    return {"counts": counts, "verdict": verdict, "advisory": advisory}
