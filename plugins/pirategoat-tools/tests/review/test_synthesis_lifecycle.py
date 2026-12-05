"""Tests for synthesis-agent lifecycle measurement.

The reconciliator (step 8) and the decision critic (step 10) never run
`agent/bootstrap.py`, never write a `<agent>-review.json`, and are never
in `dispatch-plan.json` — so the reviewer lifecycle machinery cannot see
them. This module measures them with a dispatch marker the script owns
and a completion observed at the next step, and the tests here pin the
two facts that make that measurement trustworthy: a never-measured phase
reports absent (never zero), and a marker with no artifact at finalize
reports stalled.
"""

import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from helpers.review_fixtures import canonical_findings_ledger
from review import agents_status, critic_adjustments
from review import synthesis_lifecycle as lifecycle
from review.atomic_io import atomic_write_json
from review import run_paths
from review.reviewer_lifecycle import started_marker_path
from review.reviewer_names import derive_reviewer_name


T0 = datetime(2026, 8, 19, 12, 0, 0, tzinfo=timezone.utc)


def _marker(out, name):
    """The dispatch marker's path, via the production spelling.

    Never `out / f"{name}.started"`: that literal is what the reviewer
    contract owns, and hardcoding any suffix here would let the tests keep
    passing while the writer and the reader drifted onto different files.
    """
    return Path(lifecycle.marker_path(str(out), name))


def _set_mtime(path, when):
    stamp = when.timestamp()
    os.utime(path, (stamp, stamp))


def _read(out):
    return json.loads(run_paths.artifact_path(out, "synthesis_agents").read_text())


def _entry(payload, name):
    for entry in payload["agents"]:
        if entry["agent"] == name:
            return entry
    return None


def _critic_snapshot(out, verdict):
    """Publish the live digest-bound critic snapshot used by readers."""
    critic_adjustments.write_critic_verdict(
        str(out), verdict, critic_adjustments.empty_proposal()
    )
    return run_paths.artifact_path(out, "critic_verdict")


@pytest.fixture
def out(tmp_path):
    directory = tmp_path / "out"
    directory.mkdir()
    for subdir in (
        run_paths.PIPELINE_SUBDIR,
        run_paths.REVIEWERS_SUBDIR,
        run_paths.SYNTHESIS_SUBDIR,
        run_paths.SCRATCH_SUBDIR,
    ):
        (directory / subdir).mkdir()
    return directory


class TestDispatchMarker:
    def test_the_marker_is_namespaced_out_of_the_reviewer_suffix(self, out):
        """The whole point of the suffix: a tool scanning for reviewer
        markers must not be able to see these. pirategoat-bot's resume
        path did exactly that scan and treated both synthesis agents as
        reviewers — seeding them as permanently NOT_DISPATCHED and
        renaming their markers away as orphans, which erased the stall
        signal in the one window where the marker is the only record.

        Also the marker's own format: one UTC ISO timestamp — bootstrap's
        marker BODY — under this deliberately different name, so a
        renamed-away marker can still be parsed by the reader that shares
        that body format."""
        stamp = lifecycle.mark_dispatched(
            str(out), lifecycle.RECONCILIATOR, now=T0
        )
        assert lifecycle.MARKER_SUFFIX == ".synthesis-started"
        assert not list(out.glob("*.started"))
        assert not list(out.glob(f"*{lifecycle.MARKER_SUFFIX}"))
        synthesis = out / "synthesis"
        assert [path.name for path in synthesis.glob(f"*{lifecycle.MARKER_SUFFIX}")] == [
            f"{lifecycle.RECONCILIATOR}{lifecycle.MARKER_SUFFIX}"
        ]
        marker = _marker(out, lifecycle.RECONCILIATOR)
        assert marker.is_file()
        assert marker.read_text() == stamp
        parsed = datetime.fromisoformat(marker.read_text())
        assert parsed == T0
        assert parsed.tzinfo is not None

    def test_unwritable_marker_is_best_effort(self, tmp_path):
        missing = tmp_path / "nope"
        assert lifecycle.mark_dispatched(str(missing), "decision-reviewer") is None


class TestAvailability:
    def test_undispatched_agent_absent_not_zero(self, out):
        """The critic is skipped in quick mode, so no marker is written.
        Its row is absent — not present with duration 0."""
        lifecycle.mark_dispatched(str(out), lifecycle.RECONCILIATOR, now=T0)
        findings = run_paths.artifact_path(out, "review_findings_json")
        findings.write_text("{}")
        _set_mtime(findings, T0 + timedelta(seconds=30))
        payload = lifecycle.observe(str(out), finalize=True)
        assert [entry["agent"] for entry in payload["agents"]] == [
            lifecycle.RECONCILIATOR
        ]
        assert _entry(payload, lifecycle.DECISION_CRITIC) is None


class TestCompletionObservation:
    def test_duration_uses_artifact_mtime_not_observation(self, out):
        """The critic's ~11-minute phase becomes a number, and the number
        comes from the artifact's mtime — observation-time would inflate
        it by however long finalize took to get here."""
        lifecycle.mark_dispatched(str(out), lifecycle.DECISION_CRITIC, now=T0)
        verdict = _critic_snapshot(out, "STAND")
        _set_mtime(verdict, T0 + timedelta(seconds=665))

        payload = lifecycle.observe(str(out), finalize=True)
        entry = _entry(payload, lifecycle.DECISION_CRITIC)

        assert entry["duration_ms"] == 665_000
        assert entry["completed_at"] == (T0 + timedelta(seconds=665)).isoformat()
        assert entry["stalled"] is False

    def test_critic_findings_doc_does_not_count_as_completion(self, out):
        """decision-critic-findings.md is written only when the critic
        produced a critique. Keying completion on it would report a
        crashed critic as still running, so it is not the key."""
        lifecycle.mark_dispatched(str(out), lifecycle.DECISION_CRITIC, now=T0)
        run_paths.artifact_path(out, "critic_findings").write_text("# findings")
        payload = lifecycle.observe(str(out), finalize=True)
        assert _entry(payload, lifecycle.DECISION_CRITIC)["stalled"] is True



class TestStallDetection:
    def test_marker_without_artifact_at_finalize_is_stalled(self, out):
        lifecycle.mark_dispatched(str(out), lifecycle.RECONCILIATOR, now=T0)
        payload = lifecycle.observe(str(out), finalize=True)
        entry = _entry(payload, lifecycle.RECONCILIATOR)
        assert entry["stalled"] is True
        assert entry["duration_ms"] is None

    def test_mid_flight_observation_is_not_a_stall(self, out):
        """Step 9 observes the reconciliator; a missing artifact there is
        a run still in progress, not a verdict on it."""
        lifecycle.mark_dispatched(str(out), lifecycle.RECONCILIATOR, now=T0)
        payload = lifecycle.observe(str(out))
        assert _entry(payload, lifecycle.RECONCILIATOR)["stalled"] is False
        assert payload["finalized"] is False

    def test_artifact_predating_dispatch_is_not_completion(self, out):
        """A file older than the dispatch cannot be that dispatch's
        output — reporting it as one would publish a borrowed duration."""
        lifecycle.mark_dispatched(str(out), lifecycle.RECONCILIATOR, now=T0)
        findings = run_paths.artifact_path(out, "review_findings_json")
        findings.write_text("{}")
        _set_mtime(findings, T0 - timedelta(minutes=5))
        payload = lifecycle.observe(str(out), finalize=True)
        entry = _entry(payload, lifecycle.RECONCILIATOR)
        assert entry["completed_at"] is None
        assert entry["duration_ms"] is None
        assert entry["stalled"] is True

    def test_unreadable_marker_still_counts_as_dispatched(self, out):
        _marker(out, lifecycle.RECONCILIATOR).write_text("not-a-time")
        payload = lifecycle.observe(str(out), finalize=True)
        entry = _entry(payload, lifecycle.RECONCILIATOR)
        assert entry["started_at"] is None
        assert entry["duration_ms"] is None
        assert entry["stalled"] is True

    def test_naive_marker_timestamp_is_rejected(self, out):
        _marker(out, lifecycle.RECONCILIATOR).write_text(
            "2026-08-19T12:00:00"
        )
        payload = lifecycle.observe(str(out))
        assert _entry(payload, lifecycle.RECONCILIATOR)["started_at"] is None


class TestIdempotence:
    def test_incomplete_entry_is_re_observed(self, out):
        lifecycle.mark_dispatched(str(out), lifecycle.RECONCILIATOR, now=T0)
        lifecycle.observe(str(out))
        findings = run_paths.artifact_path(out, "review_findings_json")
        findings.write_text("{}")
        _set_mtime(findings, T0 + timedelta(seconds=30))
        payload = lifecycle.observe(str(out), finalize=True)
        assert _entry(payload, lifecycle.RECONCILIATOR)["duration_ms"] == 30_000

    def test_corrupt_prior_artifact_is_re_derived(self, out):
        lifecycle.mark_dispatched(str(out), lifecycle.RECONCILIATOR, now=T0)
        run_paths.artifact_path(out, "synthesis_agents").write_text("{not json")
        findings = run_paths.artifact_path(out, "review_findings_json")
        findings.write_text("{}")
        _set_mtime(findings, T0 + timedelta(seconds=30))
        payload = lifecycle.observe(str(out))
        assert _entry(payload, lifecycle.RECONCILIATOR)["duration_ms"] == 30_000

    def test_prior_artifact_of_another_schema_is_ignored(self, out):
        lifecycle.mark_dispatched(str(out), lifecycle.RECONCILIATOR, now=T0)
        run_paths.artifact_path(out, "synthesis_agents").write_text(json.dumps({
            "schema": 99,
            "agents": [{
                "agent": lifecycle.RECONCILIATOR,
                "completed_at": T0.isoformat(),
                "duration_ms": 1,
            }],
        }))
        payload = lifecycle.observe(str(out), finalize=True)
        assert _entry(payload, lifecycle.RECONCILIATOR)["duration_ms"] is None


class TestArtifactEnvelope:
    def test_schema_and_payload_match_disk(self, out):
        """The artifact records when the agent finished, not when the
        script noticed. An earlier version carried both at the payload
        level too; the run's own step cadence already bounds the
        observation lag, so the second number answered a question
        nobody asked — the per-row half of that guarantee is
        `test_rows_carry_exactly_the_declared_keys` below."""
        payload = lifecycle.observe(str(out))
        on_disk = _read(out)
        assert on_disk == payload
        assert on_disk["schema"] == lifecycle.LIFECYCLE_SCHEMA == 1
        assert "observed_at" not in payload

    def test_rows_carry_exactly_the_declared_keys(self, out):
        """Row-shape parity at the source. ROW_KEYS is the single
        declaration the manifest builder and the metrics sanitizer both
        assert against."""
        lifecycle.mark_dispatched(str(out), lifecycle.RECONCILIATOR, now=T0)
        lifecycle.mark_dispatched(str(out), lifecycle.DECISION_CRITIC, now=T0)
        payload = lifecycle.observe(str(out), finalize=True)
        assert payload["agents"]
        for row in payload["agents"]:
            assert set(row) == set(lifecycle.ROW_KEYS)


class TestVerdictCapture:
    """The verdict is what makes the duration beside it interpretable."""

    def _complete_critic(self, out, verdict_payload, *, committed=False):
        lifecycle.mark_dispatched(str(out), lifecycle.DECISION_CRITIC, now=T0)
        if committed:
            verdict = _critic_snapshot(out, verdict_payload)
        else:
            verdict = run_paths.artifact_path(out, "critic_verdict")
            verdict.write_text(verdict_payload)
        _set_mtime(verdict, T0 + timedelta(seconds=665))
        return lifecycle.observe(str(out), finalize=True)

    def test_the_critics_verdict_rides_the_row(self, out):
        payload = self._complete_critic(out, "REVISE", committed=True)
        assert _entry(payload, lifecycle.DECISION_CRITIC)["verdict"] == "REVISE"

    def test_a_skipped_critic_is_recorded_as_skipped(self, out):
        """Historical SKIPPED rows remain readable for cohort exclusion."""
        payload = self._complete_critic(out, "SKIPPED", committed=True)
        assert _entry(payload, lifecycle.DECISION_CRITIC)["verdict"] == (
            "SKIPPED"
        )

    def test_malformed_versioned_marker_completes_but_is_not_usable(self, out):
        lifecycle.mark_dispatched(str(out), lifecycle.DECISION_CRITIC, now=T0)
        proposal = critic_adjustments.empty_proposal()
        critic_adjustments.write_critic_verdict(str(out), "STAND", proposal)
        marker = run_paths.artifact_path(out, "critic_verdict")
        atomic_write_json(str(marker), {
            "schema": 2,
            "verdict": "STAND",
            "proposal_digest": critic_adjustments.proposal_digest(proposal),
            "unexpected": True,
        })
        _set_mtime(marker, T0 + timedelta(seconds=665))

        payload = lifecycle.observe(str(out), finalize=True)
        entry = _entry(payload, lifecycle.DECISION_CRITIC)

        assert entry["completed_at"] is not None
        assert entry["duration_ms"] == 665_000
        assert entry["stalled"] is False
        assert entry["verdict"] is None

    def test_the_reconciliators_verdict_rides_its_row_too(self, out):
        lifecycle.mark_dispatched(str(out), lifecycle.RECONCILIATOR, now=T0)
        findings = run_paths.artifact_path(out, "review_findings_json")
        findings.write_text(json.dumps(
            canonical_findings_ledger(["high"])
        ))
        _set_mtime(findings, T0 + timedelta(seconds=41))
        payload = lifecycle.observe(str(out))
        assert _entry(payload, lifecycle.RECONCILIATOR)["verdict"] == (
            "request_changes"
        )

    def test_a_discarded_artifact_contributes_no_verdict(self, out):
        """An artifact predating its dispatch is not this dispatch's
        output, so attaching its conclusion to the live dispatch would
        pair a stale verdict with a live phase."""
        lifecycle.mark_dispatched(str(out), lifecycle.DECISION_CRITIC, now=T0)
        verdict = _critic_snapshot(out, "STAND")
        _set_mtime(verdict, T0 - timedelta(minutes=5))
        payload = lifecycle.observe(str(out), finalize=True)
        entry = _entry(payload, lifecycle.DECISION_CRITIC)
        assert entry["verdict"] is None
        assert entry["stalled"] is True


# ---------------------------------------------------------------------------
# Orchestration seams — the write and observation sites
# ---------------------------------------------------------------------------

from review import orchestration as orchestration_mod


def _step_8_harness(mod, out, monkeypatch):
    """Let step 8 reach its dispatch marker without real subprocesses."""
    run_paths.artifact_path(out, "dispatch_plan").write_text(
        json.dumps({"agents": []})
    )

    def reconciliation_succeeds(*_args, **_kwargs):
        run_paths.artifact_path(out, "reconciliation_context").write_text("{}")
        return "", True

    monkeypatch.setitem(
        mod._orchestrate_step_8.__globals__,
        "_run_subprocess",
        reconciliation_succeeds,
    )


class TestStepEightDispatchMarker:
    def test_marker_written_when_the_briefing_hands_off(
        self, out, monkeypatch
    ):
        mod = orchestration_mod
        _step_8_harness(mod, out, monkeypatch)
        mod._orchestrate_step_8(
            "full", {}, {"resolved_params": {}}, {}, str(out)
        )
        assert _marker(out, lifecycle.RECONCILIATOR).is_file()

    def test_no_marker_when_the_context_gate_fails(self, out, monkeypatch):
        """A step that raises never dispatched anything — a marker here
        would make a failed setup read as a stalled agent."""
        mod = orchestration_mod
        run_paths.artifact_path(out, "dispatch_plan").write_text(
            json.dumps({"agents": []})
        )
        monkeypatch.setitem(
            mod._orchestrate_step_8.__globals__,
            "_run_subprocess",
            lambda *_a, **_k: ("", False),
        )
        with pytest.raises(RuntimeError, match=r"reconciliation_context\.py failed"):
            mod._orchestrate_step_8(
                "full", {}, {"resolved_params": {}}, {}, str(out)
            )
        assert not _marker(out, lifecycle.RECONCILIATOR).exists()

    def test_no_marker_while_the_readiness_gate_is_still_waiting(
        self, out, monkeypatch
    ):
        """The waiting branch returns before the handoff. Stamping there
        would start the clock on a dispatch that has not happened."""
        mod = orchestration_mod
        run_paths.artifact_path(out, "dispatch_plan").write_text(json.dumps({
            "agents": [{"name": "code-reviewer", "status": "DISPATCH"}],
        }))
        reviewer_marker = Path(started_marker_path(
            str(out), derive_reviewer_name("code-reviewer")
        ))
        reviewer_marker.parent.mkdir(exist_ok=True)
        reviewer_marker.write_text(T0.isoformat())

        class FrozenDatetime(datetime):
            @classmethod
            def now(cls, tz=None):
                return T0 + timedelta(seconds=1)

        monkeypatch.setattr(agents_status, "datetime", FrozenDatetime)
        monkeypatch.setattr(mod, "datetime", FrozenDatetime)
        state = {"resolved_params": {}}
        mod._orchestrate_step_8("full", {}, state, {}, str(out))

        assert state["waiting_on_agents"]["running"] == ["code-reviewer"]
        assert state["waiting_on_agents"]["not_dispatched"] == []
        assert not run_paths.artifact_path(out, "review_intake").exists()
        assert not _marker(out, lifecycle.RECONCILIATOR).exists()


class TestStepTenRedispatchStartsFreshAttempt:
    """A re-entered step 10 measures the old attempt, then replaces it."""

    def test_failed_replacement_cannot_reuse_completed_critic(self, out, monkeypatch):
        mod = orchestration_mod
        completed = T0 + timedelta(seconds=665)
        replacement = T0 + timedelta(seconds=700)
        dispatch_times = iter((T0, replacement))

        class DispatchClock(datetime):
            @classmethod
            def now(cls, tz=None):
                return next(dispatch_times)

        monkeypatch.setattr(lifecycle, "datetime", DispatchClock)
        marker = _marker(out, lifecycle.DECISION_CRITIC)

        mod._orchestrate_step_10("full", {}, {}, {}, str(out))
        assert marker.read_text() == T0.isoformat()
        verdict = _critic_snapshot(out, "REVISE")
        _set_mtime(verdict, completed)
        critic_findings = run_paths.artifact_path(out, "critic_findings")
        critic_findings.write_text("prior critic")

        # Step 10 is RE-ENTERED, but the replacement critic never saves.
        mod._orchestrate_step_10("full", {}, {}, {}, str(out))
        prior = _entry(_read(out), lifecycle.DECISION_CRITIC)
        assert prior == {
            "agent": lifecycle.DECISION_CRITIC,
            "started_at": T0.isoformat(),
            "completed_at": completed.isoformat(),
            "duration_ms": 665_000,
            "verdict": "REVISE",
            "stalled": False,
        }
        assert marker.read_text() == replacement.isoformat()
        assert not verdict.exists()
        assert not run_paths.artifact_path(out, "critic_adjustments").exists()
        assert not critic_findings.exists()

        state = {}
        mod._orchestrate_step_11("pr", {}, state, {}, str(out))

        entry = _entry(_read(out), lifecycle.DECISION_CRITIC)
        assert entry["stalled"] is True
        assert entry["completed_at"] is None
        assert entry["duration_ms"] is None
        assert entry["verdict"] is None
        assert state["critic_verdict"] == "unavailable"
        assert "critic was dispatched but produced no verdict" in (
            state["degradation_notes"]
        )

    def test_the_skip_branch_observes_too(self, out):
        """The reconciliator's completion must be captured whether or not
        a critic is dispatched, so the guarantee chain has no hole."""
        from review.critic_adjustments import write_findings

        lifecycle.mark_dispatched(str(out), lifecycle.RECONCILIATOR, now=T0)
        write_findings(str(out), canonical_findings_ledger())
        _set_mtime(
            run_paths.artifact_path(out, "review_findings_json"),
            T0 + timedelta(seconds=41),
        )

        state = {}
        orchestration_mod._orchestrate_step_10(
            "full", {"quick": True}, state, {}, str(out)
        )

        assert state["step_decisions"]["10"]["critic_skipped"] is True
        assert not _marker(out, lifecycle.DECISION_CRITIC).exists()
        assert _entry(_read(out), lifecycle.RECONCILIATOR)["duration_ms"] == (
            41_000
        )

    def test_the_revise_apply_cannot_backdate_the_reconciliator(self, out):
        """Step 9 never observed; the orchestrator's REVISE adjustment
        apply rewrites review-findings.json between step 10 and finalize.
        Without step 10's observation, finalize would read the apply's
        mtime and fold the critic's phase into the reconciliator's."""
        from review.critic_adjustments import write_findings

        lifecycle.mark_dispatched(str(out), lifecycle.RECONCILIATOR, now=T0)
        findings = run_paths.artifact_path(out, "review_findings_json")
        write_findings(str(out), canonical_findings_ledger(["high"]))
        _set_mtime(findings, T0 + timedelta(seconds=41))

        orchestration_mod._orchestrate_step_10("full", {}, {}, {}, str(out))

        observed = _entry(_read(out), lifecycle.RECONCILIATOR)
        assert observed == {
            "agent": lifecycle.RECONCILIATOR,
            "started_at": T0.isoformat(),
            "completed_at": (T0 + timedelta(seconds=41)).isoformat(),
            "duration_ms": 41_000,
            "verdict": "request_changes",
            "stalled": False,
        }

        # Critic returns REVISE; the orchestrator applies adjustments,
        # rewriting the ledger far later than the reconciliator finished.
        dispatched = datetime.fromisoformat(
            _marker(out, lifecycle.DECISION_CRITIC).read_text()
        )
        verdict = _critic_snapshot(out, "REVISE")
        _set_mtime(verdict, dispatched + timedelta(seconds=665))
        write_findings(str(out), canonical_findings_ledger(["medium"]))
        _set_mtime(findings, T0 + timedelta(seconds=750))

        orchestration_mod._orchestrate_step_11("pr", {}, {}, {}, str(out))

        rows = _read(out)
        assert _entry(rows, lifecycle.RECONCILIATOR) == observed
        assert _entry(rows, lifecycle.DECISION_CRITIC)["duration_ms"] == (
            665_000
        )


class TestStepNineObservation:
    def test_step_9_records_the_reconciliator_completion(self, out):
        from review.critic_adjustments import write_findings

        lifecycle.mark_dispatched(str(out), lifecycle.RECONCILIATOR, now=T0)
        write_findings(str(out), canonical_findings_ledger())
        _set_mtime(
            run_paths.artifact_path(out, "review_findings_json"),
            T0 + timedelta(seconds=41),
        )

        orchestration_mod._orchestrate_step_9("full", {}, {}, {}, str(out))

        entry = _entry(_read(out), lifecycle.RECONCILIATOR)
        assert entry["duration_ms"] == 41_000
        assert entry["stalled"] is False


class TestStepElevenObservation:
    """The critic-duration, stall, and pre-write-observation seams at step
    11 are the same 665 000 ms / 41 000 ms outcomes
    `TestStepTenRedispatchStartsFreshAttempt::test_the_revise_apply_cannot_backdate_the_reconciliator`
    and `::test_failed_replacement_cannot_reuse_completed_critic` pin
    end to end through the real step 10 → 11 sequence; only the
    no-markers-at-all case is distinct."""

    def test_finalize_never_fabricates_rows(self, out):
        """A run with no markers at all — every run predating this
        feature. Finalize records a measured emptiness, never zeros."""
        orchestration_mod._orchestrate_step_11("pr", {}, {}, {}, str(out))
        payload = _read(out)
        assert payload["agents"] == []
        assert payload["finalized"] is True
