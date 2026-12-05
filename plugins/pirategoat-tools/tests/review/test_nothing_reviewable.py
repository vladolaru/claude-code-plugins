"""A review with nothing reviewable ends after planning.

When every changed file is filtered as noise, step 5 records the run's
abstention as the findings ledger (verdict not_applicable), routing skips
steps 6, 8, 9 and 10, and step 11 publishes NOT_APPLICABLE as a success.
"""

import contextlib
import json
import re
import sys

import pytest

from helpers.critic_seeds import _write_findings
from helpers.pipeline_process import add_commit, init_repo
from helpers.review_fixtures import artifact_file as _artifact
from review import critic_adjustments, findings_save, review_markdown, run_paths
from review import orchestration as orchestration_mod

REASON = (
    "No changed file is reviewable: 1 changed file, filtered as noise "
    "(package-lock.json)."
)
UNTRUSTED = "repo review config: UNTRUSTED reviewer 'perf' — not on the base branch"


def _run_step(mod, monkeypatch, step, out):
    monkeypatch.setattr(sys, "argv", [
        "pipeline.py", "--step", str(step), "--mode", "full",
        "--output-dir", str(out),
    ])
    mod.main()


def _lockfile_only_run(mod, monkeypatch, tmp_path):
    """A full-mode run through step 5 whose only change is a lock file."""
    repo = tmp_path / "repo"
    init_repo(repo)
    add_commit(repo, "package-lock.json")
    out = tmp_path / "out"
    monkeypatch.chdir(repo)
    _run_step(mod, monkeypatch, 1, out)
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
    _run_step(mod, monkeypatch, 5, out)
    return out


def _next_step(stdout):
    """The step number on the printed `Next:` line."""
    match = re.search(r"Next: Step (\d+)", stdout)
    assert match, stdout
    return int(match.group(1))


MALFORMED_PLAN = '{"agents": "not a list"}'


def _plan(reviewable, *, dispatched=False):
    """A dispatch plan: every registry row skipped unless `dispatched`."""
    return {
        "agents": [
            {"name": "security-reviewer", "status": "SKIPPED"},
            {"name": "repo-reviewer", "status": "DISPATCH" if dispatched else "SKIPPED"},
        ],
        "scope_summary": {"reviewable_files": reviewable, "total_files": 1},
    }


class TestStepFiveSettlesReviewability:
    def test_a_lockfile_only_change_records_the_abstention(
        self, pipeline_mod, tmp_path, monkeypatch
    ):
        out = _lockfile_only_run(pipeline_mod, monkeypatch, tmp_path)

        state = json.loads(_artifact(out, "pipeline_state").read_text())
        assert state["nothing_reviewable"] == {"skip_reason": REASON}
        ledger = json.loads(_artifact(out, "review_findings_json").read_text())
        assert ledger["verdict"] == "not_applicable"
        skipped = {entry["step"]: entry["condition"] for entry in state["skipped_steps"]}
        assert skipped.get(6) == "has_reviewable_files"

    @pytest.mark.parametrize("planner_ok, plan", [
        pytest.param(True, None, id="planner-left-no-plan"),
        pytest.param(False, _plan(0), id="planner-failed-over-an-earlier-empty-plan"),
        pytest.param(True, _plan(0, dispatched=True), id="a-reviewer-finds-its-own-scope"),
        pytest.param(True, _plan(2), id="reviewable-files"),
        pytest.param(True, MALFORMED_PLAN, id="a-plan-that-does-not-load"),
    ])
    def test_only_this_attempts_plan_with_no_one_to_dispatch_abstains(
        self, tmp_path, monkeypatch, planner_ok, plan
    ):
        """Anything else is an ordinary review, and no attempt keeps an
        earlier one's abstention, even one that fails: an earlier attempt's
        plan must not end this run, and a reviewer the plan dispatches (a
        repo reviewer with no `applies_to` finds its own scope) must not be
        dropped."""
        out = str(tmp_path)
        findings_save.save_not_applicable(out, "1", REASON)
        if plan is not None:
            plan_path = run_paths.artifact_path(out, "dispatch_plan")
            plan_path.parent.mkdir(exist_ok=True)
            plan_path.write_text(
                plan if plan == MALFORMED_PLAN else json.dumps(plan)
            )
        monkeypatch.setattr(
            orchestration_mod, "_run_subprocess", lambda *a, **k: ("", planner_ok)
        )
        state = {
            "nothing_reviewable": {"skip_reason": REASON},
            "resolved_params": {"git_range": "HEAD~1..HEAD"},
        }

        with (
            pytest.raises(ValueError) if plan == MALFORMED_PLAN
            else contextlib.nullcontext()
        ):
            orchestration_mod._orchestrate_step_5("full", {}, state, {}, out)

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
        assert result["critic_verdict"] == "unavailable"

    def test_the_record_says_nothing_was_reviewed(self, tmp_path):
        out = str(tmp_path)
        findings_save.save_not_applicable(out, "852", REASON)
        read = critic_adjustments.read_findings_file(
            run_paths.artifact_path(out, "review_findings_json")
        )
        state = {"change_purpose_items": {"verify": [
            {"id": "V1", "text": "The bump is upstream 2.3.7", "source": "PR description"},
        ]}}

        orchestration_mod.assemble_review_record(out, state, read)

        record = run_paths.artifact_path(out, "review_record").read_text()
        assert record.count(REASON) == 1
        assert "NOT_APPLICABLE at the published layer" in record
        assert "| V1 | The bump is upstream 2.3.7 | PR description |" in record
        assert "unverified" not in record and "ESCALATE" not in record

    def test_the_findings_markdown_gives_the_reason(self, tmp_path):
        out = str(tmp_path)
        findings_save.save_not_applicable(out, "852", REASON)
        data = json.loads(
            run_paths.artifact_path(out, "review_findings_json").read_text()
        )

        assert f"**Reason:** {REASON}" in review_markdown.render_markdown(data)


class TestBriefings:
    def test_step_5_says_there_is_nothing_to_triage(self, pipeline_mod, tmp_path):
        """The planner's warnings (an excluded untrusted repo reviewer must be
        loud even with nothing to dispatch) and the dependency-refresh
        warnings render for an abstention too, ahead of its verdict."""
        state = {
            "nothing_reviewable": {"skip_reason": REASON},
            "dispatch_plan_summary": {"dispatched": 0, "skipped": 31},
            "dispatch_plan_agents": [],
            "dispatch_plan_warnings": [UNTRUSTED],
            "dependency_refresh_report": {
                "tracked_files_dirty": True, "dirty_files": ["vendor/autoload.php"],
            },
        }
        guidance = pipeline_mod._step_5_dispatch_plan(
            "pr", state, {}, {"refresh_dependencies": True}, str(tmp_path)
        )
        text = "\n".join(guidance["situation"] + guidance["actions"])
        nothing = text.index("**Nothing to review.**")
        assert REASON in text
        assert -1 < text.find(UNTRUSTED) < nothing
        assert -1 < text.find("`vendor/autoload.php`") < nothing

    def test_step_11_asks_for_a_nothing_reviewed_report(self, pipeline_mod, tmp_path):
        """The note differs from a review's report; the stale-report warning
        and the host-context banner apply to both, and the note names a
        dispatch warning such as an excluded untrusted repo reviewer."""
        state = {
            "verdict": "NOT_APPLICABLE",
            "nothing_reviewable": {"skip_reason": REASON},
            "publication_pending": True,
            "ledger_status": "ok",
            "critic_verdict": "unavailable",
            "report_handoff_status": "unbound_report",
            "dispatch_plan_warnings": [UNTRUSTED],
        }
        context = {"host_context": {"banner": {
            "degraded": True, "message": "WooCommerce source unresolved.",
        }}}
        guidance = pipeline_mod._step_11_present_results(
            "pr", state, context, {"interactive": True}, str(tmp_path)
        )
        text = "\n".join(guidance["actions"])
        assert "NOT_APPLICABLE" in text and REASON in text
        assert "⚠️" in text
        assert "WooCommerce source unresolved." in text
        assert UNTRUSTED in text
        assert "APPROVE, REQUEST_CHANGES, or COMMENT" not in text
        assert "Critic verdict unavailable" not in text


    def test_a_caller_override_decides_the_form_of_the_note(
        self, pipeline_mod, tmp_path
    ):
        """Bot mode posts the report verbatim under the caller's voice rules,
        which say to omit the verdict label; the abstention note must carry
        those rules and not contradict them."""
        override = (
            "Greet the author by first name.\n"
            "WHAT TO OMIT:\n- The verdict label (APPROVE / REQUEST_CHANGES)"
        )
        state = {
            "verdict": "NOT_APPLICABLE",
            "nothing_reviewable": {"skip_reason": REASON},
            "publication_pending": True,
            "ledger_status": "ok",
            "critic_verdict": "unavailable",
        }
        guidance = pipeline_mod._step_11_present_results(
            "pr", state, {},
            {"interactive": False, "output_instructions": override},
            str(tmp_path),
        )
        text = "\n".join(guidance["actions"])
        assert override in text
        assert REASON in text
        assert "State that the verdict" not in text
        assert "Include a verdict" not in text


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


class TestRoutingAroundTheSkippedSteps:
    """After an abstention the run goes 5 → 7 → 11, and only that way."""

    def test_the_printed_route_is_five_seven_eleven(
        self, pipeline_mod, tmp_path, monkeypatch, capsys
    ):
        out = _lockfile_only_run(pipeline_mod, monkeypatch, tmp_path)
        after_five = _next_step(capsys.readouterr().out.split("Step 5 —", 1)[1])
        assert after_five == 7

        _run_step(pipeline_mod, monkeypatch, after_five, out)
        after_seven = _next_step(capsys.readouterr().out)
        assert after_seven == 11
        _run_step(pipeline_mod, monkeypatch, after_seven, out)

        state = json.loads(_artifact(out, "pipeline_state").read_text())
        skipped = {
            entry["step"]: entry["condition"] for entry in state["skipped_steps"]
        }
        assert {step: skipped.get(step) for step in (6, 8, 9, 10)} == {
            step: "has_reviewable_files" for step in (6, 8, 9, 10)
        }

    def test_a_reviewable_rerun_of_step_five_takes_back_the_skips(
        self, pipeline_mod, tmp_path, monkeypatch
    ):
        """The skip record follows the current route: a step-5 rerun over a
        range that now holds code re-decides every later step."""
        out = _lockfile_only_run(pipeline_mod, monkeypatch, tmp_path)
        add_commit(tmp_path / "repo", "app.py")
        ctx = json.loads((out / "review-context.json").read_text())
        ctx["git"].update(
            git_range="HEAD~2..HEAD",
            changed_files=["package-lock.json", "app.py"],
            changed_files_csv="package-lock.json,app.py",
        )
        (out / "review-context.json").write_text(json.dumps(ctx))

        _run_step(pipeline_mod, monkeypatch, 5, out)

        state = json.loads(_artifact(out, "pipeline_state").read_text())
        assert "nothing_reviewable" not in state
        assert "has_reviewable_files" not in {
            entry["condition"] for entry in state["skipped_steps"]
        }

    @pytest.mark.parametrize("step, next_step", [(6, 7), (8, 7), (10, 7)])
    def test_a_routed_around_step_refuses_to_run(
        self, pipeline_mod, tmp_path, monkeypatch, capsys, step, next_step
    ):
        out = _lockfile_only_run(pipeline_mod, monkeypatch, tmp_path)
        capsys.readouterr()

        with pytest.raises(SystemExit) as exit_info:
            _run_step(pipeline_mod, monkeypatch, step, out)

        assert exit_info.value.code == 1
        err = capsys.readouterr().err
        assert "nothing reviewable" in err
        assert f"--step {next_step} --output-dir {out}" in err
        assert not _artifact(out, "reconciliation_context").exists()
        ledger = json.loads(_artifact(out, "review_findings_json").read_text())
        assert ledger["verdict"] == "not_applicable"

    def test_after_the_baseline_the_refusal_points_at_step_eleven(
        self, pipeline_mod, tmp_path, monkeypatch, capsys
    ):
        out = _lockfile_only_run(pipeline_mod, monkeypatch, tmp_path)
        _run_step(pipeline_mod, monkeypatch, 7, out)
        capsys.readouterr()

        with pytest.raises(SystemExit):
            _run_step(pipeline_mod, monkeypatch, 8, out)

        assert "--step 11" in capsys.readouterr().err

    @pytest.mark.parametrize("completed", [
        pytest.param([1, 3, 5, 6], id="reviewers-dispatched"),
        pytest.param([1, 3, 5, 7, 11], id="abstention-published"),
    ])
    @pytest.mark.parametrize("step", [1, 5])
    def test_no_step_before_dispatch_runs_once_a_later_step_ran(
        self, pipeline_mod, tmp_path, monkeypatch, capsys, step, completed
    ):
        """Every step after 5 is bound to the plan or abstention step 5 made
        (the reviewers, or an abstention's baseline and published result),
        so re-planning under them is refused, never cleaned up after; step 1
        is refused before it resets the state."""
        out = tmp_path / "out"
        out.mkdir()
        monkeypatch.chdir(tmp_path)
        pipeline_mod.write_config(str(out), {"mode": "full"})
        pipeline_mod.write_state(str(out), {"completed_steps": completed})
        before = _artifact(out, "pipeline_state").read_text()

        with pytest.raises(SystemExit) as exit_info:
            _run_step(pipeline_mod, monkeypatch, step, out)

        assert exit_info.value.code == 1
        assert "fresh review run" in capsys.readouterr().err
        assert _artifact(out, "pipeline_state").read_text() == before


class TestStepSevenAfterAnAbstention:
    @pytest.mark.parametrize("host", ["claude", "codex"])
    def test_there_is_no_one_to_wait_for(self, pipeline_mod, tmp_path, host):
        state = {"nothing_reviewable": {"skip_reason": REASON}}
        guidance = pipeline_mod._step_7_save_baseline(
            "full", state, {}, {"host": host}, str(tmp_path)
        )
        text = "\n".join(guidance["situation"] + guidance["actions"])
        assert "Wait for agents" not in text
        assert "watchdog" not in text.lower()
        assert "step 8" not in text.lower()
        assert "step 11" in text.lower()

    def test_step_5_names_the_route(self, pipeline_mod, tmp_path):
        state = {"nothing_reviewable": {"skip_reason": REASON}}
        guidance = pipeline_mod._step_5_dispatch_plan(
            "pr", state, {}, {}, str(tmp_path)
        )
        text = "\n".join(guidance["actions"]).lower()
        assert "step 7" in text and "step 11" in text
        assert "continue with the next step printed below" not in text
