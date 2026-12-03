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
             unrepeated_defects=0, other_causes=None, older=0, environment=0,
             findings=None, confirming=None, **severities):
    """A summary as `summarize()` returns it. `confirming` says how many
    attacks found the defects, by cause; left out, one attack found each."""
    by_severity = {severity: 0 for severity in VALID_SEVERITIES}
    by_severity.update(severities)
    confirmed_attacks = {
        "pr_change": sum(by_severity.values()), "pre_existing": older,
        "environment": environment, **(confirming or {}),
    }
    by_cause = {cause: 0 for cause in result.CAUSES}
    by_cause.update(other_causes or {}, pr_change=failed)
    return {
        "steps": {**{name: 0 for name in result.STEP_RESULTS}, **(steps or {})},
        "attacks": {**{name: 0 for name in result.ATTACK_RESULTS}, **(attacks or {})},
        "confirmed_failed_steps": failed,
        "failed_steps_by_cause": by_cause,
        "confirmed_defects_by_severity": by_severity,
        "defects_by_other_cause": {"pre_existing": older, "environment": environment},
        "confirmed_attacks": confirmed_attacks,
        "union_verdict": verdict_for_counts(by_severity),
        "unrepeated_failed_steps": unrepeated_steps,
        "unrepeated_defects": unrepeated_defects,
        "findings_at_runtime": findings,
        "verify_at_runtime": None,
    }


def _step(n, outcome, confirmed=None, **judged):
    step = {
        "n": n, "action": "a", "expected": "e", "observed": "o",
        "result": outcome, "evidence": [], **judged,
    }
    if confirmed is not None:
        step["confirmed"] = confirmed
    return step


def _attack(attack_id, outcome, severity=None, confirmed=None, **judged):
    attack = {"id": attack_id, "result": outcome, "severity": severity, **judged}
    if confirmed is not None:
        attack["confirmed"] = confirmed
    return attack


def _finding(finding_id, severity, channel=None):
    return {"id": finding_id, "severity": severity, "channel": channel}


def _reproduced(attack_id, severity, **judged):
    return _attack(attack_id, "reproduced", severity, True, **judged)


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
            _attack("B4", "not_runnable"),
        ]
        summary = result.summarize(scenarios, attacks)
        assert summary["steps"] == {"pass": 1, "fail": 2, "blocked": 0, "skipped": 1}
        assert summary["attacks"] == {
            "reproduced": 2, "held": 1, "not_runnable": 1,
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


class TestTheUnion:
    """The review's ladder counts: five mediums request changes, three highs
    block. Settled per half, three mediums from the review and two new ones
    from the run each said COMMENT. One ladder runs over all of them."""

    def _verdict(self, findings, attacks, steps=()):
        scenarios = [{"id": "T1", "title": "t", "steps": list(steps)}]
        return result.summarize(scenarios, attacks, findings)["union_verdict"]

    def test_review_findings_and_new_runtime_defects_are_counted_together(self):
        findings = [_finding(f"f{n}", "medium") for n in (1, 2, 3)]
        attacks = [_reproduced("B1", "medium"), _reproduced("B2", "medium")]
        assert self._verdict(findings, []) == "comment"
        assert self._verdict([], attacks) == "comment"
        assert self._verdict(findings, attacks) == "request_changes"

    def test_a_defect_that_is_a_finding_counts_once_at_the_stricter_severity(self):
        findings = [_finding(f"f{n}", "medium") for n in (1, 2, 3, 4)]
        same = [_reproduced("B1", "medium", same_as="f1")]
        assert self._verdict(findings, same) == "comment"
        stricter = [_reproduced("B1", "high", same_as="f1")]
        assert self._verdict(findings, stricter) == "request_changes"

    def test_a_ledger_severity_is_never_lowered_by_a_milder_runtime_one(self):
        findings = [_finding("f1", "high")]
        assert self._verdict(
            findings, [_reproduced("B1", "low", same_as="f1")]
        ) == "request_changes"

    def test_an_advisory_finding_gates_only_once_the_run_shows_it(self):
        findings = [_finding("f1", "high", channel="advisory")]
        assert self._verdict(findings, []) == "approve"
        assert self._verdict(
            findings, [_reproduced("B1", "high", same_as="f1")]
        ) == "request_changes"

    def test_attacks_that_found_one_defect_count_once(self):
        """Five confirmed mediums request changes on the review's ladder. A
        live run confirmed five medium attacks that were two defects; had
        they been no finding, the count alone would have asked for changes
        over what one fix resolves."""
        apart = [_reproduced(f"B{n}", "medium") for n in range(1, 6)]
        assert self._verdict([], apart) == "request_changes"
        together = [_reproduced("B1", "medium")] + [
            _reproduced(f"B{n}", "medium", same_as="B1") for n in range(2, 6)
        ]
        summary = result.summarize([], together, [])
        assert summary["union_verdict"] == "comment"
        assert summary["confirmed_defects_by_severity"]["medium"] == 1
        assert summary["confirmed_attacks"]["pr_change"] == 5

    def test_one_defect_counts_at_the_strictest_severity_an_attack_found(self):
        attacks = [_reproduced("B1", "low"), _reproduced("B2", "high", same_as="B1")]
        summary = result.summarize([], attacks, [])
        assert summary["confirmed_defects_by_severity"] == {
            **{severity: 0 for severity in VALID_SEVERITIES}, "high": 1,
        }
        assert summary["union_verdict"] == "request_changes"

    def test_attacks_that_are_one_finding_are_one_defect(self):
        findings = [_finding("f1", "medium")]
        attacks = [_reproduced("B1", "medium", same_as="f1"),
                   _reproduced("B2", "low", same_as="f1")]
        summary = result.summarize([], attacks, findings)
        assert sum(summary["confirmed_defects_by_severity"].values()) == 1
        assert summary["confirmed_defects_by_severity"]["medium"] == 1
        assert summary["confirmed_attacks"]["pr_change"] == 2

    def test_older_attacks_on_one_defect_are_one_older_defect(self):
        attacks = [
            _reproduced("B1", "high", cause="pre_existing"),
            _reproduced("B2", "high", cause="pre_existing", same_as="B1"),
            _reproduced("B3", "low", cause="pre_existing"),
        ]
        summary = result.summarize([], attacks, [])
        assert summary["defects_by_other_cause"]["pre_existing"] == 2
        assert summary["confirmed_attacks"]["pre_existing"] == 3
        assert summary["union_verdict"] == "approve"

    @pytest.mark.parametrize("cause", ["pre_existing", "environment"])
    def test_a_defect_the_pr_did_not_cause_is_counted_apart(self, cause):
        attacks = [_reproduced("B1", "critical", cause=cause)]
        summary = result.summarize([], attacks, [])
        assert summary["union_verdict"] == "approve"
        assert summary["defects_by_other_cause"][cause] == 1
        assert sum(summary["defects_by_other_cause"].values()) == 1
        assert set(summary["confirmed_defects_by_severity"].values()) == {0}

    def test_a_failed_step_is_counted_under_its_cause(self):
        steps = [
            _step(1, "fail", True), _step(2, "fail", True, cause="pr_change"),
            _step(3, "fail", True, cause="instructions"),
            _step(4, "fail", True, cause="environment"),
        ]
        summary = result.summarize([{"id": "T1", "title": "t", "steps": steps}], None)
        assert summary["confirmed_failed_steps"] == 2
        assert summary["failed_steps_by_cause"] == {
            "pr_change": 2, "pre_existing": 0, "instructions": 1, "environment": 1,
        }


class TestOverallVerdict:
    @pytest.mark.parametrize("cause", ["instructions", "environment"])
    def test_a_failure_of_the_instructions_or_the_environment_cannot_approve(
        self, cause
    ):
        """Two testers saw the step fail, and it did not test the PR: the
        instructions were wrong, or the store was. That asks the PR for no
        change, and the run does not approve over a step that judged
        nothing."""
        summary = _summary(other_causes={cause: 1})
        assert result.overall_verdict("APPROVE", summary) == "COMMENT"
        assert result.overall_verdict(None, summary) == "COMMENT"

    def test_a_defect_of_the_environment_cannot_approve_either(self):
        assert result.overall_verdict("APPROVE", _summary(environment=1)) == "COMMENT"

    @pytest.mark.parametrize("summary", [
        _summary(other_causes={"pre_existing": 1}), _summary(older=1),
        _summary(other_causes={"pre_existing": 2}, older=3),
    ], ids=["a failed step", "an attack", "several"])
    @pytest.mark.parametrize("review", ["APPROVE", "COMMENT", "REQUEST_CHANGES"])
    def test_a_defect_that_predates_the_pr_never_moves_the_verdict(
        self, summary, review
    ):
        """The maintainer's rule from the start: a defect that was there
        before the PR does not count against it. It is reported, to be
        recorded and followed up. Between two unreleased commits it kept a run from approving:
        every defect had become a confirmed claim, and every confirmed
        claim attributed elsewhere was floored at COMMENT."""
        assert result.overall_verdict(review, summary) == review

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
         "attacks reproduced 1 defect of this PR (1 medium). Overall: "
         "REQUEST_CHANGES."),
        ("COMMENT",
         _summary(medium=2, low=2, steps={"pass": 3},
                  attacks={"reproduced": 7, "held": 4},
                  confirming={"pr_change": 7}),
         "COMMENT",
         "Review: COMMENT. Runtime: 3 of 3 steps passed; 7 of 11 attacks "
         "reproduced 4 defects of this PR (2 medium, 2 low). Overall: COMMENT."),
        (None, _summary(steps={"pass": 1}), "COMMENT",
         "Review: none attached. Runtime: 1 of 1 step passed. Overall: COMMENT."),
        ("APPROVE",
         _summary(failed=2, high=1, low=2, steps={"pass": 3, "fail": 2},
                  attacks={"reproduced": 3, "held": 1}),
         "REQUEST_CHANGES",
         "Review: APPROVE. Runtime: 3 of 5 steps passed, 2 failed; 3 of 4 "
         "attacks reproduced 3 defects of this PR (1 high, 2 low). Overall: "
         "REQUEST_CHANGES."),
        ("APPROVE", _summary(attacks={"held": 2, "not_runnable": 1},
                             steps={"pass": 2}), "APPROVE",
         "Review: APPROVE. Runtime: 2 of 2 steps passed; none of 3 attacks "
         "reproduced a defect of this PR. Overall: APPROVE."),
    ])
    def test_shows_what_ran_and_each_part_of_the_verdict(
        self, review, summary, overall, expected
    ):
        line = result.verdict_line(
            "completed", None, review, summary, overall,
            attacks_ran=bool(sum(summary["attacks"].values())),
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
            "completed", None, None, summary, "COMMENT", attacks_ran=True
        )
        assert (
            "Runtime: 2 of 3 steps passed, 1 failed once and did not recur; "
            "none of 2 attacks reproduced a defect of this PR, 1 did not "
            "recur." in line
        )

    def test_claims_nobody_could_repeat_are_said_so(self):
        summary = _summary(
            steps={"pass": 2, "fail": 2}, attacks={"reproduced": 2, "held": 1},
            failed=1, unrepeated_steps=1, high=1, unrepeated_defects=1,
        )
        line = result.verdict_line(
            "completed", None, None, summary, "REQUEST_CHANGES", attacks_ran=True
        )
        assert (
            "Runtime: 2 of 4 steps passed, 1 failed, 1 failed and could not be "
            "independently repeated; 1 of 3 attacks reproduced 1 defect of "
            "this PR (1 high), 1 could not be independently repeated." in line
        )

    def test_failures_and_defects_are_named_by_their_cause(self):
        summary = _summary(
            failed=1, steps={"pass": 1, "fail": 4}, older=1, environment=1, high=1,
            attacks={"reproduced": 3},
            other_causes={"instructions": 1, "environment": 1, "pre_existing": 1},
        )
        line = result.verdict_line(
            "completed", None, None, summary, "REQUEST_CHANGES", attacks_ran=True
        )
        assert (
            "Runtime: 1 of 5 steps passed, 1 failed, 1 failed because of the "
            "instructions, 1 failed because of the environment, 1 failed on a "
            "defect this PR did not cause; 1 of 3 attacks reproduced 1 defect "
            "of this PR (1 high), 1 reproduced 1 older defect, 1 reproduced 1 "
            "defect of the environment." in line
        )

    def test_an_approved_pr_with_only_an_older_defect_does_not_contradict_itself(
        self
    ):
        """A live line read "none of 9 attacks reproduced a defect, 1
        reproduced a defect this PR did not cause"."""
        summary = _summary(
            steps={"pass": 7}, attacks={"reproduced": 2, "held": 7}, older=1,
        )
        line = result.verdict_line(
            "completed", None, "APPROVE", summary, "APPROVE", attacks_ran=True
        )
        assert (
            "none of 9 attacks reproduced a defect of this PR, 1 reproduced 1 "
            "older defect, 1 did not recur." in line
        )

    def test_several_attacks_on_one_older_defect_are_counted_as_attacks_and_as_one(
        self
    ):
        summary = _summary(
            steps={"pass": 1}, attacks={"reproduced": 3}, older=1,
            confirming={"pre_existing": 3},
        )
        line = result.verdict_line(
            "completed", None, None, summary, "COMMENT", attacks_ran=True
        )
        assert "3 reproduced 1 older defect." in line
        assert "did not recur" not in line

    def test_what_the_run_showed_about_the_reviews_findings_is_counted(self):
        summary = _summary(steps={"pass": 1}, findings={
            "supported": 2, "contradicted": 1, "not_exercised": 4,
            "not_observable": 0,
        })
        line = result.verdict_line("completed", None, "COMMENT", summary, "COMMENT")
        assert (
            "1 of 1 step passed; review findings at runtime: 2 supported, "
            "1 contradicted, 4 not exercised. Overall: COMMENT." in line
        )

    def test_a_battle_stage_that_was_asked_for_and_not_run_is_said_so(self):
        """Without this the line of a run that skipped its battle stage read
        exactly like the line of a run that was never asked for one."""
        line = result.verdict_line(
            "completed", None, None, _summary(steps={"pass": 1}), "COMMENT",
            battle_skipped="no diff of the tested\ncommit",
        )
        assert line == (
            "Review: none attached. Runtime: 1 of 1 step passed; battle test "
            "not run (no diff of the tested commit). Overall: COMMENT."
        )

    def test_a_battle_stage_that_ran_no_attack_is_said_so(self):
        line = result.verdict_line(
            "completed", None, None, _summary(steps={"pass": 1}), "COMMENT",
            attacks_ran=True,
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
