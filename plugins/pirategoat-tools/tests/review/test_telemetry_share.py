"""Tests for the machine-local telemetry sharing consent store and upload."""

import base64
import copy
import json
import os
import shutil
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from review import critic_adjustments, telemetry_share
from review.evidence_manifest import build_evidence_manifest
from review.findings_ledger import DROP_REASONS_FINDING, NOTE_OUTCOMES
from review.telemetry import ReviewTelemetry
from review.verdict_rules import VALID_SEVERITIES

from helpers.gh_shim import (
    gh_call_argv,
    gh_requests,
    install_gh_shim,
    user_config_file,
    write_user_config,
)
from helpers.pipeline_process import init_bare_repo
from helpers.review_fixtures import canonical_findings_ledger
from helpers.telemetry_run import RECORDED_UNDISCLOSED, write_complete_run, write_evidence_artifacts


def test_revise_evidence_carries_ledger_verdict_and_evidence_vocabulary(tmp_path):
    write_evidence_artifacts(
        tmp_path, canonical_findings_ledger(VALID_SEVERITIES),
        verdict="REVISE", verdict_before="approve",
    )
    evidence = build_evidence_manifest(str(tmp_path))
    assert evidence["critic"]["verdict"] == "REVISE"
    assert evidence["critic"]["verdict_before_adjustments"] == "approve"
    assert {row["severity"] for row in evidence["findings"]} == set(VALID_SEVERITIES)
    assert {row["reason"] for row in evidence["dropped_findings"]} == set(DROP_REASONS_FINDING)
    assert evidence["orchestrator_notes"] == {outcome: 1 for outcome in NOTE_OUTCOMES}
    assert set(evidence["critic"]["adjustments"]) == set(critic_adjustments.ACTIONS)
    assert {outcome for counts in evidence["critic"]["adjustments"].values()
            for outcome in critic_adjustments.OUTCOMES if counts[outcome]} == set(critic_adjustments.OUTCOMES)


@pytest.fixture(autouse=True)
def config_home(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))


class TestRemoteIdentity:
    """The origin-URL grammar, exercised directly.

    `_remote_identity` is a pure function, so the URL matrix needs no git
    repositories — only the two boundary cases in `TestRepoIdentity` do.
    """

    @pytest.mark.parametrize(
        ("origin", "expected"),
        (
            ("git@github.com:acme/widget.git", "github.com/acme/widget"),
            ("https://github.com/acme/widget.git", "github.com/acme/widget"),
            ("https://github.com/acme/widget", "github.com/acme/widget"),
            (
                "git@github.example.com:acme/widget.git",
                "github.example.com/acme/widget",
            ),
            (
                "ssh://git@git.example.test:8443/acme/widget.git",
                "git.example.test:8443/acme/widget",
            ),
            (
                "https://git.example.test:9443/acme/widget.git",
                "git.example.test:9443/acme/widget",
            ),
        ),
    )
    def test_recognized_origins_yield_host_owner_name(self, origin, expected):
        assert telemetry_share._remote_identity(origin) == expected

    @pytest.mark.parametrize(
        "origin",
        (
            "not-a-url",
            # A local Windows path, not a remote; only one row needed for
            # the `_DRIVE_PATH` regex that rejects it (forward and back
            # slash forms hit the same branch).
            "C:/repos/widget",
            "\\\\server\\share\\widget",
            "https://github.com/acme",
            "https://github.com/acme/widget/extra",
        ),
    )
    def test_unrecognized_origins_have_no_identity(self, origin):
        assert telemetry_share._remote_identity(origin) is None


class TestRepoIdentity:
    """The git boundary: reading `origin` off a real repository."""

    def test_origin_remote_yields_the_shareable_identity(self, tmp_path):
        repo = init_bare_repo(tmp_path / "ssh", "git@github.com:acme/widget.git")

        assert telemetry_share.repo_identity(str(repo)) == "github.com/acme/widget"

    def test_no_remote_fails_closed_to_an_empty_identity(self, tmp_path):
        repo = init_bare_repo(tmp_path / "no-origin")

        assert telemetry_share.repo_identity(str(repo)) == ""

    def test_malformed_origin_fails_closed_to_an_empty_identity(self, tmp_path):
        """Syntax no URL parser accepts is still just "no identity"."""
        repo = init_bare_repo(
            tmp_path / "malformed-origin", "ssh://[bad/acme/widget.git"
        )

        assert telemetry_share.repo_identity(str(repo)) == ""


class TestConsentStore:
    def test_defaults_read_as_unset_with_no_config_file(self):
        assert telemetry_share.sharing_state() == "unset"
        assert telemetry_share.repo_consent("acme/widget") == "unset"

    def test_record_sharing_roundtrips_and_preserves_unrelated_keys(self, tmp_path):
        config_path = write_user_config(
            tmp_path / "xdg", {"review": {"refresh_dependencies": True}}
        )

        telemetry_share.record_sharing("enabled")

        assert telemetry_share.sharing_state() == "enabled"
        assert json.loads(config_path.read_text(encoding="utf-8")) == {
            "review": {"refresh_dependencies": True},
            "telemetry": {"sharing": "enabled"},
        }

    def test_record_repo_roundtrips_per_identity(self):
        telemetry_share.record_repo("acme/widget", "include")
        telemetry_share.record_repo("other/widget", "exclude")

        assert telemetry_share.repo_consent("acme/widget") == "include"
        assert telemetry_share.repo_consent("other/widget") == "exclude"
        assert telemetry_share.repo_consent("missing/widget") == "unset"

    @pytest.mark.parametrize(
        ("record", "arguments"),
        (
            # One row per function; each hits the same `isinstance(str) and
            # in CHOICES` guard, so the two rows also split across its two
            # sub-clauses (a wrong-but-string value, a non-string value).
            ("record_sharing", ("yes",)),
            ("record_repo", ("acme/widget", [])),
        ),
    )
    def test_invalid_values_raise_value_error_and_write_nothing(
        self, tmp_path, record, arguments
    ):
        with pytest.raises(ValueError):
            getattr(telemetry_share, record)(*arguments)

        assert not user_config_file(tmp_path / "xdg").exists()

    def test_concurrent_records_preserve_every_choice(self, tmp_path, monkeypatch):
        monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg-threads"))
        repos = [f"github.com/acme/widget-{index}" for index in range(16)]
        with ThreadPoolExecutor(max_workers=len(repos)) as workers:
            records = [
                workers.submit(telemetry_share.record_repo, repo, "include")
                for repo in repos
            ]
            for record in records:
                record.result(timeout=5)

        settings = json.loads(
            user_config_file(tmp_path / "xdg-threads").read_text(encoding="utf-8")
        )
        assert settings["telemetry"]["repos"] == {
            repo: "include" for repo in repos
        }

    def test_malformed_config_shapes_read_as_unset(self, tmp_path):
        # `telemetry_settings` parsing itself is pinned in
        # test_user_settings.py::TestTelemetrySettings; this keeps the
        # wiring through `sharing_state()`/`repo_consent()`.
        write_user_config(tmp_path / "xdg", {"telemetry": {"sharing": True, "repos": []}})

        assert telemetry_share.sharing_state() == "unset"
        assert telemetry_share.repo_consent("acme/widget") == "unset"


@pytest.fixture
def telemetry_run(tmp_path):
    """One complete PR review written by the real producers.

    See ``helpers.telemetry_run``: every manifest section and lifecycle
    event a finished run emits is present, so the redaction tests and the
    string-path ratchet see the producer's whole upload surface rather
    than a start-plus-finalize skeleton.
    """
    repo = init_bare_repo(tmp_path / "widget", "https://github.com/acme/widget.git")
    output_dir = tmp_path / "review-output"
    output_dir.mkdir()
    return write_complete_run(
        repo, output_dir, tmp_path / "logs", run_id="20260901T102400Z-telemetry"
    )


@pytest.fixture
def started_run(tmp_path):
    repo = init_bare_repo(tmp_path / "widget", "https://github.com/acme/widget.git")
    output_dir = tmp_path / "review-output"
    output_dir.mkdir()
    run = ReviewTelemetry(str(output_dir), log_dir=str(tmp_path / "logs"))
    run.start(mode="pr", repo_path=str(repo), identifier="42", run_id="run-id")
    return run


@pytest.fixture
def completed_run(started_run):
    """A complete persisted run for tests that assert transport outcomes."""
    started_run.finalize(step=11, phase="OUTPUT", title="Present Results")
    return started_run


def _install_gh_shim(tmp_path, monkeypatch, **shim_options):
    """Install the shared gh shim on PATH; returns its call log."""
    call_log = tmp_path / "gh-calls.jsonl"
    bin_dir = install_gh_shim(tmp_path / "bin", call_log, **shim_options)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    return call_log


def _seed_consent(tmp_path):
    """Write enabled + include consent for the fixture repo's identity.

    Writes into the same directory the `config_home` autouse fixture already
    points ``XDG_CONFIG_HOME`` at, so an in-process CLI call reads it.
    """
    write_user_config(tmp_path / "xdg", {
        "telemetry": {"sharing": "enabled", "repos": {FIXTURE_REPO: "include"}},
    })


def _put_requests(call_log):
    """Every Contents-API PUT as ``(remote path, decoded JSON body)``."""
    return [
        (argv[len(_PUT)], json.loads(body))
        for argv, body in gh_requests(call_log)
        if argv[:len(_PUT)] == _PUT
    ]


def _payloads(telemetry_run):
    """The fixture's manifest and JSONL lines as currently on disk."""
    manifest = json.loads(telemetry_run["manifest_path"].read_text(encoding="utf-8"))
    lines = telemetry_run["log_path"].read_text(encoding="utf-8").splitlines(keepends=True)
    return manifest, lines


def _run_cli(capsys, *args):
    """Run the consent-store CLI in-process; returns ``(code, stdout, stderr)``.

    `main()` never calls ``sys.exit`` itself (its non-zero paths are plain
    `return`s), so no `SystemExit` handling is needed here.
    """
    code = telemetry_share.main(list(args))
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def _fake_run_gh(*, login="vlad", content_state="missing", fail_jsonl_put=False,
                  fail_code=None, fail_stderr=""):
    """An in-process double for ``telemetry_share._run_gh``.

    Mirrors ``helpers/gh_shim.py``'s protocol (the ``--jq .login`` raw text,
    the Contents-API GET/PUT shapes) without spawning a subprocess, for the
    upload variants that only need `_run_gh`'s return value. Returns
    ``(fake, calls)``; ``calls`` collects every ``(arguments, body)`` pair
    `_run_gh` was invoked with.
    """
    calls: list[tuple[list[str], str | None]] = []

    def fake(arguments, body=None):
        calls.append((list(arguments), body))
        if fail_code is not None:
            return subprocess.CompletedProcess(
                args=[], returncode=fail_code, stdout="", stderr=fail_stderr
            )
        if arguments[:2] == ["user", "--jq"]:
            return subprocess.CompletedProcess(args=[], returncode=0, stdout=login, stderr="")
        if arguments[:2] == ["-X", "PUT"]:
            if fail_jsonl_put and arguments[2].endswith(".jsonl"):
                return subprocess.CompletedProcess(args=[], returncode=1, stdout="", stderr="")
            return subprocess.CompletedProcess(args=[], returncode=0, stdout="{}", stderr="")
        if content_state == "existing":
            return subprocess.CompletedProcess(
                args=[], returncode=0, stdout=json.dumps({"sha": "abc"}), stderr=""
            )
        return subprocess.CompletedProcess(
            args=[], returncode=1, stdout="", stderr="gh: Not Found (HTTP 404)"
        )

    return fake, calls


def _fake_put_paths(calls):
    """Every PUT request's remote path from a `_fake_run_gh` call log."""
    return [arguments[2] for arguments, _body in calls if arguments[:2] == ["-X", "PUT"]]


def _unreachable_gh(arguments, body=None):
    """A `_run_gh` double that fails the test loudly if the upload path calls it."""
    pytest.fail(f"_run_gh should not have been called; got {arguments!r}")


# The recorded identity of every telemetry_run fixture's repository.
FIXTURE_REPO = "github.com/acme/widget"
# Every key path in the fixture's redacted payload that carries a string, with
# agent-name dict keys collapsed to <agent>, dispatch-status keys to <status>,
# and list indices to []. The fixture is one complete run, so this is the
# producer's whole string surface; adding a path here is a disclosure
# decision: the step-12 prompt must name what it carries. Enumerated
# diagnostic codes (dispatch `invalid_reason_codes`, a critic verdict row)
# absent from a valid complete run are not listed, and the walker is an
# equality, not a superset, so a stale entry fails as loudly as a new one.
# See TestRedaction.test_every_string_bearing_key_path_is_declared.
DECLARED_STRING_PATHS = frozenset({
    "manifest.evidence.findings[].id",
    "manifest.evidence.findings[].severity",
    "manifest.evidence.findings[].sources[].agent",
    "manifest.evidence.findings[].sources[].id",
    "manifest.evidence.findings[].sources[].severity",
    "manifest.evidence.findings[].critic_action",
    "manifest.evidence.dropped_findings[].agent",
    "manifest.evidence.dropped_findings[].id",
    "manifest.evidence.dropped_findings[].reason",
    "manifest.evidence.verify_items[].id",
    "manifest.evidence.critic.verdict",
    "manifest.evidence.critic.verdict_before_adjustments",
    # Upstream host context: names, kinds, sources, versions, commits and
    # dates of the hosts the run resolved, what the repository declares it
    # requires, unresolved reasons and the banner reason — never a path
    # (summarize_host_context drops it before it reaches the manifest).
    "manifest.host_context.resolved[].name",
    "manifest.host_context.resolved[].kind",
    "manifest.host_context.resolved[].source",
    "manifest.host_context.resolved[].version",
    "manifest.host_context.resolved[].commit",
    "manifest.host_context.resolved[].refreshed",
    "manifest.host_context.resolved[].declared_minimum",
    "manifest.host_context.unresolved[].name",
    "manifest.host_context.unresolved[].reason",
    "manifest.host_context.unresolved[].version",
    "manifest.host_context.banner_reason",
    "manifest.host_context.self_provided[]",
    # Disclosed identifiers: repository, target, commit range and SHAs,
    # run id, plugin version, the host that ran the review (output_dir and
    # session_id are nulled, so absent here).
    "jsonl.agent_complete.run_id",
    "jsonl.agent_review_draft_saved.run_id",
    "jsonl.agent_start.run_id",
    "jsonl.pipeline_end.run_id",
    "jsonl.pipeline_end.snapshot.context.git_range",
    "jsonl.pipeline_start.pipeline.git.base_sha",
    "jsonl.pipeline_start.pipeline.git.head_sha",
    "jsonl.pipeline_start.pipeline.git.requested_range",
    "jsonl.pipeline_start.pipeline.host",
    "jsonl.pipeline_start.pipeline.plugin_commit",
    "jsonl.pipeline_start.pipeline.plugin_version",
    "jsonl.pipeline_start.pipeline.repo",
    "jsonl.pipeline_start.pipeline.repo_path",
    "jsonl.pipeline_start.pipeline.target",
    "jsonl.pipeline_start.run_id",
    "jsonl.step.run_id",
    "manifest.agents.completed[].run_id",
    "manifest.agents.started[].run_id",
    "manifest.run.git.base_sha",
    "manifest.run.git.head_sha",
    "manifest.run.git.requested_range",
    # Range truth: whether step 3 fetched the base (status and the SHA it
    # resolved to) and whether the local range matched GitHub's changed-file
    # count. The base ref name is undisclosed and is not projected.
    "manifest.run.git.base_fetch.status",
    "manifest.run.git.base_fetch.sha",
    "manifest.run.git.scope_check.status",
    "manifest.run.host",
    "manifest.run.id",
    "manifest.run.plugin_commit",
    "manifest.run.plugin_version",
    "manifest.run.repo",
    "manifest.run.repo_path",
    "manifest.run.target",
    "manifest.steps[].run_id",
    # Pipeline step timings, skips, and status flags: event names, phases,
    # step titles, skip conditions, timestamps, outcome and derived-Markdown
    # statuses, and the verdict's source.
    "jsonl.pipeline_end.event",
    "jsonl.pipeline_end.phase",
    "jsonl.pipeline_end.timestamp",
    "jsonl.pipeline_end.title",
    "jsonl.pipeline_end.snapshot.context.mode",
    "jsonl.pipeline_end.snapshot.context.pr_size.category",
    "jsonl.pipeline_end.snapshot.context.source",
    "jsonl.pipeline_end.summary.pr_size_category",
    "jsonl.pipeline_start.event",
    "jsonl.pipeline_start.pipeline.mode",
    "jsonl.pipeline_start.timestamp",
    "jsonl.step.event",
    "jsonl.step.phase",
    "jsonl.step.timestamp",
    "jsonl.step.title",
    "manifest.dependency_refresh.status",
    "manifest.findings_markdown.status",
    "manifest.outcome.pipeline_status",
    "manifest.outcome.summary.pr_size_category",
    "manifest.outcome.verdict_source",
    "manifest.reviewer_markdown.status",
    "manifest.run.ended_at",
    "manifest.run.mode",
    "manifest.run.started_at",
    "manifest.skipped_steps[].condition",
    "manifest.skipped_steps[].title",
    "manifest.status",
    "manifest.steps[].event",
    "manifest.steps[].phase",
    "manifest.steps[].timestamp",
    "manifest.steps[].title",
    "manifest.worktree_hygiene.baseline_captured_at",
    "manifest.worktree_hygiene.status",
    # Per-agent dispatch and outcome data: names, domains, model tiers,
    # registry-configured triage checks, statuses, verdicts, review-document
    # content hashes, and the synthesis agents' lifecycle.
    "jsonl.agent_complete.agent",
    "jsonl.agent_complete.event",
    "jsonl.agent_complete.review_digest",
    "jsonl.agent_complete.timestamp",
    "jsonl.agent_complete.verdict",
    "jsonl.agent_review_draft_saved.agent",
    "jsonl.agent_review_draft_saved.event",
    "jsonl.agent_review_draft_saved.review_digest",
    "jsonl.agent_review_draft_saved.timestamp",
    "jsonl.agent_start.agent",
    "jsonl.agent_start.domain",
    "jsonl.agent_start.event",
    "jsonl.agent_start.model_tier",
    "jsonl.agent_start.timestamp",
    "jsonl.pipeline_end.snapshot.agent_results.<agent>.verdict",
    "jsonl.pipeline_end.snapshot.dispatch.agents.<agent>.domain",
    "jsonl.pipeline_end.snapshot.dispatch.agents.<agent>.status",
    "jsonl.pipeline_end.snapshot.dispatch.by_status.<status>[]",
    "jsonl.pipeline_end.snapshot.findings.reconciliation.dispatched_agents[]",
    "jsonl.pipeline_end.snapshot.findings.reconciliation.not_applicable_agents[].name",
    "jsonl.pipeline_end.snapshot.findings.reconciliation.not_applicable_agents[].skip_reason",
    "jsonl.pipeline_end.snapshot.findings.reconciliation.reviewing_agents[]",
    "jsonl.pipeline_end.snapshot.findings.verdict",
    "jsonl.pipeline_end.summary.final_verdict",
    "manifest.agents.completed[].agent",
    "manifest.agents.completed[].event",
    "manifest.agents.completed[].review_digest",
    "manifest.agents.completed[].timestamp",
    "manifest.agents.completed[].verdict",
    "manifest.agents.started[].agent",
    "manifest.agents.started[].domain",
    "manifest.agents.started[].event",
    "manifest.agents.started[].model_tier",
    "manifest.agents.started[].timestamp",
    "manifest.dispatch.agents.<agent>.change",
    "manifest.dispatch.agents.<agent>.configured_planner_checks[]",
    "manifest.dispatch.agents.<agent>.domain",
    "manifest.dispatch.agents.<agent>.final_signal",
    "manifest.dispatch.agents.<agent>.final_status",
    "manifest.dispatch.agents.<agent>.initial_signal",
    "manifest.dispatch.agents.<agent>.initial_status",
    "manifest.dispatch.agents.<agent>.model_tier",
    "manifest.outcome.critic_verdict",
    "manifest.outcome.reconciliation.dispatched_agents[]",
    "manifest.outcome.reconciliation.not_applicable_agents[].name",
    "manifest.outcome.reconciliation.not_applicable_agents[].skip_reason",
    "manifest.outcome.reconciliation.reviewing_agents[]",
    "manifest.outcome.summary.final_verdict",
    "manifest.outcome.verdict",
    "manifest.synthesis_agents.agents[].agent",
    "manifest.synthesis_agents.agents[].completed_at",
    "manifest.synthesis_agents.agents[].started_at",
    "manifest.synthesis_agents.agents[].verdict",
    # Repo-relative paths of the reviewed change and their agent assignment.
    "jsonl.agent_start.scope.paths[]",
    "jsonl.pipeline_end.snapshot.context.changed_files[]",
    "manifest.agents.started[].scope.paths[]",
    "manifest.assignment.assigned_files[]",
    "manifest.assignment.assigned_files_by_agent.<agent>[]",
    "manifest.assignment.changed_files[]",
    "manifest.assignment.file_exclusions[].path",
    "manifest.assignment.file_exclusions[].reason",
    "manifest.assignment.reviewable_files[]",
    "manifest.assignment.semantics",
    "manifest.assignment.unassigned_reviewable_files[]",
    # Token usage by model, and the reasoning effort each agent and the
    # orchestrator ran at.
    "manifest.usage.availability.orchestrator",
    "manifest.usage.availability.subagents",
    "manifest.usage.by_agent[].agent",
    "manifest.usage.by_agent[].effort",
    "manifest.usage.by_agent[].model",
    "manifest.usage.orchestrator_effort",
    "manifest.usage.captured_at",
    "manifest.usage.reason",
    "manifest.outcome.reconciliation_verification.reason",
    "manifest.outcome.reconciliation_verification.status",
    "manifest.usage.window.ended_at",
    "manifest.usage.window.started_at",
})
# Every request the uploader makes starts with this exact argv prefix.
_API = ["api", "--hostname", "github.com"]
_PUT = [*_API, "-X", "PUT"]


def _redact_roster(reconciliation):
    """Apply the skip-reason rewrite the shared reader's roster shape needs."""
    for entry in reconciliation["not_applicable_agents"]:
        entry["skip_reason"] = "redacted"


class TestRedaction:
    def test_symbolic_ranges_are_rewritten_to_sha_ranges(self, telemetry_run):
        manifest, jsonl_lines = _payloads(telemetry_run)
        assert manifest["run"]["git"]["requested_range"].endswith("customer-rounding")

        redacted_manifest, redacted_jsonl = telemetry_share.redact_payloads(
            manifest, jsonl_lines
        )

        sha_range = "a" * 40 + ".." + "b" * 40
        assert redacted_manifest["run"]["git"]["requested_range"] == sha_range
        events = [json.loads(line) for line in redacted_jsonl]
        start = events[0]
        assert start["pipeline"]["git"]["requested_range"] == sha_range
        end = events[-1]
        assert end["snapshot"]["context"]["git_range"] == sha_range

    def test_range_without_full_shas_is_nulled_not_uploaded(self, telemetry_run):
        manifest, jsonl_lines = _payloads(telemetry_run)
        manifest["run"]["git"]["base_sha"] = ""
        redacted_manifest, redacted_jsonl = telemetry_share.redact_payloads(
            manifest, jsonl_lines
        )
        assert redacted_manifest["run"]["git"]["requested_range"] is None
        events = [json.loads(line) for line in redacted_jsonl]
        assert events[-1]["snapshot"]["context"]["git_range"] is None

    def test_symbolic_range_surviving_redaction_is_refused(self):
        with pytest.raises(ValueError, match="symbolic range"):
            telemetry_share._assert_no_symbolic_range(
                {"run": {"git": {"requested_range": "main..fix/topic"}}}
            )
        telemetry_share._assert_no_symbolic_range(
            {"run": {"git": {"requested_range": "a" * 40 + ".." + "b" * 40}}}
        )
        telemetry_share._assert_no_symbolic_range(
            {"run": {"git": {"requested_range": None}}}
        )

    def test_redaction_is_exactly_the_declared_rewrites_and_strips(self, telemetry_run):
        # The whole redaction, as an exact diff against the complete run:
        # every pop below is unconditional, so a producer that stopped
        # recording a value fails here rather than passing vacuously.
        manifest, jsonl_lines = _payloads(telemetry_run)
        jsonl_lines.append(
            json.dumps(
                {
                    "event": "step",
                    "pipeline": {
                        "repo_path": "decoy/repository",
                        "output_dir": "decoy/output-directory",
                    },
                }
            )
            + "\n"
        )

        redacted_manifest, redacted_jsonl = telemetry_share.redact_payloads(
            manifest, jsonl_lines
        )

        expected_manifest = copy.deepcopy(manifest)
        run = expected_manifest["run"]
        run["repo_path"] = FIXTURE_REPO
        run["git"]["requested_range"] = "a" * 40 + ".." + "b" * 40
        # Nulled, not popped: the shared reader requires both slots.
        run["output_dir"] = None
        run["session_id"] = None
        for decision in expected_manifest["dispatch"]["agents"].values():
            for undisclosed in (
                "initial_reason",
                "final_reason",
                "adjustment_reason",
                "planner_signals",
            ):
                decision.pop(undisclosed)
        for workspace_list in ("new_files", "changed_files", "probe_residue_removed"):
            expected_manifest["worktree_hygiene"].pop(workspace_list)
        refresh = expected_manifest["dependency_refresh"]
        refresh.pop("commands")
        refresh.pop("dirty_files")
        refresh["precheck"].pop("dirty_files")
        _redact_roster(expected_manifest["outcome"]["reconciliation"])
        assert redacted_manifest == expected_manifest

        expected_events = [json.loads(line) for line in jsonl_lines]
        start = expected_events[0]
        start["pipeline"]["repo_path"] = FIXTURE_REPO
        start["pipeline"]["git"]["requested_range"] = "a" * 40 + ".." + "b" * 40
        start["pipeline"]["output_dir"] = None
        start["pipeline"]["session_id"] = None
        critic_step = next(e for e in expected_events if e.get("step") == 10)
        critic_step["decisions"].pop("reason")
        end = next(e for e in expected_events if e["event"] == "pipeline_end")
        end["snapshot"]["context"]["git_range"] = "a" * 40 + ".." + "b" * 40
        for undisclosed in (
            "pr_title", "pr_author", "pr_url", "linked_issues", "base_ref", "head_ref",
        ):
            end["snapshot"]["context"].pop(undisclosed)
        for decision in end["snapshot"]["dispatch"]["agents"].values():
            decision.pop("reason")
        end["snapshot"].pop("files")
        _redact_roster(end["snapshot"]["findings"]["reconciliation"])
        # The decoy step event keeps its repo_path (only pipeline_start's is
        # the identity) but any output_dir is a local directory, nulled.
        expected_events[-1]["pipeline"]["output_dir"] = None
        assert [json.loads(line) for line in redacted_jsonl] == expected_events

    def test_historical_agent_identity_redaction_canonicalizes_copied_payloads(
        self, telemetry_run
    ):
        manifest, jsonl_lines = _payloads(telemetry_run)

        def use_mixed_roster(reconciliation):
            reconciliation["reviewing_agents"] = [
                "security-review",
                "performance-reviewer",
            ]
            reconciliation["dispatched_agents"] = [
                "security-review",
                "performance-reviewer",
            ]
            reconciliation["missing_agents"] = ["docs-review"]
            reconciliation["not_applicable_agents"][0]["name"] = (
                "php-tests-review"
            )

        use_mixed_roster(manifest["outcome"]["reconciliation"])
        events = [json.loads(line) for line in jsonl_lines]
        end = next(event for event in events if event["event"] == "pipeline_end")
        snapshot = end["snapshot"]
        use_mixed_roster(snapshot["findings"]["reconciliation"])
        results = snapshot["agent_results"]
        snapshot["agent_results"] = {
            "security": results["security-reviewer"],
            "performance-reviewer": results["performance-reviewer"],
            "unmapped": {"verdict": "approve"},
        }
        historical_lines = [
            json.dumps(event) + ("\n" if line.endswith("\n") else "")
            for event, line in zip(events, jsonl_lines)
        ]
        manifest_before = copy.deepcopy(manifest)
        lines_before = list(historical_lines)

        redacted_manifest, redacted_lines = telemetry_share.redact_payloads(
            manifest, historical_lines
        )

        expected_roster = {
            "reviewing_agents": ["security-reviewer", "performance-reviewer"],
            "dispatched_agents": ["security-reviewer", "performance-reviewer"],
            "missing_agents": ["docs-reviewer"],
            "not_applicable_name": "php-tests-reviewer",
        }

        def assert_canonical_roster(reconciliation):
            for field in (
                "reviewing_agents",
                "dispatched_agents",
                "missing_agents",
            ):
                assert reconciliation[field] == expected_roster[field]
            assert reconciliation["not_applicable_agents"][0]["name"] == (
                expected_roster["not_applicable_name"]
            )

        assert_canonical_roster(redacted_manifest["outcome"]["reconciliation"])
        redacted_events = [json.loads(line) for line in redacted_lines]
        redacted_snapshot = next(
            event for event in redacted_events if event["event"] == "pipeline_end"
        )["snapshot"]
        assert_canonical_roster(
            redacted_snapshot["findings"]["reconciliation"]
        )
        assert set(redacted_snapshot["agent_results"]) == {
            "security-reviewer",
            "performance-reviewer",
            "unmapped",
        }
        assert manifest == manifest_before
        assert historical_lines == lines_before

        rerendered_manifest, rerendered_lines = telemetry_share.redact_payloads(
            redacted_manifest, redacted_lines
        )

        assert rerendered_manifest == redacted_manifest
        assert rerendered_lines == redacted_lines

    def test_every_recorded_undisclosed_value_is_absent_after_redaction(
        self, telemetry_run
    ):
        manifest, jsonl_lines = _payloads(telemetry_run)
        raw_context = json.loads(
            (telemetry_run["output_dir"] / "review-context.json").read_text(
                encoding="utf-8"
            )
        )
        serialized_inputs = json.dumps({
            "manifest": manifest,
            "lines": jsonl_lines,
            "raw_context": raw_context,
        })
        # The producers really recorded each undisclosed value, so an
        # absence below is the redaction's doing, not a hollow fixture's.
        for recorded in RECORDED_UNDISCLOSED:
            assert recorded in serialized_inputs

        redacted_manifest, redacted_jsonl = telemetry_share.redact_payloads(
            manifest, jsonl_lines
        )

        events = [json.loads(line) for line in redacted_jsonl]
        serialized = json.dumps({"manifest": redacted_manifest, "events": events})
        for recorded in RECORDED_UNDISCLOSED:
            assert recorded not in serialized
        # Slots the shared reader requires survive without their text.
        critic_step = next(e for e in events if e.get("step") == 10)
        assert critic_step["decisions"] == {"critic_skipped": False}
        expected_roster = [{"name": "php-tests-reviewer", "skip_reason": "redacted"}]
        assert redacted_manifest["outcome"]["reconciliation"]["not_applicable_agents"] == expected_roster
        assert events[-1]["snapshot"]["findings"]["reconciliation"]["not_applicable_agents"] == expected_roster
        # Disclosed analytic context still uploads: what was reviewed, by
        # whom, and each workspace check's outcome without its file names.
        assert redacted_manifest["outcome"]["summary"]["pr_size_category"] == "small"
        end_context = events[-1]["snapshot"]["context"]
        assert end_context["pr_number"] == 42
        assert "src/checkout.py" in end_context["changed_files"]
        assert redacted_manifest["assignment"]["assigned_files_by_agent"] == {
            "performance-reviewer": ["src/checkout.py"],
            "security-reviewer": ["src/checkout.py", "src/tax.py"],
        }
        assert redacted_manifest["worktree_hygiene"] == {
            "status": "changed_during_review",
            "baseline_captured_at": "2026-09-01T10:24:00+00:00",
        }
        assert redacted_manifest["dependency_refresh"] == {
            "requested": True,
            "reported": True,
            "status": "completed",
            "tracked_files_dirty": False,
            "precheck": {"tracked_files_dirty": True},
        }

    def test_every_string_bearing_key_path_is_declared(self, telemetry_run):
        """Ratchet on the payload's string surface.

        Every key path that carries a string after redaction is listed
        here. A new producer field that carries text fails this test until
        it is either disclosed in the step-12 prompt (and added here) or
        stripped — never uploaded by default.
        """
        manifest, jsonl_lines = _payloads(telemetry_run)
        redacted_manifest, redacted_jsonl = telemetry_share.redact_payloads(
            manifest, jsonl_lines
        )

        paths = set()

        def walk(value, path):
            if isinstance(value, dict):
                for key, child in value.items():
                    if key.endswith("-reviewer") or path.endswith(".agent_results"):
                        segment = "<agent>"
                    elif path.endswith(".by_status"):
                        segment = "<status>"
                    else:
                        segment = key
                    walk(child, f"{path}.{segment}")
            elif isinstance(value, list):
                for child in value:
                    walk(child, f"{path}[]")
            elif isinstance(value, str):
                paths.add(path)

        walk(redacted_manifest, "manifest")
        for line in redacted_jsonl:
            event = json.loads(line)
            walk(event, f"jsonl.{event['event']}")

        assert paths == DECLARED_STRING_PATHS

    def test_no_absolute_local_path_survives_anywhere(self, telemetry_run, tmp_path):
        manifest, jsonl_lines = _payloads(telemetry_run)

        redacted_manifest, redacted_jsonl = telemetry_share.redact_payloads(
            manifest, jsonl_lines
        )
        serialized = json.dumps(
            {
                "manifest": redacted_manifest,
                "events": [json.loads(line) for line in redacted_jsonl],
            }
        )

        for absolute_prefix in ("/Users/", "/home/", "/private/", str(tmp_path)):
            assert absolute_prefix not in serialized

    @pytest.mark.parametrize(
        "leaked",
        (
            # One row per `_looks_like_local_path` branch, plus a second row
            # wherever that branch's regex has more than one path through it
            # (kept explicitly rather than trimmed to a single row):
            # `.startswith("/")`, `_EMBEDDED_DRIVE_PATH` (x2: leading and
            # mid-string), `_EMBEDDED_POSIX_PATH`, `_COLON_POSIX_PATH`,
            # `_UNC_PATH`, `_FILE_URL` (x2: leading and the case-insensitive
            # mid-string lookbehind), `_HOME_PATH` (x2: the delimiter and the
            # `:` alternative), `_ROOTED_WINDOWS_PATH`.
            pytest.param("/Users/someone/secret-probe.patch", id="absolute-posix"),
            pytest.param("C:\\Users\\alice\\repo", id="drive-path"),
            pytest.param("tool.exe D:/work/checkout", id="embedded-drive-path"),
            pytest.param("cwd=/tmp/run", id="embedded-posix"),
            pytest.param("cwd:/tmp/run", id="colon-posix"),
            pytest.param("copy \\\\server\\share\\file", id="unc"),
            pytest.param("file:///Users/alice/private", id="file-url-posix"),
            pytest.param("see FILE:///home/alice/private", id="embedded-file-url"),
            pytest.param("~/private/host", id="home"),
            pytest.param("\\private\\host", id="windows-rooted"),
            pytest.param("cwd:~/private/host", id="colon-home"),
        ),
    )
    def test_a_surviving_local_path_anywhere_fails_the_redaction_closed(self, leaked):
        # Carried in the disclosed reviewed-diff list, which survives
        # redaction — the guard, not a strip, has to catch it. A minimal
        # manifest is enough: the guard walks the whole redacted payload,
        # and `run.repo` is the only other key `redact_payloads` requires.
        manifest = {"run": {"repo": FIXTURE_REPO}, "assignment": {"changed_files": [leaked]}}

        with pytest.raises(ValueError, match="share-unsafe path"):
            telemetry_share.redact_payloads(manifest, [])

    @pytest.mark.parametrize(
        "harmless",
        (
            "github.com/acme/widget",
            "see https://example.com/docs, then ssh://host/repo",
            "plugins/woocommerce/file.php",
            # Repo-relative paths that merely CONTAIN a home-like segment.
            "src/home/index.py",
            "private/config.php",
            "refs/heads/feature/Users/import",
            "abc123..HEAD",
            "verdict: approve",
        ),
    )
    def test_share_safe_strings_pass_the_guard(self, harmless):
        manifest = {"run": {"repo": FIXTURE_REPO}, "assignment": {"changed_files": [harmless]}}

        redacted, _ = telemetry_share.redact_payloads(manifest, [])

        assert redacted["assignment"]["changed_files"] == [harmless]

    def test_missing_run_repo_fails_closed(self, telemetry_run):
        manifest = json.loads(telemetry_run["manifest_path"].read_text(encoding="utf-8"))
        manifest["run"].pop("repo")
        telemetry_run["manifest_path"].write_text(json.dumps(manifest), encoding="utf-8")

        with pytest.raises(ValueError, match="run.repo"):
            telemetry_share.redact_payloads(manifest, [])
        assert telemetry_share._upload_log(str(telemetry_run["log_path"]), FIXTURE_REPO).startswith(
            "skipped: manifest repository"
        )

    def test_manifest_naming_another_repo_than_the_consented_one_never_uploads(
        self, telemetry_run, tmp_path, monkeypatch
    ):
        # Consent is checked against the recorded pipeline-start identity;
        # the payload is read from the sibling manifest. A stale or altered
        # manifest naming a different repository must not ride on the
        # first one's consent.
        manifest = json.loads(telemetry_run["manifest_path"].read_text(encoding="utf-8"))
        manifest["run"]["repo"] = "github.com/other-owner/other-repo"
        telemetry_run["manifest_path"].write_text(json.dumps(manifest), encoding="utf-8")
        monkeypatch.setattr(
            telemetry_share, "load_user_settings",
            lambda: {"telemetry": {"sharing": "enabled", "repos": {FIXTURE_REPO: "include"}}},
        )
        call_log = _install_gh_shim(tmp_path, monkeypatch)

        assert telemetry_share.recorded_repo(str(telemetry_run["output_dir"])) == FIXTURE_REPO
        assert telemetry_share.maybe_upload(str(telemetry_run["output_dir"])) == (
            "skipped: manifest repository mismatch"
        )
        assert gh_call_argv(call_log) == []


class TestUploadRun:
    @pytest.mark.parametrize(
        "run_id",
        (
            pytest.param("safe/nested", id="slash"),
            pytest.param("../outside", id="traversal-segment"),
        ),
    )
    def test_unsafe_run_id_is_rejected_before_any_github_call(
        self, completed_run, monkeypatch, run_id
    ):
        manifest_path = Path(completed_run.manifest_path)
        manifest = json.loads(
            manifest_path.read_text(encoding="utf-8")
        )
        manifest["run"]["id"] = run_id
        manifest_path.write_text(
            json.dumps(manifest), encoding="utf-8"
        )
        monkeypatch.setattr(telemetry_share, "_run_gh", _unreachable_gh)

        outcome = telemetry_share._upload_log(
            completed_run.log_path, FIXTURE_REPO
        )

        assert outcome == "skipped: run id invalid"

    def test_uploads_both_files_to_v1_login_run_id(self, telemetry_run, tmp_path, monkeypatch):
        call_log = _install_gh_shim(tmp_path, monkeypatch)

        assert telemetry_share._upload_log(str(telemetry_run["log_path"]), FIXTURE_REPO) == (
            f"shared {telemetry_run['run_id']}"
        )

        calls = gh_call_argv(call_log)
        assert calls.count([*_API, "user", "--jq", ".login"]) == 1
        expected_root = (
            f"repos/{telemetry_share.REMOTE_REPO}/contents/"
            f"v1/vlad/{telemetry_run['run_id']}"
        )
        assert [path for path, _body in _put_requests(call_log)] == [
            f"{expected_root}.manifest.json",
            f"{expected_root}.jsonl",
        ]

    def test_existing_remote_file_is_updated_with_its_sha(self, telemetry_run, tmp_path, monkeypatch):
        call_log = _install_gh_shim(tmp_path, monkeypatch, content_state="existing")

        assert telemetry_share._upload_log(str(telemetry_run["log_path"]), FIXTURE_REPO) == (
            f"shared {telemetry_run['run_id']}"
        )

        put_bodies = [body for _path, body in _put_requests(call_log)]
        assert len(put_bodies) == 2
        assert all(body["sha"] == "abc" for body in put_bodies)

    def test_request_bodies_travel_on_stdin_never_argv(
        self, telemetry_run, tmp_path, monkeypatch
    ):
        # A base64 payload in argv exceeds Linux's 128 KiB per-argument cap
        # for any artifact above ~96 KiB — real manifests reach hundreds of
        # KiB — and subprocess would raise E2BIG before gh even started.
        call_log = _install_gh_shim(tmp_path, monkeypatch)
        manifest_path = telemetry_run["manifest_path"]
        log_path = telemetry_run["log_path"]
        manifest_bytes = manifest_path.read_bytes()
        log_bytes = log_path.read_bytes()
        manifest, jsonl_lines = _payloads(telemetry_run)
        redacted_manifest, redacted_jsonl = telemetry_share.redact_payloads(
            manifest, jsonl_lines
        )
        expected_payloads = [
            json.dumps(redacted_manifest, ensure_ascii=False).encode("utf-8"),
            "".join(redacted_jsonl).encode("utf-8"),
        ]

        assert telemetry_share._upload_log(str(telemetry_run["log_path"]), FIXTURE_REPO) == (
            f"shared {telemetry_run['run_id']}"
        )

        puts = [
            (argv, body)
            for argv, body in gh_requests(call_log)
            if argv[:len(_PUT)] == _PUT
        ]
        assert len(puts) == 2
        for (argv, body), payload in zip(puts, expected_payloads):
            assert argv[-2:] == ["--input", "-"]
            assert not any(
                argument.startswith(("content=", "message=", "sha="))
                for argument in argv
            )
            request = json.loads(body)
            assert set(request) == {"message", "content"}  # no sha: new file
            assert base64.b64decode(request["content"]) == payload
        assert manifest_path.read_bytes() == manifest_bytes
        assert log_path.read_bytes() == log_bytes

    @pytest.mark.parametrize("login", ("null", "a-b-c"))
    def test_json_looking_logins_are_raw_text(
        self, telemetry_run, monkeypatch, login
    ):
        # `--jq .login` prints raw text; these are valid GitHub usernames
        # that JSON-decoding would turn into a non-string or leave broken.
        fake, calls = _fake_run_gh(login=login)
        monkeypatch.setattr(telemetry_share, "_run_gh", fake)

        assert telemetry_share._upload_log(
            str(telemetry_run["log_path"]), FIXTURE_REPO
        ) == f"shared {telemetry_run['run_id']}"

        put_paths = _fake_put_paths(calls)
        assert put_paths and all(f"/contents/v1/{login}/" in path for path in put_paths)

    @pytest.mark.parametrize("login", ("", "{\"login\": \"x\"}"))
    def test_malformed_login_output_fails_closed(
        self, completed_run, monkeypatch, login
    ):
        fake, calls = _fake_run_gh(login=login)
        monkeypatch.setattr(telemetry_share, "_run_gh", fake)

        assert telemetry_share._upload_log(
            completed_run.log_path, FIXTURE_REPO
        ) == "skipped: upload failed (invalid login response)"
        assert _fake_put_paths(calls) == []

    def test_jsonl_failure_after_manifest_upload_reports_a_partial_share(
        self, telemetry_run, monkeypatch
    ):
        # The manifest is the unit of publication — the shared reader
        # measures a complete manifest fully without its JSONL — so once it
        # is remote the run IS shared and the outcome must say so.
        fake, calls = _fake_run_gh(fail_jsonl_put=True)
        monkeypatch.setattr(telemetry_share, "_run_gh", fake)

        outcome = telemetry_share._upload_log(
            str(telemetry_run["log_path"]), FIXTURE_REPO
        )

        assert outcome == (
            f"shared {telemetry_run['run_id']} (manifest only; jsonl upload "
            "failed: gh exited 1; ask Vlad for collaborator access)"
        )
        put_paths = _fake_put_paths(calls)
        assert [path.rsplit(".", 1)[-1] for path in put_paths] == ["json", "jsonl"]

    def test_every_request_pins_github_com_despite_gh_host(
        self, telemetry_run, tmp_path, monkeypatch
    ):
        # gh honors GH_HOST for any request without an explicit hostname —
        # routinely exported while working against a GitHub Enterprise
        # instance — which would resolve the login and the repository on the
        # wrong server. The pin must be on every request, not just the writes.
        monkeypatch.setenv("GH_HOST", "ghe.example.test")
        call_log = _install_gh_shim(tmp_path, monkeypatch, content_state="existing")

        assert telemetry_share._upload_log(str(telemetry_run["log_path"]), FIXTURE_REPO) == (
            f"shared {telemetry_run['run_id']}"
        )

        calls = gh_call_argv(call_log)
        assert len(calls) == 5  # login, two SHA lookups, two PUTs
        assert all(call[:len(_API)] == _API for call in calls)

    def test_permission_failure_cli_prints_safe_collaborator_hint(
        self, completed_run, tmp_path, monkeypatch, capsys
    ):
        private_stderr = "permission denied for secret-account@example.test token=private"
        fake, _calls = _fake_run_gh(fail_code=7, fail_stderr=private_stderr)
        monkeypatch.setattr(telemetry_share, "_run_gh", fake)
        _seed_consent(tmp_path)

        code, out, err = _run_cli(
            capsys, "upload-run", "--output-dir", completed_run.output_dir,
        )

        assert code == 0
        assert out == ""
        assert err == (
            "skipped: upload failed (gh exited 7; ask Vlad for collaborator access)\n"
        )
        assert private_stderr not in out
        assert private_stderr not in err

    def test_missing_gh_yields_one_skipped_line_and_exit_zero(
        self, completed_run, tmp_path, monkeypatch, capsys
    ):
        # Preserves the real `_run_gh`'s own except-OSError mapping, unlike
        # the fake-`_run_gh` tests above: patching `subprocess.run` (what
        # `_run_gh` calls) rather than `_run_gh` itself exercises that
        # mapping instead of bypassing it.
        def missing_gh(*_args, **_kwargs):
            raise FileNotFoundError("gh")

        monkeypatch.setattr(telemetry_share.subprocess, "run", missing_gh)
        _seed_consent(tmp_path)

        code, out, err = _run_cli(
            capsys, "upload-run", "--output-dir", completed_run.output_dir,
        )

        assert code == 0
        assert out == ""
        assert err == "skipped: upload failed (gh unavailable)\n"

    def test_timeout_yields_safe_skipped_outcome(
        self, completed_run, monkeypatch
    ):
        private_stderr = "secret-account@example.test token=private"

        def time_out(*_args, **_kwargs):
            raise subprocess.TimeoutExpired(
                cmd=["gh", "api"],
                timeout=telemetry_share.GH_TIMEOUT_SECONDS,
                stderr=private_stderr,
            )

        monkeypatch.setattr(telemetry_share.subprocess, "run", time_out)

        outcome = telemetry_share._upload_log(completed_run.log_path, FIXTURE_REPO)

        assert outcome == "skipped: upload failed (gh timed out)"
        assert private_stderr not in outcome

    def test_running_manifest_is_skipped(self, started_run, monkeypatch):
        monkeypatch.setattr(telemetry_share, "_run_gh", _unreachable_gh)

        assert telemetry_share._upload_log(started_run.log_path, FIXTURE_REPO) == (
            "skipped: run incomplete"
        )


class TestMaybeUpload:
    @pytest.mark.parametrize(
        ("sharing", "consent", "expected"),
        (
            ("disabled", "include", "skipped: sharing disabled"),
            ("unset", "include", "skipped: consent unset"),
            ("enabled", "unset", "skipped: repo consent unset"),
            ("enabled", "exclude", "skipped: repo excluded"),
            ("enabled", "include", "shared run-id"),
        ),
    )
    def test_each_consent_state_gates_correctly(
        self, started_run, tmp_path, monkeypatch, sharing, consent, expected
    ):
        started_run.finalize(step=11, phase="OUTPUT", title="Present Results")
        write_user_config(tmp_path / "xdg", {
            "telemetry": {"sharing": sharing, "repos": {FIXTURE_REPO: consent}},
        })

        if expected == "shared run-id":
            fake, calls = _fake_run_gh()
            monkeypatch.setattr(telemetry_share, "_run_gh", fake)
        else:
            monkeypatch.setattr(telemetry_share, "_run_gh", _unreachable_gh)

        assert telemetry_share.maybe_upload(started_run.output_dir) == expected
        if expected == "shared run-id":
            root = f"repos/{telemetry_share.REMOTE_REPO}/contents/v1/vlad/run-id"
            assert _fake_put_paths(calls) == [f"{root}.manifest.json", f"{root}.jsonl"]

    def test_consent_binds_to_the_recorded_run_identity_not_the_cwd(
        self, started_run, tmp_path, monkeypatch
    ):
        started_run.finalize(step=11, phase="OUTPUT", title="Present Results")
        cwd_repo = init_bare_repo(
            tmp_path / "other", "https://github.com/other/project.git"
        )
        monkeypatch.chdir(cwd_repo)
        monkeypatch.setattr(telemetry_share, "_run_gh", _unreachable_gh)
        telemetry_share.record_sharing("enabled")
        telemetry_share.record_repo("github.com/other/project", "include")

        assert telemetry_share.maybe_upload(started_run.output_dir) == "skipped: repo consent unset"

    def test_identity_less_run_fails_closed(self, tmp_path, monkeypatch):
        monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg-identity"))
        telemetry_share.record_sharing("enabled")

        outcome = telemetry_share.maybe_upload(str(tmp_path))

        assert outcome == "skipped: repository identity unavailable"


class TestRecordedRepo:
    def test_reads_the_runs_recorded_identity(self, started_run):
        assert telemetry_share.recorded_repo(started_run.output_dir) == "github.com/acme/widget"

    def test_missing_marker_reads_as_empty(self, tmp_path):
        assert telemetry_share.recorded_repo(str(tmp_path)) == ""


class TestCli:
    def test_set_repo_then_status_reports_sharing_and_repo_consent(self, tmp_path, capsys):
        # One `set-repo` then `status` sequence pins both: the config write
        # from a derived repo-path identity, and status reading it back.
        repo = init_bare_repo(tmp_path / "repo", "git@github.com:acme/widget.git")

        set_code, _set_out, _set_err = _run_cli(
            capsys, "set-repo", "--repo-path", str(repo), "include"
        )
        status_code, status_out, status_err = _run_cli(
            capsys, "status", "--repo-path", str(repo)
        )

        config_path = user_config_file(tmp_path / "xdg")
        assert set_code == 0
        assert json.loads(config_path.read_text(encoding="utf-8")) == {
            "telemetry": {"repos": {"github.com/acme/widget": "include"}},
        }
        assert status_code == 0
        assert status_out == "sharing=unset\nrepo=github.com/acme/widget consent=include\n"
        assert status_err == ""

    def test_status_reports_malformed_origin_as_unavailable(self, tmp_path, capsys):
        repo = init_bare_repo(tmp_path / "malformed-origin", "ssh://[bad/acme/widget.git")

        code, out, err = _run_cli(capsys, "status", "--repo-path", str(repo))

        assert code == 0
        assert out == "sharing=unset\nrepo=unavailable consent=unavailable\n"
        assert err == ""

    def test_set_sharing_then_status_reflects_it(self, capsys):
        set_code, _set_out, _set_err = _run_cli(capsys, "set-sharing", "enabled")
        status_code, status_out, _status_err = _run_cli(capsys, "status")

        assert set_code == 0
        assert status_code == 0
        assert status_out == "sharing=enabled\n"

    def test_set_repo_on_an_identity_less_repo_fails_with_guidance(self, tmp_path, capsys):
        repo = init_bare_repo(tmp_path / "no-origin")

        code, _out, err = _run_cli(capsys, "set-repo", "--repo-path", str(repo), "include")

        assert code == 2
        assert "no shareable identity" in err
        assert not user_config_file(tmp_path / "xdg").exists()

    def test_set_repo_output_dir_binds_to_the_recorded_run_identity(
        self, started_run, tmp_path, capsys
    ):
        code, _out, err = _run_cli(
            capsys, "set-repo",
            "--output-dir", started_run.output_dir, "include",
        )
        config_path = user_config_file(tmp_path / "xdg")

        assert code == 0, err
        assert json.loads(config_path.read_text(encoding="utf-8")) == {
            "telemetry": {"repos": {"github.com/acme/widget": "include"}},
        }


class TestPrunedRun:
    """Retention deletes run directories but never logs; ``--log`` reaches them."""

    @pytest.mark.parametrize(
        ("consent", "expected"),
        (
            ("include", "shared run-id\n"),
            ("unset", "skipped: repo consent unset\n"),
        ),
    )
    def test_upload_run_log_shares_a_pruned_run_under_the_same_consent_gates(
        self, completed_run, tmp_path, monkeypatch, capsys, consent, expected
    ):
        shutil.rmtree(completed_run.output_dir)
        write_user_config(tmp_path / "xdg", {
            "telemetry": {"sharing": "enabled", "repos": {FIXTURE_REPO: consent}},
        })
        fake, calls = _fake_run_gh()
        monkeypatch.setattr(telemetry_share, "_run_gh", fake)

        code, out, err = _run_cli(capsys, "upload-run", "--log", completed_run.log_path)

        assert (code, out, err) == (0, expected, "")
        root = f"repos/{telemetry_share.REMOTE_REPO}/contents/v1/vlad/run-id"
        uploaded = [f"{root}.manifest.json", f"{root}.jsonl"] if consent == "include" else []
        assert _fake_put_paths(calls) == uploaded

    def test_upload_run_on_a_pruned_directory_points_at_log(
        self, completed_run, tmp_path, monkeypatch, capsys
    ):
        shutil.rmtree(completed_run.output_dir)
        _seed_consent(tmp_path)
        monkeypatch.setattr(telemetry_share, "_run_gh", _unreachable_gh)

        code, out, err = _run_cli(
            capsys, "upload-run", "--output-dir", completed_run.output_dir,
        )

        assert (code, err) == (0, "")
        assert out == "skipped: run directory not found (upload a pruned run with --log)\n"

    def test_set_repo_and_status_log_bind_to_the_recorded_run_identity(
        self, completed_run, tmp_path, capsys
    ):
        shutil.rmtree(completed_run.output_dir)

        set_code, _set_out, set_err = _run_cli(
            capsys, "set-repo", "--log", completed_run.log_path, "include",
        )
        status_code, status_out, _status_err = _run_cli(
            capsys, "status", "--log", completed_run.log_path,
        )

        assert set_code == 0, set_err
        assert status_code == 0
        assert status_out == f"sharing=unset\nrepo={FIXTURE_REPO} consent=include\n"
