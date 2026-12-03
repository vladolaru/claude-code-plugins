"""`runtime-report.md` is rendered from the saved result, never written by hand.

The orchestrator used to author it from `runtime-result.json`. A dropped
step, a misquoted verdict line or a table broken by a PR author's text
would have gone unnoticed, and the report is what a person reads. These
tests hold that the report says everything the result holds, and that no
text from a draft can change its structure.
"""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from pr_test import report, result
from helpers.pr_test_drafts import (
    DEFECT, attack, claims, cut, finding, judged, reconciliation, review_run, run_draft,
    stage_b, stage_t, status, write_default_reconciliation,
)

SCRIPT = Path(result.__file__).resolve()


@pytest.fixture
def run_dir(tmp_path):
    directory = tmp_path / "run"
    (directory / "tmp").mkdir(parents=True)
    return directory


def _saved(run_dir, **drafts):
    for key, payload in drafts.items():
        (run_dir / "tmp" / result.DRAFT_FILES[key]).write_text(json.dumps(payload))
    if "reconciliation" not in drafts:
        write_default_reconciliation(run_dir)
    saved, problems = result.save(run_dir)
    assert problems == [], problems
    return saved


def _section(text, heading):
    """The lines under one `## ` heading, up to the next one."""
    lines = text.splitlines()
    start = lines.index(heading) + 1
    end = next(
        (i for i in range(start, len(lines)) if lines[i].startswith("## ")),
        len(lines),
    )
    return [line for line in lines[start:end] if line]


class TestWhatTheReportSays:
    def test_it_opens_with_the_pr_and_the_verdict_line_verbatim(self, run_dir):
        saved = _saved(run_dir, run=run_draft(), stage_t=stage_t("pass"))
        lines = report.render(saved).splitlines()
        assert lines[0] == "# Runtime verification of PR #7"
        assert lines[2] == saved["verdict_line"]

    def test_every_step_has_a_row_and_a_failed_step_says_how_it_was_settled(
        self, run_dir
    ):
        saved = _saved(
            run_dir, run=run_draft(),
            stage_t=stage_t("pass", "fail", "fail", "fail", "skipped"),
            confirmation=claims(T1_2=True, T1_3=False, T1_4=None),
        )
        rows = [
            line for line in _section(report.render(saved), "## Testing instructions")
            if line.startswith("| ") and not line.startswith("| Step")
        ]
        assert [row.split(" | ")[-1].rstrip(" |") for row in rows] == [
            "pass", "fail (confirmed)", "fail (did not recur)",
            "fail (not repeated)", "skipped",
        ]
        assert "Do thing 2." in rows[1] and "Thing 2 shows." in rows[1]

    def test_a_confirmed_failed_step_shows_what_the_confirmer_saw(self, run_dir):
        saved = _saved(
            run_dir, run=run_draft(), stage_t=stage_t("pass", "fail"),
            confirmation=claims(T1_2=True),
        )
        section = _section(report.render(saved), "## Testing instructions")
        assert any(
            line.startswith("- Step 2, repeated by the confirmer: Saw it again.")
            for line in section
        )

    def test_claims_that_did_not_recur_and_claims_nobody_repeated_are_apart(
        self, run_dir
    ):
        saved = _saved(
            run_dir, run=run_draft(), stage_t=stage_t("fail", "fail"),
            confirmation=claims(T1_1=False, T1_2=None),
        )
        text = report.render(saved)
        (recurred,) = _section(text, "## Claims that did not recur")
        (unrepeated,) = _section(text, "## Claims nobody could repeat")
        assert recurred.startswith("- T1.1:") and "It passed this time." in recurred
        assert unrepeated.startswith("- T1.2:")
        assert "No browser was available." in unrepeated

    def test_a_confirmed_defect_carries_its_repro_steps(self, run_dir):
        saved = _saved(
            run_dir, run=run_draft(battle=True), stage_t=stage_t("pass"),
            stage_b=stage_b(attack("B1", "reproduced", "high"), attack("B2", "held")),
            confirmation=claims(B1=True),
        )
        battle = _section(report.render(saved), report.ATTACKS_HEADING)
        assert "| B1 | Refund amount | diff | the UI | reproduced (confirmed) | high |" in battle
        assert "| B2 | Refund amount | diff | the UI | held |  |" in battle
        assert "1. Open the order." in battle and "2. Refund 0.001." in battle

    def test_a_defect_the_pr_did_not_cause_is_reported_apart_with_its_steps(
        self, run_dir
    ):
        saved = _saved(
            run_dir, run=run_draft(battle=True), stage_t=stage_t("pass"),
            stage_b=stage_b(attack("B1", "reproduced", "high"),
                            attack("B2", "reproduced", "low")),
            confirmation=claims(B1=True, B2=True),
            reconciliation=reconciliation(
                claims=[judged("B1", "pre_existing"), judged("B2")]),
        )
        text = report.render_sections(saved)
        battle = _section(text, report.ATTACKS_HEADING)
        assert f"#### B2: {DEFECT} (low)" in battle
        assert f"#### B1: {DEFECT} (high)" not in battle
        assert any("cause: a defect this PR did not cause" in row
                   for row in battle if row.startswith("| B1 |"))
        older = _section(text, report.FOLLOW_UP_HEADING)
        assert f"### B1: {DEFECT} (high)" in older
        assert report.follow_ups(saved)[0][:2] == ("B1", DEFECT)
        assert "1. Open the order." in older
        assert not older[0].startswith("#"), "the section opens by saying what it is"

    def test_a_step_that_failed_on_an_older_defect_is_listed_to_follow_up(
        self, run_dir
    ):
        saved = _saved(
            run_dir, run=run_draft(), stage_t=stage_t("pass", "fail"),
            confirmation=claims(T1_2=True),
            reconciliation=reconciliation(claims=[judged("T1.2", "pre_existing")]),
        )
        older = _section(report.render_sections(saved), report.FOLLOW_UP_HEADING)
        assert "### T1.2: Refund an order, step 2" in older
        assert "Do thing 2." in " ".join(older)
        assert report.follow_ups(saved) == [("T1.2", "Refund an order, step 2", "read")]
        assert any(report.BASIS_LABELS["read"] in line for line in older)

    def test_an_older_defect_a_tester_saw_without_the_change_says_so(self, run_dir):
        saved = _saved(
            run_dir, run=run_draft(battle=True), stage_t=stage_t("pass"),
            stage_b=stage_b(attack("B1", "reproduced", "high")),
            confirmation=claims(B1=True),
            reconciliation=reconciliation(
                claims=[judged("B1", "pre_existing", basis="run")]),
        )
        older = _section(report.render_sections(saved), report.FOLLOW_UP_HEADING)
        assert any(report.BASIS_LABELS["run"] in line for line in older)
        assert not any(report.BASIS_LABELS["read"] in line for line in older)

    def test_a_run_with_no_older_defect_has_no_follow_up_section(self, run_dir):
        saved = _saved(run_dir, run=run_draft(), stage_t=stage_t("pass"))
        assert report.FOLLOW_UP_HEADING not in report.render_sections(saved)
        assert report.follow_ups(saved) == []

    def test_a_run_not_asked_for_a_battle_stage_has_no_battle_section(self, run_dir):
        saved = _saved(run_dir, run=run_draft(), stage_t=stage_t("pass"))
        assert report.ATTACKS_HEADING not in report.render(saved).splitlines()

    def test_the_findings_pass_is_shown_without_a_battle_test(self, run_dir, tmp_path):
        """Stage B runs for the findings pass alone. Its attacks, and the
        findings it could not attempt, are in the report either way."""
        review = review_run(tmp_path, "COMMENT", findings=[
            finding("f1", "high"), finding("f2", "medium"),
        ])
        draft = stage_b(attack("B1", "held", source="f1"))
        draft["findings_not_attempted"] = [{"id": "f2", "reason": "A naming issue."}]
        saved = _saved(run_dir, run=run_draft(review_run=review),
                       stage_t=stage_t("pass"), stage_b=draft)
        text = report.render_sections(saved)
        attacks = _section(text, report.ATTACKS_HEADING)
        assert "| B1 | Refund amount | f1 | the UI | held |  |" in attacks
        assert "- f2: A naming issue." in attacks
        assert "- Finding f2 was not attempted: A naming issue." in _section(
            text, "## Not run"
        )

    def test_the_report_says_how_each_attack_was_driven_and_what_it_changed(
        self, run_dir
    ):
        saved = _saved(
            run_dir, run=run_draft(battle=True), stage_t=stage_t("pass"),
            stage_b=stage_b(
                attack("B1", "reproduced", "low", route="probe",
                       changes=["Store decimals set to 3.", "A throwaway plugin."]),
                attack("B2", "held", route="api"),
            ),
            confirmation=claims(B1=True),
        )
        attacks = _section(report.render_sections(saved), report.ATTACKS_HEADING)
        assert "| B1 | Refund amount | diff | a code-level probe | reproduced (confirmed) | low |" in attacks
        assert "| B2 | Refund amount | diff | the API | held |  |" in attacks
        assert "Changed for this attack: Store decimals set to 3. A throwaway plugin." in attacks

    def test_each_cut_is_shown_with_its_reason(self, run_dir):
        draft = stage_b(attack("B1", "held"))
        draft["cut"] = [
            cut(), cut("Multisite.", "out_of_scope", None, "The PR changes no network code."),
            cut("Refund twice.", "shown_by", "B1", "Same code and input."),
        ]
        saved = _saved(run_dir, run=run_draft(battle=True),
                       stage_t=stage_t("pass"), stage_b=draft)
        attacks = _section(report.render_sections(saved), report.ATTACKS_HEADING)
        assert ("- Concurrent refunds. Cannot be run: The store has no second "
                "session to race against.") in attacks
        assert "- Multisite. Outside this PR: The PR changes no network code." in attacks
        assert "- Refund twice. Shown by B1: Same code and input." in attacks

    def test_what_did_not_run_is_listed_with_its_reason(self, run_dir):
        blocked = stage_t("pass", "blocked")
        blocked["scenarios"][0]["steps"][1]["observed"] = "No browser was available."
        saved = _saved(
            run_dir,
            run=run_draft(battle=True, battle_skipped="no diff of the tested commit",
                          stood_in_for=["stage_t"]),
            stage_t=blocked,
        )
        not_run = _section(report.render(saved), "## Not run")
        assert "- T1 step 2 (blocked): No browser was available." in not_run
        assert "- Battle test: no diff of the tested commit" in not_run
        assert any("Stage T" in line and "orchestrator" in line for line in not_run)

    def test_a_blocked_run_says_that_nothing_ran_and_why(self, run_dir):
        saved = _saved(run_dir, run=run_draft(
            status="blocked", blocked_reason="no environment proved out",
            environment=None,
        ))
        text = report.render(saved)
        assert _section(text, "## Not run") == [
            "- Nothing ran: no environment proved out"
        ]
        assert "## Testing instructions" not in text.splitlines()

    def test_what_was_left_changed_is_listed(self, run_dir):
        draft = stage_t("pass")
        draft["left_changed"] = ["Order 41 could not be deleted."]
        saved = _saved(run_dir, run=run_draft(), stage_t=draft)
        assert _section(report.render(saved), "## Left changed") == [
            "- Order 41 could not be deleted."
        ]


class TestTextFromDraftsCannotChangeTheReportsStructure:
    """Steps quote the PR's author, and observations are a participant's
    words. Neither may add a row, a section or a heading."""

    HOSTILE = "a | b\n## Evidence\n| x | y |"

    def test_a_cell_keeps_its_row_and_starts_no_heading(self, run_dir):
        draft = stage_t("pass")
        draft["scenarios"][0]["steps"][0]["action"] = self.HOSTILE
        draft["scenarios"][0]["title"] = self.HOSTILE
        text = report.render(_saved(run_dir, run=run_draft(), stage_t=draft))
        headings = [line for line in text.splitlines() if line.startswith("## ")]
        assert headings.count("## Evidence") == 1
        (row,) = [line for line in text.splitlines() if line.startswith("| 1 |")]
        assert row.replace("\\|", "").count("|") == 6

    def test_a_list_item_stays_on_its_line(self, run_dir):
        draft = stage_t("pass")
        draft["left_changed"] = [self.HOSTILE]
        text = report.render(_saved(run_dir, run=run_draft(), stage_t=draft))
        assert [l for l in text.splitlines() if l.startswith("## ")].count(
            "## Evidence"
        ) == 1


class TestThePartAPrCommentCarries:
    """The merged PR comment copies `render_sections()` whole. The report is
    local and a comment is public, so that part names nothing that belongs
    to this machine: no address, no evidence file."""

    def _saved(self, run_dir):
        return _saved(
            run_dir, run=run_draft(), stage_t=stage_t("pass", "fail"),
            confirmation=claims(T1_2=True),
        )

    def test_it_names_no_address_and_no_file(self, run_dir):
        sections = report.render_sections(self._saved(run_dir))
        assert "evidence/" not in sections
        assert "localhost" not in sections

    def test_it_is_the_report_between_the_environment_and_the_evidence(
        self, run_dir
    ):
        saved = self._saved(run_dir)
        text = report.render(saved)
        before, after = text.split(report.render_sections(saved))
        assert "- Address: http://localhost:8082" in before
        assert after.lstrip("\n").startswith(f"{report.EVIDENCE_HEADING}\n")
        assert "- T1 step 1: evidence/t1-1.png" in after
        assert "- T1.2 (confirmer): evidence/confirm.png" in after

    def test_a_path_under_the_home_directory_is_replaced(self, run_dir):
        """Observations are free text. A tester who writes "Failed reading
        /Users/alex/private-clone/config.json" would put a person's name and
        a private clone's name into a public comment."""
        draft = stage_t("pass")
        step = draft["scenarios"][0]["steps"][0]
        step["observed"] = "Failed reading /Users/alex/private-clone/config.json."
        draft["left_changed"] = ["`/Users/alex/tmp/x.log` (kept), see /wp-admin/x.php"]
        saved = _saved(run_dir, run=run_draft(), stage_t=draft)
        text = report.render_sections(saved, home="/Users/alex")
        assert "/Users/alex" not in text and "private-clone" not in text
        assert "Failed reading [local path]." in text
        assert "`[local path]` (kept), see /wp-admin/x.php" in text
        assert "/Users/alex/private-clone/config.json" in report.render(saved)

    @pytest.mark.parametrize(("observed", "expected"), [
        ("Read /Users/alex2/private/config.json.", "Read /Users/alex2/private/config.json."),
        ("Read /Users/alex-old/config.json.", "Read /Users/alex-old/config.json."),
        ("Read /Users/alex.bak/config.json.", "Read /Users/alex.bak/config.json."),
        ("It is in /Users/alex.", "It is in [local path]."),
        ("It is in /Users/alex", "It is in [local path]"),
        ("Read /Users/alex/x, then stopped.", "Read [local path], then stopped."),
    ])
    def test_only_a_path_under_the_home_directory_is_replaced(
        self, run_dir, observed, expected
    ):
        """The home prefix must end at a path component. Without that,
        `/Users/alex2/...` became `[local path]2/...`: mangled text that
        still named another person's directory."""
        draft = stage_t("pass")
        draft["scenarios"][0]["steps"][0]["observed"] = observed
        saved = _saved(run_dir, run=run_draft(), stage_t=draft)
        text = report.render_sections(saved, home="/Users/alex")
        (row,) = [line for line in text.splitlines() if line.startswith("| 1 |")]
        assert f"| {expected} |" in row

    def test_a_blocked_run_carries_only_why_nothing_ran(self, run_dir):
        saved = _saved(run_dir, run=run_draft(
            status="blocked", blocked_reason="no environment proved out",
            environment=None,
        ))
        assert report.render_sections(saved).splitlines()[0] == "## Not run"


class TestSaveWritesTheReport:
    def test_save_renders_the_report_beside_the_result(self, run_dir):
        for key, payload in (("run", run_draft()), ("stage_t", stage_t("pass"))):
            (run_dir / "tmp" / result.DRAFT_FILES[key]).write_text(json.dumps(payload))
        proc = subprocess.run(
            [sys.executable, str(SCRIPT), "save", "--run-dir", str(run_dir)],
            capture_output=True, text=True,
        )
        written = run_dir / "runtime-report.md"
        saved = json.loads((run_dir / "runtime-result.json").read_text())
        sections = run_dir / "tmp" / result.COMMENT_SECTIONS
        assert proc.returncode == 0, proc.stderr
        assert proc.stdout.splitlines()[-2:] == [
            f"SECTIONS: {sections}", f"REPORT: {written}",
        ]
        assert written.read_text() == report.render(saved)
        assert sections.read_text() == report.render_sections(saved)

    def test_a_report_that_cannot_be_written_leaves_no_older_one_behind(
        self, run_dir
    ):
        """The result is saved first. If a report then fails to write, the
        Markdown left from an earlier save would describe another result."""
        for key, payload in (("run", run_draft()), ("stage_t", stage_t("pass"))):
            (run_dir / "tmp" / result.DRAFT_FILES[key]).write_text(json.dumps(payload))
        sections = run_dir / "tmp" / result.COMMENT_SECTIONS
        sections.write_text("from an earlier save")
        (run_dir / "runtime-report.md").mkdir()  # the report cannot replace it
        proc = subprocess.run(
            [sys.executable, str(SCRIPT), "save", "--run-dir", str(run_dir)],
            capture_output=True, text=True,
        )
        assert proc.returncode == 0, proc.stderr
        lines = proc.stdout.splitlines()
        assert any(line.startswith("REPORT: not rendered (") for line in lines)
        assert (run_dir / "runtime-result.json").is_file()
        assert not sections.exists()
        assert f"STALE: {sections}" not in lines

    @pytest.mark.skipif(
        not hasattr(os, "geteuid") or os.geteuid() == 0,
        reason="directory permission bits do not stop root, and not on Windows",
    )
    def test_a_stale_report_that_cannot_be_removed_is_named(self, run_dir):
        """With the drafts' directory read-only the sections can be neither
        written nor removed. Left unsaid, the older file would sit beside
        the new result and be read as its report."""
        for key, payload in (("run", run_draft()), ("stage_t", stage_t("pass"))):
            (run_dir / "tmp" / result.DRAFT_FILES[key]).write_text(json.dumps(payload))
        sections = run_dir / "tmp" / result.COMMENT_SECTIONS
        sections.write_text("from an earlier save")
        (run_dir / "tmp").chmod(0o500)
        try:
            proc = subprocess.run(
                [sys.executable, str(SCRIPT), "save", "--run-dir", str(run_dir)],
                capture_output=True, text=True,
            )
        finally:
            (run_dir / "tmp").chmod(0o700)
        lines = proc.stdout.splitlines()
        assert proc.returncode == 0, proc.stderr
        assert any(line.startswith("REPORT: not rendered (") for line in lines)
        assert f"STALE: {sections}" in lines
        assert not (run_dir / "runtime-report.md").exists()

    def test_a_rejected_save_writes_no_report(self, run_dir):
        (run_dir / "tmp" / "run.json").write_text(json.dumps(run_draft(status="done")))
        proc = subprocess.run(
            [sys.executable, str(SCRIPT), "save", "--run-dir", str(run_dir)],
            capture_output=True, text=True,
        )
        assert proc.returncode == 1
        assert not (run_dir / "runtime-report.md").exists()


class TestStandingIn:
    def test_the_orchestrator_may_record_standing_in_for_a_stage(self, run_dir):
        saved = _saved(run_dir, run=run_draft(stood_in_for=["stage_t"]),
                       stage_t=stage_t("pass"))
        assert saved["stood_in_for"] == ["stage_t"]

    @pytest.mark.parametrize("value", [["confirmer"], ["stage_t", "stage_t"], "stage_t"])
    def test_it_cannot_record_standing_in_for_the_confirmer(self, run_dir, value):
        """The rule that nobody who saw the run confirms its claims is held
        by the script as well as by the skill's prose."""
        (run_dir / "tmp" / "run.json").write_text(
            json.dumps(run_draft(stood_in_for=value))
        )
        (run_dir / "tmp" / "stage-t.json").write_text(json.dumps(stage_t("pass")))
        saved, problems = result.save(run_dir)
        assert saved is None
        assert any("run.json.stood_in_for" in problem for problem in problems)


class TestTheJudgementsAreShown:
    """What the reconciler judged is in the part a PR comment carries: a
    status for every finding and every claim of the PR's, and the cause of
    every confirmed failure."""

    def _sections(self, run_dir, tmp_path, title="Refund rounds wrong"):
        review = review_run(
            tmp_path, "COMMENT",
            findings=[finding("f1", "low", title), finding("f2", "medium")],
            verify=[("V1", "Refunds round to two decimals")],
        )
        saved = _saved(
            run_dir,
            run=run_draft(battle=True, review_run=review),
            stage_t=stage_t("pass", "fail", "fail", "fail"),
            stage_b=stage_b(attack("B1", "reproduced", "high"),
                            attack("B2", "held", source="f2")),
            confirmation=claims(T1_2=True, T1_3=True, T1_4=True, B1=True),
            reconciliation=reconciliation(
                claims=[judged("T1.2"), judged("T1.3", "instructions"),
                        judged("T1.4", "environment"), judged("B1", same_as="f1")],
                findings=[status("f1", "supported", ["B1"]),
                          status("f2", "contradicted", ["B2"])],
                verify=[status("V1", "supported", ["T1.1"])],
            ),
        )
        return saved, report.render_sections(saved)

    def test_every_finding_has_a_status_and_what_showed_it(self, run_dir, tmp_path):
        _, text = self._sections(run_dir, tmp_path)
        rows = _section(text, "## Review findings at runtime")
        assert (
            "| f1 | Refund rounds wrong | low | supported | B1 | "
            "Why f1 has this status. |" in rows
        )
        assert any(row.startswith("| f2 | A finding | medium | contradicted | B2 |")
                   for row in rows)

    def test_every_claim_of_the_prs_has_a_status(self, run_dir, tmp_path):
        _, text = self._sections(run_dir, tmp_path)
        rows = _section(text, "## The PR's claims at runtime")
        assert any(
            row.startswith("| V1 | Refunds round to two decimals | supported | T1.1 |")
            for row in rows
        )

    def test_a_confirmed_claim_shows_its_cause_and_the_finding_it_is(
        self, run_dir, tmp_path
    ):
        _, text = self._sections(run_dir, tmp_path)
        steps = _section(text, "## Testing instructions")
        assert any(
            line.startswith("- Step 2, repeated by the confirmer:")
            and "Cause: this PR's change. Why T1.2 has this cause." in line
            for line in steps
        )
        battle = _section(text, report.ATTACKS_HEADING)
        assert any("The same issue as review finding f1." in line for line in battle)

    def test_a_failure_the_instructions_caused_is_an_instruction_defect(
        self, run_dir, tmp_path
    ):
        _, text = self._sections(run_dir, tmp_path)
        defects = _section(text, "## Instruction defects")
        assert (
            "- T1.3 (a confirmed failed step): Why T1.3 has this cause." in defects
        )

    def test_what_the_pr_did_not_cause_is_listed_apart(self, run_dir, tmp_path):
        saved, text = self._sections(run_dir, tmp_path)
        apart = _section(text, "## Confirmed, and caused by the environment")
        assert apart == [
            "- T1.4: the environment. Why T1.4 has this cause.",
        ]
        rows = [l for l in _section(text, "## Testing instructions")
                if l.startswith("| 4 |")]
        assert rows[0].endswith("| fail (confirmed; cause: the environment) |")
        assert saved["overall_verdict"] == "REQUEST_CHANGES"

    def test_the_new_sections_name_no_local_path(self, run_dir, tmp_path):
        saved, text = self._sections(run_dir, tmp_path)
        assert saved["review_run"] not in text
        assert saved["review_run"] in report.render(saved)

    def test_a_findings_title_cannot_break_the_table(self, run_dir, tmp_path):
        _, text = self._sections(run_dir, tmp_path, title="a | b\n## Evidence")
        (row,) = [l for l in text.splitlines() if l.startswith("| f1 |")]
        assert row.replace("\\|", "").count("|") == 7
        assert "## Evidence" not in text.splitlines()

    def test_a_run_with_nothing_judged_has_none_of_these_sections(self, run_dir):
        saved = _saved(run_dir, run=run_draft(), stage_t=stage_t("pass"))
        headings = [l for l in report.render_sections(saved).splitlines()
                    if l.startswith("## ")]
        assert headings == [
            "## Testing instructions", "## Instruction defects",
            "## Claims that did not recur", "## Claims nobody could repeat",
            "## Left changed", "## Not run",
        ]

    def test_a_reconciliation_nobody_performed_is_said_so(self, run_dir):
        saved = _saved(
            run_dir, run=run_draft(stood_in_for=["reconciler"]),
            stage_t=stage_t("fail"), confirmation=claims(T1_1=True),
        )
        not_run = _section(report.render_sections(saved), "## Not run")
        assert any(line.startswith("- The reconciliation:") for line in not_run)


def _fake_key(prefix, body="a1B2" * 6):
    """A string with a real key's shape and no real key's value.

    Joined at run time on purpose: a key-shaped literal in this file is
    what secret scanners look for, and one of them rightly refused a push
    that held one. Nothing here is, or resembles, a key anyone issued.
    """
    return "".join((prefix, body))


FAKE_KEYS = [
    _fake_key("sk_" + "test_"), _fake_key("whsec" + "_"),
    _fake_key("gh" + "p_"), _fake_key("xox" + "b-", "1234567890-" + "a1B2" * 3),
]


class TestWhatTestersWroteIsNotCleared:
    """The part a PR comment carries copies what participants wrote. The
    script removes what it can recognise for certain and names what it can
    only suspect. Neither makes the draft safe to post unread, and nothing
    here may suggest that it does."""

    def _saved(self, run_dir, *texts, address="http://localhost:8181"):
        draft = stage_t(*["pass"] * len(texts))
        for step, text in zip(draft["scenarios"][0]["steps"], texts):
            step["observed"] = text
        run = run_draft()
        run["environment"]["address"] = address
        return _saved(run_dir, run=run, stage_t=draft)

    def _row(self, text, n=1):
        (row,) = [line for line in text.splitlines() if line.startswith(f"| {n} |")]
        return row

    def test_the_test_stores_own_address_is_replaced_and_its_paths_kept(self, run_dir):
        saved = self._saved(
            run_dir, "Opened http://localhost:8181/wp-admin/admin.php?page=wc-settings "
                     "and localhost:8181 answered.",
        )
        row = self._row(report.render_sections(saved, home="/Users/alex"))
        assert "localhost:8181" not in row
        assert "[test store]/wp-admin/admin.php?page=wc-settings" in row
        assert "http://localhost:8181" in report.render(saved)

    def test_an_address_written_without_a_scheme_is_replaced_too(self, run_dir):
        saved = self._saved(run_dir, "The page at localhost:8181/shop loaded.",
                            address="localhost:8181")
        row = self._row(report.render_sections(saved, home="/Users/alex"))
        assert "[test store]/shop" in row and "localhost:8181" not in row

    @pytest.mark.parametrize(
        "secret", FAKE_KEYS, ids=["stripe", "webhook", "github", "slack"]
    )
    def test_a_key_of_a_known_shape_is_removed_and_named(self, run_dir, secret):
        saved = self._saved(run_dir, f"The request used {secret} and passed.")
        sections = report.render_sections(saved, home="/Users/alex")
        assert secret not in sections
        assert report.REDACTED_SECRET in self._row(sections)
        kinds = [kind for kind, _ in report.to_check(saved, home="/Users/alex")]
        assert "a secret was written into a draft" in kinds

    def test_what_can_only_be_suspected_is_listed_for_a_person_to_judge(self, run_dir):
        saved = self._saved(
            run_dir,
            "Wrote /var/www/html/wp-content/debug.log and C:\\Temp\\x.log.",
            "Called https://internal.example-corp.test/api and https://docs.example.org/x.",
            "Signed in as jane.doe@example-corp.test with password: hunter2.",
        )
        found = report.to_check(saved, home="/Users/alex")
        assert ("a path on this machine", "/var/www/html/wp-content/debug.log") in found
        assert ("a path on this machine", "C:\\Temp\\x.log") in found
        assert ("a web address", "internal.example-corp.test") in found
        assert ("a web address", "docs.example.org") in found
        assert ("an email address", "jane.doe@example-corp.test") in found
        assert any(kind == "what looks like a credential" and "hunter2" not in value
                   for kind, value in found)
        # Suspected, so left in place: a container path or a public link may
        # be exactly what the step is about.
        sections = report.render_sections(saved, home="/Users/alex")
        assert "/var/www/html/wp-content/debug.log" in sections
        assert "docs.example.org" in sections

    def test_a_product_path_is_not_a_path_on_this_machine(self, run_dir):
        saved = self._saved(run_dir, "Opened /wp-admin/admin.php and /checkout/.")
        assert report.to_check(saved, home="/Users/alex") == []

    def test_save_prints_what_to_check_and_never_a_secret(self, run_dir):
        draft = stage_t("pass")
        draft["scenarios"][0]["steps"][0]["observed"] = (
            f"Used {FAKE_KEYS[0]} at https://internal.example-corp.test/."
        )
        for key, payload in (("run", run_draft()), ("stage_t", draft)):
            (run_dir / "tmp" / result.DRAFT_FILES[key]).write_text(json.dumps(payload))
        proc = subprocess.run(
            [sys.executable, str(SCRIPT), "save", "--run-dir", str(run_dir)],
            capture_output=True, text=True,
        )
        lines = [l for l in proc.stdout.splitlines() if l.startswith("ATTENTION: ")]
        assert "ATTENTION: a web address: internal.example-corp.test" in lines
        assert any("a secret was written into a draft" in line for line in lines)
        assert FAKE_KEYS[0] not in proc.stdout and "a1B2a1B2" not in proc.stdout

    def test_a_clean_part_prints_no_attention_line(self, run_dir):
        for key, payload in (("run", run_draft()), ("stage_t", stage_t("pass"))):
            (run_dir / "tmp" / result.DRAFT_FILES[key]).write_text(json.dumps(payload))
        proc = subprocess.run(
            [sys.executable, str(SCRIPT), "save", "--run-dir", str(run_dir)],
            capture_output=True, text=True,
        )
        assert "ATTENTION" not in proc.stdout
