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
    DEFECT, claims, experiment, finding, judged, reconciliation, review_run,
    run_draft, skipped_experiment,
    section as _section, stage_experiments, stage_testing, status, cli,
    write_default_reconciliation, write_drafts,
)

SCRIPT = Path(result.__file__).resolve()


def _saved(run_dir, **drafts):
    write_drafts(run_dir, **drafts)
    if "reconciliation" not in drafts:
        write_default_reconciliation(run_dir)
    saved, problems = result.save(run_dir)
    assert problems == [], problems
    return saved


class TestWhatTheReportSays:
    def test_it_opens_with_the_pr_and_the_verdict_line_verbatim(self, run_dir):
        saved = _saved(run_dir, run=run_draft(), stage_testing=stage_testing("pass"))
        lines = report.render(saved).splitlines()
        assert lines[0] == "# Runtime verification of PR #7"
        assert lines[2] == saved["verdict_line"]

    def test_every_step_has_a_row_and_a_failed_step_says_how_it_was_settled(
        self, run_dir
    ):
        saved = _saved(
            run_dir, run=run_draft(),
            stage_testing=stage_testing("pass", "fail", "fail", "fail", "skipped"),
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

    def test_claims_that_did_not_recur_and_claims_nobody_repeated_are_apart(
        self, run_dir
    ):
        saved = _saved(
            run_dir, run=run_draft(), stage_testing=stage_testing("fail", "fail"),
            confirmation=claims(T1_1=False, T1_2=None),
        )
        text = report.render(saved)
        (recurred,) = _section(text, "## Claims that did not recur")
        (unrepeated,) = _section(text, "## Claims nobody could repeat")
        assert recurred.startswith("- T1.1:") and "It passed this time." in recurred
        assert unrepeated.startswith("- T1.2:")
        assert "No browser was available." in unrepeated

    def test_a_defect_the_pr_did_not_cause_is_reported_apart_with_its_steps(
        self, run_dir
    ):
        saved = _saved(
            run_dir, run=run_draft(battle=True), stage_testing=stage_testing("pass"),
            stage_experiments=stage_experiments(experiment("E1", "reproduced", "high"),
                            experiment("E2", "reproduced", "low")),
            confirmation=claims(E1=True, E2=True),
            reconciliation=reconciliation(
                claims=[judged("E1", "pre_existing", basis="run"), judged("E2")]),
        )
        text = report.render_sections(saved)
        battle = _section(text, report.EXPERIMENTS_HEADING)
        assert f"#### E2: {DEFECT} (low)" in battle
        assert f"#### E1: {DEFECT} (high)" not in battle
        assert any("cause: a defect this PR did not cause" in row
                   for row in battle if row.startswith("| E1 |"))
        older = _section(text, report.FOLLOW_UP_HEADING)
        assert f"### E1: {DEFECT} (high)" in older
        assert report.follow_ups(saved) == [("E1", DEFECT, "run")]
        assert "1. Open the order." in older
        assert not older[0].startswith("#"), "the section opens by saying what it is"
        # How it is known: a tester saw it with the change out.
        assert any(report.BASIS_LABELS["run"] in line for line in older)
        assert not any(report.BASIS_LABELS["read"] in line for line in older)

    def test_a_step_that_failed_on_an_older_defect_is_listed_to_follow_up(
        self, run_dir
    ):
        saved = _saved(
            run_dir, run=run_draft(), stage_testing=stage_testing("pass", "fail"),
            confirmation=claims(T1_2=True),
            reconciliation=reconciliation(claims=[judged("T1.2", "pre_existing")]),
        )
        older = _section(report.render_sections(saved), report.FOLLOW_UP_HEADING)
        assert "### T1.2: Refund an order, step 2" in older
        assert "Do thing 2." in " ".join(older)
        assert report.follow_ups(saved) == [("T1.2", "Refund an order, step 2", "read")]
        assert any(report.BASIS_LABELS["read"] in line for line in older)

    def test_the_findings_pass_is_shown_without_a_battle_test(self, run_dir, tmp_path):
        """Stage Experiments runs for the findings pass alone. Its experiments, and the
        findings it could not attempt, are in the report either way."""
        review = review_run(tmp_path, "COMMENT", findings=[
            finding("f1", "high"), finding("f2", "medium"),
        ])
        draft = stage_experiments(experiment("E1", "held", source="f1"))
        draft["findings_not_attempted"] = [{"id": "f2", "reason": "A naming issue."}]
        saved = _saved(run_dir, run=run_draft(review_run=review),
                       stage_testing=stage_testing("pass"), stage_experiments=draft)
        text = report.render_sections(saved)
        experiments = _section(text, report.EXPERIMENTS_HEADING)
        assert "| E1 | Refund amount | f1 | the UI | held |  |" in experiments
        assert "- f2: A naming issue." in experiments
        assert "- Finding f2 was not attempted: A naming issue." in _section(
            text, "## Not run"
        )

    def test_each_experiment_has_a_row_and_a_confirmed_defect_can_be_repeated_from_it(
        self, run_dir
    ):
        """The row says how the experiment was driven; a confirmed defect also
        carries what was changed for it, its repro steps and its evidence."""
        defect = experiment("E1", "reproduced", "low", route="probe",
                        changes=["Store decimals set to 3.", "A throwaway plugin."])
        defect["evidence"] = ["evidence/a1.png"]
        unrunnable = experiment("E3", "not_runnable", route="cli")
        unrunnable["observed"] = "The store has no WP-CLI."
        saved = _saved(
            run_dir, run=run_draft(battle=True), stage_testing=stage_testing("pass"),
            stage_experiments=stage_experiments(
                defect, experiment("E2", "held", route="api"), unrunnable),
            confirmation=claims(E1=True),
        )
        text = report.render(saved)
        experiments = _section(text, report.EXPERIMENTS_HEADING)
        assert "| E1 | Refund amount | diff | a code-level probe | reproduced (confirmed) | low |" in experiments
        assert "| E2 | Refund amount | diff | the API | held |  |" in experiments
        assert "Changed for this experiment: Store decimals set to 3. A throwaway plugin." in experiments
        assert "1. Open the order." in experiments and "2. Refund 0.001." in experiments
        assert "- E3 (not runnable): The store has no WP-CLI." in _section(
            text, "## Not run"
        )
        evidence = _section(text, report.EVIDENCE_HEADING)
        assert "- E1: evidence/a1.png" in evidence
        assert "- E1 (confirmer): evidence/confirm.png" in evidence

    def test_each_skipped_experiment_is_shown_with_its_reason(self, run_dir):
        draft = stage_experiments(experiment("E1", "held"))
        draft["skipped"] = [
            skipped_experiment(),
            skipped_experiment(
                "Multisite.", "out_of_scope", None, "The PR changes no network code."
            ),
            skipped_experiment("Refund twice.", "shown_by", "E1", "Same code and input."),
        ]
        saved = _saved(run_dir, run=run_draft(battle=True),
                       stage_testing=stage_testing("pass"), stage_experiments=draft)
        experiments = _section(report.render_sections(saved), report.EXPERIMENTS_HEADING)
        assert ("- Concurrent refunds. Cannot be run: The store has no second "
                "session to race against.") in experiments
        assert "- Multisite. Outside this PR: The PR changes no network code." in experiments
        assert "- Refund twice. Shown by E1: Same code and input." in experiments

    def test_what_did_not_run_is_listed_with_its_reason(self, run_dir):
        blocked = stage_testing("pass", "blocked")
        blocked["scenarios"][0]["steps"][1]["observed"] = "No browser was available."
        saved = _saved(
            run_dir,
            run=run_draft(battle=True, battle_skipped="no diff of the tested commit",
                          stood_in_for=["stage_testing"]),
            stage_testing=blocked,
        )
        not_run = _section(report.render(saved), "## Not run")
        assert "- T1 step 2 (blocked): No browser was available." in not_run
        assert "- Battle test: no diff of the tested commit" in not_run
        assert any("Stage Testing" in line and "orchestrator" in line for line in not_run)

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
        assert report.render_sections(saved).splitlines()[0] == "## Not run"

    def test_an_instruction_defect_a_tester_recorded_is_listed(self, run_dir):
        """It is how the PR's author hears that the instructions are wrong."""
        draft = stage_testing("pass", "pass")
        draft["instruction_defects"] = [
            {"id": "D1", "scenario": "T1", "step": 2, "problem": "Names no menu."},
            {"id": "D2", "scenario": None, "step": None, "problem": "No setup."},
        ]
        saved = _saved(run_dir, run=run_draft(), stage_testing=draft)
        assert _section(report.render_sections(saved), "## Instruction defects") == [
            "- D1 (T1, step 2): Names no menu.",
            "- D2 (the instructions as a whole): No setup.",
        ]

    def test_what_was_left_changed_is_listed(self, run_dir):
        draft = stage_testing("pass")
        draft["left_changed"] = ["Order 41 could not be deleted."]
        saved = _saved(run_dir, run=run_draft(), stage_testing=draft)
        assert _section(report.render(saved), "## Left changed") == [
            "- Order 41 could not be deleted."
        ]


class TestTextFromDraftsCannotChangeTheReportsStructure:
    """Steps quote the PR's author, and observations are a subagent's
    words. Neither may add a row, a section or a heading."""

    HOSTILE = "a | b\n## Evidence\n| x | y |"

    def test_a_cell_keeps_its_row_and_starts_no_heading(self, run_dir):
        draft = stage_testing("pass")
        draft["scenarios"][0]["steps"][0]["action"] = self.HOSTILE
        draft["scenarios"][0]["title"] = self.HOSTILE
        text = report.render(_saved(run_dir, run=run_draft(), stage_testing=draft))
        headings = [line for line in text.splitlines() if line.startswith("## ")]
        assert headings.count("## Evidence") == 1
        (row,) = [line for line in text.splitlines() if line.startswith("| 1 |")]
        assert row.replace("\\|", "").count("|") == 6

    def test_a_list_item_stays_on_its_line(self, run_dir):
        draft = stage_testing("pass")
        draft["left_changed"] = [self.HOSTILE]
        text = report.render(_saved(run_dir, run=run_draft(), stage_testing=draft))
        assert [l for l in text.splitlines() if l.startswith("## ")].count(
            "## Evidence"
        ) == 1


class TestThePartAPrCommentCarries:
    """The merged PR comment copies `render_sections()` whole. The report is
    local and a comment is public, so that part names nothing that belongs
    to this machine: no address, no evidence file."""

    def _saved(self, run_dir):
        return _saved(
            run_dir, run=run_draft(), stage_testing=stage_testing("pass", "fail"),
            confirmation=claims(T1_2=True),
        )

    def test_it_is_the_report_between_the_environment_and_the_evidence(
        self, run_dir
    ):
        saved = self._saved(run_dir)
        text = report.render(saved)
        sections = report.render_sections(saved)
        assert "evidence/" not in sections and "localhost" not in sections
        before, after = text.split(sections)
        assert "- Address: http://localhost:8082" in before
        assert after.lstrip("\n").startswith(f"{report.EVIDENCE_HEADING}\n")
        assert "- T1 step 1: evidence/t1-1.png" in after
        assert "- T1.2 (confirmer): evidence/confirm.png" in after

    def test_a_path_under_the_home_directory_is_replaced(self, run_dir):
        """Observations are free text. A tester who writes "Failed reading
        /Users/alex/private-clone/config.json" would put a person's name and
        a private clone's name into a public comment."""
        draft = stage_testing("pass")
        step = draft["scenarios"][0]["steps"][0]
        step["observed"] = "Failed reading /Users/alex/private-clone/config.json."
        draft["left_changed"] = ["`/Users/alex/tmp/x.log` (kept), see /wp-admin/x.php"]
        saved = _saved(run_dir, run=run_draft(), stage_testing=draft)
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
        draft = stage_testing("pass")
        draft["scenarios"][0]["steps"][0]["observed"] = observed
        saved = _saved(run_dir, run=run_draft(), stage_testing=draft)
        text = report.render_sections(saved, home="/Users/alex")
        (row,) = [line for line in text.splitlines() if line.startswith("| 1 |")]
        assert f"| {expected} |" in row

class TestSaveWritesTheReport:
    def test_save_renders_the_report_beside_the_result(self, run_dir):
        """The one test that runs the file itself, from a directory that is
        no checkout: the skill runs it from the clone under test, never from
        this repository."""
        write_drafts(run_dir, run=run_draft(), stage_testing=stage_testing("pass"))
        proc = subprocess.run(
            [sys.executable, str(SCRIPT), "save", "--run-dir", str(run_dir)],
            capture_output=True, text=True, cwd=run_dir.parent,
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
        write_drafts(run_dir, run=run_draft(), stage_testing=stage_testing("pass"))
        sections = run_dir / "tmp" / result.COMMENT_SECTIONS
        sections.write_text("from an earlier save")
        (run_dir / "runtime-report.md").mkdir()  # the report cannot replace it
        proc = cli("save", run_dir)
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
        write_drafts(run_dir, run=run_draft(), stage_testing=stage_testing("pass"))
        sections = run_dir / "tmp" / result.COMMENT_SECTIONS
        sections.write_text("from an earlier save")
        (run_dir / "tmp").chmod(0o500)
        try:
            proc = cli("save", run_dir)
        finally:
            (run_dir / "tmp").chmod(0o700)
        lines = proc.stdout.splitlines()
        assert proc.returncode == 0, proc.stderr
        assert any(line.startswith("REPORT: not rendered (") for line in lines)
        assert f"STALE: {sections}" in lines
        assert not (run_dir / "runtime-report.md").exists()


class TestTheJudgementsAreShown:
    """What the reconciler judged is in the part a PR comment carries: a
    status for every finding and every claim the review rests on, and the cause of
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
            stage_testing=stage_testing("pass", "fail", "fail", "fail"),
            stage_experiments=stage_experiments(experiment("E1", "reproduced", "high"),
                            experiment("E2", "held", source="f2")),
            confirmation=claims(T1_2=True, T1_3=True, T1_4=True, E1=True),
            reconciliation=reconciliation(
                claims=[judged("T1.2"), judged("T1.3", "instructions"),
                        judged("T1.4", "environment"), judged("E1", same_as="f1")],
                findings=[status("f1", "supported", ["E1"]),
                          status("f2", "contradicted", ["E2"])],
                verify=[status("V1", "supported", ["T1.1"])],
            ),
        )
        return saved, report.render_sections(saved)

    def test_every_finding_has_a_status_and_what_showed_it(self, run_dir, tmp_path):
        _, text = self._sections(run_dir, tmp_path)
        rows = _section(text, "## Review findings at runtime")
        assert (
            "| f1 | Refund rounds wrong | low | supported | E1 | "
            "Why f1 has this status. |" in rows
        )
        assert any(row.startswith("| f2 | A finding | medium | contradicted | E2 |")
                   for row in rows)

    def test_every_claim_the_review_rests_on_has_a_status_and_where_it_came_from(self, run_dir, tmp_path):
        _, text = self._sections(run_dir, tmp_path)
        rows = _section(text, "## The claims the review rests on, at runtime")
        assert any(
            row.startswith(
                "| V1 | Refunds round to two decimals | PR description | supported | T1.1 |"
            )
            for row in rows
        )

    def test_a_confirmed_claim_shows_its_cause_and_the_finding_it_is(
        self, run_dir, tmp_path
    ):
        _, text = self._sections(run_dir, tmp_path)
        steps = _section(text, "## Testing instructions")
        assert any(
            line.startswith("- Step 2, repeated by the confirmer: Saw it again.")
            and "Cause: this PR's change. Why T1.2 has this cause." in line
            for line in steps
        )
        battle = _section(text, report.EXPERIMENTS_HEADING)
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
        saved = _saved(run_dir, run=run_draft(), stage_testing=stage_testing("pass"))
        headings = [l for l in report.render_sections(saved).splitlines()
                    if l.startswith("## ")]
        assert headings == [
            "## Testing instructions", "## Instruction defects",
            "## Claims that did not recur", "## Claims nobody could repeat",
            "## Left changed", "## Not run",
        ]
        assert report.follow_ups(saved) == []

    def test_a_reconciliation_nobody_performed_is_said_so(self, run_dir):
        saved = _saved(
            run_dir, run=run_draft(stood_in_for=["reconciler"]),
            stage_testing=stage_testing("fail"), confirmation=claims(T1_1=True),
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
    """The part a PR comment carries copies what subagents wrote. The
    script removes what it can recognise for certain and names what it can
    only suspect. Neither makes the draft safe to post unread, and nothing
    here may suggest that it does."""

    def _saved(self, run_dir, *texts, address="http://localhost:8181"):
        draft = stage_testing(*["pass"] * len(texts))
        for step, text in zip(draft["scenarios"][0]["steps"], texts):
            step["observed"] = text
        run = run_draft()
        run["environment"]["address"] = address
        return _saved(run_dir, run=run, stage_testing=draft)

    def _row(self, text, n=1):
        (row,) = [line for line in text.splitlines() if line.startswith(f"| {n} |")]
        return row

    @pytest.mark.parametrize(("address", "observed", "kept"), [
        ("http://localhost:8181",
         "Opened http://localhost:8181/wp-admin/admin.php?page=wc-settings "
         "after a request to localhost:8181.",
         "[test store]/wp-admin/admin.php?page=wc-settings"),
        ("http://localhost:8181 (admin at /wp-admin)",
         "The page at http://localhost:8181/shop loaded.", "[test store]/shop"),
        ("localhost:8181", "The page at localhost:8181/shop loaded.",
         "[test store]/shop"),
    ], ids=["a URL", "a URL with words after it", "no scheme"])
    def test_the_test_stores_own_address_is_replaced_and_its_paths_kept(
        self, run_dir, address, observed, kept
    ):
        """The address is whatever the orchestrator wrote. One that did not
        parse as a URL once cost the run its report and its comment."""
        saved = self._saved(run_dir, observed, address=address)
        row = self._row(report.render_sections(saved, home="/Users/alex"))
        assert kept in row and "localhost:8181" not in row
        assert "localhost:8181" in report.render(saved)

    @pytest.mark.parametrize(("address", "other"), [
        ("http://localhost:8181", "http://localhost:81810/shop"),
        ("http://localhost", "http://localhost:8082/shop"),
        ("http://store.test", "http://store.test.example.com/shop"),
        ("localhost:8181", "http://shop.localhost:8181/cart"),
    ], ids=["a longer port", "a port where the store has none", "a longer host",
            "a host that ends with the store's"])
    def test_another_address_that_starts_or_ends_like_the_stores_is_left_whole(
        self, run_dir, address, other
    ):
        """Cut at the store's address it read `[test store]0/shop`: an
        address nobody opened, with the one that was opened gone from what a
        person is asked to judge."""
        saved = self._saved(run_dir, f"Opened {other} by mistake.", address=address)
        assert other in self._row(report.render_sections(saved, home="/Users/alex"))
        hosts = [value for kind, value in report.to_check(saved, home="/Users/alex")
                 if kind == "a web address"]
        assert hosts == [other.split("/")[2]]

    def test_the_verdict_line_save_prints_gets_the_same_replacements(self, run_dir):
        """The comment opens with that line, and a reason a run gives is a
        subagent's sentence like any other."""
        write_drafts(run_dir, stage_testing=stage_testing("pass"), run=run_draft(
            battle=True,
            battle_skipped="The diff failed: ~/Work/clone/err.log, "
                           "http://localhost:8082/x.",
        ))
        proc = cli("save", run_dir)
        (line,) = [text for text in proc.stdout.splitlines()
                   if text.startswith("VERDICT_LINE: ")]
        assert f"{report.LOCAL_PATH}, {report.TEST_STORE}/x" in line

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
        draft = stage_testing("pass")
        draft["scenarios"][0]["steps"][0]["observed"] = (
            f"Used {FAKE_KEYS[0]} at https://internal.example-corp.test/."
        )
        write_drafts(run_dir, run=run_draft(), stage_testing=draft)
        proc = cli("save", run_dir)
        lines = [l for l in proc.stdout.splitlines() if l.startswith("ATTENTION: ")]
        assert "ATTENTION: a web address: internal.example-corp.test" in lines
        assert any("a secret was written into a draft" in line for line in lines)
        assert FAKE_KEYS[0] not in proc.stdout and "a1B2a1B2" not in proc.stdout
