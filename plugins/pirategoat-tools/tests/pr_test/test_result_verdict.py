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


def _summary(failed=0, steps=None, attacks=None, unrepeated_steps=0,
             unrepeated_defects=0, **severities):
    by_severity = {severity: 0 for severity in VALID_SEVERITIES}
    by_severity.update(severities)
    return {
        "steps": {**{name: 0 for name in result.STEP_RESULTS}, **(steps or {})},
        "attacks": {**{name: 0 for name in result.ATTACK_RESULTS}, **(attacks or {})},
        "confirmed_failed_steps": failed,
        "confirmed_defects_by_severity": by_severity,
        "unrepeated_failed_steps": unrepeated_steps,
        "unrepeated_defects": unrepeated_defects,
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

    def test_a_claim_nobody_repeated_is_counted_apart_from_one_that_did_not_recur(
        self
    ):
        """`confirmed` is null when no independent tester could repeat the
        claim. That is not the same fact as repeating it and seeing it pass."""
        scenarios = [{"id": "T1", "title": "t", "steps": [
            _step(1, "fail", True), _step(2, "fail", False), _step(3, "fail"),
        ]}]
        attacks = [
            _attack("B1", "reproduced", "high", True),
            _attack("B2", "reproduced", "high", False),
            _attack("B3", "reproduced", "critical"),
        ]
        summary = result.summarize(scenarios, attacks)
        assert summary["confirmed_failed_steps"] == 1
        assert summary["unrepeated_failed_steps"] == 1
        assert summary["unrepeated_defects"] == 1
        assert summary["confirmed_defects_by_severity"]["critical"] == 0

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

    @pytest.mark.parametrize(("review", "expected"), [
        ("APPROVE", "COMMENT"), (None, "COMMENT"),
        ("COMMENT", "COMMENT"), ("REQUEST_CHANGES", "REQUEST_CHANGES"),
    ])
    @pytest.mark.parametrize("where", ["unrepeated_steps", "unrepeated_defects"])
    def test_a_claim_nobody_repeated_keeps_the_run_from_approving(
        self, review, expected, where
    ):
        """It cannot request changes, because nobody confirmed it, and it
        cannot pass as clean, because nobody ruled it out."""
        summary = _summary(**{where: 1})
        assert result.overall_verdict(review, summary) == expected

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
    """The line a PR comment opens with must say what ran, not only what
    went wrong: "nothing failed" over a run that judged nothing reads as a
    clean bill of health."""

    @pytest.mark.parametrize(("review", "summary", "overall", "expected"), [
        ("COMMENT",
         _summary(failed=1, medium=1, steps={"pass": 5, "fail": 1},
                  attacks={"reproduced": 1, "held": 3}),
         "REQUEST_CHANGES",
         "Review: COMMENT. Runtime: 5 of 6 steps passed, 1 failed; 1 of 4 "
         "attacks reproduced a defect (1 medium). Overall: REQUEST_CHANGES."),
        (None, _summary(steps={"pass": 1}), "COMMENT",
         "Review: none attached. Runtime: 1 of 1 step passed. Overall: COMMENT."),
        ("APPROVE",
         _summary(failed=2, high=1, low=2, steps={"pass": 3, "fail": 2},
                  attacks={"reproduced": 3, "pre_existing": 1}),
         "REQUEST_CHANGES",
         "Review: APPROVE. Runtime: 3 of 5 steps passed, 2 failed; 3 of 4 "
         "attacks reproduced a defect (1 high, 2 low). Overall: REQUEST_CHANGES."),
        ("APPROVE", _summary(attacks={"held": 2, "not_runnable": 1},
                             steps={"pass": 2}), "APPROVE",
         "Review: APPROVE. Runtime: 2 of 2 steps passed; none of 3 attacks "
         "reproduced a defect. Overall: APPROVE."),
    ])
    def test_shows_what_ran_and_each_part_of_the_verdict(
        self, review, summary, overall, expected
    ):
        line = result.verdict_line(
            "completed", None, review, summary, overall,
            battle=bool(sum(summary["attacks"].values())),
        )
        assert line == expected

    def test_a_run_that_judged_nothing_does_not_read_as_clean(self):
        line = result.verdict_line("completed", None, "APPROVE", _summary(), "APPROVE")
        assert line == "Review: APPROVE. Runtime: no steps were run. Overall: APPROVE."

    def test_steps_that_could_not_be_judged_are_counted(self):
        summary = _summary(steps={"pass": 1, "blocked": 2, "skipped": 1})
        line = result.verdict_line("completed", None, None, summary, "COMMENT")
        assert "Runtime: 1 of 4 steps passed, 3 not judged." in line

    def test_claims_that_did_not_recur_are_said_so(self):
        summary = _summary(
            steps={"pass": 2, "fail": 1}, attacks={"reproduced": 1, "held": 1}
        )
        line = result.verdict_line(
            "completed", None, None, summary, "COMMENT", battle=True
        )
        assert (
            "Runtime: 2 of 3 steps passed, 1 failed once and did not recur; "
            "none of 2 attacks reproduced a defect, 1 did not recur." in line
        )

    def test_claims_nobody_could_repeat_are_said_so(self):
        summary = _summary(
            steps={"pass": 2, "fail": 2}, attacks={"reproduced": 2, "held": 1},
            failed=1, unrepeated_steps=1, high=1, unrepeated_defects=1,
        )
        line = result.verdict_line(
            "completed", None, None, summary, "REQUEST_CHANGES", battle=True
        )
        assert (
            "Runtime: 2 of 4 steps passed, 1 failed, 1 failed and could not be "
            "independently repeated; 1 of 3 attacks reproduced a defect "
            "(1 high), 1 could not be independently repeated." in line
        )

    def test_a_battle_stage_that_was_asked_for_and_not_run_is_said_so(self):
        """Without this the line of a run that skipped its battle stage read
        exactly like the line of a run that was never asked for one."""
        line = result.verdict_line(
            "completed", None, None, _summary(steps={"pass": 1}), "COMMENT",
            battle=True, battle_skipped="no diff of the tested\ncommit",
        )
        assert line == (
            "Review: none attached. Runtime: 1 of 1 step passed; battle stage "
            "not run (no diff of the tested commit). Overall: COMMENT."
        )

    def test_a_battle_stage_that_ran_no_attack_is_said_so(self):
        line = result.verdict_line(
            "completed", None, None, _summary(steps={"pass": 1}), "COMMENT",
            battle=True,
        )
        assert "1 of 1 step passed; no attacks were run." in line

    def test_a_run_not_asked_for_a_battle_stage_says_nothing_about_attacks(self):
        line = result.verdict_line(
            "completed", None, None, _summary(steps={"pass": 1}), "COMMENT"
        )
        assert line == (
            "Review: none attached. Runtime: 1 of 1 step passed. Overall: COMMENT."
        )

    def test_a_blocked_run_says_why_on_one_line(self):
        line = result.verdict_line(
            "blocked", "no environment\nproved out", "APPROVE", _summary(), "APPROVE"
        )
        assert line == (
            "Review: APPROVE. Runtime: blocked (no environment proved out). "
            "Overall: APPROVE."
        )
