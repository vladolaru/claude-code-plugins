"""A review with nothing reviewable ends after planning.

When every changed file is filtered as noise, step 5 records the run's
abstention as the findings ledger (verdict not_applicable), routing skips
steps 6, 8, 9 and 10, and step 11 publishes NOT_APPLICABLE as a success.
"""

import json
import sys

import pytest

from helpers.critic_seeds import _write_findings
from helpers.pipeline_process import add_commit, init_repo
from helpers.review_fixtures import artifact_file as _artifact
from review import critic_adjustments, findings_save, run_paths
from review import orchestration as orchestration_mod

REASON = (
    "No changed file is reviewable: 1 changed file, filtered as noise "
    "(package-lock.json)."
)


def _run_step(mod, monkeypatch, step, out):
    monkeypatch.setattr(sys, "argv", [
        "pipeline.py", "--step", str(step), "--mode", "full",
        "--output-dir", str(out),
    ])
    mod.main()


class TestStepFiveSettlesReviewability:
    def test_a_lockfile_only_change_records_the_abstention(
        self, pipeline_mod, tmp_path, monkeypatch
    ):
        repo = tmp_path / "repo"
        init_repo(repo)
        add_commit(repo, "package-lock.json")
        out = tmp_path / "out"
        monkeypatch.chdir(repo)
        _run_step(pipeline_mod, monkeypatch, 1, out)
        ctx = {
            "git": {
                "git_range": "HEAD~1..HEAD",
                "changed_files": ["package-lock.json"],
                "changed_files_csv": "package-lock.json",
                "commit_count": 1,
            },
            "pr_size": {"files": 1, "lines": 1, "category": "tiny"},
        }
        (out / "review-context.json").write_text(json.dumps(ctx))

        _run_step(pipeline_mod, monkeypatch, 5, out)

        state = json.loads(_artifact(out, "pipeline_state").read_text())
        assert state["nothing_reviewable"] == {"skip_reason": REASON}
        ledger = json.loads(_artifact(out, "review_findings_json").read_text())
        assert ledger["verdict"] == "not_applicable"
        skipped = {entry["step"]: entry["condition"] for entry in state["skipped_steps"]}
        assert skipped.get(6) == "has_reviewable_files"

    def test_a_reviewable_rerun_retires_the_stale_abstention(self, tmp_path):
        out = str(tmp_path)
        findings_save.save_not_applicable(out, "1", REASON)
        state = {"nothing_reviewable": {"skip_reason": REASON}}

        orchestration_mod._settle_reviewability(
            {}, state, {}, out,
            {"scope_summary": {"reviewable_files": 2, "total_files": 2}},
        )

        assert "nothing_reviewable" not in state
        assert not run_paths.artifact_path(out, "review_findings_json").exists()

    def test_a_reconciled_ledger_is_never_retired(self, tmp_path):
        """Only the pipeline's own abstention is retired on a rerun; a
        reconciliator's ledger is not step 5's to delete."""
        out = str(tmp_path)
        _write_findings(tmp_path, [], verdict="approve")

        orchestration_mod._settle_reviewability(
            {}, {}, {}, out,
            {"scope_summary": {"reviewable_files": 2, "total_files": 2}},
        )

        assert run_paths.artifact_path(out, "review_findings_json").exists()

    def test_no_plan_is_not_an_early_exit(self, tmp_path):
        state = {}
        orchestration_mod._settle_reviewability({}, state, {}, str(tmp_path), None)
        assert "nothing_reviewable" not in state


@pytest.fixture
def isolated_cwd(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path.parent.resolve()))


class TestStepElevenPublishesTheAbstention:
    def test_not_applicable_is_a_successful_run(self, tmp_path, isolated_cwd):
        out = str(tmp_path)
        findings_save.save_not_applicable(out, "852", REASON)
        state = {"nothing_reviewable": {"skip_reason": REASON}}
        report = run_paths.artifact_path(out, "review_report")

        orchestration_mod._orchestrate_step_11("pr", {}, state, {}, out)
        report.write_text("# Nothing reviewed\n")
        orchestration_mod._orchestrate_step_11("pr", {}, state, {}, out)

        result = json.loads(run_paths.artifact_path(out, "pipeline_result").read_text())
        assert result["verdict"] == "NOT_APPLICABLE"
        assert result["verdict_source"] == "findings ledger"
        assert result["status"] == "success"
        assert result["degradation_notes"] == []

    def test_the_record_says_nothing_was_reviewed(self, tmp_path):
        out = str(tmp_path)
        findings_save.save_not_applicable(out, "852", REASON)
        read = critic_adjustments.read_findings_file(
            run_paths.artifact_path(out, "review_findings_json")
        )

        line = orchestration_mod._render_record_verdict_line(read.findings, {})

        assert "NOT_APPLICABLE" in line and REASON in line
        assert "ESCALATE" not in line


class TestBriefings:
    def test_step_5_says_there_is_nothing_to_triage(self, pipeline_mod, tmp_path):
        state = {
            "nothing_reviewable": {"skip_reason": REASON},
            "dispatch_plan_summary": {"dispatched": 0, "skipped": 31},
            "dispatch_plan_agents": [],
        }
        guidance = pipeline_mod._step_5_dispatch_plan("pr", state, {}, {}, str(tmp_path))
        text = "\n".join(guidance["situation"] + guidance["actions"])
        assert "**Nothing to review.**" in text
        assert REASON in text

    def test_step_11_asks_for_a_nothing_reviewed_report(self, pipeline_mod, tmp_path):
        state = {
            "verdict": "NOT_APPLICABLE",
            "nothing_reviewable": {"skip_reason": REASON},
            "publication_pending": True,
            "ledger_status": "ok",
            "critic_verdict": "unavailable",
        }
        guidance = pipeline_mod._step_11_present_results(
            "pr", state, {}, {"interactive": True}, str(tmp_path)
        )
        text = "\n".join(guidance["actions"])
        assert "NOT_APPLICABLE" in text and REASON in text
        assert "APPROVE, REQUEST_CHANGES, or COMMENT" not in text
        assert "Critic verdict unavailable" not in text


class TestStepElevenGuidanceReadsCleanForAnAbstention:
    """Both passes of an interactive NOT_APPLICABLE run, as the orchestrator sees them."""

    @pytest.mark.parametrize("pass_number", [1, 2])
    def test_no_warning_or_findings_language(
        self, pipeline_mod, tmp_path, isolated_cwd, pass_number
    ):
        out = str(tmp_path)
        findings_save.save_not_applicable(out, "852", REASON)
        state = {"nothing_reviewable": {"skip_reason": REASON}}
        report = run_paths.artifact_path(out, "review_report")

        orchestration_mod._orchestrate_step_11("pr", {}, state, {}, out)
        if pass_number == 2:
            report.write_text("# Nothing reviewed\n")
            orchestration_mod._orchestrate_step_11("pr", {}, state, {}, out)
        guidance = pipeline_mod._step_11_present_results(
            "pr", state, {}, {"interactive": True}, out
        )

        text = "\n".join(guidance["actions"] + (guidance["handoff"] or []))
        assert "NOT_APPLICABLE" in text
        assert "reconciliator" not in text
        assert "⚠️" not in text
        assert "key findings" not in text
        assert "(No changed file" not in text
