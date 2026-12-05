"""Tests for review command files — shared structural tests + review commands."""

import re

import pytest

from helpers.command_helpers import (
    read_command,
    parse_frontmatter,
    load_marketplace_agents,
    load_marketplace_skills,
    load_marketplace_commands,
    ALL_REVIEW_COMMANDS,
    ALL_COMMANDS,
    ORCHESTRATOR_COMMANDS,
    COMMANDS_DIR,
)


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def marketplace_agents():
    """Agent names from marketplace.json (e.g., 'code-reviewer', 'security-reviewer')."""
    return load_marketplace_agents()


@pytest.fixture(scope="module")
def marketplace_skills():
    """Skill names from marketplace.json (e.g., 'decision-critic', 'reviewing-pr')."""
    return load_marketplace_skills()


@pytest.fixture(scope="module")
def marketplace_commands():
    """Command filenames from marketplace.json."""
    return load_marketplace_commands()


# =============================================================================
# Structural Tests — All Commands (review + non-review)
# =============================================================================
#
# TestAllCommandsStructural runs over ALL_COMMANDS, a superset of the review
# commands, so it fully contains what a review-commands-only frontmatter class
# would check.


class TestAllCommandsStructural:
    """Every command file exists, has valid frontmatter, and is registered."""

    def test_the_list_names_every_command_file(self):
        """A command left out of ALL_COMMANDS is checked by nothing here."""
        on_disk = sorted(path.name for path in COMMANDS_DIR.glob("*.md") if path.is_file())
        assert sorted(ALL_COMMANDS) == on_disk

    @pytest.mark.parametrize("command", ALL_COMMANDS)
    def test_has_frontmatter_with_description(self, command):
        content = read_command(command)
        assert content.startswith("---"), f"{command}: missing frontmatter delimiter"
        fm = parse_frontmatter(content)
        assert "description" in fm, f"{command}: frontmatter missing 'description'"
        assert len(fm["description"]) > 10, f"{command}: description too short"

    @pytest.mark.parametrize("command", ALL_COMMANDS)
    def test_a_command_that_reads_arguments_shows_them(self, command):
        """`argument-hint` is the parameter preview Claude Code shows while the
        command is typed; a command without one looks like it takes nothing."""
        content = read_command(command)
        # All currently shipped commands consume host-supplied arguments.
        _, _, body = content.split("---", 2)
        assert "$ARGUMENTS" in body, f"{command}: drops host-supplied arguments"
        hint = parse_frontmatter(content).get("argument-hint", "").strip("\"'")
        assert hint, f"{command}: reads $ARGUMENTS but declares no 'argument-hint'"
        assert hint[0] in "[<", (
            f"{command}: argument-hint {hint!r} must open with a [optional] or "
            "<required> argument"
        )

    @pytest.mark.parametrize("command", ALL_COMMANDS)
    def test_registered_in_marketplace(self, command, marketplace_commands):
        assert command in marketplace_commands, (
            f"{command}: not registered in marketplace.json commands: {marketplace_commands}"
        )


# =============================================================================
# Structural Tests — Script References (all commands reference review/pipeline.py)
# =============================================================================


class TestScriptReferences:
    """Review commands reference review/pipeline.py (which exists on disk)."""

    @pytest.mark.parametrize("command", ALL_REVIEW_COMMANDS)
    def test_references_review_pipeline(self, command):
        content = read_command(command)
        assert "review/pipeline.py" in content, (
            f"{command}: should reference review/pipeline.py"
        )


class TestReviewCommandsReferenceUnifiedScript:
    """All review commands reference review/pipeline.py with correct mode."""

    def test_pr_review_uses_pr_mode(self):
        content = read_command("pr-review.md")
        assert "--mode pr" in content

    def test_pr_review_without_an_argument_resolves_the_branch_pr(self):
        """Two orchestrators on 2026-09-07 read the bare "If empty: STOP"
        differently: one reviewed the current branch's open PR, the other
        printed usage and waited. The command decides it."""
        content = read_command("pr-review.md")
        assert "If empty: STOP" not in content
        # `gh pr view` also returns a merged or closed PR for the branch;
        # the command must ask for the state and require OPEN.
        assert "pr view --json number,url,state" in content
        assert "`state` is `OPEN`" in content

    def test_full_code_review_uses_full_mode(self):
        content = read_command("full-code-review.md")
        assert "--mode full" in content

    def test_code_review_computes_mode(self):
        content = read_command("code-review.md")
        # Mode is computed, not hardcoded: incremental by default, full on
        # full/reset, then passed through to the pipeline.
        assert "MODE=incremental" in content
        assert "MODE=full" in content
        assert '--mode "$MODE"' in content


class TestReviewRunIdentity:
    """Review commands link pipeline telemetry to the active Claude session."""

    @pytest.mark.parametrize("command", ORCHESTRATOR_COMMANDS)
    def test_step_one_passes_claude_session_id(self, command):
        content = read_command(command)
        assert '--session-id "${CLAUDE_SESSION_ID}"' in content


# =============================================================================
# Unified Mission Tests — All review commands share identity language
# =============================================================================


class TestUnifiedMission:
    """All review commands share unified mission language."""

    @pytest.mark.parametrize("command", ORCHESTRATOR_COMMANDS)
    def test_has_orchestrator_identity(self, command):
        content = read_command(command)
        assert "code review orchestrator" in content.lower()


class TestDependencyRefreshFlagDocumented:
    """Every review command documents the --refresh-deps opt-in."""

    @pytest.mark.parametrize("command", [
        "pr-review.md", "full-code-review.md", "code-review.md",
    ])
    def test_command_documents_refresh_deps(self, command):
        text = read_command(command)
        invocation = next(
            (block for block in re.finditer(r"```bash\n(.*?)\n```", text, re.DOTALL)
             if "review/pipeline.py" in block[1]),
            None,
        )
        assert invocation is not None, f"{command}: missing pipeline invocation"
        assert "[--refresh-deps]" in invocation[1]

        # Examples also mention the flag. The prose before them tells the
        # orchestrator when to pass it to the pipeline.
        statements = (
            sentence
            for paragraph in text[:invocation.start()].split("\n\n")
            for sentence in re.split(r"(?<=[.!?])\s+", paragraph.split("\n- ", 1)[0])
        )
        user_request = re.compile(
            r"\b(?:if|when)\s+the\s+user\b.*?\b(?:asks?|requests?)\b.*?\b(?:refresh|install)\b",
            re.IGNORECASE | re.DOTALL,
        )
        assert any(
            "`pipeline.py`" in sentence
            and re.search(r"\b(?:add|pass|include)\s+`--refresh-deps`", sentence, re.IGNORECASE)
            and user_request.search(sentence)
            for sentence in statements
        ), f"{command}: missing opt-in guidance for --refresh-deps"
        assert "add the flag on every run" not in " ".join(text.lower().split())


class TestDurableReviewRunDirectories:
    """Interactive review commands allocate a distinct durable run directory."""

    @pytest.mark.parametrize(
        ("command", "kind", "target"),
        [
            ("pr-review.md", "pr", '"<PR_NUMBER>"'),
            ("code-review.md", "branch", '"$(git branch --show-current)"'),
            ("full-code-review.md", "branch", '"$(git branch --show-current)"'),
            ("iterative-review.md", "iterative", '"$(git branch --show-current)"'),
        ],
    )
    def test_allocates_a_run_directory_through_run_paths(self, command, kind, target):
        """Fail if a command reuses a manually constructed review directory."""
        content = read_command(command)
        assert "REPO_ROOT=$(git rev-parse --show-toplevel)" in content
        assert (
            "OUTPUT_DIR=$(python3 ${CLAUDE_PLUGIN_ROOT}/scripts/review/run_paths.py "
            f"allocate --kind {kind} --repo-root \"$REPO_ROOT\" --target {target})"
        ) in content

    @pytest.mark.parametrize(
        "command",
        [
            "pr-review.md",
            "code-review.md",
            "full-code-review.md",
            "iterative-review.md",
        ],
    )
    def test_migrated_allocators_do_not_recreate_legacy_output_dirs(
        self, command
    ):
        content = read_command(command)
        output_assignments = [
            line for line in content.splitlines() if "OUTPUT_DIR=" in line
        ]

        assert output_assignments
        assert all("/tmp" not in line for line in output_assignments)
        assert all("TMPDIR" not in line for line in output_assignments)
        assert 'mkdir -p "$OUTPUT_DIR"' not in content

    def test_code_review_reset_removes_the_target_baseline(self):
        """Fail if reset clears a single run instead of the branch-wide baseline."""
        content = read_command("code-review.md")
        assert 'TARGET_DIR=$(dirname "$(dirname "$OUTPUT_DIR")")' in content
        assert 'rm -f "${TARGET_DIR}/.branch-review-baseline.json"' in content

    def test_pr_update_resolves_latest_matching_review_artifacts(self):
        """Fail if PR descriptions look up stale hard-coded /tmp artifact paths."""
        content = read_command("pr-update.md")
        assert (
            "latest --kind branch --repo-root \"$REPO_ROOT\" "
            '--target "$(git branch --show-current)")/review-findings.md'
        ) in content
        assert (
            "latest --kind pr --repo-root \"$REPO_ROOT\" "
            '--target "${PR_NUMBER}")/review-findings.md'
        ) in content

    def test_pr_update_uses_tmpdir_for_its_description_scratch_file(self):
        """Fail if the disposable PR body bypasses the environment temp directory."""
        content = read_command("pr-update.md")
        scratch_path = "${TMPDIR:-/tmp}/pr-description-${PR_NUMBER}.md"
        assert scratch_path in content


# =============================================================================
# Runtime verification commands: entry points that hold no procedure
# =============================================================================


class TestRuntimeVerificationCommands:
    """`/pr-test` and `/pr-review-and-test` sequence; the skill and `/pr-review`
    do the work. A copy of either's logic here would drift from its source."""

    RUNTIME_COMMANDS = ["pr-test.md", "pr-review-and-test.md"]

    @pytest.mark.parametrize("command", RUNTIME_COMMANDS)
    def test_carries_no_pipeline_or_script_call_of_its_own(self, command):
        content = read_command(command)
        for script in ("pipeline.py", "result.py", "run_paths.py"):
            assert script not in content, f"{command}: calls {script} itself"

    @pytest.mark.parametrize("command", RUNTIME_COMMANDS)
    def test_the_pr_is_optional_and_battle_is_a_mode_word(self, command):
        content = read_command(command)
        assert "[PR_URL_or_number] [battle]" in content
        assert "mode word" in content

    def test_pr_test_skill_is_registered(self, marketplace_skills):
        assert "verifying-prs-at-runtime" in marketplace_skills

    CHAIN_STEPS = ["## 1. Consent", "## 2. Review", "## 3. Verify", "## 4. Restore"]

    def _chain_step(self, heading):
        """One numbered section of the chain command, heading included."""
        content = read_command("pr-review-and-test.md")
        start = content.index(heading)
        later = self.CHAIN_STEPS[self.CHAIN_STEPS.index(heading) + 1:]
        return content[start:content.index(later[0])] if later else content[start:]

    def test_the_chain_settles_consent_then_reviews_then_verifies(self):
        """The command ends by running the PR's code, so the consent question
        comes before a long review and a denial stops before anything runs."""
        content = read_command("pr-review-and-test.md")
        positions = [content.index(heading) for heading in self.CHAIN_STEPS]
        assert positions == sorted(positions)
        assert "`/pr-review`" in self._chain_step("## 2. Review")
        assert "`/pr-test`" in self._chain_step("## 3. Verify")

    def test_the_chain_looks_for_what_the_review_would_stash_before_it_starts(self):
        """The review stashes untracked files too and the chain holds that
        stash until its end, so the PR would run without them. Asked after
        the review, the question comes too late to stop it."""
        assert "git status --porcelain" in self._chain_step("## 1. Consent")

    def test_the_consent_rule_the_skill_points_at_still_exists(self):
        # verifying-prs-at-runtime applies this paragraph by reference, as
        # /pr-branch-update does; renaming it would orphan both.
        assert "**Execution consent:**" in read_command("switch-to.md")

    def test_the_chain_runs_step_12_on_time(self):
        """Step 12's call is where an interactive review closes its telemetry.
        Postponing it would add the runtime work to the review's duration."""
        review = self._chain_step("## 2. Review")
        assert "step 12" in review
        assert "step 12" not in self._chain_step("## 3. Verify")

    def test_the_chain_only_answers_the_restore_question(self):
        assert "**not yet**" in self._chain_step("## 2. Review")

    def test_the_review_step_waits_for_the_pipelines_completion_signal(self):
        # The runtime work starts only after a complete review; the signal
        # is the one the pipeline script prints.
        assert "PIPELINE COMPLETE" in self._chain_step("## 2. Review")

    def test_pr_test_hands_the_pr_to_the_skill_as_given(self):
        # Reducing a URL to its number would test this repository's PR of
        # that number when the URL names another repository.
        content = read_command("pr-test.md")
        arguments = content.split("## Arguments", 1)[1].split("## Run", 1)[0]
        rules = re.split(r"(?m)^[ \t]*- ", arguments)[1:]
        assert any(
            "PR URL" in rule and "PR number" in rule
            and "Pass it to the skill as given" in " ".join(rule.split())
            for rule in rules
        )
        assert "extract the number" not in content.lower()

    def test_the_chain_tests_the_commit_that_was_reviewed(self):
        content = read_command("pr-review-and-test.md")
        assert "already checked out" in content

    def test_the_chain_restores_even_when_verification_stops(self):
        assert "step 4" in self._chain_step("## 3. Verify")

    def test_the_chain_rebuilds_after_it_restores_the_workspace(self):
        """`/pr-test` leaves the workspace to whoever moved the checkout. The
        chain went back to the original branch with the PR's build still
        being served."""
        restore = self._chain_step("## 4. Restore")
        assert "git checkout <original branch>" in restore
        assert "build" in restore

    def test_pr_test_names_no_step_number_of_the_skill(self):
        # It said "step 1 to step 11" after the skill grew a twelfth step.
        run = read_command("pr-test.md").split("## Run", 1)[1]
        assert "`verifying-prs-at-runtime` skill" in run
        assert not re.search(r"step \d", run)

    def test_the_chain_says_whose_step_12_it_means_after_the_skill_ran(self):
        # The review and the skill each have a step 12.
        restore = self._chain_step("## 4. Restore")
        assert restore.count("step 12") == restore.count("the review's step 12") >= 1

    def test_the_chain_stops_an_environment_the_run_started(self):
        # The skill leaves it running when a caller still has a rebuild to
        # check against it; the caller stops it afterwards.
        assert "started the environment" in self._chain_step("## 4. Restore")
