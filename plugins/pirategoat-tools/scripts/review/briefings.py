"""Pure curated-context briefings for review pipeline steps."""

import re
import shlex
import sys
from datetime import datetime, timezone
from pathlib import Path

try:
    from .change_purpose import CARRIED_OVER_MARKER, PROVENANCE
    from .pipeline_contract import (
        DEFAULT_AGENT_TIMEOUT,
        HOST_CODEX,
        NOTHING_REVIEWABLE_STATE_KEY,
        REVIEW_RECORD_MD,
        SCRIPTS_DIR,
        _STEP_MAP,
        _codex_agent_instruction,
        _codex_spawn_instruction,
        _codex_task_name,
        _host,
        _stop_operation,
        agent_effort,
    )
    from .dispatch_status import (
        ORPHANED_FILES_KEY,
        ORPHANED_FILES_LEAD,
        DISPATCHED_STATUSES,
        EXECUTION_INLINE,
        SKIPPED_QUICK_MODE,
        SKIPPED_STATUSES,
    )
    from .manifest_sections import describe_reconciliation_verification, host_identity_phrase, project_host_entry
    from .critic_adjustments import (
        LEDGER_MOVES, STAND_BATCH_RULE, quick_mode_skips_critic,
    )
    from .review_document import RECOMMENDATION_PRIORITIES
    from .run_paths import artifact_path, run_tag, scratch_dir
    from .telemetry_share import CONSENT_DISCLOSURE, REMOTE_REPO
    from .verdict_rules import PUBLISHED_NOT_APPLICABLE, VALID_SEVERITIES
    from .protocol_sections import empirical_probe_rules
except ImportError:
    _scripts_parent = str(Path(__file__).resolve().parent.parent)
    if _scripts_parent not in sys.path:
        sys.path.insert(0, _scripts_parent)
    from review.change_purpose import CARRIED_OVER_MARKER, PROVENANCE
    from review.pipeline_contract import (
        DEFAULT_AGENT_TIMEOUT,
        HOST_CODEX,
        NOTHING_REVIEWABLE_STATE_KEY,
        REVIEW_RECORD_MD,
        SCRIPTS_DIR,
        _STEP_MAP,
        _codex_agent_instruction,
        _codex_spawn_instruction,
        _codex_task_name,
        _host,
        _stop_operation,
        agent_effort,
    )
    from review.dispatch_status import (
        ORPHANED_FILES_KEY,
        ORPHANED_FILES_LEAD,
        DISPATCHED_STATUSES,
        EXECUTION_INLINE,
        SKIPPED_QUICK_MODE,
        SKIPPED_STATUSES,
    )
    from review.manifest_sections import describe_reconciliation_verification, host_identity_phrase, project_host_entry
    from review.critic_adjustments import (
        LEDGER_MOVES, STAND_BATCH_RULE, quick_mode_skips_critic,
    )
    from review.review_document import RECOMMENDATION_PRIORITIES
    from review.run_paths import artifact_path, run_tag, scratch_dir
    from review.telemetry_share import CONSENT_DISCLOSURE, REMOTE_REPO
    from review.verdict_rules import PUBLISHED_NOT_APPLICABLE, VALID_SEVERITIES
    from review.protocol_sections import empirical_probe_rules



# First line of every Claude-host dispatch prompt. The orchestrator pastes
# the fenced block verbatim as the subagent's prompt (run 6e6a: 400-char
# prompts that were the bare command), so the imperative has to be inside
# the block, not in the surrounding briefing prose.
DISPATCH_PROMPT_LEAD = (
    "Run this exact command as your FIRST tool call, before reading any file, "
    "then read the briefing file it names and follow that scope and output "
    "contract:"
)


def _artifact_display(output_dir, key):
    """Render one registry-owned artifact path for briefing prose."""
    return str(artifact_path(output_dir or "<OUTPUT_DIR>", key))


def _artifact_name(key):
    """Return one registry-owned basename for state comparisons and prose."""
    return artifact_path("", key).name


def _artifact_run_path(key):
    """Return one registry-owned path relative to the run directory.

    For literals a script echoes back, such as `SAVED <path>`, so the
    orchestrator matches the file's real location, not a bare basename.
    """
    return str(artifact_path("", key))


def _scratch_display(output_dir, name):
    """Render one staging path under the run's own scratch directory.

    Staged inputs to a validating save (a request, a draft) used to be
    named under `$TMPDIR`, which every session on a machine shares and
    which pirategoat-bot never scopes per run; the run directory already
    owns `tmp/` (`run_paths.scratch_dir`, created at allocation for
    interactive runs and by every `pipeline.py` step call otherwise, so a
    caller-supplied directory that never went through the allocator still
    has it).
    """
    return str(scratch_dir(output_dir or "<OUTPUT_DIR>") / name)


# ---------------------------------------------------------------------------
# Pipeline Identity
# ---------------------------------------------------------------------------

_PIPELINE_MISSION = (
    "You are a code review orchestrator. Run the pipeline to completion, "
    "producing an accurate and actionable review the author can act on. "
    "Every step has required artifacts; treat each as a contract. Verify "
    "each step's outputs before proceeding."
)

_PHASE_TRANSITIONS = {
    "EXECUTION": (
        "You understand the changes. Now dispatch specialist reviewers — "
        "launch every planned agent correctly. Precision here determines "
        "downstream quality."
    ),
    "SYNTHESIS": (
        "Agents have produced findings. Deduplicate, reconcile, and produce "
        "a coherent picture. Every surviving finding must trace to an agent's "
        "work. Write structured data cleanly — these files are the source of "
        "truth for remaining steps."
    ),
    "VALIDATION": (
        "The record is assembled. The decision critic will challenge your "
        "conclusions before anything is written for a human to read. Act on "
        "the critic's verdict: REVISE means revise. Persist all verdicts to "
        "their files precisely. Deliver a review the author can trust."
    ),
    "OUTPUT": (
        "Review is validated. Now write the report — once, from the settled "
        "record — then present clearly, confirm all artifacts are written, "
        "and verify the pipeline result is complete. This is what the "
        "author or calling system receives."
    ),
}

# ---------------------------------------------------------------------------
# Step Guidance (pure formatting function — no I/O, no subprocesses)
# ---------------------------------------------------------------------------

def get_step_guidance(step, mode, state, context, config=None, output_dir=None):
    """Return briefing dict for a step. Pure formatting — no I/O.

    Args:
        step: Step number (1-12)
        mode: Review mode (pr, full, incremental)
        state: Pipeline state dict (from the pipeline-state artifact)
        context: Review context dict (from the canonical artifact or gathered data)
        config: Run config dict (from the canonical run configuration), optional
        output_dir: Output directory path, optional

    Returns:
        Dict with phase, title, situation, actions, handoff, next_step, skip_reason.
        None if step number is invalid.
    """
    if step not in _STEP_MAP:
        return None

    step_def = _STEP_MAP[step]
    config = config or {}

    if step == 1:
        return _step_1_parse_input(mode, state, context, config, output_dir)
    elif step == 2:
        return _step_2_repo_setup(mode, state, context, config, output_dir)
    elif step == 3:
        return _step_3_gather_context(mode, state, context, config, output_dir)
    elif step == 4:
        return _step_4_fetch_issues(mode, state, context, config, output_dir)
    elif step == 5:
        return _step_5_dispatch_plan(mode, state, context, config, output_dir)
    elif step == 6:
        return _step_6_dispatch_agents(mode, state, context, config, output_dir)
    elif step == 7:
        return _step_7_save_baseline(mode, state, context, config, output_dir)
    elif step == 8:
        return _step_8_reconcile(mode, state, context, config, output_dir)
    elif step == 9:
        return _step_9_review_record(mode, state, context, config, output_dir)
    elif step == 10:
        return _step_10_decision_critic(mode, state, context, config, output_dir)
    elif step == 11:
        return _step_11_present_results(mode, state, context, config, output_dir)
    elif step == 12:
        return _step_12_cleanup(mode, state, context, config, output_dir)
    else:
        return None


# ---------------------------------------------------------------------------
# Step 1: Parse Input
# ---------------------------------------------------------------------------

def _step_1_parse_input(mode, state, context, config, output_dir):
    """Step 1: Parse Input — confirm parameters and mode."""
    situation = [_PIPELINE_MISSION, ""]
    actions = []

    if mode == "pr":
        pr_number = config.get("pr_number")
        if pr_number:
            situation.append(f"Mode: PR review (PR #{pr_number})")
            actions.append(f"PR #{pr_number} confirmed. Proceed to context gathering.")
        else:
            situation.append("Mode: PR review (no PR number provided)")
            actions.append("A PR number or URL is required for PR review mode.")
            actions.append("Usage: /pr-review <PR_URL_or_number>")

    elif mode == "full":
        situation.append("Mode: Full branch review")
        # Check default branch guard
        if context.get("on_default_branch"):
            actions.append("⛔ PIPELINE STOPPED: You are on the default branch.")
            actions.append("Switch to a feature branch before running a full review.")
        else:
            git_range = config.get("git_range", "")
            if git_range:
                actions.append(f"Explicit git range provided: `{git_range}`")
            else:
                actions.append("The branch range will be auto-detected from the merge base.")
            actions.append("Reviewing all changes on this branch against the base branch.")

    elif mode == "incremental":
        situation.append("Mode: Incremental branch review")
        if context.get("no_new_commits"):
            actions.append("⛔ PIPELINE STOPPED: No new commits since the last review.")
            actions.append("There is nothing new to review. Make more commits and try again.")
        else:
            actions.append("Incremental mode — reviewing only new commits since the last review.")

    return {
        "phase": "SETUP",
        "title": "Parse Input",
        "situation": situation,
        "actions": actions,
        "handoff": None,
    }


# ---------------------------------------------------------------------------
# Step 2: Repo Setup (PR mode + interactive only)
# ---------------------------------------------------------------------------

def _step_2_repo_setup(mode, state, context, config, output_dir):
    """Step 2: Repo Setup — checkout PR branch, stash changes."""
    pr_number = config.get("pr_number", "")
    gh_cmd = context.get("github_cli_command", "gh")
    ws_result = state.get("workspace_setup_result")

    manual_fallback = [
        "1. `git status` — check for uncommitted changes",
        "2. If dirty: `git stash push -u -m 'pr-review-auto-stash'`",
        "3. `git branch --show-current` — record current branch",
        f"4. `{gh_cmd} pr checkout {pr_number}`",
    ]

    if ws_result and ws_result.get("checkout_ok"):
        # Success path
        original_branch = ws_result.get("original_branch", "unknown")
        situation = [
            f"Workspace set up for PR #{pr_number}. Was on `{original_branch}`, now on PR branch.",
        ]
        stash_ref = ws_result.get("stash_ref")
        if stash_ref:
            situation.append(f"Stashed uncommitted changes (ref: `{stash_ref}`).")
        actions = ["Workspace ready. Proceed to next step."]

    elif ws_result and ws_result.get("error"):
        # Failure path
        situation = [
            f"Automatic workspace setup for PR #{pr_number} failed: {ws_result['error']}",
        ]
        actions = [
            "The reason above is gh's own; act on it, and report it if you "
            "cannot. `gh pr checkout` fetches the head, checks out the "
            "branch, and fast-forwards an existing local branch with "
            "`merge --ff-only`. Never `git reset --hard` in the reviewed "
            "clone: unlike merge it overwrites untracked files silently. If "
            "the local branch has diverged from the PR head, stop and ask "
            "the user before moving anything.",
            "Manual fallback:",
        ] + manual_fallback

    else:
        # No result path
        situation = [
            f"Setting up workspace for PR #{pr_number}. Automatic setup did not run.",
        ]
        actions = ["Manual setup required:"] + manual_fallback

    return {
        "phase": "SETUP",
        "title": "Repo Setup",
        "situation": situation,
        "actions": actions,
        "handoff": None,
    }


# ---------------------------------------------------------------------------
# Step 3: Gather Context
# ---------------------------------------------------------------------------

def _markdown_code_span(value):
    """Render an untrusted scalar as a single-line Markdown code span."""
    text = "".join(
        char if char.isprintable() else " "
        for char in str(value)
    )
    text = re.sub(r"\s+", " ", text).strip()
    longest_backtick_run = max(
        (len(match.group(0)) for match in re.finditer(r"`+", text)),
        default=0,
    )
    delimiter = "`" * max(1, longest_backtick_run + 1)
    padding = " " if not text or text.startswith("`") or text.endswith("`") else ""
    return f"{delimiter}{padding}{text}{padding}{delimiter}"


def _format_pr_metadata(context):
    """Format PR metadata for step 3 situation."""
    pr = context.get("pr", {})
    lines = []
    if pr.get("title"):
        lines.append(f"**PR:** #{pr.get('number', '?')} — \"{pr['title']}\" by {pr.get('author', '?')}")
    if pr.get("labels"):
        lines.append(f"**Labels:** {', '.join(pr['labels'])}")
    if pr.get("is_draft"):
        lines.append("**Status:** Draft PR")
    return lines


def _format_reviews_summary(context):
    """Format existing review summary for step 3 situation."""
    reviews = context.get("reviews", {})
    summary = reviews.get("summary", {})
    reviewers = reviews.get("reviewers", [])
    pending = reviews.get("pending", [])
    lines = []

    if summary.get("total", 0) > 0:
        parts = []
        for key in ("approved", "changes_requested", "commented"):
            count = summary.get(key, 0)
            if count > 0:
                parts.append(f"{count} {key.replace('_', ' ')}")
        reviewer_details = []
        for r in reviewers:
            reviewer_details.append(f"{r['login']} ({r.get('type', '?')}, {r.get('state', '?')})")
        lines.append(f"**Reviews:** {', '.join(parts) if parts else 'none'}")
        if reviewer_details:
            lines.append(f"**Reviewers:** {'; '.join(reviewer_details)}")
        if pending:
            lines.append(f"**Pending:** {', '.join(pending)}")
        lines.append("This is a re-review.")
    else:
        lines.append("**Reviews:** No existing reviews. This is the first review.")

    return lines


def _format_size(context):
    """Format PR/change size info."""
    pr_size = context.get("pr_size", {})
    category = pr_size.get("category", "unknown")
    files = pr_size.get("files", 0)
    lines = pr_size.get("lines", 0)
    return f"**Size:** {category} ({files} files, {lines} lines changed)"


def _format_staleness(context):
    """Format staleness info with freshen suggestion."""
    staleness = context.get("staleness", {})
    if not staleness.get("is_stale"):
        return []
    behind = staleness.get("commits_behind", 0)
    lines = [
        f"⚠️  **Branch is stale:** {behind} commits behind the base branch.",
        "Consider rebasing or freshening the base branch before review for the most accurate results.",
    ]
    return lines


def _format_non_default_base(context):
    """Name the base when it is not the repository's default branch.

    The script can state that the base is not the default branch; it
    cannot tell a stacked pull request (base still under review) from a
    long-lived release line. Both readings are given so the orchestrator
    decides from the PR, and neither is asserted as fact.
    """
    git = context.get("git", {})
    base_ref = git.get("base_ref")
    default_branch = git.get("default_branch")
    if not base_ref or not default_branch or base_ref == default_branch:
        return []
    # The scan establishes one fact: which merge commits brought other
    # branches' work into the range. It cannot say every remaining commit
    # is this branch's own (a branch cut from main and targeting a release
    # line carries main's commits with no merge at all), so the line never
    # claims that. Against a stale local ref the range can also carry newer
    # commits of the base itself.
    merges = git.get("foreign_merges")
    if (git.get("base_fetch") or {}).get("status") != "fetched":
        range_note = (
            "The base fetch above failed, so the range may also hold newer commits "
            "of the base itself; do not assume it is only this branch's own work."
        )
    elif merges is None:
        range_note = (
            "The merge scan could not run, so whether other branches' work was "
            "merged into this range is unknown; do not assume it is only this "
            "branch's own work."
        )
    elif merges:
        range_note = (
            "The range also holds work merged in from other branches; the "
            "merged-in-work line below names the merge commits."
        )
    else:
        range_note = (
            "No merge commit brings other branches' work into the range; commits "
            "the branch was cut from elsewhere would still be in it."
        )
    return [
        f"**Base branch:** `{base_ref}` is not the default branch (`{default_branch}`). "
        f"{range_note} If the base is another change still under review (a stacked "
        "PR), findings about code on the base belong to the base's own review; if it "
        "is a long-lived branch such as a release line, review as usual. Say which it "
        "is in the change purpose."
    ]


_RESOLVE_BASE_BY_HAND = "Resolve the base by hand before trusting any range."
_INFLATED_RANGE_ADVICE = (
    "The local range is inflated: treat GitHub's file list as the PR's scope "
    "in the change purpose, name the discrepancy there, and expect reviewer "
    "assignments to carry files the PR did not touch."
)
_SHORT_RANGE_ADVICE = (
    "The local range is short of the PR: files the PR touches will reach no "
    "reviewer. Stop and restart the run from workspace setup so the checkout "
    "and this context are rebuilt at the PR's current head; if you continue, "
    "name the missing files in the change purpose."
)


def _format_base_fetch(context):
    """One line on whether origin/<base> was refreshed before merge-base."""
    fetch = context.get("git", {}).get("base_fetch")
    if not fetch:
        return []
    ref = fetch.get("ref", "origin/<base>")
    sha = (fetch.get("sha") or "")[:8]
    if fetch.get("status") == "fetched":
        if context.get("git", {}).get("merge_base"):
            return [f"**Base:** `{ref}` fetched at `{sha}`"]
        if fetch.get("shallow"):
            return [
                f"**Base:** `{ref}` fetched at `{sha}` but merge-base failed, so there "
                "is no range. The clone is shallow, which is the usual cause: run "
                "`git fetch --unshallow origin` (or `--deepen=<n>` with enough depth "
                "to reach the base) and restart the run from workspace setup. If "
                "merge-base still fails, the branch and the base share no history."
            ]
        return [
            f"**Base:** `{ref}` fetched at `{sha}` but merge-base failed, so there is "
            f"no range. The branch and the base may share no history. {_RESOLVE_BASE_BY_HAND}"
        ]
    if not sha:
        return [
            f"**Base:** fetch of `{ref}` FAILED and the ref does not exist locally, "
            f"so no merge-base could be computed. {_RESOLVE_BASE_BY_HAND}"
        ]
    if not context.get("git", {}).get("merge_base"):
        return [
            f"**Base:** fetch of `{ref}` FAILED and merge-base against the local ref "
            f"at `{sha}` also failed, so there is no range. {_RESOLVE_BASE_BY_HAND}"
        ]
    return [
        f"**Base:** fetch of `{ref}` FAILED — merge-base was computed against the "
        f"local ref at `{sha}`, which may be behind the remote. Cross-check the "
        "file list against the PR or the remote before trusting the range."
    ]


def _format_path_list(paths, cap=10):
    """Render up to `cap` paths as code spans, then a count of the rest."""
    shown = ", ".join(_markdown_code_span(p) for p in paths[:cap])
    rest = len(paths) - cap
    return f"{shown} (+{rest} more)" if rest > 0 else shown


def _format_scope_check(context):
    """Lines comparing the local range with GitHub's file list or counts."""
    check = context.get("git", {}).get("scope_check")
    if not check or check.get("status") == "unavailable":
        return []
    github_count = check.get("github_changed_files")
    local_count = check.get("local_changed_files")
    if check.get("status") == "match":
        return [f"**Scope check:** local range matches GitHub ({github_count} files)."]
    if check.get("status") == "count_only":
        return [
            f"**Scope check:** file counts agree ({github_count}) but GitHub's file "
            "list was not available and the base or head identity could not be "
            "verified, so this is not proof of matching scope. Cross-check the file "
            "list against the PR before trusting the range."
        ]
    # Each cause gets its own sentence and instruction. Extra local files
    # mean the range holds files the PR does not; missing ones mean the
    # local range is short of the PR; a moved head or base means the range
    # was computed from different commits than GitHub's.
    lines = []
    extra = check.get("extra_local_files") or []
    missing = check.get("missing_local_files") or []
    lists_measured = check.get("extra_local_files") is not None
    if extra or missing:
        lines.append(
            f"**Scope check:** GitHub reports {github_count} changed files; the local "
            f"range has {local_count}, and the file sets differ."
        )
        if extra:
            lines.append(
                f"Local files not in the PR ({len(extra)}): {_format_path_list(extra)}. "
                + _INFLATED_RANGE_ADVICE
            )
        if missing:
            lines.append(
                f"PR files missing locally ({len(missing)}): {_format_path_list(missing)}. "
                + _SHORT_RANGE_ADVICE
            )
    elif github_count is not None and local_count is not None and github_count != local_count:
        lines.append(
            f"**Scope check:** GitHub reports {github_count} changed files; the local "
            f"range has {local_count}. "
            + (_INFLATED_RANGE_ADVICE if local_count > github_count else _SHORT_RANGE_ADVICE)
        )
    if check.get("head_matches") is False:
        lead = "" if lines else "**Scope check:** "
        lines.append(
            f"{lead}The reviewed head does not match GitHub's headRefOid: the checkout "
            "is not at the PR's current head, so the diff may predate the author's "
            "latest push. Updating the checkout mid-run is not enough, because the "
            "dispatch plan and this context were built from the old head; restart the "
            "run from workspace setup, or name the reviewed commit in the change purpose."
        )
    if check.get("base_matches") is False:
        lead = "" if lines else "**Scope check:** "
        line = (
            f"{lead}The range's merge base is not where GitHub's recorded base meets "
            "the head: the range was computed from a different base than the PR's "
            "(a base that merely advanced, or a fork point behind GitHub's recorded "
            "base, does not trip this)."
        )
        if lists_measured and not extra and not missing:
            line += (
                " The file sets agree path for path, so the difference is in the "
                "hunks the local range takes from the base."
            )
        lines.append(line + " The base line above says whether the fetch refreshed it.")
    return lines


def _format_foreign_merges(context):
    """One line naming merge commits that bring in work from other branches."""
    merges = context.get("git", {}).get("foreign_merges") or []
    if not merges:
        return []
    shas = ", ".join(f"`{m.get('sha', '')[:8]}`" for m in merges)
    noun = "merge commit" if len(merges) == 1 else "merge commits"
    return [
        f"**Merged-in work:** {len(merges)} {noun} ({shas}) bring commits that are "
        "not on the base branch. Their files are part of this range relative to the "
        "base; say in the change purpose whether they are intended as part of this "
        "change."
    ]


def _format_domain_counts(context):
    """Compute and format domain file counts from changed files."""
    git = context.get("git", {})
    changed_files = git.get("changed_files", [])
    if not changed_files:
        return []

    # Simple domain detection by file extension/path patterns
    domain_counts = {}
    for f in changed_files:
        fl = f.lower()
        domains = set()
        if fl.endswith((".php",)):
            domains.add("code")
        if fl.endswith((".js", ".ts", ".jsx", ".tsx")):
            domains.add("code")
        if fl.endswith((".py",)):
            domains.add("code")
        if "test" in fl or "spec" in fl:
            if fl.endswith((".php",)):
                domains.add("php-tests")
            elif fl.endswith((".js", ".ts", ".jsx", ".tsx")):
                domains.add("js-tests")
            elif fl.endswith((".py",)):
                domains.add("code")
        if fl.endswith((".css", ".scss")):
            domains.add("code")
        if not domains:
            domains.add("code")
        for d in domains:
            domain_counts[d] = domain_counts.get(d, 0) + 1

    if not domain_counts:
        return []

    parts = [f"{d}: {c}" for d, c in sorted(domain_counts.items())]
    return [f"**Domains:** {', '.join(parts)}"]


def _format_linked_issues(context):
    """Format linked issues — reference at top, details at bottom."""
    issues = context.get("linked_issues", [])
    if not issues:
        return [], []

    # Top reference
    top_lines = [f"**Linked issues:** {', '.join(str(i) for i in issues)}"]

    # Bottom details for fetched issues
    details = context.get("linked_issues_details", [])
    bottom_lines = []
    if details:
        bottom_lines.append("--- LINKED ISSUE DETAILS ---")
        for issue in details:
            bottom_lines.append(f"### {issue.get('id', '?')}: {issue.get('title', '?')}")
            if issue.get("body"):
                bottom_lines.append(issue["body"])
            bottom_lines.append("")
        bottom_lines.append("--- END LINKED ISSUE DETAILS ---")

    return top_lines, bottom_lines


def _format_reconciliation_verification(state):
    """One situation line: verified concerns beside repository reads."""
    if not isinstance(state.get("reconciliation_verification"), dict):
        return []
    line = "**Reconciliation:** " + describe_reconciliation_verification(state)
    if state["reconciliation_verification"].get("status") == "unverified":
        line += (
            " Treat its verifications as unevidenced rather than false: the "
            "record's verdict line says so and the decision critic will be told "
            "to verify every finding itself."
        )
    return [line]


def _change_purpose_handoff(output_dir, mode="pr"):
    """Shared handoff instructions for writing the change-purpose artifact."""
    lines = [
        f"Write a brief change-purpose summary to `{_artifact_display(output_dir, 'change_purpose')}`.",
        "Include: what the change does and why it's being made. What to verify goes under the "
        "`## Verify` and `## Context` headings below, not in a separate focus list.",
        "Attribute intent to its source (\"the PR description states...\", \"the linked issue asks for...\") "
        "and keep author-asserted discriminators, assumptions, and likelihood claims recognizable as "
        "claims — downstream stages treat this summary as material to verify, not as established fact.",
        "End the file with three headings the pipeline parses (`scripts/review/change_purpose.py`); "
        "every reviewer's REVIEW FOCUS states the tiers and the record tables who verified what:",
        "- `## Verify` — the claims the verdict rests on, a handful at most, one per line as "
        "`V1. <claim> — where: <file:line> — settled by: <what evidence settles it> — source: <provenance>`. "
        "Reviewers cite the id when they record the check that settles it. Write `None.` when nothing is load-bearing.",
        "- `## Context` — facts reviewers take as given, one per line as `C1. <fact> — source: <provenance>`. "
        "A fact whose source is `inferred from the diff` may never be Context: in branch mode your inferences are questions, not facts.",
        "- `## Author's description (extracted)` — the substantive parts of the PR description (branch mode: the commit bodies) "
        "quoted, template boilerplate dropped by your judgement. Bootstrap points every reviewer here instead of pasting the raw body.",
        "Provenance vocabulary: " + ", ".join(f"`{p}`" for p in PROVENANCE) + ".",
    ]
    if mode == "incremental":
        lines.append(
            "Incremental review: write every item fresh for this range; an item kept from the previous "
            f"review's change purpose ends with `{CARRIED_OVER_MARKER}`."
        )
    lines.append("Verify the file exists before proceeding.")
    return lines


def _dependency_refresh_briefing(state, config, output_dir):
    """Situation/actions/handoff lines for trusted-branch dependency refresh.

    Opt-in establishes execution trust; the tracked precheck establishes the
    separate worktree-custody boundary. Only a measured clean baseline offers
    adaptive execution and the validating save handoff.
    """
    if not (config or {}).get("refresh_dependencies"):
        return [], [], []
    od = output_dir or "<OUTPUT_DIR>"
    precheck = state.get("dependency_refresh_precheck") or {}
    tracked_files_dirty = precheck.get("tracked_files_dirty")

    if tracked_files_dirty is True:
        return (
            ["**Dependency refresh:** enabled, but the pipeline will not run "
             "dependency commands against an unsafe tracked baseline. The "
             "tracked worktree is dirty; preserve the requester's work and "
             "continue with the existing host context.", ""],
            [],
            [],
        )
    if tracked_files_dirty is not False:
        return (
            ["**Dependency refresh:** enabled, but the pipeline will not run "
             "dependency commands while the tracked baseline is unknown. "
             "Continue with the existing host context.", ""],
            [],
            [],
        )

    situation = [
        "**Dependency refresh (trusted-branch mode):** the requester "
        "authorized adaptive dependency refresh in this worktree, and the "
        "tracked baseline is clean.",
    ]
    situation.append("")

    actions = [
        "1. Inspect the repository and reviewed change, then decide whether "
        "dependency installation is needed. Do not infer work from a fixed "
        "manager list.",
        "2. When refresh work is needed, run the appropriate "
        "lockfile-preserving commands adaptively in the relevant directories "
        "within the requester's effective opt-in. Record every attempted "
        "command and whether it exited successfully.",
        "3. After any install attempt, re-resolve host context so reviewers "
        "see the resulting state: "
        f"`python3 {SCRIPTS_DIR / 'context.py'} --output-dir {od} "
        "--refresh-host-context`",
        "4. Prepare the exact schema-1 request at "
        f"`{_scratch_display(od, 'dependency-refresh-report.json')}`. When inspection finds no "
        "refresh work, report `not_needed` with an empty command list.",
        "",
    ]

    handoff = [
        f"Prepare one of these request shapes at `{_scratch_display(od, 'dependency-refresh-report.json')}`:",
        "```json",
        '{"schema": 1, "status": "not_needed", "commands": []}',
        "```",
        "or, when commands were attempted:",
        "```json",
        '{"schema": 1, "status": "<completed | partial | failed>",',
        ' "commands": [{"directory": "<dir>", "command": "<command run>", '
        '"exit_status": "<ok | failed>"}]}',
        "```",
        "Publish it only through the validating save channel:",
        f"`python3 {SCRIPTS_DIR / 'dependency_refresh.py'} save "
        f"--output-dir {od} --report "
        f'"{_scratch_display(od, "dependency-refresh-report.json")}"`',
        "Proceed only when the command prints literal `SAVED "
        f"{_artifact_run_path('dependency_refresh')}`.",
    ]
    return situation, actions, handoff


def _host_entry_line(entry):
    """One resolved runtime host with the identity the run verified against."""
    phrase = host_identity_phrase(project_host_entry(entry))
    return f"- `{entry.get('name')}` via {entry.get('source')}: `{entry.get('path')}` — {phrase}"


def _step_3_gather_context(mode, state, context, config, output_dir):
    """Step 3: Gather Context — present curated briefing."""
    git = context.get("git", {})
    situation = []
    actions = []
    handoff = None

    # Git range
    git_range = git.get("git_range", "")
    if git_range:
        situation.append(f"**Git range:** `{git_range}`")
    situation.extend(_format_base_fetch(context))
    situation.extend(_format_non_default_base(context))
    situation.extend(_format_scope_check(context))
    situation.extend(_format_foreign_merges(context))

    # Commit count
    commit_count = git.get("commit_count", 0)
    if commit_count:
        situation.append(f"**Commits:** {commit_count}")

    # Size
    if context.get("pr_size"):
        situation.append(_format_size(context))

    # PR metadata (PR mode only)
    if mode == "pr":
        situation.extend(_format_pr_metadata(context))

    # Reviews summary (PR mode only)
    if mode == "pr" and context.get("reviews"):
        situation.extend(_format_reviews_summary(context))

    # Staleness
    situation.extend(_format_staleness(context))

    # Domain counts
    situation.extend(_format_domain_counts(context))

    # Linked issues
    issue_top, issue_bottom = _format_linked_issues(context)
    situation.extend(issue_top)
    if issue_bottom:
        situation.append("")
        situation.extend(issue_bottom)

    # Diff stats
    diff_stats = git.get("diff_stats", "")
    if diff_stats:
        situation.append(f"**Diff stats:**\n```\n{diff_stats}\n```")
        situation.append("")

    previous = state.get("previous_change_purpose")
    if previous:
        situation.append(
            f"**Previous review's change purpose:** `{previous}` — read it before writing this one; "
            f"carry an item forward only with `{CARRIED_OVER_MARKER}` at its end, and write everything "
            "else fresh for this range."
        )
        situation.append("")

    host_context = context.get("host_context")
    if host_context:
        banner = host_context.get("banner") or {}
        resolved = host_context.get("resolved") or []
        runtime = sorted(
            [e for e in resolved if isinstance(e, dict) and e.get("kind") == "runtime-host"],
            key=lambda e: e.get("name", ""),
        )
        library_root_count = sum(1 for e in resolved if isinstance(e, dict) and e.get("kind") == "library-dep")
        degraded = f"⚠ degraded ({banner.get('reason')}) — " if banner.get("degraded") else ""
        situation.append(
            f"**Host context:** {degraded}{len(runtime)} runtime-host(s), "
            f"{library_root_count} dependency root(s) resolved."
        )
        for entry in runtime:
            situation.append(_host_entry_line(entry))
        for item in host_context.get("unresolved") or []:
            if not isinstance(item, dict):
                continue
            declared = f" (declared {item['version']})" if item.get("version") else ""
            situation.append(f"- `{item.get('name')}` unresolved: {item.get('reason', 'unknown')}{declared}")
        diagnostics = host_context.get("diagnostics") or {}
        for name in diagnostics.get("self_provided") or []:
            situation.append(f"- `{name}` is provided by this repository and was not resolved as an upstream host.")
        for error in diagnostics.get("config_errors") or []:
            situation.append(f"⚠️  Host config: {error}")

    # Trusted-branch dependency refresh — renders only when the requester
    # opted in (run-config refresh_dependencies).
    refresh_situation, refresh_actions, refresh_handoff = \
        _dependency_refresh_briefing(state, config, output_dir)
    situation.extend(refresh_situation)

    # Actions — refresh first, so host context is fresh before the
    # change-purpose summary is written.
    actions.extend(refresh_actions)
    actions.append("Review the context above and write the change-purpose summary.")

    # Handoff — the refresh report gates step 3 whenever a refresh was
    # instructed; change-purpose joins it unless unfetched issues push the
    # summary to step 4.
    has_unfetched = state.get("resolved_params", {}).get("has_unfetched_issues", False)
    handoff_lines = list(refresh_handoff)
    if not has_unfetched:
        if handoff_lines:
            handoff_lines.append("")
        handoff_lines.extend(_change_purpose_handoff(output_dir, mode))
    handoff = handoff_lines or None

    return {
        "phase": "SETUP",
        "title": "Gather Context",
        "situation": situation,
        "actions": actions,
        "handoff": handoff,
    }


# ---------------------------------------------------------------------------
# Step 4: Fetch Issue Context (conditional — has_unfetched_issues)
# ---------------------------------------------------------------------------

def _step_4_fetch_issues(mode, state, context, config, output_dir):
    """Step 4: Fetch Issue Context — Linear issues via MCP."""
    issues = context.get("linked_issues", [])
    # Filter to Linear IDs only
    import re as _re
    linear_ids = [i for i in issues if _re.match(r'^[A-Z]+-\d+$', str(i))]

    situation = [
        f"Linked Linear issues detected: {', '.join(linear_ids)}",
        "These issues need fetching for you to get the full context.",
    ]

    actions = [
        "Use the Linear MCP server to fetch the details for each linked issue:",
        "",
    ]
    for issue_id in linear_ids:
        actions.append(f"- Fetch **{issue_id}**: title, description, status, labels")
    actions.append("")
    actions.append("After fetching, you'll have enough context to write the change purpose.")

    handoff = _change_purpose_handoff(output_dir, mode)

    return {
        "phase": "SETUP",
        "title": "Fetch Issue Context",
        "situation": situation,
        "actions": actions,
        "handoff": handoff,
    }


# ---------------------------------------------------------------------------
# Step 5: Dispatch Plan + Triage
# ---------------------------------------------------------------------------

def _step_5_dispatch_plan(mode, state, context, config, output_dir):
    """Present the planner baseline for main-orchestrator adjustment."""
    od = output_dir or "<OUTPUT_DIR>"

    situation = []
    actions = []

    if (config or {}).get("refresh_dependencies"):
        report = state.get("dependency_refresh_report")
        if not isinstance(report, dict):
            situation.extend([
                "⚠️  The requested dependency-refresh report is missing or "
                "malformed. Reviewer dispatch may proceed, but dependency "
                "freshness is not recorded.",
                "",
            ])
        elif report.get("tracked_files_dirty") is True:
            situation.append(
                "⚠️  The dependency-refresh report records a dirty final "
                "tracked state before reviewer dispatch."
            )
            for path in report.get("dirty_files", []):
                if isinstance(path, str):
                    situation.append(f"- `{path}`")
            situation.append("")
        elif report.get("tracked_files_dirty") is not False:
            situation.extend([
                "⚠️  The dependency-refresh report records an unknown final "
                "tracked state before reviewer dispatch.",
                "",
            ])

    situation.extend([_PHASE_TRANSITIONS["EXECUTION"], ""])

    plan_summary = state.get("dispatch_plan_summary", {})
    plan_agents = state.get("dispatch_plan_agents", [])
    plan_warnings = state.get("dispatch_plan_warnings", [])

    # Coverage warnings go FIRST — a degraded-coverage signal must not be buried
    # under the agent list. Unrecognized-source files would otherwise produce a
    # clean review for code no reviewer read.
    if plan_warnings:
        for w in plan_warnings:
            situation.append(f"⚠️  {w}")
        situation.append("")

    # An abstention shares the warnings above and differs only from here:
    # there is no plan to triage, so it states its verdict and route.
    nothing = state.get(NOTHING_REVIEWABLE_STATE_KEY)
    if nothing:
        situation.append(f"**Nothing to review.** {nothing['skip_reason']}")
        return {
            "phase": "EXECUTION",
            "title": "Dispatch Plan + Triage",
            "situation": situation,
            "actions": [
                "No reviewer is dispatched and there is nothing to triage. "
                "The pipeline recorded this run's verdict as `not_applicable` "
                f"in `{_artifact_display(od, 'review_findings_json')}`; "
                "dispatch, reconciliation, the review record step and the "
                "decision critic do not run.",
                "Continue with step 7, which saves the review baseline; "
                "step 11 then writes the report that nothing was reviewed.",
            ],
            "handoff": None,
        }

    purpose = state.get("change_purpose_items")
    if isinstance(purpose, dict):
        problems = purpose.get("problems") or []
        if purpose.get("structured"):
            situation.append(
                f"Change purpose: {len(purpose.get('verify') or [])} Verify item(s), "
                f"{len(purpose.get('context') or [])} Context item(s)."
            )
        else:
            situation.append(
                "⚠️  Change purpose: no `## Verify` / `## Context` / "
                "`## Author's description (extracted)` headings — reviewers get no "
                "tiers and the record cannot table who verified what. Rewrite it in "
                "the step-3 shape before dispatch."
            )
        for problem in problems:
            situation.append(f"⚠️  Change purpose: {problem}.")
        if problems:
            situation.append(
                f"Fix `{_artifact_display(od, 'change_purpose')}` before dispatch; every "
                "reviewer's REVIEW FOCUS and the record's verify-item table are built from it."
            )
        situation.append("")

    if plan_summary:
        situation.append(
            f"Dispatch plan computed: {plan_summary.get('dispatched', 0)} agents to dispatch, "
            f"{plan_summary.get('skipped', 0)} skipped, "
            f"{plan_summary.get('low_signal', 0)} low-signal."
        )

    is_quick = bool(config and config.get("quick"))

    # Build human-readable dispatch summary from agent details
    if plan_agents:
        # In quick mode, filter out SKIPPED_QUICK_MODE agents from display
        visible_agents = [
            a for a in plan_agents
            if not (is_quick and a["status"] == SKIPPED_QUICK_MODE)
        ]
        dispatched = [a for a in visible_agents if a["status"] in DISPATCHED_STATUSES]
        skipped = [a for a in visible_agents if a["status"] in SKIPPED_STATUSES]

        if dispatched:
            situation.append("")
            situation.append("**Dispatching:**")
            for a in dispatched:
                focus = a.get("focus", "")
                label = f"{a['name']} — {focus}" if focus else a['name']
                reason = a["reason"]
                if reason and reason != "always dispatch (domain has files)":
                    situation.append(f"- {label} ({reason})")
                else:
                    situation.append(f"- {label}")

        if skipped:
            situation.append("")
            situation.append("**Skipped:**")
            for a in skipped:
                focus = a.get("focus", "")
                label = f"{a['name']} — {focus}" if focus else a['name']
                situation.append(f"- {label} | {a['reason']}")
    else:
        situation.append("(Dispatch plan will be computed by the script at runtime.)")

    actions.append(
        "**Main orchestrator adjustment rule: Lean toward skipping.** The planner "
        "handles keyword/file-type signals, while you, the main orchestrator, have "
        "read the diff and understand the change semantically. Use that to adjust "
        "the plan:"
    )
    actions.append(
        '- Agents with reason "conditional (domain has files, no triage signal to skip)" '
        "were dispatched by default, not evidence — skip if their focus is clearly "
        "irrelevant to the change."
    )
    actions.append(
        "- Only force-dispatch a skipped agent when you're confident it will find "
        "something the plan missed."
    )
    # Quick mode asks for the opposite (skip on uncertain value, below), so a
    # briefing carries one of the two standards, never both.
    if not is_quick:
        actions.append(
            "- The size of the diff, or what you expect a reviewer to find, is not a "
            "reason to skip it: skip a reviewer only when the change holds nothing of "
            "the kind it reviews."
        )
    actions.append(
        '- An agent skipped for "no files in … domain", or a repo reviewer skipped '
        "for isolated execution, cannot be force-dispatched: no review comes of "
        "it (its scope is empty, or bootstrap refuses to run its prompt inline). "
        "A claim you want checked against the code is a step-8 note "
        "(reconciliation_notes.py)."
    )
    actions.append("")
    actions.append(
        "Record every adjustment in ONE call — it validates each name and "
        f"transition against `{_artifact_display(od, 'dispatch_plan')}`, writes "
        "atomically, and prints one line per adjustment that the next briefing "
        "repeats (never edit the plan file by hand or with a script of your own):"
    )
    actions.append("```")
    actions.append(
        f'python3 {SCRIPTS_DIR}/dispatch_adjust.py --output-dir "{od}" '
        '--skip <agent> "<why the diff makes its focus irrelevant>" '
        '--dispatch <agent> "<what it will find that the plan missed>"'
    )
    actions.append("```")
    actions.append(
        "`--skip` moves a dispatched agent to `SKIPPED_OVERRIDE`, `--dispatch` moves a "
        "skipped one to `DISPATCH_OVERRIDE`; both are repeatable, `--dry-run` previews, "
        "and a refused request exits 1 naming the fix. Skip the call when the plan "
        "stands as computed."
    )

    if is_quick:
        actions.append("")
        actions.append(
            "**Quick mode active.** Be aggressive with skips — uncertain value means skip."
        )

    additional = config.get("additional_instructions") if config else None
    if additional:
        actions.append("")
        actions.append("## Reviewer-Requested Focus")
        actions.append(f"> {additional}")
        actions.append("")
        actions.append(
            "Ensure the dispatch plan covers this focus. Adjust skipped agents if "
            "they're relevant to this guidance."
        )

    return {
        "phase": "EXECUTION",
        "title": "Dispatch Plan + Triage",
        "situation": situation,
        "actions": actions,
        "handoff": None,
    }


def _codex_run_tag(output_dir):
    """Return the run tag Codex task names carry, or "" with no output dir.

    Steps 6, 8 and 10 must derive the same tag, or step 8 targets tasks
    step 6 never spawned. A briefing rendered without an output directory
    (only a placeholder to show) falls back to the bare agent name.
    """
    return run_tag(output_dir) if output_dir else ""


# ---------------------------------------------------------------------------
# Step 6: Dispatch Agents
# ---------------------------------------------------------------------------

def _step_6_dispatch_agents(mode, state, context, config, output_dir):
    """Step 6: Dispatch Agents — parallel agent dispatch with concrete calls."""
    git = context.get("git", {})
    git_range = state.get("resolved_params", {}).get("git_range") or git.get("git_range", "")
    dispatched = state.get("dispatched_agents", [])
    od = output_dir or "<OUTPUT_DIR>"

    situation = [
        f"{len(dispatched)} agents ready for dispatch." if dispatched else
        "Agents will be dispatched based on the dispatch plan.",
    ]
    # The adjustments step 5 recorded, repeated where the maintainer
    # watching the session sees them: a silent skip looks like no skip.
    adjustments = state.get("dispatch_adjustments")
    if isinstance(adjustments, list):
        if adjustments:
            situation.append("")
            situation.append("**Adjustments recorded at step 5:**")
            for row in adjustments:
                planner = row.get("planner_status") or "planner status unknown"
                situation.append(
                    f"- {row.get('status')} {row.get('name')} — "
                    f"{row.get('override_reason') or 'no reason recorded'} "
                    f"(planner: {planner})"
                )
                if row.get(ORPHANED_FILES_KEY):
                    situation.append(
                        "  " + ORPHANED_FILES_LEAD
                        + ", ".join(f"`{path}`" for path in row[ORPHANED_FILES_KEY])
                    )
        else:
            situation.append("No adjustments: the planner's plan is dispatched as computed.")

    codex_host = _host(config) == HOST_CODEX
    tag = _codex_run_tag(output_dir)
    if codex_host:
        actions = [
            "Dispatch ALL eligible reviewers in parallel with multiple `spawn_agent` calls.",
            "Issue the calls together rather than waiting for one reviewer before starting the next.",
            "For each subagent, use the canonical reviewer definition and exact bootstrap command below.",
            "",
        ]
    else:
        actions = [
            "Dispatch ALL eligible agents in a SINGLE message with MULTIPLE Agent tool calls.",
            "Each agent runs in parallel - do NOT dispatch them one at a time.",
            "",
        ]

    if dispatched:
        if codex_host:
            actions.append("Codex subagent dispatch inputs:")
        else:
            actions.append("Agent dispatch calls (copy each to an Agent tool):")
        actions.append("")
        for agent in dispatched:
            name = agent.get("name", agent) if isinstance(agent, dict) else agent
            adapter = agent.get("adapter") if isinstance(agent, dict) else None
            agent_type = adapter or name
            if adapter:
                # Repo-contributed reviewer: dispatch the generic adapter
                # subagent, parameterized with this reviewer's ref. The Agent
                # tool's subagent_type MUST be the adapter (a real CC subagent),
                # not the synthetic instance name.
                scope_domains = ",".join(agent.get("scope_domains") or ["code"])
                # ref/label/id all originate from the reviewed repo's
                # .pirategoat/config.json (PR-controlled, semi-trusted), and the
                # adapter is instructed to run this command in a shell. Every
                # token MUST be shell-quoted to prevent command injection. Use
                # `or` (not dict.get default) so an explicit None falls back
                # instead of embedding the literal string "None".
                cmd_parts = [
                    "python3", f"{SCRIPTS_DIR}/agent/bootstrap.py",
                    "--agent", adapter,
                    "--instance-name", name,
                    "--repo-agent-ref", agent.get("ref") or "",
                    "--adapter-label", agent.get("label") or name,
                    "--execution", agent.get("execution") or EXECUTION_INLINE,
                    "--channel", agent.get("channel") or "blocking",
                    "--scope-domains", scope_domains,
                    # The tier actually dispatched for this instance (the
                    # model hint below) — telemetry must record it, not the
                    # adapter registry's static tier, or the manifest holds
                    # conflicting models for one agent. On the Codex host no
                    # Claude model override is applied (the native subagent
                    # runs the Codex model), so forwarding the declaration
                    # would attribute the execution to a tier that never ran;
                    # empty falls back to the adapter's registry "inherit".
                    "--model-tier", "" if codex_host else (agent.get("model") or ""),
                    "--range", git_range,
                    "--output-dir", od,
                ]
                cmd = " ".join(shlex.quote(p) for p in cmd_parts)
                model = agent.get("model")
                model_hint = f" with model `{model}`" if model else ""
                if codex_host:
                    actions.append(f"**{name}** (repo reviewer adapter):")
                else:
                    actions.append(
                        f"**{name}** (repo reviewer - dispatch as subagent_type "
                        f"`{adapter}`{model_hint}):"
                    )
                if codex_host:
                    actions.append(
                        "- Apply no Claude model override. The task name below is this "
                        "reviewer instance's identity; the shared adapter definition "
                        "remains below, and the bootstrap `--instance-name` argument "
                        "carries the same identity."
                    )
                    actions.append(
                        "- " + _codex_spawn_instruction(
                            _codex_task_name(name, tag), agent_effort(agent_type)
                        )
                    )
                    actions.append(
                        f"- {_codex_agent_instruction(agent_type)} Then run the exact "
                        "bootstrap command below, read the briefing file it names, "
                        "and follow that scope and output contract."
                    )
                actions.append("```")
                if not codex_host:
                    actions.append(DISPATCH_PROMPT_LEAD)
                actions.append(cmd)
                actions.append("```")
                actions.append("")
            else:
                actions.append(f"**{name}:**")
                if codex_host:
                    actions.append(
                        "- " + _codex_spawn_instruction(
                            _codex_task_name(name, tag), agent_effort(agent_type)
                        )
                    )
                    actions.append(
                        f"- {_codex_agent_instruction(agent_type)} Then run the exact "
                        "bootstrap command below, read the briefing file it names, "
                        "and follow that scope and output contract."
                    )
                actions.append("```")
                if not codex_host:
                    actions.append(DISPATCH_PROMPT_LEAD)
                actions.append(f'python3 {SCRIPTS_DIR}/agent/bootstrap.py --agent {name} --range "{git_range}" --output-dir "{od}"')
                actions.append("```")
                actions.append("")

    # The wait rules live in step 7: the background watchdog on Claude
    # Code, the --wait poll loop on Codex. An invitation to poll here had
    # two of three 2026-09-14 orchestrators waiting inside step 6 before
    # they ever reached step 7.
    actions.append(
        "Do NOT poll or wait here. As soon as the dispatch calls are issued, "
        "run step 7: it says how to wait for the agents."
    )

    return {
        "phase": "EXECUTION",
        "title": "Dispatch Agents",
        "situation": situation,
        "actions": actions,
        "handoff": None,
    }


# ---------------------------------------------------------------------------
# Step 7: Save Review Baseline
# ---------------------------------------------------------------------------

def _draft_finalization_guidance():
    """The two draft facts that hold on both hosts.

    When and how the orchestrator may finalize someone else's draft is a
    per-host wake-up rule, so it lives in each host's waiting bullets
    below, not here.
    """
    return [
        "A saved review draft remains RUNNING; only final "
        "`reviewers/<reviewer>/review.json` that passes canonical validation is FINISHED; "
        "an invalid final filename is terminal process evidence only.",
        "A TIMED_OUT unfinalized draft remains timed out and is discarded "
        "when review intake closes.",
        "",
    ]

def _step_7_save_baseline(mode, state, context, config, output_dir):
    """Step 7: Save Review Baseline — script writes file internally."""
    git = context.get("git", {})
    git_range = state.get("resolved_params", {}).get("git_range") or git.get("git_range", "")
    od = output_dir or "<OUTPUT_DIR>"

    situation = [
        "Review baseline saved to `.branch-review-baseline.json` in the "
        "target directory.",
    ]

    actions = []
    if mode == "incremental":
        actions.append(
            "Baseline saved. Next `/code-review` will only cover new commits from this point forward."
        )
    elif mode == "full":
        actions.append(
            "Review baseline saved. Next `/code-review` on this branch will start from this point."
        )
    else:  # PR mode
        actions.append("Review baseline saved.")

    actions.append("")
    actions.append("The script wrote `.branch-review-baseline.json` in the target directory "
                   "with the current HEAD SHA, timestamp, review type, and git range.")

    if state.get(NOTHING_REVIEWABLE_STATE_KEY):
        # Step 5 dispatched no reviewer, so there is nothing to wait for;
        # the wait guidance below would send the orchestrator to step 8,
        # which this run routes around.
        actions.extend([
            "",
            "No reviewer was dispatched: no changed file is reviewable, so "
            "there is nothing to wait for. Continue with step 11, which "
            "writes the report that nothing was reviewed.",
        ])
        return {
            "phase": "EXECUTION",
            "title": "Save Review Baseline",
            "situation": situation,
            "actions": actions,
            "handoff": None,
        }

    actions.append("")
    actions.append("**Wait for agents before step 8.**")
    actions.append("")
    actions.extend(_draft_finalization_guidance())

    if _host(config) == HOST_CODEX:
        actions.extend([
            "Poll for completion once a minute — the wait lives inside the "
            "script, so each call blocks for up to 60 seconds before "
            "returning control to you:",
            "```",
            f"python3 {SCRIPTS_DIR}/agents_status.py --output-dir \"{od}\" --wait --max-seconds 60",
            "```",
            "- Exit code 0 (ALL_DONE): proceed to step 8",
            "- Exit code 3 (60s elapsed, still running): re-run the same "
            "call, no commentary",
            "- NOT_DISPATCHED agents: dispatch them first, then re-check",
            "- BOOTSTRAP_ERROR agents: do not dispatch them again; bootstrap "
            "already stopped them with the error shown, and they are "
            "excluded from reconciliation",
            "- A `DRAFT` line for an agent whose Codex task has returned: "
            "run the exact command on its `FINALIZE_REVIEW_COMMAND` line, "
            "then re-check",
            "",
            "A RUNNING agent flips to TIMED_OUT at the agent timeout "
            f"(default {DEFAULT_AGENT_TIMEOUT}s) and stops blocking "
            "ALL_DONE, so exit 0 always arrives.",
        ])
    else:
        # The watchdog is the completion signal, not a backstop: --wait
        # re-reads the reviewer directories every 1.5s and exits the instant
        # nothing is left to wait for, so it cannot lag a host notification.
        # That makes a poll after each FINISHED notification pure duplicate
        # work — on the 2026-09-10 field runs those polls and the turns that
        # narrated them were 17-23% of the orchestrator's input tokens.
        # Notifications stay in the briefing only for the anomalies the disk
        # cannot resolve on its own: a reviewer that saved a draft without
        # finalizing it, errored, or timed out.
        actions.extend([
            "1. Launch ONE watchdog in the BACKGROUND (a Bash call with "
            "`run_in_background: true`). It exits the moment every reviewer "
            "is done on disk, or at expiry:",
            "```",
            f"python3 {SCRIPTS_DIR}/agents_status.py --output-dir \"{od}\" --wait --max-seconds 1500",
            "```",
            "2. END YOUR TURN.",
            "",
            "On wake-up, act on what woke you:",
            # NOT_DISPATCHED is read BEFORE the exit code, not under exit 2:
            # `all_done` is `running == 0`, so an agent that never wrote a
            # started marker does not block ALL_DONE, and step 8 closes
            # intake on exit 0 — the reviewer could never submit.
            "- The watchdog exited: run "
            f"`python3 {SCRIPTS_DIR}/agents_status.py --output-dir \"{od}\"` "
            "once. Any NOT_DISPATCHED agents: dispatch them, launch a fresh "
            "watchdog, end your turn — ALL_DONE does not wait for an agent "
            "that never started. Never dispatch BOOTSTRAP_ERROR agents again: "
            "bootstrap already stopped them with the error shown. Otherwise "
            "exit 0: proceed to step 8; "
            "exit 2: launch a fresh watchdog, end your turn.",
            "- A subagent notification whose result begins `STATUS: "
            "FINISHED`: no action. End your turn; the watchdog fires when "
            "all are done.",
            "- Any other subagent notification (no FINISHED line, an error, "
            "a timeout): run agents_status once. A `DRAFT` line in that "
            "agent's block: run the exact command on its "
            "`FINALIZE_REVIEW_COMMAND` line, then end your turn.",
            "- A task-id you have already acted on: no action.",
            "",
            "Never: foreground `sleep`, keepalive turns, or a status call "
            "without a wake-up.",
        ])

    return {
        "phase": "EXECUTION",
        "title": "Save Review Baseline",
        "situation": situation,
        "actions": actions,
        "handoff": None,
    }


# ---------------------------------------------------------------------------
# Step 8: Reconcile + Verify
# ---------------------------------------------------------------------------

def _step_8_reconcile(mode, state, context, config, output_dir):
    """Step 8: Reconcile + Verify — dispatch reconciliator with all context."""
    # Readiness gate: if agents are still running, wait for them
    waiting = state.get("waiting_on_agents")
    if waiting and waiting.get("running"):
        # Record when we first started waiting (preserve across retries)
        if "first_waiting_at" not in waiting:
            waiting["first_waiting_at"] = datetime.now(timezone.utc).isoformat()

        # Time-based escalation: if we've waited longer than the agent timeout
        # plus a grace period, force-proceed with available results
        agent_timeout = waiting.get("agent_timeout_seconds", DEFAULT_AGENT_TIMEOUT)
        escalation_threshold = agent_timeout + 60  # 60s grace period
        try:
            first_waiting = datetime.fromisoformat(waiting["first_waiting_at"])
            elapsed = (datetime.now(timezone.utc) - first_waiting).total_seconds()
        except (ValueError, KeyError):
            elapsed = 0

        if elapsed >= escalation_threshold:
            # Escalate: proceed with whatever agents completed
            running = waiting["running"]
            elapsed_min = int(elapsed // 60)
            # Clear waiting state so reconciliation proceeds
            state.pop("waiting_on_agents", None)
            # Store escalation warning for the normal reconciliation briefing
            state["_escalation_warning"] = (
                f"**Escalation:** Waited {elapsed_min}m for {len(running)} agent(s) "
                f"that never finished: {', '.join(running)}. "
                f"**Use {_stop_operation(config)} on these agents before proceeding.**"
            )
            # Don't return — fall through to normal reconciliation briefing below
        else:
            # Not yet escalated — return WAITING briefing
            running = waiting["running"]
            od = output_dir or "<OUTPUT_DIR>"
            situation = [
                f"**Waiting:** {len(running)} agent(s) still running: {', '.join(running)}",
                "Reconciliation cannot start until all dispatched agents have finished.",
            ]
            not_dispatched = waiting.get("not_dispatched", [])
            if not_dispatched:
                situation.append(
                    f"**Also not dispatched:** {', '.join(not_dispatched)} — dispatch these first."
                )

            # Remaining budget before the escalation above force-proceeds —
            # a fresh watchdog here should not outlive that backstop.
            remaining_budget = max(1, int(escalation_threshold - elapsed))

            if _host(config) == HOST_CODEX:
                actions = _draft_finalization_guidance() + [
                    "Poll for completion once a minute — the wait lives "
                    "inside the script, so each call blocks for up to 60 "
                    "seconds before returning control to you:",
                    "```",
                    f"python3 {SCRIPTS_DIR}/agents_status.py --output-dir \"{od}\" --wait --max-seconds 60",
                    "```",
                    "- Exit code 0 (ALL_DONE): re-run step 8",
                    "- Exit code 3 (60s elapsed, still running): re-run the "
                    "same call, no commentary",
                    "- A `DRAFT` line for an agent whose Codex task has "
                    "returned: run the exact command on its "
                    "`FINALIZE_REVIEW_COMMAND` line, then re-check",
                    f"A RUNNING agent flips to TIMED_OUT at the {agent_timeout}s "
                    "agent timeout, so exit 0 always arrives; the escalation "
                    f"above force-proceeds {escalation_threshold}s after "
                    "waiting began.",
                ]
            else:
                actions = _draft_finalization_guidance() + [
                    "1. Launch a fresh watchdog in the BACKGROUND (a Bash "
                    "call with `run_in_background: true`) — the step-7 one "
                    "may already have expired, and this may be the only "
                    "remaining wake-up. It exits the moment every reviewer "
                    "is done on disk, or at expiry:",
                    "```",
                    f"python3 {SCRIPTS_DIR}/agents_status.py --output-dir \"{od}\" --wait --max-seconds {remaining_budget}",
                    "```",
                    "2. END YOUR TURN.",
                    "",
                    "On wake-up, act on what woke you:",
                    "- The watchdog exited: run "
                    f"`python3 {SCRIPTS_DIR}/agents_status.py --output-dir \"{od}\"` "
                    "once. Exit 0: re-run step 8. Exit 2: launch a fresh "
                    "watchdog, end your turn.",
                    "- A subagent notification whose result begins `STATUS: "
                    "FINISHED`: no action. End your turn; the watchdog fires "
                    "when all are done.",
                    "- Any other subagent notification (no FINISHED line, an "
                    "error, a timeout): run agents_status once. A `DRAFT` "
                    "line in that agent's block: run the exact command on "
                    "its `FINALIZE_REVIEW_COMMAND` line, then end your turn.",
                    "- A task-id you have already acted on: no action.",
                    "",
                    "Never: foreground `sleep`, keepalive turns, or a status "
                    "call without a wake-up.",
                ]

            return {
                "phase": "SYNTHESIS",
                "title": "Reconcile + Verify — WAITING",
                "situation": situation,
                "actions": actions,
                "handoff": None,
                "blocks_progress": True,
            }

    # Normal reconciliation briefing (agents done or escalated)
    escalation = state.pop("_escalation_warning", None)

    git = context.get("git", {})
    git_range = state.get("resolved_params", {}).get("git_range") or git.get("git_range", "")
    changed_files_csv = git.get("changed_files_csv", "")
    od = output_dir or "<OUTPUT_DIR>"
    agents_state = state.get("agents", {})
    dispatched = agents_state.get("dispatched", [])
    completed = agents_state.get("completed", [])
    discarded_drafts = agents_state.get("discarded_drafts", [])
    change_purpose = state.get("change_purpose")
    commit_messages = state.get("commit_messages", [])

    situation = [
        _PHASE_TRANSITIONS["SYNTHESIS"],
        "",
        f"**Agents dispatched:** {', '.join(dispatched) if dispatched else 'see dispatch plan'}",
        f"**Agents completed:** {', '.join(completed) if completed else 'check status'}",
    ]
    if discarded_drafts:
        situation.append(
            "**Discarded reviewer drafts:** "
            + ", ".join(discarded_drafts)
        )

    intake = state.get("review_intake", {})
    if intake.get("status") == "closed":
        discarded = intake.get("discarded_drafts", [])
        situation.append(
            "**Review intake:** closed before synthesis; discarded "
            + (", ".join(discarded) if discarded else "no drafts")
            + "."
        )

    if change_purpose:
        situation.append(f"**Change purpose (author-stated — claims to verify, not established fact):** {change_purpose}")
    elif commit_messages:
        situation.append(f"**Change purpose (derived from commits — claims to verify, not established fact):** {'; '.join(commit_messages[:3])}")

    if escalation:
        situation.insert(0, escalation)
        situation.insert(1, "")

    stop_operation = _stop_operation(config)
    # Said once, here: intake is closed, so every later step inherits it.
    actions = [
        (f"**1. {stop_operation}** stuck agents that exceeded their timeout."
         if escalation else
         f"**1. {stop_operation}** all remaining background review agents."),
        "A reviewer completion notification arriving from now on needs no action.",
        "",
    ]
    tag = _codex_run_tag(output_dir)
    if _host(config) == HOST_CODEX and dispatched:
        actions.extend([
            "Codex task targets:",
            ", ".join(f"`{_codex_task_name(name, tag)}`" for name in dispatched),
            "",
        ])
    if _host(config) == HOST_CODEX:
        actions.extend([
            "**2. Spawn `review-reconciliator`.**",
            "- " + _codex_spawn_instruction(
                _codex_task_name("review-reconciliator", tag),
                agent_effort("review-reconciliator"),
            ),
            f"- {_codex_agent_instruction('review-reconciliator')}",
            "- Then provide exactly this prompt:",
        ])
    else:
        actions.append("**2. Dispatch `review-reconciliator`** with exactly this prompt:")
    actions.append("```")
    actions.append(
        f"Reconciliation context: {_artifact_display(od, 'reconciliation_context')}"
    )
    # The directory, never a file: a path labelled "builder" gets read,
    # and the agent only ever needs the directory on sys.path.
    actions.append(f"Plugin scripts directory: {SCRIPTS_DIR.parent}")
    actions.append(f"Output directory: {od}")
    actions.append(
        "Orchestrator notes: read orchestrator_notes in the context and "
        "answer each with an outcome and evidence; a confirmed note about "
        "severity changes that severity in the same pass, and a confirmed "
        "note that is itself a defect in the diff becomes a finding sourced "
        "to the note."
    )
    actions.append("```")
    actions.append(
        "The prompt carries nothing else — the change purpose is already in "
        "the context. A disagreement you noticed between reviewers, two "
        "findings you believe describe one concern, or any fact you want "
        "weighed goes into the context as a note, BEFORE dispatch, stated as "
        "a claim, so the reconciliator must confirm or refute it with "
        "evidence rather than adopt it. Name the path and line that would "
        "settle the claim, and never say it needs no re-derivation: a note the "
        "reconciliator may not test is a conclusion it would have to adopt. "
        "A Verify item you settled yourself by "
        "reading the code is a note too, opening with its id (\"V3: wc-csv is "
        "registered only on admin_enqueue_scripts, WCAdminAssets.php:50\"); "
        "the reconciliator's confirmation then cites `verifies=[\"V3\"]` and "
        "the record credits the item instead of leaving it unverified for the "
        "decision critic to redo:"
    )
    actions.append("```bash")
    actions.append(
        f'python3 {SCRIPTS_DIR}/reconciliation_notes.py --output-dir "{od}" '
        '--note "<one claim, stated as a claim>"'
    )
    actions.append("```")
    actions.append("")
    actions.append(
        f"**Expected output:** `{_artifact_display(od, 'review_findings_json')}` — the "
        "reconciliator's only artifact. The pipeline renders "
        f"`{_artifact_display(od, 'review_findings_md')}` from it; the agent writes no Markdown."
    )

    additional = config.get("additional_instructions") if config else None
    if additional:
        actions.append("")
        actions.append("**Reviewer-Requested Focus:**")
        actions.append(f"> {additional}")
        actions.append("Give additional weight to findings addressing this guidance.")

    handoff = [
        f"Verify `{_artifact_display(od, 'review_findings_json')}` exists before proceeding.",
    ]

    return {
        "phase": "SYNTHESIS",
        "title": "Reconcile + Verify",
        "situation": situation,
        "actions": actions,
        "handoff": handoff,
    }


# ---------------------------------------------------------------------------
# Review coverage rendering (shared by the record assembler and step 11)
# ---------------------------------------------------------------------------

def _run_wide_review_gaps(file_review):
    """Return unclaimed files that no reviewer received inline or claimed.

    `agents_with_unclaimed_review_by_file` is deliberately per-agent: one
    reviewer can leave a file unclaimed while another received it inline or
    claimed it from their queue. Only the set difference is a run-wide gap.
    """
    if not isinstance(file_review, dict):
        return {}
    unclaimed = file_review.get("agents_with_unclaimed_review_by_file")
    if not isinstance(unclaimed, dict):
        return {}
    covered_elsewhere = set()
    for field in (
        "agents_receiving_inline_diff_by_file",
        "agents_claiming_review_by_file",
    ):
        population = file_review.get(field)
        if isinstance(population, dict):
            covered_elsewhere.update(population)
    return {
        path: agents
        for path, agents in unclaimed.items()
        if path not in covered_elsewhere
    }


def _split_unscoped(file_review):
    """(unowned, excluded, orphaned): the unscoped files no domain owns but
    the planner considered reviewable, the ones it excluded by design, and
    the ones whose only matching reviewer the orchestrator skipped by
    override (a dict of path to the skipped agents). When the exclusion
    population is unmeasured everything not orphaned is unowned — the
    honest reading, since nothing proved any of them were excluded."""
    unscoped = file_review.get("unscoped_files")
    unscoped = unscoped if isinstance(unscoped, list) else []
    # Already restricted to the unscoped population by the producer
    # (`manifest_sections._override_orphaned_files`).
    orphaned = file_review.get("override_orphaned_files")
    orphaned = orphaned if isinstance(orphaned, dict) else {}
    rest = [path for path in unscoped if path not in orphaned]
    noise = file_review.get("noise_filtered_files")
    if not isinstance(noise, list):
        return rest, [], orphaned
    noise_set = set(noise)
    return (
        [path for path in rest if path not in noise_set],
        [path for path in rest if path in noise_set],
        orphaned,
    )


def _has_file_review_content(file_review):
    """True when the coverage section would render anything at all.

    This is `_render_file_review_section`'s own early-return condition,
    named. The gate that decides whether to point the report at the
    record's coverage block used to build the entire section — sorting
    three dicts and emitting a line per file — purely to test the result
    for emptiness, then discard it.
    """
    if not isinstance(file_review, dict):
        return False
    claims = file_review.get("agents_claiming_review_by_file")
    unscoped = file_review.get("unscoped_files")
    return bool(
        _run_wide_review_gaps(file_review)
        or (claims if isinstance(claims, dict) else {})
        or (unscoped if isinstance(unscoped, list) else [])
    )


def _has_file_review_gap(file_review):
    """True when something is PROVEN uncovered, claims aside.

    Files starved for every reviewer and reviewable files no domain matched
    are gaps; files the planner excluded by design are accounting.
    Inline receipt or a reviewed-file claim makes a file accounted for at
    run level; the latter remains a claim rather than proof of read. Demanding
    the verdict acknowledge "this gap" on a claims-only run converts that
    hedge into the certainty it was written to avoid.
    """
    if not isinstance(file_review, dict):
        return False
    unowned, _excluded, orphaned = _split_unscoped(file_review)
    return bool(_run_wide_review_gaps(file_review) or unowned or orphaned)


def _render_file_review_section(file_review):
    """Render the report's complete `## Review coverage` section, or "".

    One paste, three populations, each with its own honest sentence:

    * **gaps** — matched a reviewer domain, received no inline diff, and
      earned no reviewed-file claim from any matching reviewer.
    * **unscoped** — matched no reviewer domain at all, so no agent's
      scope ever contained them.
    * **claims** — never diffed inline, read from the queue by a reviewer's
      own account — the mechanism working, recorded as a claim.

    They are never merged: "no one saw it" and "someone says they saw it"
    are different facts, and so are "starved by the diff line cap" and
    "routed to nobody". Returning finished Markdown rather than a
    description is the whole point — the orchestrator's job here is to
    paste, not to summarize.
    """
    if not isinstance(file_review, dict):
        return ""
    gaps = _run_wide_review_gaps(file_review)
    claims = file_review.get("agents_claiming_review_by_file")
    claims = claims if isinstance(claims, dict) else {}
    unowned, excluded, orphaned = _split_unscoped(file_review)
    unscoped = unowned + excluded
    if not (gaps or claims or unscoped or orphaned):
        return ""

    lines = ["## Review coverage", ""]
    if gaps:
        lines.append(
            f"{len(gaps)} changed file(s) were skipped by every matching "
            "agent's diff line cap and no reviewer reported reviewing them "
            "from the review-claimable queue:"
        )
        lines.append("")
        for f_path, agents in sorted(gaps.items()):
            agents_list = agents if isinstance(agents, list) else [agents]
            skipped_by = ", ".join(
                _markdown_code_span(agent) for agent in agents_list
            )
            lines.append(
                f"- {_markdown_code_span(f_path)} (skipped by: {skipped_by})"
            )
        lines.append("")
    if orphaned:
        lines.append(
            f"{len(orphaned)} changed file(s) matched only a reviewer the "
            "orchestrator skipped and were reviewed by no one — the skip "
            "removed the one agent whose scope would have contained them:"
        )
        lines.append("")
        for f_path, agents in sorted(orphaned.items()):
            skipped_by = ", ".join(_markdown_code_span(agent) for agent in agents)
            lines.append(
                f"- {_markdown_code_span(f_path)} (skipped by override: {skipped_by})"
            )
        lines.append("")
    if unowned:
        measured = isinstance(file_review.get("noise_filtered_files"), list)
        lines.append(
            f"{len(unowned)} changed file(s) matched no reviewer's domain "
            "and were reviewed by no one — no agent's scope contained them "
            "in any form"
            + ("" if measured else
               " (this counts every changed file, including "
               "binaries and non-reviewable paths — run-level metrics count "
               "reviewable files only, so its 'uncovered' figure can be "
               "smaller)")
            + ":"
        )
        lines.append("")
        for f_path in sorted(unowned):
            lines.append(f"- {_markdown_code_span(f_path)}")
        lines.append("")
    if excluded:
        lines.append(
            f"{len(excluded)} changed file(s) were excluded from review by design "
            "(the planner's noise patterns: lock files, media and binary assets, "
            "translations, snapshots, minified or generated assets, vendored and "
            "build paths) and matched no reviewer's domain — listed for "
            "accounting, not as a gap:"
        )
        lines.append("")
        for f_path in sorted(excluded):
            lines.append(f"- {_markdown_code_span(f_path)}")
        lines.append("")
    if claims:
        lines.append("### Claimed from the review-claimable queue")
        lines.append("")
        lines.append(
            f"{len(claims)} changed file(s) never received their diff "
            "inline: a reviewer read them from the review-claimable queue, "
            "which is the designed path for files over the diff line cap. "
            "The pipeline records the claim, not the read:"
        )
        lines.append("")
        for f_path, agents in sorted(claims.items()):
            agents_list = agents if isinstance(agents, list) else [agents]
            claimed_by = ", ".join(
                _markdown_code_span(agent) for agent in agents_list
            )
            lines.append(
                f"- {_markdown_code_span(f_path)} (claimed by: {claimed_by})"
            )
        lines.append("")
    return "\n".join(lines).rstrip("\n")


# ---------------------------------------------------------------------------
# Step 9: Review Record
# ---------------------------------------------------------------------------

def _step_9_review_record(mode, state, context, config, output_dir):
    """Step 9: Review Record — read what the pipeline assembled.

    This step used to have the orchestrator author the audience report from
    the ledger, which meant the audience-facing document was born BEFORE
    the decision critic ran and had to be edited back into agreement with
    a ledger that moved underneath it. Authoring moved wholesale to step
    11, after validation. What is left here is a reading step: the
    pipeline has already assembled the review record — the complete,
    machine-written account of the run — and the orchestrator's job is to
    read it and satisfy itself that it presents a review worth standing
    behind before the critic starts pulling on it.
    """
    od = output_dir or "<OUTPUT_DIR>"
    degradation = state.get("degradation", {})

    situation = []
    actions = []

    change_purpose = state.get("change_purpose")
    commit_messages = state.get("commit_messages", [])

    # Rendered once, at step 8. The orchestrator wrote this text itself at
    # step 4 and the reconciliation context carries it; run 3's
    # transcript held four copies of an 8.1 KB purpose. Point, don't paste.
    if change_purpose:
        situation.append(
            "**Change purpose:** written by you at step 4 to "
            f"`{_artifact_display(od, 'change_purpose')}` and carried in the "
            "reconciliation context — the reconciled findings, not that "
            "framing, are the source of truth."
        )
    elif commit_messages:
        situation.append(f"**Change purpose (from commits — the reconciled findings, not this framing, are the source of truth):** {'; '.join(commit_messages[:3])}")

    situation.extend(_format_reconciliation_verification(state))

    if degradation.get("reconciliation_failed"):
        # The sanctioned LLM-authored fallback. With no ledger there is no
        # record to assemble, so there is nothing for this step to hand
        # over; the raw agent output is the only material, and step 11
        # asks for the manual synthesis.
        situation.append(
            "⚠️ Reconciliation failed — there is no findings ledger, so the "
            "pipeline assembled no review record. This run is in degraded "
            "mode and works from raw agent output."
        )
        actions.append(
            f"Read the individual `{od}/reviewers/<reviewer>/review.md` files directly "
            "(raw agent output) and build your own picture of the change."
        )
        actions.append(
            f"You will synthesize `{_artifact_display(od, 'review_report')}` manually at step 11, "
            "from that raw output. Do not write it now — the decision "
            "critic runs first."
        )
        return {
            "phase": "SYNTHESIS",
            "title": "Review Record",
            "situation": situation,
            "actions": actions,
            "handoff": None,
        }

    # Three states, never two — the same discipline step 10's
    # `critic_source` follows a hundred lines below. A run that recorded
    # NO assembly outcome (older state, a briefing fetched on its own) has
    # not been measured, and saying "the record is assembled at <path>" for
    # it states a fact nothing established. An unmeasured absence and a
    # measured success are different claims.
    record_outcome = state.get("review_record")
    if not isinstance(record_outcome, dict):
        actions.append(
            f"**Read `{_artifact_display(od, 'review_record')}` if it is there.** This run "
            "recorded no assembly outcome, so whether the pipeline wrote "
            "the record is unknown — look, rather than assume either way. "
            f"If it is absent, read `{_artifact_display(od, 'review_findings_json')}` directly; "
            "it is the canonical ledger the record projects."
        )
    elif record_outcome.get("status") != "complete":
        situation.append(
            f"⚠️ The pipeline could not assemble `{_artifact_display(od, 'review_record')}`. "
            f"Read `{_artifact_display(od, 'review_findings_json')}` directly instead — it is the "
            "canonical ledger the record would have projected."
        )
    else:
        actions.append(
            f"**The review record is assembled at `{_artifact_display(od, 'review_record')}`.** "
            "The pipeline wrote it from the findings ledger and this run's "
            "own measurements — findings, verified checks, the reconciler's "
            "assessment, observations, dropped sources, answered notes, run "
            "notes, and the coverage measurement. Nothing in it was authored "
            "by an agent, and nothing in the ledger is missing from it: read "
            f"the record, not `{_artifact_name('review_findings_json')}` through "
            "a script of your own."
        )
        actions.append("")
        actions.append(
            "Read it end to end and verify it presents the review you would "
            "stand behind: the findings are the ones you expect, the "
            "coverage section matches what the run actually reached, and "
            "nothing in it surprises you. Then proceed."
        )
        actions.append("")
        actions.append(
            "**Do not edit it, and do not write a report yet.** The record "
            "is the pipeline's own account and stays machine-written; the "
            f"audience-facing `{_artifact_name('review_report')}` is authored from a "
            "source-bound settlement at step 11, after the decision critic "
            "has run and any adjustments have landed. Writing prose now "
            "would only be prose that has to be corrected later."
        )

    actions.append("")
    # The reviewers' own §Empirical Probes, not a copy of it: the
    # orchestrator spot-checks at steps 9 and 10 under the same rules.
    actions.append(
        "**Empirical verification rules** (the ones every reviewer and the "
        "decision critic follow) for any claim you spot-check by running code:"
    )
    actions.append(empirical_probe_rules())

    return {
        "phase": "SYNTHESIS",
        "title": "Review Record",
        "situation": situation,
        "actions": actions,
        # No gate: this step asks the orchestrator for no artifact. The
        # record is the pipeline's own write, and gating on a file the
        # pipeline just wrote would be theatre — the same reason step 10's
        # quick-skip branch carries no handoff.
        "handoff": None,
    }


# ---------------------------------------------------------------------------
# Step 10: Decision Critic
# ---------------------------------------------------------------------------

# Distinguishes "step 10's orchestration never ran" from the measured
# absence it records as `None`. A briefing that cannot tell them apart
# reports a filesystem it never looked at.
_NO_RECORDED_SOURCE = object()


def _step_10_decision_critic(mode, state, context, config, output_dir):
    """Step 10: Decision Critic — stress-test conclusions."""
    od = output_dir or "<OUTPUT_DIR>"
    review_record_name = _artifact_name("review_record")
    findings_md_name = _artifact_name("review_findings_md")
    findings_json_name = _artifact_name("review_findings_json")

    # Quick-mode critic skip: low-risk verdicts don't need stress-testing
    recon_verdict = state.get("reconciliation_verdict", "")
    skip_critic = quick_mode_skips_critic(config, recon_verdict)

    if skip_critic:
        situation = [
            _PHASE_TRANSITIONS["VALIDATION"],
            f"Quick mode is active and reconciliation verdict is **{recon_verdict}** — "
            "skipping the decision critic. Low-risk verdicts do not need stress-testing.",
        ]
        actions = [
            f"Nothing to do here. The pipeline recorded the skip itself in "
            f"`{_artifact_display(od, 'critic_verdict')}`, and step 11 derives the "
            f"published verdict from `{_artifact_display(od, 'review_findings_json')}`.",
            "",
            "Proceed to the next step.",
        ]
        # No handoff: this branch asks the orchestrator for no artifact, and
        # a gate on a file the pipeline writes would be theatre.
        handoff = None

        return {
            "phase": "VALIDATION",
            "title": "Decision Critic",
            "situation": situation,
            "actions": actions,
            "handoff": handoff,
        }

    degradation = state.get("degradation", {})

    situation = [_PHASE_TRANSITIONS["VALIDATION"]]
    actions = []

    # Determine which file the critic should review.
    #
    # By EXISTENCE, recorded at step 10's orchestration into
    # `state["critic_source"]`, because this module is pure. The two things
    # this replaced were both proxies for existence and both wrong: a
    # `report_synthesis_failed` degradation key that no writer under
    # scripts/ ever set (so the fallback never fired, however badly step 9
    # had gone), and the findings-render outcome, which reports `complete`
    # for a run that had no ledger to render — pointing the critic at a
    # Markdown file nobody wrote.
    #
    # Order is preference, not availability: the machine-assembled record
    # first, the pipeline-rendered findings Markdown second, and the
    # canonical ledger last — the critic can read JSON, and a raw findings
    # list is a worse read than a rendering but an infinitely better one
    # than a missing file. The audience report is not in the list at all:
    # it is authored at step 11, after this critic runs.
    critic_source = state.get("critic_source", _NO_RECORDED_SOURCE)
    if critic_source is _NO_RECORDED_SOURCE:
        # No recorded facts at all (step 10's orchestration never ran).
        # That is not a measured absence and must not render as one, so
        # the nominal target stands.
        critic_target = _artifact_display(od, "review_record")
    elif critic_source is None:
        # Measured absence: step 10 looked and found none of the three.
        critic_target = _artifact_display(od, "review_record")
        situation.append(
            f"⚠️ No review artifact was found to stress-test — neither "
            f"{review_record_name}, {findings_md_name}, nor "
            f"{findings_json_name} is present. The critic has nothing to "
            "read; expect its verdict to be unusable."
        )
    else:
        source_keys = {
            review_record_name: "review_record",
            findings_md_name: "review_findings_md",
            findings_json_name: "review_findings_json",
        }
        critic_target = _artifact_display(
            od, source_keys.get(critic_source, "review_record")
        )
        if critic_source != review_record_name:
            reason = (
                " (the findings Markdown render did not complete)"
                if critic_source == findings_json_name
                and degradation.get("findings_markdown_incomplete")
                else ""
            )
            situation.append(
                f"⚠️ `{review_record_name}` is missing — critic will "
                f"review `{critic_source}` instead{reason}."
            )

    ledger_status = state.get("ledger_status")
    has_findings = (
        ledger_status == "ok" if ledger_status is not None
        else not degradation.get("reconciliation_failed")
    )
    findings_path = _artifact_display(od, "review_findings_json")

    codex_host = _host(config) == HOST_CODEX
    tag = _codex_run_tag(output_dir)
    if codex_host:
        actions.append(
            "Spawn `decision-reviewer` to stress-test the review conclusions. "
            + _codex_spawn_instruction(
                _codex_task_name("decision-reviewer", tag),
                agent_effort("decision-reviewer"),
            )
        )
        actions.append(
            _codex_agent_instruction("decision-reviewer")
        )
    else:
        actions.append(
            "Dispatch the `decision-reviewer` agent to stress-test the review conclusions."
        )
    actions.append("")
    actions.append("Use this dispatch prompt:")
    actions.append("```")
    if has_findings:
        # Two paths, both read directly — no context document is built.
        # The record IS the curated read (it renders the ledger through the
        # same renderer, with each finding's `fN` and check's `cN` id), and the
        # ledger itself is the machine-readable anchor the critic keys its
        # adjustments by. A builder that merged them into a third file
        # existed only because the record did not.
        actions.append(
            f"Review record to stress-test (for critic.py --report): "
            f"{critic_target}"
        )
        actions.append(
            f"Structured findings (for critic.py --context): {findings_path}"
        )
    else:
        actions.append(f"Review document to stress-test: {critic_target}")
        actions.append(f"No structured findings available (reconciliation failed) — critique the document directly without --context.")
    actions.append(f"Output directory: {od}")
    # The directory, never a file, like the step-8 prompt: the critic saves
    # through critic.py and must run the same code the run was built with,
    # not whatever another session's plugin-root pointer names.
    actions.append(f"Plugin scripts directory: {SCRIPTS_DIR.parent}")
    git = context.get("git", {})
    head_ref = git.get("head_ref")
    head_sha = git.get("head_sha")
    if head_ref and head_sha:
        actions.append(f"Checkout: {head_ref} @ {str(head_sha)[:12]}")
    else:
        actions.append(
            "Checkout: unknown — verify `git rev-parse --abbrev-ref HEAD` and "
            "`git rev-parse HEAD` yourself before reading any file."
        )
    verification = state.get("reconciliation_verification")
    line = "Reconciliation verification: " + describe_reconciliation_verification(state)
    if not isinstance(verification, dict) or verification.get("status") == "unverified":
        line += (
            " Verify every finding against the source yourself; the record's "
            "verifications are not evidenced by an observed read."
        )
    actions.append(line)
    # The critic runs code to verify claims, so it carries the reviewers'
    # §Empirical Probes verbatim; its definition holds no copy to drift.
    actions.append("Probe rules for any code you run:")
    actions.append(empirical_probe_rules())
    actions.append(f"Context: <one-line summary of PR scope, verdict, and finding count>")
    actions.append(
        "Return STAND, REVISE, or ESCALATE. Author findings first at "
        f"`{_scratch_display(od, _artifact_name('critic_findings'))}`, then publish the findings "
        "and verdict through `critic.py --save` for every verdict. Never "
        "write a canonical `decision-critic-*` artifact directly."
    )
    actions.append(
        "On REVISE, also author every finding or check adjustment in "
        f"`{_scratch_display(od, _artifact_name('critic_adjustments'))}`; on a STAND that "
        f"carries wording corrections, that file holds {STAND_BATCH_RULE}. "
        "Pass it to the same `critic.py --save` command, per your agent "
        "instructions; a bare STAND or an ESCALATE invokes the command "
        "without an adjustments file. A recommendation that exists only as "
        "prose cannot reach the machine-readable ledger, while a raw write "
        "bypasses its source-bound commit."
    )
    actions.append("```")
    actions.append("")
    actions.append("**Wait for the critic to finish — do not run in background.**")
    actions.append("")
    actions.append(
        "Read the critic's verdict — before acting on it, and before any "
        "adjustments. The critic saved it itself, through `critic.py "
        "--save`, the channel that validates the whole artifact set and "
        "writes it atomically:"
    )
    actions.append("```bash")
    actions.append(f'cat "{_artifact_display(od, "critic_verdict")}"')
    actions.append("```")
    actions.append(
        "**You write nothing here.** That file is the critic's own "
        "artifact and it already exists; a second, hand-written copy would "
        "be an unvalidated writer of a file three things depend on — the "
        "admission gate inside the adjustments applier, step 11's derived "
        "verdict, and the critic's measured duration, which is keyed on "
        "this file's mtime. A mistranscription would overwrite a "
        "channel-validated verdict with a typo."
    )
    actions.append(
        "If the file is absent, the critic produced no verdict. Write "
        "nothing in its place and carry on: a dispatched critic that "
        "produced no verdict is a run that lost its stress test, step 11 "
        "reports it as a degradation, and a stand-in would hide exactly "
        "that."
    )
    # On Codex a plain message starts no turn, and a second spawn under
    # the first attempt's task name is refused.
    if codex_host:
        send_how = (
            " with `followup_task` to "
            f"`{_codex_task_name('decision-reviewer', tag)}` (a plain "
            "message starts no turn on Codex)"
        )
        redispatch_how = (
            " and spawn arguments under task name "
            f"`{_codex_task_name('decision-reviewer', tag, 2)}`"
        )
    else:
        send_how = redispatch_how = ""
    actions.append(
        "If the critic terminated with an API error (a safeguard refusal "
        "or an invalid_request) after it started and before its verdict "
        f"file exists: send it one message{send_how}, `Continue from where you "
        "stopped and save your verdict through critic.py --save`, and "
        "wait again; do not read its draft files, since restating them "
        "makes you a co-author of the proposal you adjudicate next. If it "
        f"cannot be resumed, dispatch it once more with the same prompt{redispatch_how}, "
        "once. Either way, note the retry in your step-11 report's run "
        "notes with the error text, since telemetry cannot see it yet."
    )
    actions.append("")
    actions.append("Act on the critic's verdict:")
    actions.append("")
    actions.append(
        "**STAND** — No changes to severities or verdict; the review stands "
        "as reconciled. If the critic filed wording corrections (`correct` "
        "entries), adjudicate them exactly as under REVISE below; the "
        "assessment and recommendations stand, since nothing they rest on "
        "moved. Then proceed to the next step."
    )
    actions.append("")
    actions.append(
        "**REVISE** — the machine-readable ledger updates first, the prose second:"
    )
    actions.append(
        f"1) Read the critic's recommendations, the committed proposal IDs "
        f"in `{_artifact_display(od, 'critic_adjustments')}`, the source-bound marker "
        f"in `{_artifact_display(od, 'critic_verdict')}`, the current "
        f"`{_artifact_display(od, 'review_findings_json')}` ledger, and the source files needed to "
        f"probe each material claim."
    )
    actions.append(
        "2) Probe the claims with `git grep`/`Read`, then author ONLY "
        f"this schema-2 adjudication request at `{_scratch_display(od, 'critic-adjudication.json')}`:"
    )
    actions.append("```json")
    actions.append("{")
    actions.append('  "schema": 2,')
    actions.append('  "verified": ["<script-assigned-adjustment-id>"],')
    actions.append('  "refuted": [')
    actions.append("    {")
    actions.append(
        '      "adjustment_id": "<another-script-assigned-adjustment-id>",'
    )
    actions.append(
        '      "rejection_reason": "<what the source probe disproved>"'
    )
    actions.append("    }")
    actions.append("  ],")
    actions.append('  "revised_assessment": null,')
    actions.append('  "revised_recommendations": null')
    actions.append("}")
    actions.append("```")
    actions.append(
        "   Account for positive claims PER ENTRY, never in aggregate. Put "
        "only individually confirmed IDs in `\"verified\"` and only "
        "individually disproved IDs in `\"refuted\"`, each refutation with "
        "its non-empty reason. Every committed ID omitted from both lists is "
        "derived as `not_checked`. The orchestrator never edits the committed "
        "proposal. `revised_assessment` and `revised_recommendations` stay "
        "null unless you revise that text: a revised assessment is a "
        "string, and revised recommendations are an object with keys among "
        + ", ".join(f"`{priority}`" for priority in RECOMMENDATION_PRIORITIES)
        + ", each a list of non-empty strings; an empty value is refused. "
        f"A batch that moves {LEDGER_MOVES} "
        "invalidates the reconciler's assessment and "
        "recommendations, and these are where the revised text goes. A "
        "wording-only batch leaves both standing: supply revised text only "
        "when a verified correction contradicts them (a corrected "
        "recommendation the ledger's recommendations restate). Revised "
        "text rides the applied batch and invalidates the reconciler's "
        "text on the record; a batch you refute whole installs neither."
    )
    actions.append(
        "3) Save the request there, then run "
        "the validating adjudication channel exactly once:"
    )
    actions.append("```bash")
    actions.append(
        f'python3 {SCRIPTS_DIR}/critic_adjustments.py adjudicate '
        f'--output-dir "{od}" < "{_scratch_display(od, "critic-adjudication.json")}"'
    )
    actions.append("```")
    actions.append(
        "A successful handoff reports `RECORDED ADJUDICATION`, the derived "
        "`VERIFIED | REFUTED | NOT_CHECKED` counts, `REVISED ASSESSMENT: "
        "present|absent|not installed`, `REVISED RECOMMENDATIONS: "
        "present|absent|not installed`, "
        "`APPLIED | REJECTED`, and the `LEDGER VERDICT`, plus a "
        f"`RECORDED IN {_artifact_name('review_findings_json')}:` line naming "
        "the ledger keys that now hold the result (`applied_critic_adjustments`, "
        "`rejected_critic_adjustments`, `invalidated_assessments`, "
        "`invalidated_recommendations`); nothing else records the "
        "adjudication, so do not look for it in other files or runs. On "
        "any `REJECTED:` line, correct only the temp request and resubmit it; "
        "never edit the output artifact or bypass `adjudicate`."
    )
    actions.append(
        f"The adjudication channel verifies "
        f"`{_artifact_display(od, 'critic_verdict')}` "
        f"against the committed proposal digest and then records your "
        f"adjudication in `{_artifact_display(od, 'review_findings_json')}` in a single write "
        f"through the ledger's sole writer."
    )
    actions.append(
        "Never hand-edit the findings ledger either: that one write "
        "carries provenance, invalidates the reconciler's prior assessment and recommendations "
        "when an accepted operation moves the ledger, and each of them when you supply its revised "
        "text, installs what you supplied, recounts findings, and derives the "
        "final ledger verdict. Refuted operations do not invalidate or "
        "replace the assessment or recommendations."
    )
    actions.append(
        f"4) Nothing else to edit. The pipeline re-assembles "
        f"`{_artifact_display(od, 'review_record')}` from the updated ledger at step 11, and "
        f"`{_artifact_name('review_report')}` is authored there — once, from that settled "
        f"record. There is no report to bring back into agreement with the "
        f"JSON, which is exactly why authoring waits until after you."
    )
    actions.append(
        "   The script-derived per-entry outcome reaches the record on "
        "its own. Never report the batch in aggregate anywhere — \"all N "
        "probed\" over a batch where one entry went unprobed publishes "
        "that entry as verified, which is the exact false claim per-entry "
        "outcome tracking exists to prevent."
    )
    actions.append("")
    actions.append(
        "**ESCALATE** — nothing to do here. The pipeline forces the "
        "published verdict to **COMMENT** at step 11: an ESCALATE means the "
        "review's conclusions did not survive the stress test, so none of "
        "them is strong enough to gate a merge."
    )
    actions.append("")
    actions.append(
        "**You do not write a final review verdict.** Step 11 DERIVES it "
        f"from `{_artifact_display(od, 'review_findings_json')}` — the one artifact whose verdict "
        "was actually computed from findings, and which the adjustments "
        "command above recomputes for you. Transcribing a verdict by hand "
        "is how a review holding a critical finding used to publish COMMENT."
    )

    handoff = [
        f"You have READ `{_artifact_display(od, 'critic_verdict')}` if the critic "
        f"saved one, and written nothing verdict-shaped yourself. If the "
        f"critic produced no verdict, that file is absent and stays "
        f"absent — step 11 reports it.",
        f"On REVISE, or a STAND with corrections: `{_artifact_display(od, 'review_findings_json')}` "
        f"carries the applied adjustments. Nothing else needs syncing — step 11 re-assembles "
        f"the record from that ledger before the report is written.",
    ]

    return {
        "phase": "VALIDATION",
        "title": "Decision Critic",
        "situation": situation,
        "actions": actions,
        "handoff": handoff,
    }


# ---------------------------------------------------------------------------
# Step 11: Present Results
# ---------------------------------------------------------------------------

# The report's voice. Bot runs override this wholesale through
# `output_instructions` in the run configuration (pirategoat-bot seeds it, and
# the result IS the posted PR comment); interactive runs fall back to the
# mode-appropriate default below. These live at step 11 because that is
# where the report is authored — once, from the final post-critic state.
# Default output instructions for PR mode
# One grouping rule for both default voices, built from the ledger's own
# severity vocabulary: the old hand-written "critical > important > consider"
# mapped five severities onto three labels, one of them a real severity's
# name, so a report headed two high findings "Critical".
_SEVERITY_GROUPING = (
    "by severity, each group headed by the ledger's own severity name, "
    "highest first ("
    + " > ".join(VALID_SEVERITIES)
    + "); omit empty groups and never relabel a severity (a high finding "
    "is never headed Critical)"
)

_DEFAULT_OUTPUT_INSTRUCTIONS_PR = """\
Address the PR author by first name — use a warm, collegial tone.
Be specific and actionable, not vague.
Acknowledge intent or effort before raising concerns.
Frame suggestions collaboratively: "What if we...?" not "You should..."
Say what's genuinely good, plainly.

STRUCTURE:
- Brief human recap (3-5 short bullets: what you noticed, what matters)
- Below a ---, detailed findings in a collapsible <details> block
- For each finding: the file/line, what's wrong, what to do about it
- Group findings """ + _SEVERITY_GROUPING + """

Include a clear verdict recommendation and summary of key findings.
Keep it actionable — every finding should have a concrete recommendation.
Carry every reconciled finding into the report as a finding — do not demote
one into narrative-only "tradeoff"/"note to be aware of" prose. Never present
an unverified likelihood claim ("rare", "narrow corner", "coincidental") as
fact; if the findings don't verify it, don't assert it.
"""

_DEFAULT_OUTPUT_INSTRUCTIONS_BRANCH = """\
Be specific and actionable, not vague.
Frame suggestions collaboratively.

STRUCTURE:
- Brief summary of key findings
- Detailed findings grouped """ + _SEVERITY_GROUPING + """
- For each finding: the file/line, what's wrong, what to do about it

Include a clear verdict recommendation and summary of key findings.
Keep it actionable — every finding should have a concrete recommendation.
Carry every reconciled finding into the report as a finding — do not demote
one into narrative-only "tradeoff"/"note to be aware of" prose. Never present
an unverified likelihood claim ("rare", "narrow corner", "coincidental") as
fact; if the findings don't verify it, don't assert it.
"""



def _derived_markdown_status_line(state, output_dir, *, key, label, suffix=None):
    """Summarize one derived-Markdown outcome for a human.

    Both derived families — the per-reviewer `reviewers/<reviewer>/review.md` rendered
    at step 8 and the ledger Markdown rendered at steps 9 and 11 — are
    best-effort renders that record the same written/expected/status
    outcome, so they report through one helper rather than two that drift.
    `suffix` is passed to the printed recovery command, which is what makes
    that command rebuild the family the line is actually about.
    """
    outcome = state.get(key)
    if not isinstance(outcome, dict) or outcome.get("ran") is not True:
        detail = "materialization did not run"
    else:
        written = outcome.get("written", 0)
        expected = outcome.get("expected", 0)
        if outcome.get("status") == "complete" and written == expected:
            if written > 0:
                return f"{label}: materialized {written}/{expected} files."
            # A completed render of zero sources is a measured zero, not a
            # gap. Warning about it and offering a recovery command sends
            # the reader after work that cannot exist — there is no source
            # JSON in the directory for the command to render.
            return f"{label}: nothing to render (no source JSON)."
        detail = f"materialization {outcome.get('status', 'incomplete')} ({written}/{expected} files)"

    command = (
        f"python3 {shlex.quote(str(SCRIPTS_DIR / 'review_markdown.py'))} "
        f"materialize {shlex.quote(str(output_dir))}"
    )
    if suffix:
        command += f" --suffix {shlex.quote(suffix)}"
    return f"⚠️ {label}: {detail}; regenerate with: `{command}`."


def _run_degraded(state):
    """Did finalize publish a degraded run?

    One predicate, read by every step that can be a run's last — step 11
    (bot mode) and step 12 (interactive) — so the completion footer cannot
    tell one host the truth and the other a checkmark. An unfinalized run
    reads as not degraded: there is no outcome to report, and claiming one
    either way would be a fabrication.
    """
    status = state.get("pipeline_status")
    return bool(status) and status != "success"


def _settlement_lines(state):
    """Render settled state according to its publication phase.

    Reads the facts step 11's orchestration recorded in state rather than
    re-opening the terminal result — this module is pure, the same division
    that already puts `critic_source` in state for step 10.

    A prepare pass may describe state as prepared, but must not call it a
    projection: the terminal result does not exist yet. A publish pass can
    say published because the report handoff and terminal marker now exist.
    A run whose settlement never ran records nothing rather than fabricating
    a success line.
    """
    status = state.get("pipeline_status")
    if not status:
        return None
    verdict = state.get("verdict") or "unknown"
    source = state.get("verdict_source")
    source_suffix = f" ({source})" if source else ""
    label = (
        "Prepared state"
        if state.get("publication_pending") is not False
        else "Published"
    )
    lines = [f"{label}: status={status}  verdict={verdict}{source_suffix}"]
    notes = state.get("degradation_notes")
    if isinstance(notes, list) and notes:
        lines.append("Degradations:")
        lines.extend(f"  - {note}" for note in notes)
    return lines


def _caller_output_instructions(config):
    """The caller's report voice as briefing lines, or [] when none is set.

    pirategoat-bot seeds `output_instructions` into the run configuration;
    the report is then posted verbatim as the PR comment, so every report
    the step authors carries these lines in place of a default voice.
    """
    output_instructions = (config or {}).get("output_instructions")
    if not output_instructions:
        return []
    return ["**Output instructions (caller override):**", output_instructions]


def _report_authoring_actions(mode, state, context, config, output_dir):
    """The step-11 block that authors or regenerates the bound report.

    This is the whole of the review's audience-facing output, and in bot
    mode it IS the posted GitHub PR comment (pirategoat-bot reads the file
    verbatim). It is authored here, at the end, for one reason: nothing
    presentation-shaped exists while the decision critic runs, so there is
    no pre-critic prose for a REVISE to chase. Everything the report needs
    is settled by now — the ledger has absorbed any adjustments, the record
    has been re-assembled from it, and the verdict has been derived. The
    source fingerprint handles the exceptional late change by rejecting
    stale prose and requiring regeneration before publication.
    """
    od = output_dir or "<OUTPUT_DIR>"
    override = _caller_output_instructions(config)
    abstained = state.get("verdict") == PUBLISHED_NOT_APPLICABLE
    degradation = state.get("degradation", {})
    handoff_status = state.get("report_handoff_status")
    regenerate = handoff_status in {
        "source_changed", "stale_report_unchanged", "unbound_report",
    }
    actions = []

    reconciliation_failed = bool(degradation.get("reconciliation_failed"))
    ledger_status = state.get("ledger_status")
    ledger_usable = ledger_status == "ok"
    ledger_absent = ledger_status == "absent"
    record_outcome = state.get("review_record")
    record_usable = (
        not reconciliation_failed
        and ledger_usable
        and isinstance(record_outcome, dict)
        and record_outcome.get("status") == "complete"
    )
    settled_source_label = (
        "pipeline's reason below"
        if abstained
        else "newly settled record and ledger below"
        if ledger_usable
        else "available finalized reviewer sources below"
    )

    if handoff_status == "source_changed":
        actions.append(
            "⚠️ **The prepared report source changed during re-settlement.** "
            "The existing report is stale and cannot be published. "
            f"Regenerate it from the {settled_source_label}."
        )
        actions.append("")
    elif handoff_status == "stale_report_unchanged":
        actions.append(
            "⚠️ **The rejected stale report has not changed.** Regenerate "
            f"it from the {settled_source_label} before "
            "re-running step 11."
        )
        actions.append("")
    elif handoff_status == "unbound_report":
        actions.append(
            "⚠️ **The existing report predates a prepared source binding.** "
            "It is not deliverable as-is. Regenerate it from the "
            f"{settled_source_label}, then re-run step 11."
        )
        actions.append("")

    # Host context banner passthrough — if degraded, surface at the top.
    banner = (context.get("host_context") or {}).get("banner") or {}
    if banner.get("degraded"):
        record_projection = (
            " (the pipeline renders the same blockquote onto the record "
            "from the findings JSON)"
            if ledger_usable and not abstained
            else ""
        )
        actions.append(
            f"**Host context banner:** prepend this blockquote to the top of "
            f"`{_artifact_name('review_report')}`{record_projection}:"
        )
        actions.append("")
        actions.append(f"> **⚠ Host Context Banner:** {banner.get('message', '')}")
        actions.append("")

    if abstained:
        nothing = state.get(NOTHING_REVIEWABLE_STATE_KEY) or {}
        reason = nothing.get("skip_reason", "no changed file is reviewable.")
        caution = (
            "Do not describe the change as safe or correct; no reviewer "
            "read it. If a human should look at the filtered files (a "
            "dependency bump can carry a security fix or a supply-chain "
            "risk), say so in one sentence."
        )
        warnings = state.get("dispatch_plan_warnings") or []
        if warnings:
            caution += (
                " Name each planner warning, since it says what else did "
                f"not run: {'; '.join(map(str, warnings))}."
            )
        if override:
            # The caller's voice rules govern the posted note, including
            # whether a verdict label appears at all, so this says what to
            # convey and leaves the form to them.
            return actions + [
                f"Write `{_artifact_display(od, 'review_report')}` as a short "
                "note, not a review. Convey once, in your own words, that "
                f"nothing was reviewed and why (the pipeline recorded: "
                f"{reason}), and that this is "
                f"neither an approval nor a request for changes. {caution} "
                "Follow the caller's output instructions below for the form.",
                "",
                *override,
            ]
        return actions + [
            f"Write `{_artifact_display(od, 'review_report')}` as a short "
            "note, not a review. Say once, in your own words, that nothing "
            f"was reviewed and why; the pipeline recorded: {reason} "
            f"State that the verdict is {PUBLISHED_NOT_APPLICABLE}, neither "
            f"an approval nor a request for changes. {caution}",
        ]

    action_verb = "Regenerate" if regenerate else "Author"
    actions.append(
        f"**{action_verb} `{_artifact_display(od, 'review_report')}` now"
        + (".** " if regenerate else " — once.** ")
        + "This is the "
        "audience-facing presentation of the review"
        + (
            ", and it is posted verbatim as the PR comment."
            if not config.get("interactive", True)
            else "."
        )
    )
    actions.append("")

    if reconciliation_failed:
        actions.append(
            "⚠️ Reconciliation failed, so there is no ledger and no review "
            f"record. Synthesize the report manually from the raw "
            f"`{od}/reviewers/<reviewer>/review.md` files — this is the sanctioned "
            "degraded path. Say plainly in the report that reconciliation "
            "failed and the findings are unreconciled."
        )
    elif ledger_absent:
        actions.append(
            "⚠️ The canonical ledger is absent, so there is no usable review "
            f"record. Synthesize the report manually from the finalized "
            f"`{od}/reviewers/<reviewer>/review.md` files and say plainly that the "
            "findings are unreconciled."
        )
    elif not ledger_usable:
        actions.append(
            "⚠️ The canonical ledger was rejected at the pipeline boundary "
            f"(status: `{ledger_status or 'unavailable'}`), so it is "
            "not valid report source context. Synthesize the report manually "
            f"from the finalized `{od}/reviewers/<reviewer>/review.md` files and say "
            "plainly that the findings are unreconciled."
        )
    elif record_usable:
        actions.append(
            f"**Source:** `{_artifact_display(od, 'review_record')}` — the pipeline's own "
            "machine-assembled account of this run, re-assembled moments "
            f"ago from the final ledger — and `{_artifact_display(od, 'review_findings_json')}`, "
            "the canonical ledger it projects. The record is the reference "
            "the report must not contradict: every finding, severity, "
            "count, check, and coverage statement in your report has to "
            "agree with it."
        )
    else:
        actions.append(
            f"**Source:** `{_artifact_display(od, 'review_findings_json')}` — the canonical "
            f"ledger. The pipeline could not assemble `{REVIEW_RECORD_MD}` "
            "for this run, so read the ledger directly."
        )
    actions.append("")

    # The report's voice: the caller's override verbatim when one exists
    # (bot mode seeds it into the run configuration), otherwise the
    # mode-appropriate default with the PR author's name folded in.
    if override:
        actions.extend(override)
    elif mode == "pr":
        pr = context.get("pr", {})
        author_name = pr.get("author_name", "")
        if author_name:
            first_name = author_name.split()[0]
            instructions = _DEFAULT_OUTPUT_INSTRUCTIONS_PR.replace(
                "Address the PR author by first name",
                f"Address {first_name} by name"
            )
        else:
            instructions = _DEFAULT_OUTPUT_INSTRUCTIONS_PR
        actions.append("**Output instructions (default — PR mode):**")
        actions.append(instructions)
    else:
        actions.append("**Output instructions (default — branch mode):**")
        actions.append(_DEFAULT_OUTPUT_INSTRUCTIONS_BRANCH)

    actions.append("")
    verdict_source_clause = (
        f"it came from `{_artifact_display(od, 'review_findings_json')}`, and the report is a "
        "presentation of that decision, not a second one."
        if ledger_usable
        else "the rejected or absent ledger is not a source for this report, "
             "so present the pipeline's fallback or override, not a second "
             "decision."
    )
    actions.append(
        "Include a verdict (APPROVE, REQUEST_CHANGES, or COMMENT) matching "
        "the one the pipeline derived and printed below — "
        f"{verdict_source_clause}"
    )

    if ledger_usable:
        actions.append(
            f"**What held comes from the ledger, never from memory.** Any "
            f"\"what we checked and it held\" / \"verified absences\" "
            f"content in the report is quoted from the `## Verified Checks` "
            f"section of the record — the reconciliator recorded there "
            f"exactly the checks that "
            f"survived its method judgment, with attribution. Do not "
            f"reconstruct that list from what you recall reviewers saying: "
            f"a check the reconciliator rejected as method-inadequate "
            f"would come back as fact. If that section is absent, nothing "
            f"was recorded as held — write no such section rather than "
            f"filling one in."
        )

    # Coverage. The measurement itself is already rendered, complete and
    # hedged, in the record — so the report quotes it rather than
    # re-deriving it. A field run once paraphrased "skipped by every
    # matching agent's diff line cap and no reviewer reported reviewing
    # them" into "read by nobody", false for 8 of 41 files.
    if record_usable and _has_file_review_content(state.get("file_review")):
        gap_clause = (
            " The verdict must acknowledge this gap."
            if _has_file_review_gap(state.get("file_review"))
            else ""
        )
        actions.append("")
        actions.append(
            f"**⚠ Review coverage.** The record carries a `## Review "
            f"coverage` section. Copy it into `{_artifact_display(od, 'review_report')}` "
            "VERBATIM. You may add your own commentary AFTER the block; "
            "never restate, summarize, re-count, or edit the machine's "
            "sentences — the hedges in them are the measurement, and a "
            f"tighter paraphrase is a false claim.{gap_clause}"
        )

    actions.append("")
    actions.append(
        "**Coverage and scope facts come only from the record.** What the "
        "review reached is the record's `## Review coverage` section and its "
        "run notes; a sentence about the review's reach, coverage, or scope "
        "that appears in the critic's findings and not there is unverified "
        "and must not enter the report."
    )
    foreign = state.get("critic_prose_paths_outside_diff")
    if isinstance(foreign, list) and foreign:
        actions.append(
            f"The critic's findings name {len(foreign)} path(s) not in this "
            f"diff: {_format_path_list(foreign)}. A claim about any of them is not a fact about "
            "this review's reach; carry it into the report only as the "
            "critic's own verification note, never as coverage."
        )

    actions.append("")
    actions.append(
        "**This is a source-bound handoff.** Write from the exact settled "
        "sources above. The next step-11 pass rechecks their fingerprint "
        "before terminal publication and rejects this report if settlement "
        "changed underneath it."
    )
    return actions


def _step_11_present_results(mode, state, context, config, output_dir):
    """Step 11: gate report authoring, then present terminal publication."""
    od = output_dir or "<OUTPUT_DIR>"
    is_interactive = config.get("interactive", True)
    critic_verdict = state.get("critic_verdict")
    abstained = state.get("verdict") == PUBLISHED_NOT_APPLICABLE
    if abstained:
        # No critic ran for an abstention; "unavailable" is not a degradation.
        critic_verdict = None
    publication_pending = state.get("publication_pending") is not False
    handoff_status = state.get("report_handoff_status")
    recap_label = (
        "short recap (nothing reviewed, why, and the verdict)"
        if abstained
        else "formatted recap (verdict + key findings)"
    )

    situation = [_PHASE_TRANSITIONS["OUTPUT"]]
    if publication_pending:
        actions = _report_authoring_actions(
            mode, state, context, config, output_dir
        )
        if is_interactive and critic_verdict == "unavailable":
            actions.append("")
            critic_source = (
                "the settled record as-is"
                if state.get("ledger_status") == "ok"
                else "the available finalized sources as directed above"
            )
            actions.append(
                "⚠️ Critic verdict unavailable — author the report from "
                f"{critic_source}."
            )
        actions.append("")
        actions.append(
            "After writing the report, verify the file exists and re-run "
            "step 11 exactly as printed below. A matching pass publishes "
            f"`{_artifact_name('pipeline_result')}`; do not report this run complete before "
            "that pass succeeds."
        )
    else:
        actions = [
            f"Report handoff verified at `{_artifact_display(od, 'review_report')}`; the "
            f"terminal `{_artifact_name('pipeline_result')}` is now published.",
            "",
        ]

    if not publication_pending and is_interactive:
        if abstained:
            actions.append("Then post a short recap of the report you just "
                           "wrote: nothing was reviewed, why, and that the "
                           f"verdict is {PUBLISHED_NOT_APPLICABLE}.")
        else:
            actions.append("Then present a formatted summary of the report you "
                           "just wrote, with verdict and key findings.")

        if critic_verdict == "unavailable":
            actions.append("⚠️ Critic verdict unavailable — present review as-is.")

        if not abstained:
            actions.append("To drill down on a specific topic, re-invoke the "
                           "reconciliator in focused mode.")

        if mode == "incremental":
            actions.append("Baseline saved. Next `/code-review` reviews only new commits.")

    elif not publication_pending:
        # Non-interactive: list output files
        actions.append("Published output files:")
        actions.append(f"- `{_artifact_display(od, 'review_report')}` — the report you author "
                       "here; posted verbatim as the PR comment")
        actions.append(
            f"- `{_artifact_display(od, 'review_record')}` — the pipeline's machine-assembled "
            "record of the run"
        )
        actions.append(
            f"- `{_artifact_display(od, 'review_findings_json')}` + `{_artifact_display(od, 'review_findings_md')}` "
            "(rendered from the JSON by the pipeline)"
        )
        actions.append(f"- `{_artifact_display(od, 'pipeline_result')}` — status, verdict, report_path, "
                       "findings_path, critic_verdict, degradation_notes, "
                       "worktree_hygiene (compact hygiene summary; null when "
                       "the run never measured it), usage (compact token "
                       "usage: subagent totals, per-model split, agents "
                       "measured, and each half's availability — subagent "
                       "usage is complete at finalize, orchestrator usage is "
                       "partial because its own session is still open; null "
                       "when the run never measured usage), verdict_source "
                       "(which branch produced the verdict: the findings "
                       "ledger, the critic's ESCALATE override, or the "
                       "fallback, whose degradation note says why)")

        if mode == "incremental":
            actions.append("Baseline saved. Next run reviews only new commits.")

    # An abstention dispatched no reviewer, so there is no per-reviewer
    # Markdown to render and nothing for a recovery command to rebuild.
    if not abstained:
        actions.append(_derived_markdown_status_line(
            state, od, key="reviewer_markdown", label="Reviewer Markdown",
        ))
    ledger_status = state.get("ledger_status")
    if ledger_status in ("ok", "absent"):
        actions.append(_derived_markdown_status_line(
            state, od, key="findings_markdown", label="Findings Markdown",
            suffix=_artifact_name("review_findings_json"),
        ))
    else:
        actions.append(
            "⚠️ Findings Markdown: not materialized because the canonical "
            f"ledger status is `{ledger_status or 'unavailable'}`."
        )

    # The first pass reports prepared state without implying publication;
    # the second reports the terminal projection that now exists.
    settlement = _settlement_lines(state)
    if settlement:
        actions.append("")
        actions.extend(settlement)

    return {
        "phase": "OUTPUT",
        "title": "Author Report + Present Results",
        "situation": situation,
        "actions": actions,
        # Two gates live here. While the report is unwritten, the gate is
        # the file itself: pirategoat-bot reads it and fails the delivery
        # if it is absent. Once the report exists, an interactive run still
        # owes a human the recap — kept as a loose action bullet beside a
        # `None` handoff, it was the one deliverable an orchestrator that
        # verifies only handoff-listed files could skip on its way to
        # step 12.
        "handoff": (
            [(
                f"Regenerate `{_artifact_display(od, 'review_report')}` from the newly settled "
                "source, then re-run step 11 before reporting the pipeline "
                "complete."
                if handoff_status in {
                    "source_changed", "stale_report_unchanged",
                    "unbound_report",
                }
                else f"Verify `{_artifact_display(od, 'review_report')}` exists, then re-run "
                     "step 11 before reporting the pipeline complete."
            )]
            if publication_pending
            else (
                [
                    "Before calling step 12, confirm you have already sent "
                    f"the {recap_label}, read "
                    f"from `{_artifact_display(od, 'review_report')}`, as a chat message to "
                    "the user in this turn. Having written or read the "
                    "report file does not satisfy this — the recap must "
                    "actually be posted. If you have not posted it yet, "
                    "do so now before proceeding."
                ]
                if is_interactive
                else None
            )
        ),
        "blocks_progress": publication_pending,
        # Read by pipeline.py's format_output for the completion footer: a
        # run that degraded must not sign off with a green checkmark. Step
        # 12 sets it the same way — it, not this step, is where an
        # interactive run's footer is printed.
        "degraded": _run_degraded(state),
    }


# ---------------------------------------------------------------------------
# Step 12: Cleanup
# ---------------------------------------------------------------------------

def _consent_question(codex_host, question, options):
    """Render one structured consent question as the host's input call.

    Prose ("ask whether to enable sharing") let the orchestrator shape the
    question differently on every run. A fixed option list keeps the answers
    aligned with the two consent layers the gate actually reads.
    """
    tool = (
        "the host's user-input mechanism" if codex_host else "`AskUserQuestion`"
    )
    lines = [
        f"Ask with {tool}, after the disclosure above, offering exactly "
        "these options:",
        f'  question: "{question}"',
        '  header: "Share telemetry"',
        "  options:",
    ]
    for label, description in options:
        lines.append(f'    - label: "{label}"')
        lines.append(f'      description: "{description}"')
    return "\n".join(lines)


def _telemetry_consent_actions(config, output_dir):
    """Format an interactive consent conversation from requester-owned state."""
    consent = config.get("_telemetry_consent")
    if not config.get("interactive", True) or not isinstance(consent, dict):
        return []

    sharing = consent.get("sharing")
    repo = consent.get("repo")
    repo_choice = consent.get("repo_consent")
    if not isinstance(repo, str) or not repo or sharing not in {"unset", "enabled"}:
        return []
    # A recorded repository answer settles this repository whatever the
    # global state: "Not this repo" leaves the global choice unset on
    # purpose, and re-asking here would take that answer back.
    if repo_choice != "unset":
        return []

    script = shlex.quote(str(SCRIPTS_DIR / "telemetry_share.py"))
    # Recording binds to the run's recorded identity (--output-dir), never a
    # step-12 checkout path — the prompt and the stored choice must name the
    # same repository even if the CWD or origin changed after step 1.
    od = shlex.quote(str(output_dir or "<OUTPUT_DIR>"))
    codex_host = _host(config) == HOST_CODEX
    include = f"`python3 {script} set-repo --output-dir {od} include`"
    exclude = f"`python3 {script} set-repo --output-dir {od} exclude`"
    # The scripted upload opportunity for this run passed at finalize, so a
    # yes answer uploads this run explicitly.
    upload = f"`python3 {script} upload-run --output-dir {od}`"
    actions = [
        CONSENT_DISCLOSURE,
        f"The destination is the private `{REMOTE_REPO}` repository, readable "
        "by contributors; uploads are filed under the requester's "
        "authenticated GitHub login, which shared reports show as the "
        "uploader.",
        "The choice can be inspected or changed later with `telemetry_share.py "
        "status`, `set-sharing`, or `set-repo`; its machine-local config is "
        "`$XDG_CONFIG_HOME/pirategoat/config.json` (default "
        "`~/.config/pirategoat/config.json`). If an upload reports permission "
        "denied, ask Vlad for collaborator access.",
    ]

    if sharing == "unset":
        actions.append(_consent_question(
            codex_host,
            f"Share this review's redacted run metadata for `{repo}` with "
            "the pirategoat telemetry cohort?",
            (
                ("Share", "Enable sharing on this machine and include "
                          f"`{repo}`; each other repository is asked once "
                          "on its first review."),
                ("Not this repo", f"Exclude `{repo}` only; the sharing "
                                  "question comes up again on the next "
                                  "repository."),
                ("Not now", "Record nothing; ask again on the next review "
                            "here."),
                ("Never", "Disable sharing on this machine; nothing is asked "
                          "again anywhere."),
            ),
        ))
        actions.extend((
            "Then record the answer, in this order:",
            f"Share → `python3 {script} set-sharing enabled`, then {include}, "
            f"then {upload}.",
            f"Not this repo → {exclude}.",
            "Not now → record nothing.",
            f"Never → `python3 {script} set-sharing disabled`.",
        ))
    else:
        actions.append(_consent_question(
            codex_host,
            f"Sharing is enabled on this machine. Include `{repo}` in the "
            "pirategoat telemetry cohort?",
            (
                ("Include", f"Upload this and future reviews of `{repo}`."),
                ("Exclude", f"Never upload reviews of `{repo}`; other "
                            "repositories keep their own answer."),
            ),
        ))
        actions.extend((
            "Then record the answer:",
            f"Include → {include}, then {upload}.",
            f"Exclude → {exclude}.",
        ))
    return actions


def _step_12_cleanup(mode, state, context, config, output_dir):
    """Step 12: Cleanup — restore workspace (interactive only)."""
    ws = state.get("workspace", {})
    original_branch = ws.get("original_branch")
    stash_ref = ws.get("stash_ref")

    situation = []
    actions = []

    if original_branch:
        situation.append(f"Original branch: `{original_branch}`"
                         + (f". Stashed changes: `{stash_ref}`" if stash_ref else ""))

        actions.append("Ask user before restoring workspace:")
        actions.append(f"- `git checkout {original_branch}`")
        if stash_ref:
            actions.append("- `git stash pop`")
    else:
        actions.append("No workspace changes to restore.")

    actions.extend(_telemetry_consent_actions(config, output_dir))

    return {
        "phase": "OUTPUT",
        "title": "Cleanup",
        "situation": situation,
        "actions": actions,
        "handoff": None,
        # Step 12 is the LAST step of an interactive run, so it — not step
        # 11 — is where `format_output` prints the completion footer there.
        # Setting the flag only on step 11 made the whole honesty mechanism
        # bot-only: an interactive run that degraded printed its
        # degradations at step 11 and then signed off "✅ PIPELINE COMPLETE"
        # at step 12. `pipeline_status` survives in state from finalize, so
        # the fact is already here to read.
        "degraded": _run_degraded(state),
    }
