"""Side-effecting step orchestration for the review pipeline.

This module owns the per-step work that touches the world: subprocess
execution, the dependency-refresh safety precheck and the adaptive
briefing built from it, dispatch-plan persistence, and readiness-gated
materialization of the derived Markdown together with its outcome state.

``assemble_review_record()`` is the machine projection of the findings
ledger. Step 11 closes the run through a two-pass terminal publication
gate: settlement on the first pass, terminal publication on the second.
"""

import hashlib
import json
import os
import re
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

try:
    from .pipeline_contract import (
        AGENT_WAIT_GRACE_SECONDS,
        CONTEXT_GATHER_TIMEOUT,
        NOTHING_REVIEWABLE_STATE_KEY,
        REVIEW_RECORD_MD,
        SCRIPTS_DIR,
        _git_output,
        _host,
    )
    from .dispatch_status import (
        ORPHANED_FILES_KEY,
        DISPATCH_OVERRIDE,
        DISPATCHED_STATUSES,
        LOW_SIGNAL_DISPATCH_SIGNALS,
        OVERRIDE_REASON_KEY,
        PLANNER_STATUS_KEY,
        SKIPPED_OVERRIDE,
        SKIPPED_STATUSES,
        load_dispatch_plan,
    )
    from .dependency_refresh import (
        load_dependency_refresh_report,
        observe_tracked_worktree,
    )
    from .change_purpose import checks_settling, ledger_citations, undeclared_citations
    from . import agents_status
    from . import atomic_io
    from .atomic_io import atomic_write_json, atomic_write_text
    from .reviewer_lifecycle import (
        close_review_intake,
        review_paths,
        reviewer_markdown_path,
    )
    from .reviewer_names import derive_reviewer_name
    from .run_paths import artifact_path
    from .briefings import _render_file_review_section
    from .reconciliation_context import strip_severity_floor_markers
    from . import critic_adjustments
    from . import findings_save
    from . import manifest_sections
    from . import synthesis_lifecycle
    from .review_markdown import (
        materialize_markdown,
        render_markdown,
        render_review_body,
    )
    from .verdict_rules import NOT_APPLICABLE_VERDICT, publish_verdict
    from .workspace_setup import SETUP_TIMEOUT_SECONDS
except ImportError:
    _scripts_parent = str(Path(__file__).resolve().parent.parent)
    if _scripts_parent not in sys.path:
        sys.path.insert(0, _scripts_parent)
    from review.pipeline_contract import (
        AGENT_WAIT_GRACE_SECONDS,
        CONTEXT_GATHER_TIMEOUT,
        NOTHING_REVIEWABLE_STATE_KEY,
        REVIEW_RECORD_MD,
        SCRIPTS_DIR,
        _git_output,
        _host,
    )
    from review.dispatch_status import (
        ORPHANED_FILES_KEY,
        DISPATCH_OVERRIDE,
        DISPATCHED_STATUSES,
        LOW_SIGNAL_DISPATCH_SIGNALS,
        OVERRIDE_REASON_KEY,
        PLANNER_STATUS_KEY,
        SKIPPED_OVERRIDE,
        SKIPPED_STATUSES,
        load_dispatch_plan,
    )
    from review.dependency_refresh import (
        load_dependency_refresh_report,
        observe_tracked_worktree,
    )
    from review.change_purpose import checks_settling, ledger_citations, undeclared_citations
    from review import agents_status
    from review import atomic_io
    from review.atomic_io import atomic_write_json, atomic_write_text
    from review.reviewer_lifecycle import (
        close_review_intake,
        review_paths,
        reviewer_markdown_path,
    )
    from review.reviewer_names import derive_reviewer_name
    from review.run_paths import artifact_path
    from review.briefings import _render_file_review_section
    from review.reconciliation_context import strip_severity_floor_markers
    from review import critic_adjustments
    from review import findings_save
    from review import manifest_sections
    from review import synthesis_lifecycle
    from review.review_markdown import (
        materialize_markdown,
        render_markdown,
        render_review_body,
    )
    from review.verdict_rules import NOT_APPLICABLE_VERDICT, publish_verdict
    from review.workspace_setup import SETUP_TIMEOUT_SECONDS

from git_paths import decode_git_c_quoted_path


# Reserved marker for pipeline-created probe files. Nothing user-owned
# may carry it, which is what makes the step-11 residue sweep a safe,
# targeted delete instead of a tree-wide git reset/clean (forbidden:
# the reviewed repo is the user's live tree and may hold uncommitted work).
PROBE_MARKER = "pirategoat-probe"


def _is_normalized_relative_path(path):
    if not isinstance(path, str) or not path or os.path.isabs(path):
        return False
    return all(
        component not in ("", ".", "..") for component in path.split("/")
    )


# One spelling of the status arguments for both the step-3 snapshot and the
# step-11 comparison, so the two can never drift into reporting a format
# difference as a worktree change. `--untracked-files=all` is load-bearing:
# plain porcelain collapses an untracked directory into a single "?? dir/"
# entry without recursing, which would both coarsen the comparison and hide
# a probe file created inside a new directory from the sweep. Porcelain
# reports every path relative to the repository root regardless of where it
# is invoked, which is why both halves pin the root explicitly below.
_GIT_STATUS_ARGS = ["status", "--porcelain", "--untracked-files=all"]

# The usage capture correlates the main session transcript with every
# subagent transcript the run produced, so its cost scales with the JSONL
# the run wrote — tens of megabytes for a large review. A minute is
# generous for that parse and small enough that a hung capture cannot hold
# finalize open; the timeout expiring simply leaves the run unmeasured.
USAGE_SNAPSHOT_TIMEOUT = 60


def baseline_path(config, output_dir):
    """Resolve the cross-run review baseline outside the run directory."""
    target_dir = config.get("target_dir")
    if target_dir:
        return os.path.join(target_dir, ".branch-review-baseline.json")
    if config.get("mode") == "incremental":
        raise RuntimeError(
            "incremental review needs target_dir in caller configuration"
        )
    return str(artifact_path(output_dir, "worktree_baseline"))


# ---------------------------------------------------------------------------
# Dispatch Plan Persistence
# ---------------------------------------------------------------------------

def _preserve_initial_dispatch_plan(output_dir, plan):
    """Atomically preserve the planner baseline without blocking the review.

    Any prior baseline is removed first so a failed measurement write cannot
    make an older plan look like the current run's deterministic output.
    """
    initial_path = artifact_path(output_dir, "dispatch_plan_initial")
    try:
        try:
            os.remove(initial_path)
        except FileNotFoundError:
            pass

        initial_path.parent.mkdir(exist_ok=True)
        atomic_write_json(initial_path, plan)
    except (OSError, TypeError, ValueError):
        try:
            os.remove(initial_path)
        except OSError:
            pass


def _dispatch_adjustments(plan):
    """The orchestrator's overrides in the final plan, each beside the
    planner's status `dispatch_adjust.py` stamped when it overrode it, for
    the step-6 briefing to repeat."""
    return [
        {
            "name": a["name"],
            "status": a.get("status"),
            OVERRIDE_REASON_KEY: a.get(OVERRIDE_REASON_KEY),
            PLANNER_STATUS_KEY: a.get(PLANNER_STATUS_KEY),
            # The changed files a skip left with no reviewer; None when
            # dispatch_adjust.py could not measure them.
            ORPHANED_FILES_KEY: (
                list(a[ORPHANED_FILES_KEY])
                if isinstance(a.get(ORPHANED_FILES_KEY), list) else None
            ),
        }
        for a in plan.get("agents", [])
        if a.get("status") in (DISPATCH_OVERRIDE, SKIPPED_OVERRIDE)
    ]


# ---------------------------------------------------------------------------
# Subprocess Helper
# ---------------------------------------------------------------------------

def _run_subprocess(cmd, cwd=None, timeout=60):
    """Run a subprocess and return (stdout, success). Never raises."""
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, cwd=cwd, timeout=timeout)
        if r.returncode == 0:
            return r.stdout.strip(), True
        print(f"WARNING: {cmd[0]} exited {r.returncode}: {r.stderr[:200]}", file=sys.stderr)
        return r.stdout.strip(), False
    except (subprocess.TimeoutExpired, FileNotFoundError, OSError) as e:
        print(f"WARNING: {cmd[0]} failed: {e}", file=sys.stderr)
        return "", False


_FINDINGS_MD = artifact_path("", "review_findings_md").name


# What the step-10 briefing may point the decision critic at, best first.
# Existence decides, not a flag: the branch this replaced read a
# `report_synthesis_failed` key no writer under scripts/ ever set.
#
# The audience-facing report is deliberately NOT a candidate: it does not exist
# yet at step 10 — it is authored once at step 11, after this critic has
# run — and listing a file that cannot be there would make the fallback
# branch fire on every single run. The record is what the critic reads.
_CRITIC_SOURCE_CANDIDATES = (
    ("review_record", REVIEW_RECORD_MD),
    ("review_findings_md", _FINDINGS_MD),
    ("review_findings_json", critic_adjustments.FINDINGS_FILENAME),
)

# The complete output of one critic attempt. Step 10 removes this set before
# handing off a replacement, so every reader sees either the new attempt's
# snapshot or an honestly incomplete attempt — never the prior decision.
_CRITIC_OUTPUT_KEYS = (
    "critic_findings",
    "critic_adjustments",
    "critic_verdict",
)


def _record_findings_markdown(state, outcome):
    """Record the findings-render outcome AND its degradation flag together.

    Both render seams (step 9, step 11) call this. When they each did their
    own recording, step 11 updated the outcome but not the flag, so a
    step-9 failure that step 11 repaired left `findings_markdown_incomplete`
    standing — and that flag is a fact the step-10 briefing reads. Two
    writers of one paired fact is how the pair comes apart.
    """
    state["findings_markdown"] = outcome
    degradation = state.setdefault("degradation", {})
    if outcome["status"] == "complete":
        degradation.pop("findings_markdown_incomplete", None)
        if not degradation:
            state.pop("degradation", None)
    else:
        degradation["findings_markdown_incomplete"] = True


def _unusable_ledger_outcome(read) -> tuple:
    """The `(outcome, error)` a derived artifact reports for a ledger it never got.

    Absent is a measured zero: nothing was asked of the renderer, so
    nothing is missing, and the step-9 briefing's degraded branch routes
    the run to manual synthesis. Every other non-OK state is a ledger that
    exists and could not be used — one expected artifact, unwritten.

    Both derived artifacts report it identically because it is the same
    fact about the same read. Two spellings of this shape is how the
    findings render and the record once disagreed about whether a run had
    a ledger at all.
    """
    if read.status == critic_adjustments.FINDINGS_READ_ABSENT:
        return (
            {"ran": True, "written": 0, "expected": 0, "status": "complete"},
            None,
        )
    return (
        {"ran": True, "written": 0, "expected": 1, "status": "failed"},
        f"{critic_adjustments.FINDINGS_FILENAME} unreadable ({read.status})",
    )


def _render_findings_markdown(output_dir: str, read) -> tuple:
    """Render findings Markdown from the ledger this step already read.

    Returns ``(outcome, error)``: ``outcome`` mirrors the reviewer-Markdown
    vocabulary (``complete`` / ``failed``) with the same written/expected
    counts, and ``error`` is the exception text when the render failed.
    Never raises — a derived artifact that could not be rendered is a
    degradation to report, never a reason to abort a step.

    ``render_markdown`` is a pure function of the ledger dict, so the
    rendering cannot disagree with what the step read; the write is atomic,
    so a failed render leaves the previous file rather than a partial one.
    """
    if read.status != critic_adjustments.FINDINGS_READ_OK:
        return _unusable_ledger_outcome(read)
    outcome = {
        "ran": True, "written": 0, "expected": 1, "status": "complete",
    }
    try:
        atomic_write_text(
            artifact_path(output_dir, "review_findings_md"),
            render_markdown(read.findings),
        )
    except Exception as err:  # noqa: BLE001 — best-effort by design
        outcome["status"] = "failed"
        return outcome, str(err)
    outcome["written"] = 1
    return outcome, None


# ---------------------------------------------------------------------------
# Review Record Assembly
# ---------------------------------------------------------------------------

def _render_record_body(findings: dict) -> str:
    """The record's findings/checks body, stripped of prose floor markers.

    Byte-identical to what the findings Markdown shows for the same ledger
    (modulo the prose-marker strip), because it IS the same function. A
    second copy of these sections is how the two documents would
    eventually disagree about a finding.

    The strip runs on the RENDERED text rather than on a field-by-field
    copy of the ledger. A `Severity-floor:` restatement left in prose reads
    to the decision critic as an instruction not to demote, and demoting is
    the judgment the critic exists to make on its own — so the strip has to
    cover every field the renderer prints. Enumerating those fields is what
    made an omission possible; stripping the output cannot miss one. The
    structured floor survives: `render_review_body` writes it as
    `**Severity floor:** <severity>`, which the marker pattern
    (`Severity-floor:`, hyphenated) does not match. The findings ledger
    on disk is untouched — the reviewer keeps their own words.
    """
    return strip_severity_floor_markers(render_review_body(findings))


def _host_summary_phrase(entry):
    """One already-projected runtime host for the durable record."""
    return (
        f"{entry.get('name')} via {entry.get('source')} "
        f"({manifest_sections.host_identity_phrase(entry)})"
    )


def _dispatch_plan_summary(agents):
    """Counts for the record: how many rows were dispatched, skipped, and
    dispatched on no positive triage evidence. The last is read from the
    row's `signal`, never from its prose `reason` (dispatch_status.py's
    rule): the count used to search the reason for the word "conditional",
    so a reword zeroed it and a keyword dispatch whose reason said
    "conditional" inflated it.
    """
    return {
        "dispatched": sum(1 for a in agents if a.get("status") in DISPATCHED_STATUSES),
        "skipped": sum(1 for a in agents if a.get("status") in SKIPPED_STATUSES),
        "low_signal": sum(
            1 for a in agents
            if a.get("status") in DISPATCHED_STATUSES
            and a.get("signal") in LOW_SIGNAL_DISPATCH_SIGNALS
        ),
    }


def _render_run_notes(state: dict, hosts) -> str:
    """The run's own measurements and actions, which the ledger cannot carry.

    These facts live in pipeline state, except the hosts: `hosts` is the
    projection of the run's review-context host manifest, the same read
    bootstrap and telemetry make, so a step-3 handoff that re-resolves
    hosts after a dependency refresh is reflected here without a copy in
    state to keep in sync. An absent fact says so — "not requested" and "not
    recorded" are different from a measured clean result, and none of the
    three may be reported as either of the others.
    """
    lines = ["## Run notes", ""]

    precheck = state.get("dependency_refresh_precheck")
    if not isinstance(precheck, dict):
        lines.append("- Dependency refresh: not requested.")
    elif precheck.get("tracked_files_dirty") is True:
        lines.append(
            "- Dependency refresh: refused before execution because the "
            "tracked worktree was dirty."
        )
    elif precheck.get("tracked_files_dirty") is not False:
        lines.append(
            "- Dependency refresh: refused before execution because the "
            "tracked worktree state was unknown."
        )
    else:
        report = state.get("dependency_refresh_report")
        if not isinstance(report, dict):
            lines.append(
                "- Dependency refresh: requested but not recorded."
            )
        else:
            commands = report.get("commands")
            command_count = len(commands) if isinstance(commands, list) else 0
            lines.append(
                f"- Dependency refresh: {report.get('status')}; "
                f"{command_count} command(s) reported; final tracked files "
                f"dirty: {_tri_state(report.get('tracked_files_dirty'))}."
            )
            if report.get("superseded"):
                lines.append(
                    f"  Superseded {len(report['superseded'])} earlier "
                    f"report(s); the last one was `{report['superseded'][-1].get('status')}`."
                )

    summary = state.get("dispatch_plan_summary")
    if isinstance(summary, dict) and summary:
        lines.append(
            f"- Dispatch: {summary.get('dispatched', 0)} dispatched, "
            f"{summary.get('skipped', 0)} skipped "
            f"({summary.get('low_signal', 0)} low-signal)."
        )
    else:
        lines.append("- Dispatch: no plan summary recorded for this run.")

    if not isinstance(hosts, dict):
        lines.append("- Host context: not recorded.")
    else:
        runtime = [
            entry for entry in hosts.get("resolved") or []
            if isinstance(entry, dict) and entry.get("kind") == "runtime-host"
        ]
        if runtime:
            lines.append("- Host context: " + "; ".join(_host_summary_phrase(e) for e in runtime) + ".")
        else:
            lines.append("- Host context: no runtime host resolved.")
        unresolved = hosts.get("unresolved") or []
        if unresolved:
            lines.append(
                "- Unresolved hosts: "
                + ", ".join(f"{u.get('name')} ({u.get('reason', 'unknown')})" for u in unresolved)
                + "."
            )

    agents = state.get("agents")
    discarded_drafts = (
        agents.get("discarded_drafts") if isinstance(agents, dict) else None
    )
    if isinstance(discarded_drafts, list) and discarded_drafts:
        lines.append(
            "- Discarded reviewer drafts: "
            + ", ".join(discarded_drafts)
            + "."
        )

    warnings = state.get("dispatch_plan_warnings")
    if isinstance(warnings, list):
        for warning in warnings:
            lines.append(f"- ⚠ Dispatch warning: {warning}")

    lines.append(
        "- Reconciliation verification: "
        + manifest_sections.describe_reconciliation_verification(state)
    )

    return "\n".join(lines)


def _tri_state(value) -> str:
    """`true`/`false`/`unknown` — never a bare `None` printed as "None"."""
    if value is True:
        return "true"
    if value is False:
        return "false"
    return "unknown"


def _render_record_verdict_line(findings: dict, state: dict) -> str:
    """The record's closing verdict, stated at the layer that computed it.

    The ledger verdict is the only one derived from findings. The published
    layer is shown beside it through the one shared mapping, with the single
    override that can still change it named rather than left as a surprise
    at finalize.

    The caller hands over a ledger that passed `validate_findings_document`,
    so the verdict is present and in vocabulary. The branches that once
    rendered "none recorded" and "unrecognized at the published layer" are
    gone: they described states the reader had already rejected.
    """
    if findings["verdict"] == NOT_APPLICABLE_VERDICT:
        return (
            f"**Verdict — not applicable ({publish_verdict(NOT_APPLICABLE_VERDICT)} "
            "at the published layer).** No reviewer ran, so this run neither "
            "approves the change nor asks for changes."
        )
    ledger = findings["verdict"]
    line = (
        f"**Verdict — from the findings ledger: `{ledger}` "
        f"({publish_verdict(ledger)} at the published layer).** A critic "
        "ESCALATE overrides the published verdict to COMMENT at finalize; "
        "this line reports the ledger, the only verdict actually computed "
        "from findings."
    )
    verification = state.get("reconciliation_verification")
    if isinstance(verification, dict) and verification.get("status") == "unverified":
        line += (
            " Reconciliation is UNVERIFIED: no repository read by the "
            "reconciliator was observed (the read detector is not "
            "exhaustive), so the verified concerns above are not evidenced "
            "by its transcript and rest on the reviewers' own claims and "
            "the source snippets."
        )
    return line


def _table_cell(text):
    return " ".join(str(text or "").split()).replace("|", "\\|")


def _render_verify_items(state, findings):
    """The change purpose's Verify items and the ledger checks that settle
    each, or "" when the purpose declared none. Derived from the ledger,
    not the reconciliation context: this is what survived reconciliation
    and adjudication, which is what the critic is stress-testing."""
    items = (state.get("change_purpose_items") or {}).get("verify") or []
    if not items:
        return ""
    if findings["verdict"] == NOT_APPLICABLE_VERDICT:
        # Nothing could settle an item in a run no reviewer ran, so the
        # ordinary "unverified" reading would blame a review that never
        # happened; the items are what a human is left to check.
        lines = [
            "## Verify items", "",
            "*The claims the orchestrator said the change rests on. No "
            "reviewer ran, so this run checked none of them; they are left "
            "for a human.*", "",
            "| Item | Claim | Source |",
            "|---|---|---|",
        ]
        lines.extend(
            f"| {item['id']} | {_table_cell(item.get('text'))} | "
            f"{_table_cell(item.get('source') or 'no source')} |"
            for item in items
        )
        return "\n".join(lines)
    labelled = ledger_citations(findings)
    settled = checks_settling(items, labelled)
    lines = [
        "## Verify items", "",
        "*The claims the orchestrator said the verdict rests on, and the "
        "surviving checks and confirmed orchestrator notes that cite each. "
        "An item nobody settled is a claim the review rests on unverified.*", "",
        "| Item | Claim | Source | Settled by |",
        "|---|---|---|---|",
    ]
    for item in items:
        cites = settled.get(item["id"]) or []
        settled_by = (
            "; ".join(f"`{c['id']}` ({c['reviewer']})" for c in cites)
            if cites else "no surviving check or confirmed note — unverified"
        )
        marker = " (carried over)" if item.get("carried_over") else ""
        lines.append(
            f"| {item['id']}{marker} | {_table_cell(item.get('text'))} | "
            f"{_table_cell(item.get('source') or 'no source')} | {settled_by} |"
        )
    # A citation of an id the purpose never declared is the trace of a
    # renumbering after dispatch or a wrong-tier id; dropping it would
    # leave the real item reading as unverified with nothing to explain.
    for citation in undeclared_citations(items, labelled):
        lines.append("")
        lines.append(
            f"- `{citation['id']}` ({citation['reviewer']}) cites "
            f"{citation['cites']}, which the change purpose does not declare."
        )
    return "\n".join(lines)


def assemble_review_record(output_dir: str, state: dict, read) -> tuple:
    """Assemble the review record from the ledger and the run's own facts.

    Returns ``(outcome, error)`` in the same vocabulary the derived-Markdown
    renders use (``complete`` / ``failed`` with written/expected counts),
    and never raises: a record the pipeline could not assemble is a
    degradation to report, never a reason to abort a step.

    The caller's single `FindingsRead` decides ``expected``: a run that
    never reconciled asked nothing of the assembler, so it reports zero.

    Everything here is composed from renderers that already exist:
    ``render_review_body`` for the findings/checks body and
    ``_render_file_review_section`` for the file review, both byte-identical
    to what their own callers produce. The record's own new prose is three
    things — its header, the run notes, and the closing verdict line.

    The write is atomic, so a failed assembly leaves the previous record
    intact rather than replacing it with a half-built one.
    """
    if read.status != critic_adjustments.FINDINGS_READ_OK:
        return _unusable_ledger_outcome(read)
    outcome = {
        "ran": True, "written": 0, "expected": 1, "status": "complete",
    }
    findings = read.findings
    try:
        sections = [
            "# Review Record",
            "",
            f"*Assembled by the review pipeline from "
            f"`{critic_adjustments.FINDINGS_FILENAME}` "
            "and this run's own measurements. No agent writes or edits this "
            "file — it is the reference the audience-facing report must not "
            "contradict.*",
            "",
            # The one handle this rendering deliberately does not carry.
            # Findings are addressed by a canonical fN ledger `id`, and the
            # renderer this body shares with the findings Markdown titles
            # each finding rather than numbering it. Saying so here is what
            # keeps a reader — the decision critic above all — from
            # inventing a positional label ("F1") as a key: that exact
            # substitution once failed every adjustment in a REVISE batch
            # with "no finding with id 'F1'".
            "*Findings are keyed by the canonical fN `id` in "
            f"`{critic_adjustments.FINDINGS_FILENAME}` (`findings[].id`). "
            "There are no "
            "positional labels here, and a positional label is not a key "
            "anything can resolve.*",
            "",
            _render_record_body(findings).rstrip("\n"),
            "",
            _render_run_notes(
                state, manifest_sections.build_host_context_manifest(output_dir)
            ),
        ]
        verify_items = _render_verify_items(state, findings)
        if verify_items:
            sections.extend(["", verify_items])
        file_review = _render_file_review_section(
            state.get("file_review")
        )
        if file_review:
            sections.extend(["", file_review])
        sections.extend([
            "",
            "---",
            "",
            _render_record_verdict_line(findings, state),
            "",
        ])
        atomic_write_text(
            artifact_path(output_dir, "review_record"), "\n".join(sections)
        )
    except Exception as err:  # noqa: BLE001 — best-effort by design
        outcome["status"] = "failed"
        return outcome, str(err)

    outcome["written"] = 1
    return outcome, None


def _record_review_record(state, outcome):
    """Record the record-assembly outcome AND its degradation flag together.

    The same paired-fact discipline `_record_findings_markdown` follows for
    the findings render, and for the same reason: both assembly seams
    (step 9, step 11) write through here, so a step-9 failure that step 11
    repaired cannot leave a stale flag standing for a later reader.
    """
    state["review_record"] = outcome
    degradation = state.setdefault("degradation", {})
    if outcome["status"] == "complete":
        degradation.pop("review_record_incomplete", None)
        if not degradation:
            state.pop("degradation", None)
    else:
        degradation["review_record_incomplete"] = True


# ---------------------------------------------------------------------------
# Step Orchestration (side effects — subprocesses, file I/O)
# ---------------------------------------------------------------------------

def _dependency_refresh_safety_state():
    """Observe the tracked baseline that gates optional refresh actions."""
    try:
        repo_root = _git_output("rev-parse", "--show-toplevel")
        if not repo_root:
            repo_root = os.getcwd()
    except Exception:
        repo_root = os.getcwd()
    return observe_tracked_worktree(repo_root)


def _orchestrate_step_2(mode, config, state, context, output_dir):
    # Run workspace_setup.py to stash, record branch, checkout PR
    pr_number = config.get("pr_number", "")
    if pr_number:
        setup_cmd = [
            sys.executable, str(SCRIPTS_DIR / "workspace_setup.py"),
            "--pr-number", str(pr_number),
        ]
        stdout, ok = _run_subprocess(setup_cmd, timeout=SETUP_TIMEOUT_SECONDS)
        if ok and stdout:
            try:
                ws_result = json.loads(stdout)
                state["workspace"]["original_branch"] = ws_result.get("original_branch")
                state["workspace"]["stash_ref"] = ws_result.get("stash_ref")
                state["workspace_setup_result"] = ws_result
            except (json.JSONDecodeError, KeyError):
                state["workspace_setup_result"] = {"error": "Failed to parse script output"}
        else:
            state["workspace_setup_result"] = {
                "error": "workspace_setup.py failed or produced no output",
                "checkout_ok": False,
            }

    return context


# ---------------------------------------------------------------------------
# Worktree Hygiene
# ---------------------------------------------------------------------------

def _resolve_current_repo_root():
    """Absolute, symlink-resolved root of the repo containing CWD, or None.

    Repo identity is what makes the step-11 sweep safe: a baseline records
    the repo it measured and the sweep refuses to delete anywhere else.

    Named for the cwd it resolves, to stay distinct from
    ``context._resolve_repo_root(path)`` in this same package, which
    answers the same question for a path it is handed.
    """
    try:
        proc = subprocess.run(
            ["git", "rev-parse", "--show-toplevel"],
            capture_output=True, text=True, timeout=30,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    root = proc.stdout.strip()
    if not root:
        return None
    try:
        return os.path.realpath(root)
    except OSError:
        return None


def _git_status_lines(repo_root):
    """Porcelain status of `repo_root`, or None when git could not answer.

    Pinned to an explicit root with `git -C`, the same way dependency
    refresh's `observe_tracked_worktree()` pins its own probe,
    so the measurement never silently describes whatever repo the process
    happened to be standing in.
    """
    try:
        proc = subprocess.run(
            ["git", "-C", repo_root] + _GIT_STATUS_ARGS,
            capture_output=True, text=True, timeout=30,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    return [line for line in proc.stdout.splitlines() if line.strip()]


def _capture_worktree_baseline(output_dir):
    """Snapshot the reviewed worktree's git status for end-of-run hygiene.

    The snapshot records the repo root it measured, because step 11 will not
    delete anything unless the repo it is standing in then is provably the
    same one. Any failure yields no baseline file, so the comparison has
    nothing to read and reports hygiene "unknown" — never "clean" (zero !=
    unknown) — and, with no verified baseline, sweeps nothing.

    Limitation: `--untracked-files=all` still does not list ignored paths, so
    a probe written inside a gitignored directory is invisible to both the
    report and the sweep. Probes belong in non-ignored paths.
    """
    repo_root = _resolve_current_repo_root()
    if repo_root is None:
        return
    entries = _git_status_lines(repo_root)
    if entries is None:
        return
    payload = {
        "schema": 1,
        "captured_at": datetime.now(timezone.utc).isoformat(),
        "repo_root": repo_root,
        "entries": entries,
    }
    try:
        baseline_file = artifact_path(output_dir, "worktree_baseline")
        baseline_file.parent.mkdir(exist_ok=True)
        atomic_write_json(
            baseline_file, payload
        )
    except OSError:
        pass


def _capture_usage_snapshot(output_dir):
    """Capture the run's token usage into its pipeline artifact.

    A subprocess rather than an import on purpose: the measurement lives in
    `scripts/analysis/`, which already depends on `scripts/review/` for the
    telemetry and dispatch-status contracts. Importing it back here would
    close that loop and make the pipeline's finalize path depend on the
    analysis package's import graph.

    Returns the compact summary for the pipeline result, or None when the
    run has no snapshot to report.
    """
    _run_subprocess(
        [
            sys.executable,
            str(SCRIPTS_DIR.parent / "analysis" / "usage_snapshot.py"),
            "--output-dir", str(output_dir),
        ],
        timeout=USAGE_SNAPSHOT_TIMEOUT,
    )
    return _usage_summary(output_dir)


def _usage_summary(output_dir):
    """Compact token-usage projection for the pipeline result.

    Built from the manifest section rather than from the raw artifact, so
    both durable surfaces sanitize the snapshot exactly once and cannot
    disagree about what a usable measurement looks like.

    None means the run has no snapshot at all — the capture never ran,
    failed, or wrote something unreadable. A snapshot that ran and measured
    nothing is different: it reports its own "missing" availability with
    null totals, never zeros, so a consumer can tell an unmeasured run from
    a run measured at zero tokens.
    """
    section = manifest_sections.build_usage_manifest(str(output_dir))
    if section is None:
        return None
    totals = section["subagent_totals"] or {}
    counts = section["agents_measured"]

    def count(name):
        value = counts.get(name)
        return value if isinstance(value, int) else "?"

    return {
        "subagent_effective_input": totals.get("effective_input_tokens"),
        "subagent_output": totals.get("output_tokens"),
        "by_model": {
            model: {
                "eff_in": usage["effective_input_tokens"],
                "out": usage["output_tokens"],
            }
            for model, usage in section["usage_by_model"].items()
        },
        "agents_measured": f"{count('measured')}/{count('expected')}",
        # Both halves, never flattened: the subagent number is complete
        # evidence at finalize while the orchestrator's is partial by
        # construction, and a single flag could not say that.
        "availability": section["availability"],
        # The warrant behind "partial": False means the capture substituted
        # its own window bound because the run was still open, which is the
        # normal finalize case. A closed window whose orchestrator half is
        # still partial is the other story — damaged transcript evidence —
        # and a consumer cannot tell them apart without this.
        "window_closed": section["window"]["closed"],
        # Why nothing was measured, in the snapshot's own word; None when
        # it measured something. pirategoat-bot ignores this block.
        "reason": section["reason"],
    }


# A repository path as prose names one: at least one directory segment,
# including scoped segments, and a filename with one or more extensions.
# The boundaries prevent starting inside a URL or another path-shaped token;
# an optional :line suffix belongs to the prose reference, not the path.
# This is a token match, not a judgement: it finds paths the critic wrote,
# and the briefing says only that they are not in the diff.
_PROSE_PATH_RE = re.compile(
    r"(?<![\w@./:-])"
    r"((?:@?[\w.-]+/)+[\w-]+(?:\.[\w-]+)*\.[A-Za-z0-9]+)"
    r"(?::\d+)?"
    r"(?![\w@/-]|:|\.[\w-])"
)
_PROSE_URL_RE = re.compile(
    r'''https?://[^\s<>{}\[\]()`"'—–]+'''
)


def _critic_prose_paths_outside_diff(output_dir, changed_files):
    """Paths the critic's findings prose names that the diff does not hold.

    Run 6e6a's critic wrote a coverage sentence about files the review
    never reached and the report repeated it. The pipeline cannot judge
    prose, but it can list every path the prose names that is not in the
    diff, so the report author knows which statements are not facts of
    this review. None when the critic wrote no findings file.
    """
    path = artifact_path(output_dir, "critic_findings")
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return None
    changed = set(changed_files)
    url_spans = [match.span() for match in _PROSE_URL_RE.finditer(text)]
    return sorted(
        {
            match.group(1)
            for match in _PROSE_PATH_RE.finditer(text)
            if _is_prose_path(match.group(1))
            and not _names_changed_file(match.group(1), changed)
            and not any(
                match.start(1) < url_end and url_start < match.end(1)
                for url_start, url_end in url_spans
            )
        }
    )


def _is_prose_path(path):
    """A path-shaped token that can name a repository file.

    A relative prefix (`./`, `../`) is not a repository location, and a
    first segment with no letter (`3/4.5`) is a ratio, not a directory.
    """
    first = path.split("/", 1)[0]
    return first not in (".", "..") and re.search(r"[A-Za-z]", first) is not None


def _names_changed_file(path, changed):
    """True when the prose path names a changed file, in full or abbreviated.

    Critics abbreviate: `includes/class-wc-order.php` names
    `plugins/woocommerce/includes/class-wc-order.php` in the diff. An
    exact-membership test would report that file as outside the diff,
    which is a false fact, so a prose path counts as in-diff when it is
    a changed file or a trailing-segment suffix of one.
    """
    if path in changed:
        return True
    suffix = "/" + path
    return any(item.endswith(suffix) for item in changed)


def _reconciliation_verification(output_dir, read):
    """Compare claimed verified concerns with measured repository reads.

    Measure the reconciliator's own transcript through stdout mode so step 9
    cannot replace or reproject the durable usage snapshot. Missing evidence
    stays unmeasured; measured zero reads is unverified, never a save gate.
    An unmeasured count carries the candidate snapshot's `reason` (None
    when the snapshot gave none, gave one that is not a reason code
    (`manifest_sections.safe_usage_reason`), or could not be read), so the
    step-9 note can say why; the state reaches the review record, the
    critic's prompt and the manifest's `outcome`.
    """
    verified = None
    if read.status == critic_adjustments.FINDINGS_READ_OK:
        verified = manifest_sections.safe_nonnegative_int(
            read.findings.get("meta", {}).get("reconciliation", {}).get("verified_concern_count")
        )
    stdout, ok = _run_subprocess(
        [
            sys.executable,
            str(SCRIPTS_DIR.parent / "analysis" / "usage_snapshot.py"),
            "--output-dir", str(output_dir),
            "--stdout",
        ],
        timeout=USAGE_SNAPSHOT_TIMEOUT,
    )
    reads = None
    snapshot = None
    if ok and stdout:
        try:
            snapshot = json.loads(stdout)
        except json.JSONDecodeError:
            snapshot = None
        rows = snapshot.get("subagent_usage") if isinstance(snapshot, dict) else None
        for row in rows if isinstance(rows, list) else []:
            if isinstance(row, dict) and row.get("agent") == synthesis_lifecycle.RECONCILIATOR:
                reads = manifest_sections.safe_nonnegative_int(row.get("repository_reads"))
    status = "unmeasured" if reads is None else "unverified" if reads == 0 else "verified"
    reason = manifest_sections.safe_usage_reason(
        snapshot.get("reason") if isinstance(snapshot, dict) else None
    )
    return {
        "verified_concern_count": verified,
        "repository_reads": reads,
        "status": status,
        "reason": reason if status == "unmeasured" else None,
    }


def _check_worktree_hygiene(output_dir):
    """Compare current git status to the step-3 baseline; sweep probe residue.

    Writes and returns the run's worktree-hygiene evidence.

    Probe-removal evidence is cumulative within one run directory. Step 11
    has a report-handoff re-entry, and a successful first sweep necessarily
    makes the second observation clean; carrying the prior removed paths is
    what makes this mutating check idempotent at the publication boundary.
    Step 1's stale-artifact sweep removes this file before a new run.

    The sweep is gated on a verified baseline. The snapshot records the repo
    root it measured; this function resolves the root it is standing in now
    and deletes nothing unless both exist and name the same repo. No baseline
    means no delete, ever — removing files from a repo this run never
    measured would be acting on a filename alone, and a run directory reused
    across repos, or a process whose CWD moved, is exactly how that happens.
    An unverified pair reports "unknown", never "clean".

    Within a verified repo, only UNTRACKED files whose BASENAME carries
    PROBE_MARKER are deleted: the reserved name guarantees nothing
    user-owned can match it, matching on the basename keeps a marker-named
    *directory* from condemning the ordinary files inside it, and probes are
    new files by construction, so a tracked path carrying the marker is
    somebody's versioned work rather than residue. Everything else is
    reported untouched because it may be the user's — "changed during
    review" is informational, not blame. A targeted unlink is the only
    mutation this function makes; it never resets, cleans, stashes, or
    unstages, because the reviewed repo is the requester's live tree and may
    hold uncommitted work. A probe someone staged is therefore reported, not
    deleted.
    """
    hygiene_path = artifact_path(output_dir, "worktree_hygiene")
    hygiene_path.parent.mkdir(exist_ok=True)
    prior_removed = []
    prior_baseline_captured_at = None
    try:
        with open(hygiene_path, "r", encoding="utf-8") as f:
            prior = json.load(f)
        if isinstance(prior, dict) and prior.get("schema") == 1:
            removed = prior.get("probe_residue_removed")
            if isinstance(removed, list):
                prior_removed = [
                    path for path in removed
                    if _is_normalized_relative_path(path)
                ]
            captured = prior.get("baseline_captured_at")
            if isinstance(captured, str):
                prior_baseline_captured_at = captured
    except (FileNotFoundError, OSError, json.JSONDecodeError):
        pass

    result = {
        "schema": 1,
        "status": "unknown",
        "baseline_captured_at": None,
        "new_files": [],
        "changed_files": [],
        "probe_residue_removed": [],
    }
    baseline = None
    baseline_root = None
    baseline_captured_at = None
    baseline_path = artifact_path(output_dir, "worktree_baseline")
    if os.path.isfile(baseline_path):
        try:
            with open(baseline_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            entries = data.get("entries") if isinstance(data, dict) else None
            root = data.get("repo_root") if isinstance(data, dict) else None
            if isinstance(entries, list) and isinstance(root, str) and root:
                baseline = {e for e in entries if isinstance(e, str)}
                baseline_root = root
                captured = data.get("captured_at")
                baseline_captured_at = (
                    captured if isinstance(captured, str) else None
                )
        except (OSError, json.JSONDecodeError):
            baseline = None
            baseline_root = None
            baseline_captured_at = None

    # The identity gate. Everything below — the sweep included — happens
    # only inside the repo the baseline actually measured.
    current_root = _resolve_current_repo_root()
    verified_root = (
        current_root
        if current_root is not None and current_root == baseline_root
        else None
    )

    if verified_root is not None:
        current = _git_status_lines(verified_root)
        if current is not None:
            # Sweep probe residue first — a probe left behind by a dead agent
            # is pipeline-owned by construction of the reserved name, so
            # removing it also keeps it out of the comparison below, where it
            # would otherwise read as a foreign change. Porcelain format: two
            # status chars, a space, then the path, reported relative to the
            # repo root; `--untracked-files=all` lists every untracked file
            # individually, so a probe inside a directory that did not exist
            # at baseline is visible here instead of being hidden behind a
            # single "?? newdir/" entry. Git C-quotes any path carrying
            # bytes that need escaping (non-ASCII under core.quotePath's
            # default, control characters, quotes, leading/trailing
            # whitespace), so the printed text is not always the filename:
            # the shared decoder recovers the on-disk name, with
            # surrogateescape because an unlink must address the exact
            # bytes. A malformed quoted line decodes to None and fails
            # closed — reported as an ordinary entry below, never acted on.
            # Unquoted lines pass through byte-identical; in particular no
            # stripping happens, which would remap "probe.go " to a
            # different file.
            remaining = []
            for line in current:
                path, _was_quoted = decode_git_c_quoted_path(
                    line[3:], errors="surrogateescape"
                )
                abs_path = (
                    os.path.join(verified_root, path)
                    if path is not None
                    else None
                )
                if (
                    path is not None
                    and line[:2] == "??"
                    and PROBE_MARKER in os.path.basename(path)
                    # Defense in depth, and the one thing that stops a
                    # marker-named symlink to a directory from being
                    # unlinked: only regular files (and links to them) are
                    # residue.
                    and os.path.isfile(abs_path)
                ):
                    try:
                        os.remove(abs_path)
                    except OSError:
                        # Residue we could not remove is still residue:
                        # report it as an ordinary entry rather than
                        # claiming a sweep.
                        remaining.append(line)
                    else:
                        result["probe_residue_removed"].append(path)
                    continue
                remaining.append(line)
            current = remaining

            appeared = sorted(set(current) - baseline)
            result["new_files"] = [e for e in appeared if e.startswith("??")]
            result["changed_files"] = [
                e for e in appeared if not e.startswith("??")
            ]
            result["status"] = (
                "changed_during_review" if appeared else "clean"
            )
            # Only meaningful once the comparison actually happened: it dates
            # the snapshot the counts are relative to, so a reader looking at
            # an odd number can see how much review the window covers.
            result["baseline_captured_at"] = baseline_captured_at
    # An unverified pair, or a status run that failed, leaves the status at
    # its "unknown" default: with nothing to compare against, reporting
    # "clean" would publish an absent measurement as a measured zero.

    result["probe_residue_removed"] = list(dict.fromkeys(
        prior_removed + result["probe_residue_removed"]
    ))
    if (
        result["baseline_captured_at"] is None
        and result["probe_residue_removed"]
    ):
        result["baseline_captured_at"] = prior_baseline_captured_at

    try:
        # Git paths may contain surrogateescape code points for undecodable
        # bytes. ASCII JSON escapes preserve those path identities while
        # keeping the UTF-8 artifact write valid on every host.
        atomic_write_text(hygiene_path, json.dumps(result, indent=2))
    except OSError:
        # The in-process result still reaches step 11's pipeline result, so
        # an unwritable artifact costs the record, not the measurement.
        pass
    return result


def _previous_change_purpose(config, output_dir):
    """The previous run's change-purpose path from the incremental baseline,
    or None when there is no baseline, no recorded run, or no such file."""
    try:
        with open(baseline_path(config, output_dir), encoding="utf-8") as handle:
            baseline = json.load(handle)
    except (OSError, ValueError, RuntimeError):
        return None
    last_run_dir = baseline.get("last_run_dir") if isinstance(baseline, dict) else None
    if not isinstance(last_run_dir, str) or not last_run_dir:
        return None
    path = artifact_path(last_run_dir, "change_purpose")
    return str(path) if os.path.isfile(path) else None


def _orchestrate_step_3(mode, config, state, context, output_dir):
    context_path = artifact_path(output_dir, "review_context")

    # Run context.py to collect git context, PR metadata, etc.
    gather_cmd = [sys.executable, str(SCRIPTS_DIR / "context.py"),
                  "--output-dir", output_dir]
    if mode == "pr":
        pr_number = config.get("pr_number", "")
        if pr_number:
            gather_cmd.extend(["--pr-number", pr_number])
    else:
        gather_cmd.append("--branch")
        if mode == "incremental":
            gather_cmd.append("--incremental")
    git_range = config.get("git_range")
    if git_range:
        gather_cmd.extend(["--git-range", git_range])

    stdout, ok = _run_subprocess(gather_cmd, timeout=CONTEXT_GATHER_TIMEOUT)
    # Re-read context after context.py writes the boundary artifact.
    if os.path.isfile(context_path):
        try:
            with open(context_path) as f:
                context = json.load(f)
        except (json.JSONDecodeError, OSError):
            pass

    # Hydrate state from gathered context
    if context.get("has_unfetched_issues"):
        state["resolved_params"]["has_unfetched_issues"] = True
    # Store git range in resolved_params for downstream steps
    git = context.get("git", {})
    if git.get("git_range"):
        state["resolved_params"]["git_range"] = git["git_range"]

    # Trusted-branch dependency refresh — one tracked-state custody gate.
    # The interactive orchestrator decides whether and what to install.
    if config.get("refresh_dependencies"):
        state["dependency_refresh_precheck"] = _dependency_refresh_safety_state()

    if mode == "incremental":
        previous = _previous_change_purpose(config, output_dir)
        if previous:
            state["previous_change_purpose"] = previous

    # Baseline for the step-11 hygiene comparison. Taken at the end of
    # context gathering — the earliest point the run has a settled view of
    # the tree — so everything already there is recorded as the user's
    # pre-existing state, and everything that appears afterwards (the
    # orchestrator's own step-3 dependency refresh included) is measured
    # as having changed during the review rather than blamed on anyone.
    _capture_worktree_baseline(output_dir)

    return context


def _orchestrate_step_5(mode, config, state, context, output_dir):
    state["change_purpose_items"] = manifest_sections.read_change_purpose(output_dir)
    if config.get("refresh_dependencies"):
        try:
            report = load_dependency_refresh_report(output_dir)
        except Exception:
            report = None
        state["dependency_refresh_report"] = report

    # Run plan_dispatch.py to determine which agents to dispatch
    git = context.get("git", {})
    git_range = state.get("resolved_params", {}).get("git_range") or git.get("git_range", "")
    plan = None
    # Each attempt starts with no abstention, so no failure below (a plan
    # that does not load raises) can leave an earlier attempt's for step 11
    # to publish over a range that may have changed.
    state.pop(NOTHING_REVIEWABLE_STATE_KEY, None)
    critic_adjustments.retire_not_applicable(output_dir)
    state["dispatch_plan_summary"] = {}
    state["dispatch_plan_agents"] = []
    state["dispatch_plan_warnings"] = []
    if git_range:
        planner_cmd = [
            sys.executable, str(SCRIPTS_DIR / "plan_dispatch.py"),
            "--mode", mode,
            "--git-range", git_range,
            "--output-dir", output_dir,
            "--host", _host(config),
        ]
        changed_csv = git.get("changed_files_csv", "")
        if changed_csv:
            planner_cmd.extend(["--changed-files-list", changed_csv])
        # Pass review context for PR metadata triage (title, body, labels, branch, issues)
        ctx_path = artifact_path(output_dir, "review_context")
        if os.path.isfile(ctx_path):
            planner_cmd.extend(["--review-context", ctx_path])
        if config.get("quick"):
            planner_cmd.append("--quick")

        _stdout, ok = _run_subprocess(planner_cmd, timeout=60)

        # A malformed or unreadable plan raises on purpose; only a plan
        # that is not there reads as no plan.
        try:
            loaded = load_dispatch_plan(artifact_path(output_dir, "dispatch_plan"))
        except FileNotFoundError:
            loaded = None
        if loaded is not None:
            agents = loaded["agents"]
            state["dispatch_plan_summary"] = _dispatch_plan_summary(agents)
            # Store agent details for human-readable step 5 summary
            state["dispatch_plan_agents"] = [
                {
                    "name": a["name"],
                    "focus": a.get("focus", ""),
                    "status": a.get("status", ""),
                    "reason": a.get("reason", ""),
                }
                for a in agents
            ]
            # Surface coverage warnings (e.g. unrecognized source language).
            state["dispatch_plan_warnings"] = loaded.get("warnings", [])
            if ok:
                _preserve_initial_dispatch_plan(output_dir, loaded)
                plan = loaded

    # Only this attempt's plan may end the run: a plan the planner did not
    # just write is an earlier attempt's, over a range that may have changed.
    _settle_reviewability(config, state, context, output_dir, plan)

    return context


_NOISE_NAMES_SHOWN = 10


def _nothing_reviewable_reason(changed_files, total_files):
    """The run's skip reason, naming what changed when the context says."""
    if not total_files:
        return "No changed file is reviewable: the range changes no file."
    noun = "file" if total_files == 1 else "files"
    reason = (
        f"No changed file is reviewable: {total_files} changed {noun}, "
        "filtered as noise"
    )
    if changed_files:
        shown = ", ".join(changed_files[:_NOISE_NAMES_SHOWN])
        if len(changed_files) > _NOISE_NAMES_SHOWN:
            shown += f", … (+{len(changed_files) - _NOISE_NAMES_SHOWN} more)"
        reason += f" ({shown})"
    return reason + "."


def _settle_reviewability(config, state, context, output_dir, plan):
    """Record the run's abstention when this attempt's plan has no reviewer.

    `plan` is the plan the planner just wrote, or None. The run abstains
    only when its `scope_summary.reviewable_files`, the planner's count
    after noise filtering, is zero AND it dispatches no one: a reviewer
    that finds its own scope (a repo reviewer with no `applies_to`) still
    runs on a noise-only range, and `dispatch_adjust.py` refuses to revive
    a `no_domain_files` skip. An abstaining run ends here: the ledger
    records `not_applicable` and the router skips dispatch,
    reconciliation, the record step and the critic. Anything else is an
    ordinary review.
    """
    summary = plan.get("scope_summary") if isinstance(plan, dict) else None
    reviewable = summary.get("reviewable_files") if isinstance(summary, dict) else None
    if reviewable != 0 or any(
        agent["status"] in DISPATCHED_STATUSES for agent in plan["agents"]
    ):
        return
    git = context.get("git", {})
    changed = [
        path.strip()
        for path in git.get("changed_files_csv", "").split(",")
        if path.strip()
    ] or list(git.get("changed_files") or [])
    reason = _nothing_reviewable_reason(
        changed, summary.get("total_files", len(changed))
    )
    findings_save.save_not_applicable(
        output_dir, str(config.get("pr_number") or ""), reason
    )
    state[NOTHING_REVIEWABLE_STATE_KEY] = {"skip_reason": reason}


def _orchestrate_step_6(mode, config, state, context, output_dir):
    plan_path = artifact_path(output_dir, "dispatch_plan")
    if os.path.isfile(plan_path):
        try:
            plan = load_dispatch_plan(plan_path)
            dispatched = [
                {
                    "name": a["name"],
                    "domain": a.get("domain", ""),
                    # Adapter fields (present only for repo-contributed
                    # reviewers). Carried so step 6 can emit the ref-mode
                    # bootstrap command instead of a plain --agent call.
                    "adapter": a.get("adapter"),
                    "ref": a.get("ref"),
                    "label": a.get("label"),
                    "channel": a.get("channel"),
                    "execution": a.get("execution"),
                    "model": a.get("model"),
                    "scope_domains": a.get("scope_domains"),
                }
                for a in plan.get("agents", [])
                if a.get("status") in DISPATCHED_STATUSES
            ]
            state["dispatched_agents"] = dispatched
            state["dispatch_adjustments"] = _dispatch_adjustments(plan)
            # Recompute dispatch_plan_summary from final plan (post-override)
            all_agents = plan["agents"]
            state["dispatch_plan_summary"] = _dispatch_plan_summary(all_agents)
        # As in step 5: a malformed or unreadable plan raises; only a plan
        # removed since the existence check reads as no plan.
        except FileNotFoundError:
            state["dispatched_agents"] = []
    else:
        state["dispatched_agents"] = []

    return context


def _orchestrate_step_7(mode, config, state, context, output_dir):
    git = context.get("git", {})
    git_range = state.get("resolved_params", {}).get("git_range") or git.get("git_range", "")
    base_ref = git.get("base_ref", "main")

    head_sha, _ = _run_subprocess(["git", "rev-parse", "HEAD"])
    if not head_sha or len(head_sha) < 7:
        head_sha = "0000000"

    review_baseline_path = baseline_path(config, output_dir)
    review_count = 0
    if os.path.isfile(review_baseline_path):
        try:
            with open(review_baseline_path) as f:
                old = json.load(f)
            review_count = old.get("review_count", 0)
        except (json.JSONDecodeError, OSError):
            pass

    baseline = {
        "last_reviewed_sha": head_sha,
        "last_reviewed_at": datetime.now(timezone.utc).isoformat(),
        "review_type": mode,
        "review_count": review_count + 1,
        "base_ref": base_ref,
        "git_range_used": git_range or f"{head_sha}..HEAD",
        # Where this run's artifacts live, so the next incremental review
        # can point the orchestrator at this change purpose (plan C, item 12e).
        "last_run_dir": output_dir,
    }
    with open(review_baseline_path, "w") as f:
        json.dump(baseline, f, indent=2)

    return context


def _orchestrate_step_8(mode, config, state, context, output_dir):
    # Hard readiness gate: every dispatched agent must have finished
    # before reconciliation may start. A direct call, not a subprocess:
    # check_status() builds this exact dict internally, and the branch
    # this replaced spawned a Python interpreter to render that dict as a
    # human-readable table and then recovered the agent names by splitting
    # the table's lines on whitespace.
    try:
        status = agents_status.check_status(output_dir)
    except (FileNotFoundError, ValueError, OSError, json.JSONDecodeError) as exc:
        # Name the defect, not just the gate. A hand-edited dispatch plan
        # reaches here with the checker working exactly as designed, and a
        # bare "the checker failed" sent the reader after the wrong file.
        raise RuntimeError(
            f"reviewer status check failed ({exc}) — review intake "
            "remains open"
        ) from exc

    if not status["all_done"]:
        previous_waiting = state.get("waiting_on_agents", {})
        agent_timeout = status["timeout_seconds"]
        waiting = {
            "running": [
                agent["name"] for agent in status["agents"]
                if agent["status"] == "RUNNING"
            ],
            "not_dispatched": [
                agent["name"] for agent in status["agents"]
                if agent["status"] == "NOT_DISPATCHED"
            ],
            "agent_timeout_seconds": agent_timeout,
            "first_waiting_at": previous_waiting.get("first_waiting_at")
            or datetime.now(timezone.utc).isoformat(),
        }
        state["waiting_on_agents"] = waiting
        try:
            first_waiting = datetime.fromisoformat(waiting["first_waiting_at"])
            elapsed = (
                datetime.now(timezone.utc) - first_waiting
            ).total_seconds()
        except ValueError:
            elapsed = 0
        if elapsed < agent_timeout + AGENT_WAIT_GRACE_SECONDS:
            return context
    else:
        state.pop("waiting_on_agents", None)

    # Freeze exactly the dispatched reviewer identities before any consumer
    # renders or loads final JSON. Draft saving/finalization and this close
    # share the output-directory lock, so no draft can cross
    # this boundary after the status gate decides to proceed. The identities
    # come from the status gate itself: it already opened and validated the
    # dispatch plan to get here, and a run without one never reaches this
    # line.
    dispatched_names = status["dispatched_names"]
    try:
        intake_close = close_review_intake(output_dir, dispatched_names)
    except Exception as exc:
        raise RuntimeError(
            "review intake could not be closed — reconciliation inputs "
            "are not frozen"
        ) from exc
    review_intake = dict(intake_close)
    review_intake.pop("invalid_final_reviews", None)
    review_intake.pop("completed", None)
    state["review_intake"] = review_intake
    discarded_drafts = review_intake["discarded_drafts"]
    degradation = state.setdefault("degradation", {})
    if discarded_drafts:
        degradation["reviewer_drafts_discarded"] = True
    else:
        degradation.pop("reviewer_drafts_discarded", None)
        if not degradation:
            state.pop("degradation", None)

    # Materialize human-facing Markdown from every settled canonical JSON
    # after the status gate confirms readiness or its wait window elapses.
    reviewer_markdown = {
        "ran": True,
        "written": 0,
        "expected": 0,
        "status": "failed",
    }
    materialization_failed = False
    written_markdown = set()
    try:
        written_paths = materialize_markdown(output_dir)
        written_markdown = {
            os.path.abspath(os.fspath(path)) for path in written_paths
        }
    except Exception as err:  # noqa: BLE001 — best-effort by design
        materialization_failed = True
        print(
            f"reviewer markdown materialization failed: {err}",
            file=sys.stderr,
        )

    expected_markdown = {
        os.path.abspath(reviewer_markdown_path(
            output_dir, derive_reviewer_name(name)
        ))
        for name in dispatched_names
        if os.path.isfile(
            review_paths(output_dir, derive_reviewer_name(name)).final
        )
    }
    reviewer_markdown["written"] = len(written_markdown & expected_markdown)
    reviewer_markdown["expected"] = len(expected_markdown)
    if not materialization_failed:
        reviewer_markdown["status"] = (
            "complete"
            if expected_markdown <= written_markdown
            else "partial"
        )
    state["reviewer_markdown"] = reviewer_markdown
    degradation = state.setdefault("degradation", {})
    if reviewer_markdown["status"] == "complete":
        degradation.pop("reviewer_markdown_incomplete", None)
        if not degradation:
            state.pop("degradation", None)
    else:
        degradation["reviewer_markdown_incomplete"] = True

    cp_path = artifact_path(output_dir, "change_purpose")
    if os.path.isfile(cp_path):
        try:
            with open(cp_path) as f:
                state["change_purpose"] = f.read().strip()
        except OSError:
            pass
    state["change_purpose_items"] = manifest_sections.read_change_purpose(output_dir)

    git = context.get("git", {})
    git_range = state.get("resolved_params", {}).get("git_range") or git.get("git_range", "")
    if git_range and not state.get("change_purpose"):
        log_out, _ = _run_subprocess(["git", "log", "--format=%s", git_range])
        if log_out:
            state["commit_messages"] = log_out.strip().split("\n")

    # Narrowed to THIS run's dispatched set, and ordered by it. The
    # intake close classifies a wider population — the dispatched
    # names plus any draft a previous close discarded — so on a
    # resumed close an agent could otherwise stand under `completed`
    # while the `dispatched` list beside it, which the step-8 briefing
    # renders, never named it.
    completed_at_close = set(intake_close["completed"])
    state["agents"] = {
        "dispatched": dispatched_names,
        "completed": [
            name for name in dispatched_names
            if name in completed_at_close
        ],
        "discarded_drafts": discarded_drafts,
    }

    # Build reconciliation context (pre-gather all data for the reconciliator)
    recon_ctx_cmd = [
        sys.executable, str(SCRIPTS_DIR / "reconciliation_context.py"),
        "--output-dir", output_dir,
        "--git-range", git_range,
        "--changed-files", context.get("git", {}).get("changed_files_csv", ""),
    ]
    cp = state.get("change_purpose", "")
    if cp:
        recon_ctx_cmd.extend(["--change-purpose", cp])
    pr_id = config.get("pr_number", "")
    if pr_id:
        recon_ctx_cmd.extend(["--pr-id", str(pr_id)])
    # Always pass this run's dispatched set — the status gate proved a
    # dispatch plan exists, so the set is known even when it is empty. An
    # empty value means the plan ran and selected 0 agents (e.g. a docs-only
    # change), and tells reconciliation_context.py to load nothing rather
    # than scan for stale reviewer-directory finals.
    recon_ctx_cmd.extend(["--dispatched-agents", ",".join(dispatched_names)])
    _, ctx_ok = _run_subprocess(recon_ctx_cmd, timeout=30)
    recon_ctx_path = artifact_path(output_dir, "reconciliation_context")
    if not ctx_ok or not os.path.isfile(recon_ctx_path):
        raise RuntimeError(
            "reconciliation_context.py failed — cannot proceed to "
            "reconciliation without a valid context file. "
            f"Check stderr above. Expected: {recon_ctx_path}"
        )

    # Dispatch marker for the reconciliator — the last thing this step does
    # before its briefing tells the orchestrator to hand off. The LLM
    # performs the Task call, so the script cannot observe the agent's own
    # boot the way `agent/bootstrap.py` does for reviewers; this is the
    # dispatch-adjacent instant the script DOES own. Placed after the
    # context gate on purpose: a step that raises above never dispatched
    # anything, and a marker there would make a failed setup read as a
    # stalled agent. Best-effort — an unwritable marker costs a
    # measurement, never the review.
    synthesis_lifecycle.mark_dispatched(
        output_dir, synthesis_lifecycle.RECONCILIATOR
    )

    return context


def _load_plan_or_none(output_dir):
    """The run's dispatch plan, or None when no valid plan exists — every
    measurement taken from it is then unmeasured, not empty."""
    try:
        return load_dispatch_plan(artifact_path(output_dir, "dispatch_plan"))
    except (OSError, ValueError, json.JSONDecodeError):
        return None


def _plan_changed_files(plan):
    """The plan's noise-filtered file list, or None when it has none."""
    files = (plan or {}).get("changed_files")
    if not isinstance(files, list):
        return None
    return [path for path in files if isinstance(path, str)]


def _plan_override_orphans(plan):
    """Every changed file an override skip left with no reviewer, mapped to
    the skipped agents whose scope alone covered it, from what
    `dispatch_adjust.py` stamped; None without a plan."""
    if plan is None:
        return None
    orphans = {}
    for agent in plan.get("agents", []):
        if agent.get("status") != SKIPPED_OVERRIDE:
            continue
        for path in agent.get(ORPHANED_FILES_KEY) or []:
            if isinstance(path, str):
                orphans.setdefault(path, set()).add(agent["name"])
    return {path: sorted(names) for path, names in sorted(orphans.items())}


def _orchestrate_step_9(mode, config, state, context, output_dir):
    # First thing this step does: observe how the reconciliator's dispatch
    # ended. Step 9 is the next moment the SCRIPT re-enters after step 8's
    # briefing handed the agent off, so this is the earliest — and
    # therefore tightest — observation the run can take. What it records
    # is a completion, not this moment: `completed_at` in the artifact is
    # the findings ledger's mtime.
    # `finalize=False` — an agent with no artifact here is one this
    # observation caught mid-flight, which is not yet a stall.
    synthesis_lifecycle.observe(output_dir)

    # The step-8 completion path: the reconciliator has published
    # the findings ledger and nothing else. Findings Markdown is a
    # mechanical render of that ledger, owned by the pipeline — the report
    # this step is about to brief reads it, the step-10 critic falls back
    # to it, and finalize offers it as the report of last resort. Rendering
    # it here (rather than asking the agent to hand-write this projection) is
    # what makes those three consumers unable to read a stale artifact.
    read = critic_adjustments.read_findings_file(
        artifact_path(output_dir, "review_findings_json")
    )
    state["ledger_status"] = read.status
    findings_markdown, render_error = _render_findings_markdown(
        output_dir, read
    )
    if render_error:
        print(
            f"findings markdown materialization failed: {render_error}",
            file=sys.stderr,
        )
    _record_findings_markdown(state, findings_markdown)

    # Measure the three inline-coverage populations the record carries:
    # proof gaps, unverified claims, and files no reviewer's scope ever
    # contained. The third is why a file matching no domain (lockfile,
    # binary, dotfile) stops being invisible — it appears in none of the
    # per-agent buckets by construction. Measured here, from the run's own
    # durable artifacts, rather than read back out of the reconciliation
    # context: the reconciliator never used this measurement, so carrying
    # it through the context only gave a re-entered step a stale copy to
    # find. An absent CSV reaches the aggregator as the unmeasured case it
    # is — `unscoped_files` stays None rather than reading as a clean bill.
    changed_csv = context.get("git", {}).get("changed_files_csv", "")
    changed_files = [f.strip() for f in changed_csv.split(",") if f.strip()]
    plan = _load_plan_or_none(output_dir)
    state["file_review"] = manifest_sections.aggregate_file_review(
        output_dir, changed_files=changed_files,
        reviewable_files=_plan_changed_files(plan),
        override_orphans=_plan_override_orphans(plan),
    )
    state["reconciliation_verification"] = _reconciliation_verification(
        output_dir, read
    )

    # Assemble the record LAST, once the coverage populations are in state:
    # the record carries them, and assembling before they were loaded would
    # publish a record whose coverage section is silently empty on a run
    # that had gaps. Same best-effort contract as the findings render — a
    # record the pipeline could not assemble is a degradation the step-9
    # briefing reports, never an exception out of the step.
    record_outcome, record_error = assemble_review_record(
        output_dir, state, read
    )
    if record_error:
        print(
            f"review record assembly failed: {record_error}",
            file=sys.stderr,
        )
    _record_review_record(state, record_outcome)

    return context


def _orchestrate_step_10(mode, config, state, context, output_dir):
    # Observe BEFORE anything else this step does — the same first-thing
    # rule steps 9 and 11 follow — and here it is load-bearing twice over.
    #
    # 1. Step 10 is genuinely re-entered after a COMPLETED critic (the
    #    skip-decision block below says so in as many words: a rerun once
    #    the reconciled verdict escalates). Observing first closes that
    #    attempt's measurement before its outputs are retired below; the
    #    replacement dispatch then becomes the only current attempt.
    #
    # 2. It closes the REVISE window on the RECONCILIATOR. The
    #    orchestrator's adjudication is the one write that carries critic
    #    adjustments into the findings ledger, and it lands between step
    #    10 and step 11, so on a run whose step 9 never observed, finalize
    #    alone would read that write's mtime and fold the critic's phase
    #    into the reconciliator's duration. Reading here — before the
    #    critic is even dispatched, and on BOTH the dispatch and skip
    #    branches — captures the ledger while its mtime is still the
    #    reconciliator's own completion.
    synthesis_lifecycle.observe(output_dir)

    # Read reconciliation verdict for quick-mode critic skip decision,
    # through the ledger's one shared reader. Inline, this was a fifth
    # spelling of open/parse/use with the narrower `(JSONDecodeError,
    # OSError)` guard and an unconditional `.get()` behind it — so a
    # valid-JSON, non-object ledger (`[1, 2]`, `"hello"`, `5`) escaped the
    # guard and raised AttributeError out of step 10. Exactly the hole
    # `read_committed_proposal()` closed for the verdict files, one
    # artifact over. Any state but OK means no usable verdict to read.
    read = critic_adjustments.read_findings_file(
        artifact_path(output_dir, "review_findings_json")
    )
    state["ledger_status"] = read.status
    if read.status == critic_adjustments.FINDINGS_READ_OK:
        state["reconciliation_verdict"] = read.findings["verdict"]
    elif read.status != critic_adjustments.FINDINGS_READ_ABSENT:
        state["reconciliation_verdict"] = ""

    # Which artifact the decision critic can actually be pointed at, best
    # first. briefings.py is pure, so the filesystem question is answered
    # here and travels in state — as the filename, because the filename is
    # the whole answer. The dict this replaced carried three more keys the
    # briefing derived its target from a second time, and one of them
    # (`render_incomplete`) restated a degradation flag already in state.
    state["critic_source"] = next(
        (
            name for key, name in _CRITIC_SOURCE_CANDIDATES
            if os.path.isfile(artifact_path(output_dir, key))
        ),
        None,
    ) if read.status == critic_adjustments.FINDINGS_READ_OK else None

    # Record critic skip decision for telemetry.
    # Clear any stale decision first (step 10 may be rerun after the
    # findings ledger's verdict leaves critic_adjustments.QUICK_MODE_SKIP_VERDICTS).
    state.setdefault("step_decisions", {}).pop("10", None)
    recon_verdict = state.get("reconciliation_verdict", "")
    should_skip = critic_adjustments.quick_mode_skips_critic(config, recon_verdict)
    if should_skip:
        reason = f"quick mode + reconciliation verdict: {recon_verdict}"
        state["step_decisions"]["10"] = {
            "critic_skipped": True,
            "reason": reason,
        }

    # A step-10 re-entry starts a new critic decision, including the
    # pipeline-owned quick skip. Retire the whole prior attempt under the
    # same lock as the next marker/snapshot so a failed replacement cannot
    # leave an old verdict readable as the new result.
    with atomic_io.output_dir_lock(output_dir):
        for key in _CRITIC_OUTPUT_KEYS:
            try:
                os.unlink(artifact_path(output_dir, key))
            except FileNotFoundError:
                pass
        try:
            os.unlink(synthesis_lifecycle.marker_path(
                output_dir, synthesis_lifecycle.DECISION_CRITIC
            ))
        except FileNotFoundError:
            pass

        if should_skip:
            # The PIPELINE records its own skip. This used to be an
            # instruction in the step-10 briefing — the orchestrator was
            # told to transcribe a verdict for a decision the pipeline had
            # already made — so a run whose orchestrator stopped short left
            # no verdict artifact at all, indistinguishable at finalize
            # from a critic that ran and crashed. A fact the pipeline knows
            # is a fact the pipeline writes, and that separation is what
            # lets finalize read a missing artifact beside a dispatch
            # marker as the real degradation it is.
            critic_adjustments.write_critic_verdict(
                output_dir,
                critic_adjustments.CRITIC_VERDICT_SKIPPED,
                critic_adjustments.empty_proposal(),
            )
        else:
            synthesis_lifecycle.mark_dispatched(
                output_dir, synthesis_lifecycle.DECISION_CRITIC
            )

    return context


_STEP_11_DEGRADATION_CODES = frozenset({
    "critic_adjudication_missing",
    "critic_unavailable_after_dispatch",
    "critic_adjustment_inspection_failed",
    "findings_markdown_render_failed",
    "review_record_assembly_failed",
    "probe_residue_swept",
    "findings_missing",
    "ledger_verdict_unusable",
})
_PROBE_RESIDUE_DISCRIMINATOR_PREFIX = "paths-sha256:"


def _degradation_identity(record):
    return record["code"], record.get("discriminator")


def _valid_degradation_discriminator(code, discriminator):
    """Accept only the discriminator shape owned by one known producer."""
    if code != "probe_residue_swept":
        return discriminator is None
    if not isinstance(discriminator, str) or not discriminator.startswith(
        _PROBE_RESIDUE_DISCRIMINATOR_PREFIX
    ):
        return False
    return _valid_sha256(
        discriminator[len(_PROBE_RESIDUE_DISCRIMINATOR_PREFIX):]
    )


def _record_step_11_degradation(
    records, code, message, discriminator=None,
):
    """Record one degradation by stable producer identity, first message."""
    if not isinstance(code, str) or code not in _STEP_11_DEGRADATION_CODES:
        raise ValueError(f"unknown step-11 degradation code: {code}")
    if not isinstance(message, str) or not message:
        raise ValueError("step-11 degradation message must be non-empty")
    if not _valid_degradation_discriminator(code, discriminator):
        raise ValueError("invalid step-11 degradation discriminator")
    identity = (code, discriminator)
    record = {"code": code, "message": message}
    if discriminator is not None:
        record["discriminator"] = discriminator

    # Probe residue is one cumulative fact, not one event per finalize pass.
    # Replace it in place as the swept set grows so public prose reports only
    # the current total and its position among other degradation facts stays
    # stable across re-entry.
    if code == "probe_residue_swept":
        matching = [
            index for index, existing in enumerate(records)
            if existing.get("code") == code
        ]
        if matching:
            records[matching[0]] = record
            for index in reversed(matching[1:]):
                del records[index]
            return

    if any(_degradation_identity(record) == identity for record in records):
        return
    records.append(record)


def _valid_degradation_records(value):
    """Validate the private record collection as one provenance unit."""
    if not isinstance(value, list):
        return []
    for record in value:
        if not isinstance(record, dict):
            return []
        if set(record) - {"code", "message", "discriminator"}:
            return []
        if not (
            isinstance(record.get("code"), str)
            and record["code"] in _STEP_11_DEGRADATION_CODES
            and isinstance(record.get("message"), str) and record["message"]
        ):
            return []
        if not _valid_degradation_discriminator(
            record["code"], record.get("discriminator")
        ):
            return []
    return value


def _merge_step_11_degradation_records(state, current_records):
    """Carry step-11 degradations across handoff by stable identity.

    The public ``degradation_notes`` and the legacy private string list are
    presentation prose, not provenance, so neither is an inheritance source.
    A malformed private record collection is ignored as a whole.
    """
    prior_records = _valid_degradation_records(
        state.get("step_11_degradation_records")
    )
    merged = []
    for record in [*prior_records, *current_records]:
        _record_step_11_degradation(
            merged,
            record["code"],
            record["message"],
            record.get("discriminator"),
        )
    return merged


def _degradation_messages(records):
    return [record["message"] for record in records]


def _degradation_identities(records):
    identities = []
    for record in records:
        identity = {"code": record["code"]}
        if record.get("discriminator") is not None:
            identity["discriminator"] = record["discriminator"]
        identities.append(identity)
    return identities


def _sha256_bytes(payload):
    return hashlib.sha256(payload).hexdigest()


def _probe_residue_provenance(paths):
    """Return stable private provenance for cumulative swept repo paths."""
    normalized = []
    for path in paths:
        if not _is_normalized_relative_path(path):
            raise ValueError("probe residue provenance requires normalized paths")
        normalized.append(path)
    normalized = sorted(set(normalized))
    encoded = json.dumps(
        normalized, ensure_ascii=True, separators=(",", ":"),
    ).encode("utf-8")
    return {
        "count": len(normalized),
        "discriminator": (
            _PROBE_RESIDUE_DISCRIMINATOR_PREFIX + _sha256_bytes(encoded)
        ),
    }


def _artifact_source_identity(path):
    """Return a content identity that distinguishes absence from bytes."""
    try:
        with open(path, "rb") as artifact:
            payload = artifact.read()
    except FileNotFoundError:
        return {"status": "absent", "sha256": None}
    except OSError:
        return {"status": "unreadable", "sha256": None}
    return {"status": "present", "sha256": _sha256_bytes(payload)}


def _report_source_fingerprint(
    output_dir, findings_status, status, verdict, verdict_source,
    critic_verdict, degradation_records,
):
    """Bind source bytes to settled facts and stable degradation identities."""
    source = {
        "review_record": _artifact_source_identity(
            artifact_path(output_dir, "review_record")
        ),
        "review_findings": {
            **_artifact_source_identity(
                artifact_path(output_dir, "review_findings_json")
            ),
            "read_status": findings_status,
        },
        "terminal_facts": {
            "status": status,
            "verdict": verdict,
            "verdict_source": verdict_source,
            "critic_verdict": critic_verdict,
            "degradation_identities": _degradation_identities(
                degradation_records
            ),
        },
    }
    encoded = json.dumps(
        source, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
    ).encode("utf-8")
    return _sha256_bytes(encoded)


def _valid_sha256(value):
    return (
        isinstance(value, str)
        and len(value) == 64
        and all(char in "0123456789abcdef" for char in value)
    )


def _bind_report_handoff(state, report_path, source_fingerprint):
    """Decide whether this report is bound to the current settlement."""
    prepared = state.get("prepared_report_source_fingerprint")
    if not _valid_sha256(prepared):
        prepared = None

    report_identity = _artifact_source_identity(report_path)
    report_digest = report_identity["sha256"]
    stale_digest = state.get("stale_report_digest")
    if not _valid_sha256(stale_digest):
        stale_digest = None
        state.pop("stale_report_digest", None)

    if report_digest is None:
        state["prepared_report_source_fingerprint"] = source_fingerprint
        state["report_handoff_status"] = (
            "report_missing"
            if report_identity["status"] == "absent"
            else "report_unreadable"
        )
        return True

    if prepared is None:
        state["prepared_report_source_fingerprint"] = source_fingerprint
        state["stale_report_digest"] = report_digest
        state["report_handoff_status"] = "unbound_report"
        return True

    if prepared != source_fingerprint:
        state["prepared_report_source_fingerprint"] = source_fingerprint
        state["stale_report_digest"] = report_digest
        state["report_handoff_status"] = "source_changed"
        return True

    if stale_digest == report_digest:
        state["report_handoff_status"] = "stale_report_unchanged"
        return True

    state.pop("stale_report_digest", None)
    state["report_handoff_status"] = "published"
    return False


def _orchestrate_step_11(mode, config, state, context, output_dir):
    # Synthesis-agent lifecycle, adjudicated FIRST and for a hard ordering
    # reason: finalize itself may recover an apply to the findings ledger,
    # and that write moves the mtime this measurement
    # reads as the reconciliator's
    # completion. Observing after that write would report the
    # reconciliator as having finished at finalize time — the run's whole
    # wall clock instead of its synthesis phase.
    #
    # The guarantee is a chain, not this one placement. Steps 9, 10, and
    # 11 each observe before doing anything else, and every observation
    # carries an already-completed row forward verbatim, so the recorded
    # completion is always the EARLIEST evidence any step saw:
    #   step 9  — reads the findings ledger straight out of the
    #             reconciliator's own write.
    #   step 10 — reads it again before the critic is dispatched, which
    #             is what covers a run whose step 9 never observed: the
    #             orchestrator's REVISE settlement lands on that ledger
    #             between step 10 and here, and without step 10's
    #             reading finalize would fold the critic's phase into the
    #             reconciliator's duration.
    #   step 11 — this call, which adds the critic's own completion and
    #             is the last chance to observe before finalize writes.
    #
    # `finalize=True` is the stall adjudication: both agents run in the
    # orchestrator's foreground, so nothing here can interrupt one — the
    # policy is report, never kill. A marker with no completion artifact
    # at this point records `stalled: true` and how long the stall had
    # lasted, which is the artifact a hung run previously never produced.
    synthesis_lifecycle.observe(output_dir, finalize=True)

    # Read critic verdict from file (written by the orchestrator at step 10
    # when the critic ran, by the pipeline itself on the quick skip), through
    # critic_adjustments.py's own presentation wrapper — one parser and
    # one SKIPPED/missing → "unavailable" mapping, shared with (and kept
    # in sync with) the raw reader `adjudicate()`'s gate uses.
    state["critic_verdict"] = critic_adjustments.critic_verdict_for_state(
        output_dir
    )

    critic_verdict = state["critic_verdict"]

    changed_csv = context.get("git", {}).get("changed_files_csv", "")
    state["critic_prose_paths_outside_diff"] = _critic_prose_paths_outside_diff(
        output_dir,
        [f.strip() for f in changed_csv.split(",") if f.strip()],
    )

    findings_path = artifact_path(output_dir, "review_findings_json")
    # The step's one read of the ledger, and therefore its one authority on
    # whether a ledger exists. Everything below asks this result, never the
    # filesystem a second time.
    read = critic_adjustments.read_findings_file(findings_path)
    degradation_records = []

    # Critic-absence honesty, keyed on the DISPATCH MARKER and the usable
    # verdict — never on whether some file exists.
    #
    # `critic_verdict_for_state()` collapses a missing verdict file and an
    # explicit SKIPPED into "unavailable": the right presentation for
    # pirategoat-bot, which shows either as "not cross-validated", but it
    # cannot tell a critic that was never dispatched from one that was
    # dispatched and said nothing usable. The marker is what separates
    # them, and only the second is a degradation — quick mode skipping the
    # critic is the pipeline working as designed (its SKIPPED record is
    # pipeline-written, and that branch writes no marker), while a
    # dispatched critic with no usable verdict is a run that lost its
    # stress test.
    #
    # Checking `critic_verdict` rather than the artifact's existence is
    # what makes this honest in BOTH directions. An artifact check degrades
    # the orchestrator that stopped short and stays silent for the one that
    # dutifully recorded a SKIPPED stand-in for a crashed critic — rewarding
    # the compliant run for hiding the same lost stress test. Both rows of
    # that table are the same fact, so both land here. (The step-10
    # briefing no longer asks for that stand-in either.)
    critic_dispatched = os.path.isfile(synthesis_lifecycle.marker_path(
        output_dir, synthesis_lifecycle.DECISION_CRITIC
    ))
    if critic_dispatched and critic_verdict == "unavailable":
        _record_step_11_degradation(
            degradation_records,
            "critic_unavailable_after_dispatch",
            "critic was dispatched but produced no verdict"
        )

    # Report whether the critic's proposal was ever adjudicated. Step 10's
    # briefing, for a REVISE or a STAND that carries wording corrections,
    # has the orchestrator probe each entry and submit
    # its verified/refuted claims through `adjudicate`, which is the one and
    # only writer that carries them into the ledger. Any orchestrator — bot
    # or interactive — can stop short of that (a crash, an early return, a
    # main orchestrator that skips ahead), and a ledger published without
    # the adjustments the critic asked for is a real degradation the run
    # must say out loud. Step 11 does not adjudicate on the orchestrator's
    # behalf: an unprobed batch applied here would publish "not_checked"
    # decisions nobody chose.
    if (
        read.status != critic_adjustments.FINDINGS_READ_ABSENT
        and critic_verdict in critic_adjustments.PROPOSAL_VERDICTS
    ):
        try:
            proposal_state = critic_adjustments.adjudication_state(output_dir)
        except (ValueError, OSError, json.JSONDecodeError) as err:
            _record_step_11_degradation(
                degradation_records,
                "critic_adjustment_inspection_failed",
                f"critic adjustment inspection failed: {err}",
            )
        else:
            if proposal_state == "pending":
                _record_step_11_degradation(
                    degradation_records,
                    "critic_adjudication_missing",
                    f"critic {critic_verdict} proposal was never adjudicated; "
                    "the ledger is published without its adjustments",
                )

    # Re-render the derived artifacts from the FINAL ledger — immediately
    # after the adjustments landed and before anything else reads them, so
    # every downstream consumer in this function and in step 11's briefing
    # sees the ledger the run actually publishes. This is the seam that
    # closes the field-proven staleness: every critic REVISE used to leave
    # the hand-written Markdown showing pre-adjustment severities while
    # the JSON showed post-adjustment ones.
    #
    # The review record matters most here. It is what the step-11 briefing
    # tells the orchestrator to author the report from, and the report is
    # the run's whole audience-facing output — a record still describing
    # the pre-critic ledger would be a post-critic report built on
    # pre-critic facts.
    #
    # Both are best-effort by construction: a render failure is a
    # degradation note, never an exception out of finalize, and never a
    # faked file.
    findings_markdown, render_error = _render_findings_markdown(
        output_dir, read
    )
    _record_findings_markdown(state, findings_markdown)
    if render_error:
        _record_step_11_degradation(
            degradation_records,
            "findings_markdown_render_failed",
            f"{_FINDINGS_MD} render failed: {render_error}"
        )
    record_outcome, record_error = assemble_review_record(
        output_dir, state, read
    )
    _record_review_record(state, record_outcome)
    if record_error:
        _record_step_11_degradation(
            degradation_records,
            "review_record_assembly_failed",
            f"{REVIEW_RECORD_MD} assembly failed: {record_error}"
        )

    # Hygiene: the reviewed repo is the requester's live working tree, so
    # finalize accounts for what the run left in it. The sweep runs here
    # rather than nowhere because a probe that outlived the command that
    # created it is pipeline-owned litter; everything else is reported and
    # left alone, since it may be the requester's own work.
    hygiene = _check_worktree_hygiene(output_dir)
    # Measured hygiene rides the pipeline result as data; an unmeasured run
    # carries null rather than a zeroed summary, so a consumer can never
    # read "nothing was measured" as "nothing happened".
    hygiene_summary = None
    if hygiene.get("status") != "unknown":
        hygiene_summary = {
            "status": hygiene.get("status"),
            "new_files": len(hygiene.get("new_files", [])),
            "changed_files": len(hygiene.get("changed_files", [])),
            "probe_residue_removed": len(
                hygiene.get("probe_residue_removed", [])
            ),
            "baseline_captured_at": hygiene.get("baseline_captured_at"),
        }
    # Only the sweep degrades the run. A requester editing their own tree
    # during a review is routine, and `status` is a bot contract that has to
    # keep meaning "the review pipeline underperformed" — spending it on
    # someone else's ordinary keystrokes would teach every consumer to
    # ignore it. Swept residue is different in kind: it is a pipeline
    # participant breaking the rule that a probe is created, run, and
    # deleted by the same command.
    if hygiene.get("probe_residue_removed"):
        probe_provenance = _probe_residue_provenance(
            hygiene["probe_residue_removed"]
        )
        _record_step_11_degradation(
            degradation_records,
            "probe_residue_swept",
            f"probe residue swept at finalize: "
            f"{probe_provenance['count']} file(s) — a probe should be "
            "deleted in the same command that created it",
            probe_provenance["discriminator"],
        )
    # "unknown" is silent by construction now: with no verified baseline
    # nothing was swept and nothing was compared, so there is no outcome to
    # report — only the absence of one, which `worktree_hygiene: null` here,
    # the hygiene artifact, and the run manifest's `worktree_hygiene` section
    # already state.

    # What the review cost, captured while the evidence still exists. Every
    # subagent transcript is closed by now, so their usage is completely
    # measurable; the orchestrator is measuring its own still-open session
    # and says so. A failed or absent capture is silent for the same reason
    # hygiene "unknown" is: every run older than this feature has no
    # snapshot, and a run whose session files are gone has nothing to
    # measure, so a legacy-normal absence must never spend the `status` field.
    usage_summary = _capture_usage_snapshot(output_dir)

    # The audience-facing report is the terminal handoff, not a best-effort
    # projection. On the first pass it is expected to be absent: settlement
    # above prepares the state and the briefing asks the orchestrator to
    # author it. Only a re-entered step 11 may publish the terminal result,
    # and that result points at this exact file — never the review record or
    # findings Markdown as a fallback. pirategoat-bot treats the result's
    # existence as "complete" during resume discovery and then reads the
    # report verbatim, so publishing those two facts separately creates an
    # unrecoverable run.
    report_path = str(artifact_path(output_dir, "review_report"))
    if read.status == critic_adjustments.FINDINGS_READ_ABSENT:
        _record_step_11_degradation(
            degradation_records,
            "findings_missing",
            f"{critic_adjustments.FINDINGS_FILENAME} was absent during "
            "step 11 settlement"
        )

    # The published verdict is DERIVED from the findings ledger, not
    # transcribed. It used to travel LLM → review-verdict.json → here, with
    # a Rule 23 sync writing it back over the ledger's own verdict; a run
    # whose orchestrator wrote COMMENT above a ledger holding a critical
    # finding published COMMENT, and the sync then made the ledger agree
    # with the transcription rather than the other way round. Deriving
    # removes the transcription step entirely: the ledger is the only
    # artifact whose verdict any reviewer, reconciliator, or critic batch
    # actually computed, and `critic_adjustments.adjudicate()` recomputes
    # it as part of its one ledger write, so it is current by the time
    # finalize reads it. `verdict_rules.publish_verdict()` is the one place
    # the two verdict layers meet.
    # The pure report briefing must never reopen or independently classify
    # the ledger. Carry this exact reader result across the boundary so it
    # can name the ledger as source context only when this pass accepted it.
    state["ledger_status"] = read.status
    ledger_verdict = (
        publish_verdict(read.findings["verdict"])
        if read.status == critic_adjustments.FINDINGS_READ_OK
        else None
    )

    if critic_verdict == critic_adjustments.ESCALATE_VERDICT:
        # The critic's one unilateral power, exercised by the pipeline
        # rather than asked of the orchestrator: ESCALATE means the review's
        # conclusions did not survive the stress test, so nothing it
        # concluded is strong enough to gate a merge.
        verdict = "COMMENT"
        verdict_source = "critic ESCALATE override"
    elif ledger_verdict is not None:
        verdict = ledger_verdict
        verdict_source = "findings ledger"
    else:
        verdict = "COMMENT"
        verdict_source = "fallback: no usable ledger verdict"
        _record_step_11_degradation(
            degradation_records,
            "ledger_verdict_unusable",
            f"no usable verdict in {critic_adjustments.FINDINGS_FILENAME} — "
            "verdict fell "
            "back to COMMENT"
        )

    # Computed last: every degradation any of the work above discovered has
    # to reach the status it is reported beside, or the run publishes
    # "success" while carrying a note that says otherwise. Step 11's report
    # handoff makes this function re-entrant, so merge its own prior records
    # by producer identity before deriving status: a transient prepare-pass
    # failure remains part of the terminal run even when publication can
    # repeat that work cleanly, while changing diagnostics cannot multiply
    # one event or destabilize the source fingerprint.
    degradation_records = _merge_step_11_degradation_records(
        state, degradation_records
    )
    degradation_notes = _degradation_messages(degradation_records)
    status = "success" if not degradation_records else "degraded"
    source_fingerprint = _report_source_fingerprint(
        output_dir,
        read.status,
        status,
        verdict,
        verdict_source,
        critic_verdict,
        degradation_records,
    )
    publication_pending = _bind_report_handoff(
        state, report_path, source_fingerprint
    )

    pipeline_result = {
        "status": status,
        "verdict": verdict,
        "report_path": report_path,
        "findings_path": (
            str(findings_path)
            if read.status != critic_adjustments.FINDINGS_READ_ABSENT
            else None
        ),
        "critic_verdict": critic_verdict,
        "degradation_notes": degradation_notes,
        "review_baseline_saved": os.path.isfile(
            baseline_path(config, output_dir)
        ),
        "worktree_hygiene": hygiene_summary,
        "usage": usage_summary,
        # Which of the three derivation branches produced `verdict`. Not a
        # closed vocabulary a consumer branches on — it is the audit line
        # that says whether the published verdict came from the ledger, from
        # the critic's override, or from the fallback the degradation note
        # beside it already explains.
        "verdict_source": verdict_source,
        # Step 9 owns this measurement; None when that step never ran.
        "reconciliation_verification": state.get("reconciliation_verification"),
    }
    result_path = artifact_path(output_dir, "pipeline_result")

    state["verdict"] = verdict
    state["pipeline_status"] = status
    # Carried into state so step 11's pure briefing can describe prepared
    # settlement on pass one and terminal publication on pass two without
    # re-reading the pipeline result — the same division that already puts
    # `critic_source` here.
    state["verdict_source"] = verdict_source
    state["degradation_notes"] = list(degradation_notes)
    state["step_11_degradation_records"] = [
        dict(record) for record in degradation_records
    ]
    # Migration from the immediately preceding string-only private state:
    # those messages carry no trustworthy producer identity, so never reuse
    # them as either audit facts or fingerprint input.
    state.pop("step_11_degradation_notes", None)
    state["publication_pending"] = publication_pending

    if publication_pending:
        # Keep the terminal-marker invariant true even if a human deletes
        # the report and explicitly re-enters this step after an earlier
        # publication. The normal prepare pass has no result to remove.
        try:
            os.remove(result_path)
        except FileNotFoundError:
            pass
        return context

    atomic_write_json(result_path, pipeline_result)

    return context


def _orchestrate_step(step, mode, config, state, context, output_dir):
    """Run step-specific side effects (subprocesses, file I/O).

    Called by main() BEFORE get_step_guidance(). Mutates state and context
    in place. Returns the (possibly updated) context dict.
    """
    if step == 2:
        return _orchestrate_step_2(
            mode, config, state, context, output_dir
        )
    if step == 3:
        return _orchestrate_step_3(
            mode, config, state, context, output_dir
        )
    if step == 5:
        return _orchestrate_step_5(
            mode, config, state, context, output_dir
        )
    if step == 6:
        return _orchestrate_step_6(
            mode, config, state, context, output_dir
        )
    if step == 7:
        return _orchestrate_step_7(
            mode, config, state, context, output_dir
        )
    if step == 8:
        return _orchestrate_step_8(
            mode, config, state, context, output_dir
        )
    if step == 9:
        return _orchestrate_step_9(
            mode, config, state, context, output_dir
        )
    if step == 10:
        return _orchestrate_step_10(
            mode, config, state, context, output_dir
        )
    if step == 11:
        return _orchestrate_step_11(
            mode, config, state, context, output_dir
        )
    return context
