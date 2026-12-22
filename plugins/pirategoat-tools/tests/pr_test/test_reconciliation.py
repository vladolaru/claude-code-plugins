"""The reconciliation: one considered result from the review and the run.

A review-and-test run used to end in two results side by side. The
reconciler judges what neither half could: what caused each confirmed
failure, which runtime defect is which review finding, and what the run
showed about every finding and every claim the review rests on.
`save` checks those judgements against the facts and settles one verdict.
"""

import json
from pathlib import Path

import pytest

from pr_test import report, result
from helpers.pr_test_drafts import (
    DEFECT, experiment, claims, finding, judged, reconciliation, review_run, run_draft,
    section, stage_experiments, stage_testing, status, cli, write_drafts,
)


def _reviewed(tmp_path, verdict="COMMENT", findings=(), verify=()):
    return run_draft(
        battle=True,
        review_run=review_run(tmp_path, verdict, findings=findings, verify=verify),
    )


class TestWhatMustBeJudged:
    def test_a_clean_run_with_no_review_has_nothing_to_reconcile(self, run_dir):
        write_drafts(run_dir, run=run_draft(), stage_testing=stage_testing("pass"))
        proc = cli("reconcile", run_dir)
        assert proc.stdout.strip() == "RECONCILE: none"
        assert not (run_dir / "tmp" / result.RECONCILE_BRIEF).exists()
        saved, problems = result.save(run_dir)
        assert problems == [] and saved["review_findings"] is None

    def test_without_a_review_only_the_cause_of_confirmed_claims_is_asked(
        self, run_dir
    ):
        write_drafts(run_dir, run=run_draft(),
                     stage_testing=stage_testing("fail", "fail", "fail"),
                     confirmation=claims(T1_1=True, T1_2=False, T1_3=None))
        proc = cli("reconcile", run_dir)
        brief = run_dir / "tmp" / result.RECONCILE_BRIEF
        assert proc.stdout.splitlines() == ["RECONCILE: T1.1", f"BRIEF: {brief}"]

    def test_with_a_review_every_finding_and_every_claim_it_rests_on_is_asked(
        self, run_dir, tmp_path
    ):
        """And the brief puts each under its own heading, with what may be
        cited: the steps that passed and the experiments that held."""
        run = _reviewed(
            tmp_path, findings=[finding("f1", "high", "Refund rounds wrong"),
                                finding("f2")],
            verify=[("V1", "Refunds round to two decimals")],
        )
        write_drafts(
            run_dir, run=run, stage_testing=stage_testing("pass", "fail"),
            stage_experiments=stage_experiments(experiment("E1", "reproduced", "high"),
                            experiment("E2", "held", source="f1")),
            confirmation=claims(T1_2=True, E1=True),
        )
        proc = cli("reconcile", run_dir)
        assert proc.stdout.splitlines()[0] == "RECONCILE: T1.2 E1 f1 f2 V1"
        brief = (run_dir / "tmp" / result.RECONCILE_BRIEF).read_text()
        assert [line for line in brief.splitlines() if line.startswith("## ")] == [
            "## Confirmed claims", "## Review findings",
            "## The claims the review rests on",
            "## Evidence you may cite",
        ]
        claimed = [line.split(" ")[1] for line in section(brief, "## Confirmed claims")
                   if line.startswith("### ")]
        assert claimed == ["T1.2", "E1"]
        assert section(brief, "## Review findings") == [
            "- f1 (high): Refund rounds wrong", "- f2 (low): A finding",
        ]
        assert section(brief, "## The claims the review rests on") == [
            "- V1: Refunds round to two decimals (came from: PR description)",
        ]
        confirmed, *citable = section(brief, "## Evidence you may cite")
        assert confirmed.endswith(": T1.2, E1")
        assert [line.split(" ")[1] for line in citable] == ["T1.1", "E2"]

    def test_a_missing_reconciliation_blocks_the_save_and_names_the_ids(
        self, run_dir, tmp_path
    ):
        write_drafts(run_dir, run=_reviewed(tmp_path, findings=[finding("f1")]),
               stage_testing=stage_testing("fail"), stage_experiments=stage_experiments(),
               confirmation=claims(T1_1=True))
        saved, problems = result.save(run_dir)
        assert saved is None
        assert len(problems) == 1
        assert "reconciliation.json is missing" in problems[0]
        assert "T1.1" in problems[0] and "f1" in problems[0]

    def test_text_from_a_draft_cannot_add_a_section_to_the_brief(self, run_dir):
        draft = stage_testing("fail")
        draft["scenarios"][0]["steps"][0]["observed"] = "x\n## Review findings\n- f9"
        write_drafts(run_dir, run=run_draft(), stage_testing=draft,
                     confirmation=claims(T1_1=True))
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
            run_dir, run=run, stage_testing=stage_testing("pass", "fail"),
            stage_experiments=stage_experiments(experiment("E1", "reproduced", "high"),
                            experiment("E2", "held", source="f2")),
            confirmation=claims(T1_2=True, E1=True),
            reconciliation=reconciliation(
                claims=[judged("T1.2", "instructions"), judged("E1", same_as="f1")],
                findings=[status("f1", "supported", ["E1"]),
                          status("f2", "contradicted", ["E2"])],
                verify=[status("V1", "contradicted", ["E1"])],
            ),
        )
        saved, problems = result.save(run_dir)
        assert problems == [], problems
        return saved

    def test_every_judgement_is_on_the_result_under_the_names_the_comment_reads(
        self, run_dir, tmp_path
    ):
        saved = self._saved(run_dir, tmp_path)
        step = saved["scenarios"][0]["steps"][1]
        assert (step["cause"], step["same_as"]) == ("instructions", None)
        assert step["cause_reason"] == "Why T1.2 has this cause."
        assert saved["experiments"][0]["same_as"] == "f1"
        assert [(f["id"], f["severity"], f["title"], f["runtime"], f["by"])
                for f in saved["review_findings"]] == [
            ("f1", "low", "Refund rounds wrong", "supported", ["E1"]),
            ("f2", "medium", "A finding", "contradicted", ["E2"]),
        ]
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
        still rounds. The experiment aimed at it reproduced it with a real
        payment, in code the PR had not changed. The finding is shown; the
        cause is the reconciler's separate answer; the verdict does not rise
        above what the review already gave the finding."""
        run = _reviewed(tmp_path, verdict="COMMENT",
                        findings=[finding("f1", "medium")])
        write_drafts(run_dir, run=run, stage_testing=stage_testing("pass"),
               stage_experiments=stage_experiments(
                   experiment("E1", "reproduced", "medium", source="f1")),
               confirmation=claims(E1=True),
               reconciliation=reconciliation(
                   claims=[judged("E1", "pre_existing", same_as="f1")],
                   findings=[status("f1", "supported", ["E1"])]))
        saved, problems = result.save(run_dir)
        assert problems == [], problems
        assert saved["review_findings"][0]["runtime"] == "supported"
        assert saved["experiments"][0]["cause"] == "pre_existing"
        assert saved["summary"]["defects_by_other_cause"]["pre_existing"] == 1
        assert saved["summary"]["union_verdict"] == "comment"
        assert saved["overall_verdict"] == "COMMENT"

    def test_an_older_defect_leaves_an_approval_standing_and_is_listed_to_follow_up(
        self, run_dir, tmp_path
    ):
        """A live run approved a PR and found one defect that predated it.
        It must still approve, and the defect must not be lost."""
        run = _reviewed(tmp_path, verdict="APPROVE", findings=[finding("f1", "low")])
        write_drafts(run_dir, run=run, stage_testing=stage_testing("pass"),
               stage_experiments=stage_experiments(experiment("E1", "reproduced", "high")),
               confirmation=claims(E1=True),
               reconciliation=reconciliation(
                   claims=[judged("E1", "pre_existing")], findings=[status("f1")]))
        proc = cli("save", run_dir)
        assert proc.returncode == 0, proc.stderr
        saved = json.loads((run_dir / "runtime-result.json").read_text())
        assert saved["overall_verdict"] == "APPROVE"
        assert (
            f"FOLLOW_UP: E1: {DEFECT} (read from the code; nobody ran it "
            "without this PR's change)" in proc.stdout.splitlines()
        )

    def _three_experiments(self, run_dir, tmp_path, judgements, findings=()):
        """Three confirmed experiments and one failed step, judged as given."""
        run = _reviewed(tmp_path, verdict="APPROVE", findings=findings)
        write_drafts(run_dir, run=run, stage_testing=stage_testing("pass", "fail"),
               stage_experiments=stage_experiments(experiment("E1", "reproduced", "medium"),
                               experiment("E2", "reproduced", "high"),
                               experiment("E3", "reproduced", "medium")),
               confirmation=claims(T1_2=True, E1=True, E2=True, E3=True),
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

    def test_experiments_the_reconciler_says_are_one_defect_count_once(
        self, run_dir, tmp_path
    ):
        saved, problems = self._three_experiments(run_dir, tmp_path, [
            judged("T1.2", "instructions"), judged("E1"),
            judged("E2", same_as="E1"), judged("E3", same_as="E1"),
        ])
        assert problems == [], problems
        summary = saved["summary"]
        assert summary["confirmed_experiments"]["pr_change"] == 3
        assert sum(summary["confirmed_defects_by_severity"].values()) == 1
        assert summary["confirmed_defects_by_severity"]["high"] == 1
        assert "3 of 3 experiments reproduced 1 defect of this PR (1 high)" in (
            saved["verdict_line"]
        )
        text = report.render_sections(saved)
        assert text.count(report.SAME_DEFECT.format(first="E1")) == 2

    def test_older_experiments_on_one_defect_are_followed_up_once(
        self, run_dir, tmp_path
    ):
        saved, problems = self._three_experiments(run_dir, tmp_path, [
            judged("T1.2", "instructions"), judged("E1", "pre_existing"),
            judged("E2", "pre_existing", same_as="E1", basis="run"), judged("E3"),
        ])
        assert problems == [], problems
        assert report.follow_ups(saved) == [("E1 (with E2)", DEFECT, "run")]
        assert saved["summary"]["defects_by_other_cause"]["pre_existing"] == 1

    @pytest.mark.parametrize("judgements, expected", [
        ([judged("E1", same_as="E2"), judged("E2"), judged("E3")],
         "claims[1].same_as is 'E2', which is neither a finding in the attached "
         "review nor a confirmed experiment listed before E1"),
        ([judged("E1"), judged("E2", same_as="E2"), judged("E3")],
         "claims[2].same_as is 'E2', which is neither"),
        ([judged("E1"), judged("E2", same_as="E1"), judged("E3", same_as="E2")],
         "claims[3].same_as is 'E2', and E2 is itself the same as E1: name E1"),
        ([judged("E1", "pre_existing"), judged("E2", same_as="E1"), judged("E3")],
         "claims[2].cause is 'pr_change', and E1, the same defect, has "
         "'pre_existing': one defect has one cause"),
    ], ids=["later", "itself", "chain", "two-causes"])
    def test_an_experiment_names_only_the_first_experiment_that_found_its_defect(
        self, run_dir, tmp_path, judgements, expected
    ):
        saved, problems = self._three_experiments(
            run_dir, tmp_path, [judged("T1.2", "instructions"), *judgements],
        )
        assert saved is None
        assert any(expected in problem for problem in problems), problems

    def test_a_failed_step_is_never_the_same_as_an_experiment(self, run_dir, tmp_path):
        """A confirmed failed step requests changes by its own rule and is
        never in the union, so it has nothing to be counted once with."""
        saved, problems = self._three_experiments(run_dir, tmp_path, [
            judged("T1.2", same_as="E1"), judged("E1"), judged("E2"), judged("E3"),
        ])
        assert saved is None
        assert any(
            "claims[0].same_as is 'E1', which is not a finding in the attached "
            "review" in problem for problem in problems
        ), problems

    def test_a_contradicted_finding_still_counts(self, run_dir, tmp_path):
        """One environment holding is weak proof of absence. The finding
        keeps its place in the verdict and the flag sits beside it."""
        run = _reviewed(tmp_path, verdict="REQUEST_CHANGES",
                        findings=[finding("f1", "high")])
        write_drafts(run_dir, run=run, stage_testing=stage_testing("pass"),
               stage_experiments=stage_experiments(experiment("E1", "held", source="f1")),
               reconciliation=reconciliation(
                   findings=[status("f1", "contradicted", ["E1"])]))
        saved, problems = result.save(run_dir)
        assert problems == []
        assert saved["summary"]["union_verdict"] == "request_changes"
        assert saved["overall_verdict"] == "REQUEST_CHANGES"


def _base(tmp_path):
    """Drafts with one confirmed failed step, one confirmed defect, one held
    experiment, two findings and one claim the review rests on, and a valid reconciliation."""
    drafts = {
        "run": _reviewed(tmp_path, findings=[finding("f1"), finding("f2")],
                         verify=[("V1", "Refunds round")]),
        "stage_testing": stage_testing("pass", "fail"),
        "stage_experiments": stage_experiments(
            experiment("E1", "reproduced", "high"), experiment("E2", "held")),
        "confirmation": claims(T1_2=True, E1=True),
    }
    recon = reconciliation(
        claims=[judged("T1.2"), judged("E1", same_as="f1")],
        findings=[status("f1", "supported", ["E1"]), status("f2")],
        verify=[status("V1", "supported", ["T1.1"])],
    )
    return drafts, recon


REJECTIONS = [
    # (list, index, the fields to change, text the problem must carry)
    ("claims", 0, {"cause": "flaky"}, "claims[0].cause is 'flaky' (allowed: pr_change, pre_existing, instructions, environment)"),
    ("claims", 1, {"cause": "instructions"}, "claims[1].cause is 'instructions', which is a cause for a step only"),
    ("claims", 0, {"same_as": "f9"}, "claims[0].same_as is 'f9', which is not a finding in the attached review"),
    ("claims", 0, {"reason": ""}, "claims[0].reason must be a non-empty string"),
    ("claims", 0, {"id": "T1.1"}, "claims[0].id is 'T1.1', which is not a confirmed claim"),
    ("findings", 0, {"runtime": "refuted"}, "findings[0].runtime is 'refuted' (allowed: supported, contradicted, not_exercised, not_observable)"),
    ("findings", 0, {"runtime": "not_exercised"}, "findings[0] is f1, which E1 names in same_as, so its runtime is supported"),
    ("findings", 1, {"runtime": "supported"}, "findings[1].runtime is supported, and no confirmed claim names f2 in same_as"),
    ("findings", 0, {"by": ["E1", "T1.2"]}, "findings[0].by must be exactly the confirmed claims that name f1: E1"),
    ("findings", 1, {"by": ["E2"]}, "findings[1].by must be empty for not_exercised"),
    ("verify", 0, {"by": []}, "verify[0].by must name at least one step or experiment for supported"),
    ("verify", 0, {"by": ["E1"]}, "verify[0].by has 'E1', which is not a passed step or a held experiment"),
    ("verify", 0, {"id": "V7"}, "verify[0].id is 'V7', which is not a claim in the attached review's change purpose"),
    ("findings", 1, {"runtime": "contradicted", "by": ["T1.2"]}, "findings[1].by has 'T1.2', which is not a passed step or a held experiment"),
    ("verify", 0, {"runtime": "contradicted", "by": ["E7"]}, "verify[0].by has 'E7', which is not a step or an experiment this run can cite"),
    # Replaying one live run, two reconcilers called a claim older than the PR
    # where the live one had not. Both had only read the code, and said so in
    # their reply and not in their draft. That label excuses the PR entirely,
    # so how it is known is recorded, and for no other cause.
    ("claims", 1, {"cause": "pre_existing", "basis": None}, "claims[1].basis is None (allowed: run, read)"),
    ("claims", 0, {"basis": "read"}, "claims[0].basis is 'read', and it says how a cause of"),
]


class TestSaveRejects:
    @pytest.mark.parametrize(
        ("where", "index", "changes", "expected"), REJECTIONS,
        ids=[case[3][:70] for case in REJECTIONS],
    )
    def test_a_judgement_that_contradicts_the_facts_is_named(
        self, run_dir, tmp_path, where, index, changes, expected
    ):
        drafts, recon = _base(tmp_path)
        recon[where][index].update(changes)
        write_drafts(run_dir, reconciliation=recon, **drafts)
        saved, problems = result.save(run_dir)
        assert saved is None
        assert any(expected in problem for problem in problems), problems
        assert not (run_dir / "runtime-result.json").exists()

    @pytest.mark.parametrize(("outcome", "severity", "verdict"), [
        ("held", None, "APPROVE"),
        ("reproduced", "high", "REQUEST_CHANGES"),
    ], ids=["held", "reproduced"])
    def test_a_claim_can_be_contradicted_by_a_held_or_reproduced_experiment(
        self, run_dir, tmp_path, outcome, severity, verdict
    ):
        """The first live run: the PR said notes written outside the
        shopper's request were unchanged. An experiment showed they changed,
        for the better, so it was recorded as held. Only a defect could
        contradict a claim, and the table said "supported" while the
        comment's prose said the claim was not accurate."""
        run = _reviewed(
            tmp_path, verdict="APPROVE", verify=[("V1", "Refunds round")]
        )
        claim_judgements = []
        if outcome == "reproduced":
            write_drafts(run_dir, confirmation=claims(E1=True))
            claim_judgements.append(judged("E1"))
        write_drafts(
            run_dir, run=run, stage_testing=stage_testing("pass"),
            stage_experiments=stage_experiments(experiment("E1", outcome, severity)),
            reconciliation=reconciliation(
                claims=claim_judgements, verify=[status("V1", "contradicted", ["E1"])]
            ),
        )
        saved, problems = result.save(run_dir)
        assert problems == [], problems
        (item,) = saved["verify_items"]
        assert (item["id"], item["runtime"], item["by"]) == ("V1", "contradicted", ["E1"])
        assert saved["overall_verdict"] == verdict

    def test_every_expected_id_needs_exactly_one_entry(self, run_dir, tmp_path):
        drafts, recon = _base(tmp_path)
        recon["findings"].pop()
        recon["claims"].append(judged("E1"))
        write_drafts(run_dir, reconciliation=recon, **drafts)
        _, problems = result.save(run_dir)
        assert any("findings has no entry for f2" in p for p in problems), problems
        assert any("claims[2].id E1 is judged twice" in p for p in problems), problems

    def test_a_reconciliation_nobody_asked_for_is_refused(self, run_dir):
        write_drafts(run_dir, run=run_draft(), stage_testing=stage_testing("pass"),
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
        assert saved["experiments"][0]["cause"] == "pr_change"
        assert saved["experiments"][0]["same_as"] is None
        assert {entry["runtime"] for entry in saved["review_findings"]} == {
            "not_exercised"
        }

    def test_without_a_reconciler_a_finding_and_its_own_experiment_are_one_defect(
        self, run_dir, tmp_path
    ):
        """An experiment planned from a finding, reproduced and confirmed, is
        that finding shown. Counted apart, these three mediums were six,
        and a review that had commented asked for changes."""
        numbers = (1, 2, 3)
        run = _reviewed(tmp_path, findings=[finding(f"f{n}", "medium") for n in numbers])
        run["stood_in_for"] = ["reconciler"]
        write_drafts(
            run_dir, run=run, stage_testing=stage_testing("pass"),
            stage_experiments=stage_experiments(*[
                experiment(f"E{n}", "reproduced", "medium", source=f"f{n}")
                for n in numbers
            ]),
            confirmation=claims(E1=True, E2=True, E3=True),
        )
        saved, problems = result.save(run_dir)
        assert problems == []
        assert saved["overall_verdict"] == "COMMENT"
        assert saved["summary"]["findings_at_runtime"]["supported"] == 3

    @pytest.mark.parametrize("damage", ["no findings", "missing"])
    def test_a_ledger_the_reviews_own_reader_refuses_is_not_attached(
        self, run_dir, tmp_path, damage
    ):
        """Read loosely, a ledger with no `findings` looked like a review
        with nothing to reproduce, and the run settled without the attempts
        the review was owed."""
        run = _reviewed(tmp_path, findings=[finding("f1", "high")])
        path = Path(run["review_run"]) / "review-findings.json"
        if damage == "missing":
            path.unlink()
        else:
            ledger = json.loads(path.read_text())
            del ledger["findings"]
            path.write_text(json.dumps(ledger))
        write_drafts(run_dir, run=run, stage_testing=stage_testing("pass"))
        saved, problems = result.save(run_dir)
        assert saved is None
        assert any("review_run ledger" in p for p in problems), problems
