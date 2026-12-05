"""The findings pass: every review finding rated medium or higher gets an
attempt to reproduce it by running.

Before this a finding was tested at runtime only when `battle` was asked,
and then it competed with exploration for a place in the plan. `save` reads
the ledger itself and holds Stage Attacks to the pass: it ran, and it accounted
for every finding it owed.
"""

import json

import pytest

from pr_test import result
from helpers.pr_test_drafts import (
    attack, cut, finding, reconciliation, review_run, run_draft, stage_attacks,
    stage_testing, status, write_drafts,
)


def _save(run_dir, **drafts):
    write_drafts(run_dir, **drafts)
    return result.save(run_dir)


def _run(tmp_path, findings, **overrides):
    return run_draft(
        review_run=review_run(tmp_path, "COMMENT", findings=findings), **overrides
    )


FINDINGS = [finding("f1", "high"), finding("f2", "medium"), finding("f3", "low")]


def _unexercised_findings(*ids):
    return reconciliation(findings=[status(item_id) for item_id in ids])


class TestThePassIsOwedByTheLedger:
    def test_a_finding_rated_medium_or_higher_needs_stage_attacks_without_battle(
        self, run_dir, tmp_path
    ):
        saved, problems = _save(
            run_dir, run=_run(tmp_path, FINDINGS), stage_testing=stage_testing("pass")
        )
        assert saved is None
        assert len(problems) == 1
        assert "stage-attacks.json is missing" in problems[0]
        assert "f1, f2" in problems[0] and "f3" not in problems[0]

    def test_a_review_with_only_low_findings_owes_no_pass(self, run_dir, tmp_path):
        saved, problems = _save(
            run_dir, run=_run(tmp_path, [finding("f1", "low")]),
            stage_testing=stage_testing("pass"),
            reconciliation=_unexercised_findings("f1"),
        )
        assert problems == [] and saved["attacks"] is None

    def test_an_attempt_per_finding_satisfies_it(self, run_dir, tmp_path):
        saved, problems = _save(
            run_dir, run=_run(tmp_path, FINDINGS), stage_testing=stage_testing("pass"),
            stage_attacks=stage_attacks(
                attack("A1", "held", source="f1"), attack("A2", "held", source="f2")
            ),
            reconciliation=_unexercised_findings("f1", "f2", "f3"),
        )
        assert problems == [], problems
        assert [a["source"] for a in saved["attacks"]] == ["f1", "f2"]
        assert saved["battle"] is False
        assert (
            "none of 2 attacks reproduced a defect of this PR"
            in saved["verdict_line"]
        )


class TestEveryOwedFindingIsAccountedFor:
    def _stage_attacks(self, *attacks, not_attempted=()):
        draft = stage_attacks(*attacks)
        draft["findings_not_attempted"] = list(not_attempted)
        return draft

    def test_a_finding_with_no_attempt_and_no_reason_is_named(
        self, run_dir, tmp_path
    ):
        saved, problems = _save(
            run_dir, run=_run(tmp_path, FINDINGS), stage_testing=stage_testing("pass"),
            stage_attacks=self._stage_attacks(attack("A1", "held", source="f1")),
        )
        assert saved is None
        assert any("has no attack sourced from f2" in p for p in problems), problems

    @pytest.mark.parametrize(("entry", "expected"), [
        ({"id": "f1", "reason": "x"},
         "findings_not_attempted[0].id is f1, and A1 is sourced from it"),
        ({"id": "f9", "reason": "x"},
         "findings_not_attempted[0].id is 'f9', which is not a finding in the attached review"),
        ({"id": "f2", "reason": ""},
         "findings_not_attempted[0].reason must be a non-empty string"),
        ({"id": "f2"}, "findings_not_attempted[0] is missing: reason"),
    ])
    def test_a_not_attempted_entry_is_checked(self, run_dir, tmp_path, entry, expected):
        saved, problems = _save(
            run_dir, run=_run(tmp_path, FINDINGS), stage_testing=stage_testing("pass"),
            stage_attacks=self._stage_attacks(
                attack("A1", "held", source="f1"), attack("A2", "held", source="f2"),
                not_attempted=[entry],
            ),
        )
        assert saved is None
        assert any(expected in problem for problem in problems), problems


class TestHowAnAttackWasDriven:
    """Three live runs read "what may I change" three ways, and the reading
    decided whether a defect was shown on a real screen or by calling code
    directly. The record now says which, and what was changed to get there."""

    def _stage_attacks(self, **fields):
        draft = stage_attacks(attack("A1", "reproduced", "low"))
        draft["attacks"][0].update(fields)
        return draft

    @pytest.mark.parametrize(("fields", "expected"), [
        ({"route": "reflection"},
         "attacks[0].route is 'reflection' (allowed: ui, api, cli, probe)"),
        ({"changes": "none"}, "attacks[0].changes must be a list of non-empty strings"),
        ({"changes": [""]}, "attacks[0].changes must be a list of non-empty strings"),
    ])
    def test_the_route_and_the_changes_are_checked(self, run_dir, fields, expected):
        saved, problems = _save(
            run_dir, run=run_draft(battle=True), stage_testing=stage_testing("pass"),
            stage_attacks=self._stage_attacks(**fields),
        )
        assert saved is None
        assert any(expected in problem for problem in problems), problems

    def test_the_second_tester_is_told_how_and_what_to_set_up(self):
        draft = self._stage_attacks(
            route="probe",
            changes=["A must-use plugin that registers the bank gateway twice."],
        )
        brief = result.claims_brief(stage_testing("pass"), draft)
        assert "Driven through: a code-level probe" in brief
        assert "- A must-use plugin that registers the bank gateway twice." in brief


class TestACutNeedsAReason:
    """The battle test had a ceiling of twelve attacks. In three live runs
    it stopped at nine twice, cutting one attack "for time" and one as the
    "same branch" as another that the orchestrator later judged the more
    important, and reached twelve once, dropping two cheap attacks. A fixed
    number fits neither. There is none now; a cut has to say why."""

    def _save(self, run_dir, *cuts):
        draft = stage_attacks(attack("A1", "held"), attack("A2", "held"),
                              attack("A3", "not_runnable"))
        draft["cut"] = list(cuts)
        return _save(run_dir, run=run_draft(battle=True),
                     stage_testing=stage_testing("pass", "pass", "skipped"),
                     stage_attacks=draft)

    @pytest.mark.parametrize("by", ["A2", "T1", "T1.2"])
    def test_a_cut_shown_by_another_names_a_step_or_attack_that_ran(
        self, run_dir, by
    ):
        saved, problems = self._save(
            run_dir, cut("Refund twice.", "shown_by", by, "Same code and input."),
            cut(),
        )
        assert problems == [], problems
        assert [entry["reason"] for entry in saved["attacks_cut"]] == [
            "shown_by", "cannot_run",
        ]

    @pytest.mark.parametrize(("entry", "expected"), [
        (cut(reason="for_time"),
         "cut[0].reason is 'for_time' (allowed: cannot_run, out_of_scope, shown_by)"),
        (cut(reason="shown_by", by=None),
         "cut[0].by must name the step or attack that shows it"),
        (cut(reason="shown_by", by="A9"),
         "cut[0].by is 'A9', which is not a step or an attack that ran in this run"),
        # An attack that could not run and a skipped step show nothing.
        (cut(reason="shown_by", by="A3"), "cut[0].by is 'A3', which is not"),
        (cut(reason="shown_by", by="T1.3"), "cut[0].by is 'T1.3', which is not"),
        (cut(reason="cannot_run", by="A1"), "cut[0].by is only for shown_by; use null"),
        (cut(detail=""), "cut[0].detail must be a non-empty string"),
        ("Skipped for time.", "cut[0] must be an object"),
    ])
    def test_a_cut_without_a_reason_from_the_three_is_refused(
        self, run_dir, entry, expected
    ):
        saved, problems = self._save(run_dir, entry)
        assert saved is None
        assert any(expected in problem for problem in problems), problems


class TestTheBattleTestStaysAWord:
    @pytest.mark.parametrize("battle", [False, True], ids=["not asked", "asked"])
    def test_an_attack_from_the_diff_needs_the_battle_test_to_be_asked(
        self, run_dir, tmp_path, battle
    ):
        judgements = {}
        if battle:
            judgements["reconciliation"] = _unexercised_findings("f1", "f2", "f3")
        saved, problems = _save(
            run_dir, run=_run(tmp_path, FINDINGS, battle=battle),
            stage_testing=stage_testing("pass"),
            stage_attacks=stage_attacks(
                attack("A1", "held", source="f1"),
                attack("A2", "held", source="f2"),
                attack("A3", "held", source="diff"),
            ),
            **judgements,
        )
        if battle:
            assert problems == [], problems
            published = json.loads((run_dir / "runtime-result.json").read_text())
            assert [(a["id"], a["source"]) for a in published["attacks"]] == [
                ("A1", "f1"), ("A2", "f2"), ("A3", "diff")
            ]
        else:
            assert saved is None
            assert any(
                "attacks[2].source is 'diff'" in p and "battle" in p
                for p in problems
            ), problems

    def test_a_skipped_battle_test_does_not_excuse_the_pass(self, run_dir, tmp_path):
        run = _run(tmp_path, FINDINGS, battle=True, battle_skipped="no diff")
        saved, problems = _save(run_dir, run=run, stage_testing=stage_testing("pass"))
        assert saved is None
        assert any("stage-attacks.json is missing" in p for p in problems)

        saved, problems = _save(
            run_dir, run=run, stage_testing=stage_testing("pass"),
            stage_attacks=stage_attacks(attack("A1", "held", source="f1"),
                            attack("A2", "held", source="f2")),
            reconciliation=_unexercised_findings("f1", "f2", "f3"),
        )
        assert problems == [], problems
        assert (
            "none of 2 attacks reproduced a defect of this PR; battle test not "
            "run (no diff)"
            in saved["verdict_line"]
        )
