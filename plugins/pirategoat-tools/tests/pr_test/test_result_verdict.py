"""The runtime verdict arithmetic: counts, the strictest-of-three rule, the line."""

import pytest

from pr_test import result
from review.verdict_rules import VALID_SEVERITIES, verdict_for_counts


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
        "failed_steps_by_cause": by_cause,
        "confirmed_defects_by_severity": by_severity,
        "defects_by_other_cause": {"pre_existing": older, "environment": environment},
        "confirmed_attacks": confirmed_attacks,
        "union_verdict": verdict_for_counts(by_severity),
        "unrepeated_failed_steps": unrepeated_steps,
        "unrepeated_defects": unrepeated_defects,
        "findings_at_runtime": findings,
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
            _attack("A1", "reproduced", "high", True),
            _attack("A2", "reproduced", "medium", False),
            _attack("A3", "held"),
            _attack("A4", "not_runnable"),
        ]
        summary = result.summarize(scenarios, attacks)
        assert summary["steps"] == {"pass": 1, "fail": 2, "blocked": 0, "skipped": 1}
        assert summary["attacks"] == {
            "reproduced": 2, "held": 1, "not_runnable": 1,
        }
        assert summary["failed_steps_by_cause"]["pr_change"] == 1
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
            _attack("A1", "reproduced", "high", True),
            _attack("A2", "reproduced", "high", False),
            _attack("A3", "reproduced", "critical"),
        ]
        summary = result.summarize(scenarios, attacks)
        assert summary["failed_steps_by_cause"]["pr_change"] == 1
        assert summary["unrepeated_failed_steps"] == 1
        assert summary["unrepeated_defects"] == 1
        assert summary["confirmed_defects_by_severity"]["critical"] == 0


class TestTheUnion:
    """The review's ladder counts: five mediums request changes, three highs
    block. Settled per half, three mediums from the review and two new ones
    from the run each said COMMENT. One ladder runs over all of them."""

    def _verdict(self, findings, attacks, steps=()):
        scenarios = [{"id": "T1", "title": "t", "steps": list(steps)}]
        return result.summarize(scenarios, attacks, findings)["union_verdict"]

    def test_review_findings_and_new_runtime_defects_are_counted_together(self):
        findings = [_finding(f"f{n}", "medium") for n in (1, 2, 3)]
        attacks = [_reproduced("A1", "medium"), _reproduced("A2", "medium")]
        assert self._verdict(findings, []) == "comment"
        assert self._verdict([], attacks) == "comment"
        assert self._verdict(findings, attacks) == "request_changes"

    def test_a_defect_that_is_a_finding_counts_once_at_the_stricter_severity(self):
        findings = [_finding(f"f{n}", "medium") for n in (1, 2, 3, 4)]
        same = [_reproduced("A1", "medium", same_as="f1")]
        assert self._verdict(findings, same) == "comment"
        stricter = [_reproduced("A1", "high", same_as="f1")]
        assert self._verdict(findings, stricter) == "request_changes"
        # The stricter of the two, so a milder runtime severity lowers nothing.
        assert self._verdict(
            [_finding("f1", "high")], [_reproduced("A1", "low", same_as="f1")]
        ) == "request_changes"

    def test_an_advisory_finding_gates_only_once_the_run_shows_it(self):
        findings = [_finding("f1", "high", channel="advisory")]
        assert self._verdict(findings, []) == "approve"
        assert self._verdict(
            findings, [_reproduced("A1", "low", same_as="f1")]
        ) == "request_changes"
        # Shown to be true and to harm nobody, it stays as the review left it.
        assert self._verdict(
            findings, [_reproduced("A1", "info", same_as="f1")]
        ) == "approve"

    @pytest.mark.parametrize(("findings", "attacks", "overall"), [
        ([_finding("f1", "high")], [], "COMMENT"),
        ([_finding("f1", "high")], [_reproduced("A1", "high", same_as="f1")],
         "REQUEST_CHANGES"),
        ([_finding(f"f{n}", "medium") for n in (1, 2, 3, 4)],
         [_reproduced("A1", "medium")], "REQUEST_CHANGES"),
    ], ids=["set aside, nothing confirmed", "set aside, then shown", "not set aside"])
    def test_findings_the_review_set_aside_count_only_once_the_run_shows_them(
        self, findings, attacks, overall
    ):
        """A critic's ESCALATE publishes COMMENT over a ledger that asks for
        changes. Laddered again here, that ledger made the overall verdict
        REQUEST_CHANGES with every step passed and nothing reproduced. A
        review that published what its ledger says keeps every finding."""
        summary = result.summarize([], attacks, findings, "COMMENT")
        assert result.overall_verdict("COMMENT", summary) == overall

    @pytest.mark.parametrize(("findings", "attacks", "defects", "verdict"), [
        ([], [_reproduced(f"A{n}", "medium") for n in range(1, 6)],
         {"medium": 5}, "request_changes"),
        ([], [_reproduced("A1", "medium")] + [
            _reproduced(f"A{n}", "medium", same_as="A1") for n in range(2, 6)
        ], {"medium": 1}, "comment"),
        ([], [_reproduced("A1", "low"), _reproduced("A2", "high", same_as="A1")],
         {"high": 1}, "request_changes"),
        ([_finding("f1", "medium")],
         [_reproduced("A1", "medium", same_as="f1"),
          _reproduced("A2", "low", same_as="f1")],
         {"medium": 1}, "comment"),
    ], ids=["apart", "one defect", "at its strictest severity", "one finding"])
    def test_attacks_that_found_one_defect_count_once(
        self, findings, attacks, defects, verdict
    ):
        """Five confirmed mediums request changes on the review's ladder. A
        live run confirmed five medium attacks that were two defects; had
        they been no finding, the count alone would have asked for changes
        over what one fix resolves."""
        summary = result.summarize([], attacks, findings)
        assert summary["confirmed_defects_by_severity"] == {
            **{severity: 0 for severity in VALID_SEVERITIES}, **defects,
        }
        assert summary["union_verdict"] == verdict
        assert summary["confirmed_attacks"]["pr_change"] == len(attacks)

    def test_older_attacks_on_one_defect_are_one_older_defect(self):
        attacks = [
            _reproduced("A1", "high", cause="pre_existing"),
            _reproduced("A2", "high", cause="pre_existing", same_as="A1"),
            _reproduced("A3", "low", cause="pre_existing"),
        ]
        summary = result.summarize([], attacks, [])
        assert summary["defects_by_other_cause"]["pre_existing"] == 2
        assert summary["confirmed_attacks"]["pre_existing"] == 3
        assert summary["union_verdict"] == "approve"

    @pytest.mark.parametrize("cause", ["pre_existing", "environment"])
    def test_a_defect_the_pr_did_not_cause_is_counted_apart(self, cause):
        attacks = [_reproduced("A1", "critical", cause=cause)]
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
        assert summary["failed_steps_by_cause"] == {
            "pr_change": 2, "pre_existing": 0, "instructions": 1, "environment": 1,
        }


class TestOverallVerdict:
    @pytest.mark.parametrize(("review", "expected"), [
        ("APPROVE", "APPROVE"), ("REQUEST_CHANGES", "REQUEST_CHANGES"),
        (None, "COMMENT"),
    ])
    def test_a_clean_run_keeps_the_reviews_verdict_and_never_approves_alone(
        self, review, expected
    ):
        assert result.overall_verdict(review, _summary()) == expected

    @pytest.mark.parametrize("failed", [0, 1])
    def test_a_not_applicable_review_sets_no_floor(self, failed):
        """A review that read nothing carries no verdict to keep: the run
        settles exactly as it would with no review attached."""
        summary = _summary(failed=failed)
        assert result.overall_verdict("NOT_APPLICABLE", summary) == (
            result.overall_verdict(None, summary)
        )

    @pytest.mark.parametrize("review", ["APPROVE", None])
    def test_a_confirmed_failed_step_requests_changes(self, review):
        assert result.overall_verdict(review, _summary(failed=1)) == "REQUEST_CHANGES"

    @pytest.mark.parametrize(("review", "severities", "expected"), [
        ("APPROVE", {"high": 1}, "REQUEST_CHANGES"),
        ("APPROVE", {"medium": 1}, "COMMENT"),
        ("APPROVE", {"low": 4, "info": 2}, "APPROVE"),
        ("COMMENT", {"critical": 1}, "REQUEST_CHANGES"),
        ("COMMENT", {"low": 1}, "COMMENT"),
        ("REQUEST_CHANGES", {"medium": 1}, "REQUEST_CHANGES"),
        (None, {"low": 3}, "COMMENT"),
    ])
    def test_defects_of_this_pr_raise_the_reviews_verdict_and_never_lower_it(
        self, review, severities, expected
    ):
        """The first three are the outcomes the design states over an
        approving review, pinned so a ladder change that moves them is seen
        here and in the changelog."""
        assert result.overall_verdict(review, _summary(**severities)) == expected

    @pytest.mark.parametrize("summary", [
        _summary(other_causes={"instructions": 1}),
        _summary(other_causes={"environment": 1}),
        _summary(environment=1),
        _summary(unrepeated_steps=1),
        _summary(unrepeated_defects=1),
    ], ids=["a step, the instructions", "a step, the environment",
            "a defect of the environment", "a step nobody repeated",
            "a defect nobody repeated"])
    def test_a_failure_that_judged_nothing_about_the_pr_cannot_approve(
        self, summary
    ):
        """Two testers saw it fail and it did not test the PR, or nobody
        could repeat it. Either asks the PR for no change, so it cannot
        request any; and the run does not approve over a failure it has not
        put to rest."""
        assert result.overall_verdict("APPROVE", summary) == "COMMENT"
        assert result.overall_verdict("REQUEST_CHANGES", summary) == "REQUEST_CHANGES"

    @pytest.mark.parametrize("summary", [
        _summary(other_causes={"pre_existing": 1}), _summary(older=1),
    ], ids=["a failed step", "an attack"])
    def test_a_defect_that_predates_the_pr_never_moves_the_verdict(self, summary):
        """The maintainer's rule from the start: a defect that was there
        before the PR does not count against it. It is reported, to be
        recorded and followed up. Between two unreleased commits it kept a
        run from approving: every confirmed claim attributed elsewhere was
        floored at COMMENT."""
        assert result.overall_verdict("APPROVE", summary) == "APPROVE"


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
        ("NOT_APPLICABLE", _summary(steps={"pass": 1}), "COMMENT",
         "Review: NOT_APPLICABLE. Runtime: 1 of 1 step passed. Overall: COMMENT."),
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
            steps={"pass": 2, "fail": 1},
            attacks={"reproduced": 1, "held": 1, "not_runnable": 1},
        )
        line = result.verdict_line(
            "completed", None, None, summary, "COMMENT", attacks_ran=True
        )
        assert line == (
            "Review: none attached. Runtime: 2 of 3 steps passed, 1 failed once "
            "and did not recur; none of 3 attacks reproduced a defect of this PR, "
            "1 did not recur. Overall: COMMENT."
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

    def test_a_battle_test_that_was_asked_for_and_not_run_is_said_so(self):
        """Without this the line of a run that skipped its battle test read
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

    def test_a_blocked_run_says_why_on_one_line(self):
        line = result.verdict_line(
            "blocked", "no environment\nproved out", "APPROVE", _summary(), "APPROVE"
        )
        assert line == (
            "Review: APPROVE. Runtime: blocked (no environment proved out). "
            "Overall: APPROVE."
        )
