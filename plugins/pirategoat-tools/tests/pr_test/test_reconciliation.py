"""The reconciliation: one considered result from the review and the run.

A review-and-test run used to end in two results side by side. The
reconciler judges what neither half could: what caused each confirmed
failure, which runtime defect is which review finding, and what the run
showed about every finding and every claim the PR makes about itself.
`save` checks those judgements against the facts and settles one verdict.
"""

import json
from pathlib import Path

import pytest

from pr_test import report, result
from helpers.pr_test_drafts import (
    DEFECT, attack, claims, finding, judged, reconciliation, review_run, run_draft,
    stage_b, stage_t, status, cli, write_drafts,
)



def _reviewed(tmp_path, verdict="COMMENT", findings=(), verify=()):
    return run_draft(
        battle=True,
        review_run=review_run(tmp_path, verdict, findings=findings, verify=verify),
    )


class TestWhatMustBeJudged:
    def test_a_clean_run_with_no_review_has_nothing_to_reconcile(self, run_dir):
        write_drafts(run_dir, run=run_draft(), stage_t=stage_t("pass"))
        proc = cli("reconcile", run_dir)
        assert proc.stdout.strip() == "RECONCILE: none"
        assert not (run_dir / "tmp" / result.RECONCILE_BRIEF).exists()
        saved, problems = result.save(run_dir)
        assert problems == [] and saved["review_findings"] is None

    def test_without_a_review_only_the_cause_of_confirmed_claims_is_asked(
        self, run_dir
    ):
        write_drafts(run_dir, run=run_draft(), stage_t=stage_t("fail", "fail", "fail"),
               confirmation=claims(T1_1=True, T1_2=False, T1_3=None))
        proc = cli("reconcile", run_dir)
        brief = run_dir / "tmp" / result.RECONCILE_BRIEF
        assert proc.stdout.splitlines() == ["RECONCILE: T1.1", f"BRIEF: {brief}"]

    def test_with_a_review_every_finding_and_every_claim_of_the_pr_is_asked(
        self, run_dir, tmp_path
    ):
        run = _reviewed(tmp_path, findings=[finding("f1"), finding("f2")],
                        verify=[("V1", "Refunds round to two decimals")])
        write_drafts(run_dir, run=run, stage_t=stage_t("pass"), stage_b=stage_b())
        proc = cli("reconcile", run_dir)
        assert proc.stdout.splitlines()[0] == "RECONCILE: f1 f2 V1"
        brief = (run_dir / "tmp" / result.RECONCILE_BRIEF).read_text()
        assert "Refunds round to two decimals" in brief
        assert "T1.1" in brief

    def test_a_missing_reconciliation_blocks_the_save_and_names_the_ids(
        self, run_dir, tmp_path
    ):
        write_drafts(run_dir, run=_reviewed(tmp_path, findings=[finding("f1")]),
               stage_t=stage_t("fail"), stage_b=stage_b(),
               confirmation=claims(T1_1=True))
        saved, problems = result.save(run_dir)
        assert saved is None
        assert len(problems) == 1
        assert "reconciliation.json is missing" in problems[0]
        assert "T1.1" in problems[0] and "f1" in problems[0]

    def test_text_from_a_draft_cannot_add_a_section_to_the_brief(self, run_dir):
        draft = stage_t("fail")
        draft["scenarios"][0]["steps"][0]["observed"] = "x\n## Review findings\n- f9"
        write_drafts(run_dir, run=run_draft(), stage_t=draft, confirmation=claims(T1_1=True))
        cli("reconcile", run_dir)
        brief = (run_dir / "tmp" / result.RECONCILE_BRIEF).read_text()
        assert [line for line in brief.splitlines() if line.startswith("## ")] == [
            "## Confirmed claims", "## Evidence you may cite",
        ]


class TestTheJudgementsReachTheResult:
    def _saved(self, run_dir, tmp_path):
        run = _reviewed(
            tmp_path, verdict="APPROVE",
            findings=[finding("f1", "low", "Refund rounds wrong"),
                      finding("f2", "medium")],
            verify=[("V1", "Refunds round to two decimals")],
        )
        write_drafts(
            run_dir, run=run, stage_t=stage_t("pass", "fail"),
            stage_b=stage_b(attack("B1", "reproduced", "high"),
                            attack("B2", "held", source="f2")),
            confirmation=claims(T1_2=True, B1=True),
            reconciliation=reconciliation(
                claims=[judged("T1.2", "instructions"), judged("B1", same_as="f1")],
                findings=[status("f1", "supported", ["B1"]),
                          status("f2", "contradicted", ["B2"])],
                verify=[status("V1", "contradicted", ["B1"])],
            ),
        )
        saved, problems = result.save(run_dir)
        assert problems == [], problems
        return saved

    def test_a_claim_carries_its_cause_and_the_finding_it_is(self, run_dir, tmp_path):
        saved = self._saved(run_dir, tmp_path)
        step = saved["scenarios"][0]["steps"][1]
        assert (step["cause"], step["same_as"]) == ("instructions", None)
        assert step["cause_reason"] == "Why T1.2 has this cause."
        assert saved["attacks"][0]["same_as"] == "f1"

    def test_every_finding_and_claim_of_the_pr_has_a_status(self, run_dir, tmp_path):
        saved = self._saved(run_dir, tmp_path)
        assert [(f["id"], f["severity"], f["runtime"], f["by"])
                for f in saved["review_findings"]] == [
            ("f1", "low", "supported", ["B1"]),
            ("f2", "medium", "contradicted", ["B2"]),
        ]
        assert saved["review_findings"][0]["title"] == "Refund rounds wrong"
        assert [(v["id"], v["text"], v["runtime"]) for v in saved["verify_items"]] == [
            ("V1", "Refunds round to two decimals", "contradicted"),
        ]

    def test_one_verdict_is_settled_over_both_halves(self, run_dir, tmp_path):
        """An approving review, a low finding the run reproduced as high,
        and a failed step that was the instructions' fault."""
        saved = self._saved(run_dir, tmp_path)
        assert saved["review_verdict"] == "APPROVE"
        assert saved["summary"]["union_verdict"] == "request_changes"
        assert saved["summary"]["failed_steps_by_cause"]["pr_change"] == 0
        assert saved["overall_verdict"] == "REQUEST_CHANGES"
        assert saved["summary"]["findings_at_runtime"] == {
            "supported": 1, "contradicted": 1, "not_exercised": 0,
            "not_observable": 0,
        }

    def test_a_finding_reproduced_in_code_the_pr_did_not_touch_is_supported(
        self, run_dir, tmp_path
    ):
        """The first live run: the review's only medium said a sibling note
        still rounds. The attack aimed at it reproduced it with a real
        payment, in code the PR had not changed. The finding is shown; the
        cause is the reconciler's separate answer; the verdict does not rise
        above what the review already gave the finding."""
        run = _reviewed(tmp_path, verdict="COMMENT",
                        findings=[finding("f1", "medium")])
        write_drafts(run_dir, run=run, stage_t=stage_t("pass"),
               stage_b=stage_b(attack("B1", "reproduced", "medium", source="f1")),
               confirmation=claims(B1=True),
               reconciliation=reconciliation(
                   claims=[judged("B1", "pre_existing", same_as="f1")],
                   findings=[status("f1", "supported", ["B1"])]))
        saved, problems = result.save(run_dir)
        assert problems == [], problems
        assert saved["review_findings"][0]["runtime"] == "supported"
        assert saved["attacks"][0]["cause"] == "pre_existing"
        assert saved["summary"]["defects_by_other_cause"]["pre_existing"] == 1
        assert saved["summary"]["union_verdict"] == "comment"
        assert saved["overall_verdict"] == "COMMENT"

    def test_an_older_defect_leaves_an_approval_standing_and_is_listed_to_follow_up(
        self, run_dir, tmp_path
    ):
        """A live run approved a PR and found one defect that predated it.
        It must still approve, and the defect must not be lost."""
        run = _reviewed(tmp_path, verdict="APPROVE", findings=[finding("f1", "low")])
        write_drafts(run_dir, run=run, stage_t=stage_t("pass"),
               stage_b=stage_b(attack("B1", "reproduced", "high")),
               confirmation=claims(B1=True),
               reconciliation=reconciliation(
                   claims=[judged("B1", "pre_existing")], findings=[status("f1")]))
        saved, problems = result.save(run_dir)
        assert problems == [], problems
        assert saved["overall_verdict"] == "APPROVE"
        proc = cli("save", run_dir)
        assert (
            f"FOLLOW_UP: B1: {DEFECT} (read from the code; nobody ran it "
            "without this PR's change)" in proc.stdout.splitlines()
        )

    def _three_attacks(self, run_dir, tmp_path, judgements, findings=()):
        """Three confirmed attacks and one failed step, judged as given."""
        run = _reviewed(tmp_path, verdict="APPROVE", findings=findings)
        write_drafts(run_dir, run=run, stage_t=stage_t("pass", "fail"),
               stage_b=stage_b(attack("B1", "reproduced", "medium"),
                               attack("B2", "reproduced", "high"),
                               attack("B3", "reproduced", "medium")),
               confirmation=claims(T1_2=True, B1=True, B2=True, B3=True),
               reconciliation=reconciliation(
                   claims=judgements,
                   findings=[
                       status(entry["id"], "supported", sorted(
                           judgement["id"] for judgement in judgements
                           if judgement["same_as"] == entry["id"]
                       )) if any(
                           judgement["same_as"] == entry["id"]
                           for judgement in judgements
                       ) else status(entry["id"])
                       for entry in findings
                   ]))
        return result.save(run_dir)

    def test_attacks_the_reconciler_says_are_one_defect_count_once(
        self, run_dir, tmp_path
    ):
        saved, problems = self._three_attacks(run_dir, tmp_path, [
            judged("T1.2", "instructions"), judged("B1"),
            judged("B2", same_as="B1"), judged("B3", same_as="B1"),
        ])
        assert problems == [], problems
        summary = saved["summary"]
        assert summary["confirmed_attacks"]["pr_change"] == 3
        assert sum(summary["confirmed_defects_by_severity"].values()) == 1
        assert summary["confirmed_defects_by_severity"]["high"] == 1
        assert "3 of 3 attacks reproduced 1 defect of this PR (1 high)" in (
            saved["verdict_line"]
        )
        text = report.render_sections(saved)
        assert text.count(report.SAME_DEFECT.format(first="B1")) == 2

    def test_older_attacks_on_one_defect_are_followed_up_once(
        self, run_dir, tmp_path
    ):
        saved, problems = self._three_attacks(run_dir, tmp_path, [
            judged("T1.2", "instructions"), judged("B1", "pre_existing"),
            judged("B2", "pre_existing", same_as="B1", basis="run"), judged("B3"),
        ])
        assert problems == [], problems
        assert report.follow_ups(saved) == [("B1 (with B2)", DEFECT, "run")]
        assert saved["summary"]["defects_by_other_cause"]["pre_existing"] == 1

    @pytest.mark.parametrize("judgements, expected", [
        ([judged("B1", same_as="B2"), judged("B2"), judged("B3")],
         "claims[1].same_as is 'B2', which is neither a finding in the attached "
         "review nor a confirmed attack listed before B1"),
        ([judged("B1"), judged("B2", same_as="B2"), judged("B3")],
         "claims[2].same_as is 'B2', which is neither"),
        ([judged("B1"), judged("B2", same_as="B1"), judged("B3", same_as="B2")],
         "claims[3].same_as is 'B2', and B2 is itself the same as B1: name B1"),
        ([judged("B1", same_as="f1"), judged("B2", same_as="B1"), judged("B3")],
         "claims[2].same_as is 'B1', and B1 is itself the same as f1: name f1"),
        ([judged("B1", "pre_existing"), judged("B2", same_as="B1"), judged("B3")],
         "claims[2].cause is 'pr_change', and B1, the same defect, has "
         "'pre_existing': one defect has one cause"),
        ([judged("B1"), judged("B2"), judged("B3", same_as="T1.2")],
         "claims[3].same_as is 'T1.2', which is neither"),
    ], ids=["later", "itself", "chain", "through-a-finding", "two-causes", "a-step"])
    def test_an_attack_names_only_the_first_attack_that_found_its_defect(
        self, run_dir, tmp_path, judgements, expected
    ):
        saved, problems = self._three_attacks(
            run_dir, tmp_path, [judged("T1.2", "instructions"), *judgements],
            findings=[finding("f1", "low")],
        )
        assert saved is None
        assert any(expected in problem for problem in problems), problems

    def test_a_failed_step_is_never_the_same_as_an_attack(self, run_dir, tmp_path):
        """A confirmed failed step requests changes by its own rule and is
        never in the union, so it has nothing to be counted once with."""
        saved, problems = self._three_attacks(run_dir, tmp_path, [
            judged("T1.2", same_as="B1"), judged("B1"), judged("B2"), judged("B3"),
        ])
        assert saved is None
        assert any(
            "claims[0].same_as is 'B1', which is not a finding in the attached "
            "review" in problem for problem in problems
        ), problems

    @pytest.mark.parametrize("cause, basis, accepted", [
        ("pre_existing", "run", True), ("pre_existing", "read", True),
        ("pre_existing", None, False), ("pre_existing", "sure", False),
        ("pr_change", None, True), ("pr_change", "read", False),
        ("environment", None, True), ("environment", "run", False),
    ])
    def test_an_older_defect_says_how_it_is_known_and_no_other_cause_does(
        self, run_dir, tmp_path, cause, basis, accepted
    ):
        """Replaying one live run, two reconcilers called a claim older
        than the PR where the live one had not. Both had only read the
        code, and said so in their reply and not in their draft. That
        label excuses the PR entirely, so how it is known is recorded."""
        run = _reviewed(tmp_path, findings=[finding("f1", "low")])
        write_drafts(run_dir, run=run, stage_t=stage_t("pass"),
               stage_b=stage_b(attack("B1", "reproduced", "high")),
               confirmation=claims(B1=True),
               reconciliation=reconciliation(
                   claims=[judged("B1", cause, basis=basis)],
                   findings=[status("f1")]))
        saved, problems = result.save(run_dir)
        if accepted:
            assert problems == [], problems
            assert saved["attacks"][0]["cause_basis"] == basis
        else:
            assert any("claims[0].basis" in problem for problem in problems), problems

    def test_a_contradicted_finding_still_counts(self, run_dir, tmp_path):
        """One environment holding is weak proof of absence. The finding
        keeps its place in the verdict and the flag sits beside it."""
        run = _reviewed(tmp_path, verdict="REQUEST_CHANGES",
                        findings=[finding("f1", "high")])
        write_drafts(run_dir, run=run, stage_t=stage_t("pass"),
               stage_b=stage_b(attack("B1", "held", source="f1")),
               reconciliation=reconciliation(
                   findings=[status("f1", "contradicted", ["B1"])]))
        saved, problems = result.save(run_dir)
        assert problems == []
        assert saved["summary"]["union_verdict"] == "request_changes"
        assert saved["overall_verdict"] == "REQUEST_CHANGES"


def _base(tmp_path):
    """Drafts with one confirmed failed step, one confirmed defect, one held
    attack, two findings and one claim of the PR's, and a valid reconciliation."""
    drafts = {
        "run": _reviewed(tmp_path, findings=[finding("f1"), finding("f2")],
                         verify=[("V1", "Refunds round")]),
        "stage_t": stage_t("pass", "fail"),
        "stage_b": stage_b(attack("B1", "reproduced", "high"), attack("B2", "held")),
        "confirmation": claims(T1_2=True, B1=True),
    }
    recon = reconciliation(
        claims=[judged("T1.2"), judged("B1", same_as="f1")],
        findings=[status("f1", "supported", ["B1"]), status("f2")],
        verify=[status("V1", "supported", ["T1.1"])],
    )
    return drafts, recon


REJECTIONS = [
    # (list, index, field, bad value, text the problem must carry)
    ("claims", 0, "cause", "flaky", "claims[0].cause is 'flaky' (allowed: pr_change, pre_existing, instructions, environment)"),
    ("claims", 1, "cause", "instructions", "claims[1].cause is 'instructions', which is a cause for a step only"),
    ("claims", 0, "same_as", "f9", "claims[0].same_as is 'f9', which is not a finding in the attached review"),
    ("claims", 0, "reason", "", "claims[0].reason must be a non-empty string"),
    ("claims", 0, "id", "T1.1", "claims[0].id is 'T1.1', which is not a confirmed claim"),
    ("findings", 0, "runtime", "refuted", "findings[0].runtime is 'refuted' (allowed: supported, contradicted, not_exercised, not_observable)"),
    ("findings", 0, "runtime", "not_exercised", "findings[0] is f1, which B1 names in same_as, so its runtime is supported"),
    ("findings", 1, "runtime", "supported", "findings[1].runtime is supported, and no confirmed claim names f2 in same_as"),
    ("findings", 0, "by", ["B1", "T1.2"], "findings[0].by must be exactly the confirmed claims that name f1: B1"),
    ("findings", 1, "by", ["B2"], "findings[1].by must be empty for not_exercised"),
    ("verify", 0, "by", [], "verify[0].by must name at least one step or attack for supported"),
    ("verify", 0, "by", ["B1"], "verify[0].by has 'B1', which is not a passed step or a held attack"),
    ("verify", 0, "id", "V7", "verify[0].id is 'V7', which is not a claim in the attached review's change purpose"),
]


class TestSaveRejects:
    @pytest.mark.parametrize(
        ("where", "index", "field", "bad", "expected"), REJECTIONS,
        ids=[case[4][:70] for case in REJECTIONS],
    )
    def test_a_judgement_that_contradicts_the_facts_is_named(
        self, run_dir, tmp_path, where, index, field, bad, expected
    ):
        drafts, recon = _base(tmp_path)
        recon[where][index][field] = bad
        write_drafts(run_dir, reconciliation=recon, **drafts)
        saved, problems = result.save(run_dir)
        assert saved is None
        assert any(expected in problem for problem in problems), problems
        assert not (run_dir / "runtime-result.json").exists()

    def test_the_base_drafts_are_valid(self, run_dir, tmp_path):
        drafts, recon = _base(tmp_path)
        write_drafts(run_dir, reconciliation=recon, **drafts)
        saved, problems = result.save(run_dir)
        assert problems == [] and saved is not None

    def test_a_contradicted_finding_cites_what_passed(self, run_dir, tmp_path):
        drafts, recon = _base(tmp_path)
        recon["findings"][1] = status("f2", "contradicted", ["T1.2"])
        write_drafts(run_dir, reconciliation=recon, **drafts)
        _, problems = result.save(run_dir)
        assert any(
            "findings[1].by has 'T1.2', which is not a passed step or a held attack"
            in problem for problem in problems
        ), problems

    def test_a_field_left_out_is_named_and_never_crashes_the_save(
        self, run_dir, tmp_path
    ):
        drafts, recon = _base(tmp_path)
        del recon["claims"][0]["same_as"]
        del recon["findings"][1]["by"]
        write_drafts(run_dir, reconciliation=recon, **drafts)
        saved, problems = result.save(run_dir)
        assert saved is None
        assert any("claims[0] is missing: same_as" in p for p in problems), problems
        assert any("findings[1] is missing: by" in p for p in problems), problems

    @pytest.mark.parametrize("by", [["B2"], ["T1.1"], ["B1"], ["B2", "B1"]])
    def test_a_claim_of_the_prs_can_be_false_with_nothing_broken(
        self, run_dir, tmp_path, by
    ):
        """The first live run: the PR said notes written outside the
        shopper's request were unchanged. An attack showed they changed,
        for the better, so it was recorded as held. Only a defect could
        contradict a claim, and the table said "supported" while the
        comment's prose said the claim was not accurate."""
        drafts, recon = _base(tmp_path)
        recon["verify"][0] = status("V1", "contradicted", by)
        write_drafts(run_dir, reconciliation=recon, **drafts)
        saved, problems = result.save(run_dir)
        assert problems == [], problems
        assert saved["verify_items"][0]["runtime"] == "contradicted"
        assert saved["overall_verdict"] == "REQUEST_CHANGES"

    def test_a_contradicted_claim_still_cites_something_that_ran(
        self, run_dir, tmp_path
    ):
        drafts, recon = _base(tmp_path)
        recon["verify"][0] = status("V1", "contradicted", ["B7"])
        write_drafts(run_dir, reconciliation=recon, **drafts)
        _, problems = result.save(run_dir)
        assert any(
            "verify[0].by has 'B7', which is not a step or an attack this run "
            "can cite" in problem for problem in problems
        ), problems

    def test_every_expected_id_needs_exactly_one_entry(self, run_dir, tmp_path):
        drafts, recon = _base(tmp_path)
        recon["findings"].pop()
        recon["claims"].append(judged("B1"))
        write_drafts(run_dir, reconciliation=recon, **drafts)
        _, problems = result.save(run_dir)
        assert any("findings has no entry for f2" in p for p in problems), problems
        assert any("claims[2].id B1 is judged twice" in p for p in problems), problems

    def test_a_reconciliation_nobody_asked_for_is_refused(self, run_dir):
        write_drafts(run_dir, run=run_draft(), stage_t=stage_t("pass"),
               reconciliation=reconciliation())
        saved, problems = result.save(run_dir)
        assert saved is None
        assert any("reconciliation.json exists" in p for p in problems)

    def test_without_a_reconciler_save_records_the_plain_reading(
        self, run_dir, tmp_path
    ):
        """When no reconciler produced a draft, nobody picks a cause in its
        place: `save` records every confirmed claim as the PR's and every
        finding and claim as not exercised, and takes no draft beside that."""
        drafts, recon = _base(tmp_path)
        drafts["run"]["stood_in_for"] = ["reconciler"]
        write_drafts(run_dir, reconciliation=recon, **drafts)
        _, problems = result.save(run_dir)
        assert any("reconciliation.json exists" in p and "stood_in_for" in p
                   for p in problems), problems

        (run_dir / "tmp" / result.DRAFT_FILES["reconciliation"]).unlink()
        saved, problems = result.save(run_dir)
        assert problems == []
        assert saved["overall_verdict"] == "REQUEST_CHANGES"
        assert saved["attacks"][0]["cause"] == "pr_change"
        assert saved["attacks"][0]["same_as"] is None
        assert {entry["runtime"] for entry in saved["review_findings"]} == {
            "not_exercised"
        }

    def test_without_a_reconciler_a_finding_and_its_own_attack_are_one_defect(
        self, run_dir, tmp_path
    ):
        """An attack planned from a finding, reproduced and confirmed, is
        that finding shown. Counted apart, these three mediums were six,
        and a review that had commented asked for changes."""
        numbers = (1, 2, 3)
        run = _reviewed(tmp_path, findings=[finding(f"f{n}", "medium") for n in numbers])
        run["stood_in_for"] = ["reconciler"]
        write_drafts(
            run_dir, run=run, stage_t=stage_t("pass"),
            stage_b=stage_b(*[
                attack(f"B{n}", "reproduced", "medium", source=f"f{n}")
                for n in numbers
            ]),
            confirmation=claims(B1=True, B2=True, B3=True),
        )
        saved, problems = result.save(run_dir)
        assert problems == []
        assert saved["overall_verdict"] == "COMMENT"
        assert saved["summary"]["findings_at_runtime"]["supported"] == 3

    @pytest.mark.parametrize("damage", ["no findings", "another schema"])
    def test_a_ledger_the_reviews_own_reader_refuses_is_not_attached(
        self, run_dir, tmp_path, damage
    ):
        """Read loosely, a ledger with no `findings` looked like a review
        with nothing to reproduce, and the run settled without the attempts
        the review was owed."""
        run = _reviewed(tmp_path, findings=[finding("f1", "high")])
        path = Path(run["review_run"]) / "review-findings.json"
        ledger = json.loads(path.read_text())
        if damage == "no findings":
            del ledger["findings"]
        else:
            ledger["schema"] = 99
        path.write_text(json.dumps(ledger))
        write_drafts(run_dir, run=run, stage_t=stage_t("pass"))
        saved, problems = result.save(run_dir)
        assert saved is None
        assert any("review_run ledger cannot be read" in p for p in problems), problems

    def test_a_review_without_its_ledger_cannot_be_attached(self, run_dir, tmp_path):
        run = _reviewed(tmp_path)
        (Path(run["review_run"]) / "review-findings.json").unlink()
        write_drafts(run_dir, run=run, stage_t=stage_t("pass"), stage_b=stage_b())
        saved, problems = result.save(run_dir)
        assert saved is None
        assert any("review_run ledger" in problem for problem in problems)
