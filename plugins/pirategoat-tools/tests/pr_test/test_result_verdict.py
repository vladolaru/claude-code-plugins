"""The runtime verdict arithmetic: counts, the strictest-of-three rule, the line."""

import pytest

from pr_test import result
from review.verdict_rules import (
    LEDGER_VERDICTS,
    VALID_SEVERITIES,
    publish_verdict,
    verdict_for_counts,
)

REVIEWS = [None, *result.PUBLISHED_VERDICTS]


def _summary(failed=0, **severities):
    by_severity = {severity: 0 for severity in VALID_SEVERITIES}
    by_severity.update(severities)
    return {
        "steps": {},
        "attacks": {},
        "confirmed_failed_steps": failed,
        "confirmed_defects_by_severity": by_severity,
    }


def _step(n, outcome, confirmed=None):
    step = {
        "n": n, "action": "a", "expected": "e", "observed": "o",
        "result": outcome, "evidence": [],
    }
    if confirmed is not None:
        step["confirmed"] = confirmed
    return step


def _attack(attack_id, outcome, severity=None, confirmed=None):
    attack = {"id": attack_id, "result": outcome, "severity": severity}
    if confirmed is not None:
        attack["confirmed"] = confirmed
    return attack


class TestSummarize:
    def test_only_confirmed_claims_reach_the_verdict_counts(self):
        scenarios = [{"id": "T1", "title": "t", "steps": [
            _step(1, "pass"), _step(2, "fail", True),
            _step(3, "fail", False), _step(4, "skipped"),
        ]}]
        attacks = [
            _attack("B1", "reproduced", "high", True),
            _attack("B2", "reproduced", "medium", False),
            _attack("B3", "held"),
            _attack("B4", "pre_existing"),
        ]
        summary = result.summarize(scenarios, attacks)
        assert summary["steps"] == {"pass": 1, "fail": 2, "blocked": 0, "skipped": 1}
        assert summary["attacks"] == {
            "reproduced": 2, "pre_existing": 1, "held": 1, "not_runnable": 0,
        }
        assert summary["confirmed_failed_steps"] == 1
        assert summary["confirmed_defects_by_severity"] == {
            "critical": 0, "high": 1, "medium": 0, "low": 0, "info": 0,
        }

    def test_a_run_without_a_battle_stage_counts_no_attacks(self):
        summary = result.summarize([], None)
        assert set(summary["attacks"].values()) == {0}


class TestOverallVerdict:
    @pytest.mark.parametrize("review", REVIEWS)
    def test_a_clean_run_returns_the_floor(self, review):
        assert result.overall_verdict(review, _summary()) == (review or "COMMENT")

    @pytest.mark.parametrize("review", REVIEWS)
    def test_a_confirmed_failed_step_requests_changes(self, review):
        assert result.overall_verdict(review, _summary(failed=1)) == "REQUEST_CHANGES"

    @pytest.mark.parametrize("severity", VALID_SEVERITIES)
    @pytest.mark.parametrize("review", REVIEWS)
    def test_defects_raise_the_floor_through_the_reviews_own_ladder(
        self, review, severity
    ):
        # The expectation calls the ladder, so a ladder change moves this
        # module with it instead of leaving a second rule behind.
        ladder = publish_verdict(verdict_for_counts({severity: 1}))
        expected = max(
            review or "COMMENT", ladder, key=result.PUBLISHED_VERDICTS.index
        )
        assert result.overall_verdict(review, _summary(**{severity: 1})) == expected

    @pytest.mark.parametrize(("severities", "expected"), [
        ({"high": 1}, "REQUEST_CHANGES"),
        ({"medium": 1}, "COMMENT"),
        ({"low": 4, "info": 2}, "APPROVE"),
    ])
    def test_todays_ladder_over_an_approving_review(self, severities, expected):
        """The three outcomes the design states, pinned so a ladder change
        that moves them is seen here and in the changelog."""
        assert result.overall_verdict("APPROVE", _summary(**severities)) == expected

    def test_nothing_lowers_a_review_that_requested_changes(self):
        assert (
            result.overall_verdict("REQUEST_CHANGES", _summary()) == "REQUEST_CHANGES"
        )

    def test_a_run_without_a_review_never_approves(self):
        assert result.overall_verdict(None, _summary(low=3)) == "COMMENT"

    def test_every_verdict_the_ladder_can_publish_has_a_strictness_rank(self):
        published = {publish_verdict(verdict) for verdict in LEDGER_VERDICTS}
        assert published <= set(result.PUBLISHED_VERDICTS)


class TestVerdictLine:
    @pytest.mark.parametrize(("review", "summary", "overall", "expected"), [
        ("COMMENT", _summary(failed=1, medium=1), "REQUEST_CHANGES",
         "Review: COMMENT. Runtime: 1 failed step, 1 reproduced defect "
         "(1 medium). Overall: REQUEST_CHANGES."),
        (None, _summary(), "COMMENT",
         "Review: none attached. Runtime: nothing failed or reproduced. "
         "Overall: COMMENT."),
        ("APPROVE", _summary(failed=2, high=1, low=2), "REQUEST_CHANGES",
         "Review: APPROVE. Runtime: 2 failed steps, 3 reproduced defects "
         "(1 high, 2 low). Overall: REQUEST_CHANGES."),
    ])
    def test_shows_each_part_of_the_verdict(self, review, summary, overall, expected):
        line = result.verdict_line("completed", None, review, summary, overall)
        assert line == expected

    def test_a_blocked_run_says_why(self):
        line = result.verdict_line(
            "blocked", "no environment proved out", "APPROVE", _summary(), "APPROVE"
        )
        assert line == (
            "Review: APPROVE. Runtime: blocked (no environment proved out). "
            "Overall: APPROVE."
        )
