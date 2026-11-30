"""`runtime-report.md` is rendered from the saved result, never written by hand.

The orchestrator used to author it from `runtime-result.json`. A dropped
step, a misquoted verdict line or a table broken by a PR author's text
would have gone unnoticed, and the report is what a person reads. These
tests hold that the report says everything the result holds, and that no
text from a draft can change its structure.
"""

import json
import subprocess
import sys
from pathlib import Path

import pytest

from pr_test import report, result
from helpers.pr_test_drafts import attack, claims, run_draft, stage_b, stage_t

SCRIPT = Path(result.__file__).resolve()


@pytest.fixture
def run_dir(tmp_path):
    directory = tmp_path / "run"
    (directory / "tmp").mkdir(parents=True)
    return directory


def _saved(run_dir, **drafts):
    for key, payload in drafts.items():
        (run_dir / "tmp" / result.DRAFT_FILES[key]).write_text(json.dumps(payload))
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
        assert "- Step 2, repeated by the confirmer: Saw it again." in section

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
        battle = _section(report.render(saved), "## Battle testing")
        assert "| B1 | Refund amount | diff | reproduced (confirmed) | high |" in battle
        assert "| B2 | Refund amount | diff | held |  |" in battle
        assert "1. Open the order." in battle and "2. Refund 0.001." in battle

    def test_a_pre_existing_defect_is_reported_as_not_this_prs(self, run_dir):
        saved = _saved(
            run_dir, run=run_draft(battle=True), stage_t=stage_t("pass"),
            stage_b=stage_b(attack("B1", "pre_existing")),
        )
        battle = _section(report.render(saved), "## Battle testing")
        assert "### Defects this PR did not cause" in battle
        assert "1. Open the order." in battle

    def test_a_run_not_asked_for_a_battle_stage_has_no_battle_section(self, run_dir):
        saved = _saved(run_dir, run=run_draft(), stage_t=stage_t("pass"))
        assert "## Battle testing" not in report.render(saved).splitlines()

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
        assert "- Battle stage: no diff of the tested commit" in not_run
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
