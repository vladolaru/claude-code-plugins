"""A review with nothing reviewable ends after planning.

When every changed file is filtered as noise, step 5 records the run's
abstention as the findings ledger (verdict not_applicable), routing skips
steps 6, 8, 9 and 10, and step 11 publishes NOT_APPLICABLE as a success.
"""

import json
import sys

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
