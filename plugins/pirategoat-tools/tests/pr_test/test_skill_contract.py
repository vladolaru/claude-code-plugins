"""The skill's prose and the save channel's code must name the same things.

Participants learn the draft filenames, the result vocabulary and the field
names from the skill's files; `result.py` rejects anything else. A rename
on one side with no test would surface only as a rejected draft at the end
of a long run.
"""

import json
import re
from pathlib import Path

import pytest

from pr_test import result

PLUGIN_ROOT = Path(__file__).resolve().parents[2]
SKILL_DIR = PLUGIN_ROOT / "skills" / "verifying-prs-at-runtime"
SKILL = SKILL_DIR / "SKILL.md"
RULES = SKILL_DIR / "references" / "environment-rules.md"
STAGE_T = SKILL_DIR / "references" / "testing-instructions.md"
STAGE_B = SKILL_DIR / "references" / "battle-testing.md"
ALL_FILES = (SKILL, RULES, STAGE_T, STAGE_B)


def _json_blocks(path):
    """Every ```json fenced block in a Markdown file, as text."""
    return re.findall(r"```json\n(.*?)\n```", path.read_text(), flags=re.DOTALL)


def _keys(node):
    """Every object key in a parsed JSON example, at any depth."""
    if isinstance(node, dict):
        return set(node) | set().union(*map(_keys, node.values()), set())
    if isinstance(node, list):
        return set().union(*map(_keys, node), set())
    return set()


class TestSkillFiles:
    def test_the_skill_has_name_and_description_frontmatter(self):
        text = SKILL.read_text()
        assert text.startswith("---\nname: verifying-prs-at-runtime\ndescription: ")

    @pytest.mark.parametrize("path", ALL_FILES, ids=lambda p: p.name)
    def test_every_file_the_procedure_hands_out_exists(self, path):
        assert path.is_file()

    @pytest.mark.parametrize("path", (RULES, STAGE_T, STAGE_B), ids=lambda p: p.name)
    def test_the_procedure_names_each_reference_by_its_path(self, path):
        assert f"references/{path.name}" in SKILL.read_text()

    def test_paths_resolve_through_skill_dir_on_both_hosts(self):
        text = SKILL.read_text()
        assert "$SKILL_DIR" in text
        assert "CLAUDE_SKILL_DIR" not in text and "CLAUDE_PLUGIN_ROOT" not in text


class TestNoRequiredEnvironmentFile:
    """The environment is identified by what can be proven, not by a file a
    clone must carry. One maintainer's convention must not become the
    plugin's requirement."""

    @pytest.mark.parametrize("path", ALL_FILES, ids=lambda p: p.name)
    def test_no_file_names_an_environment_document(self, path):
        text = path.read_text()
        assert "LOCAL_ENVIRONMENT" not in text
        assert ".agents/" not in text

    def test_preflight_states_the_four_facts_to_prove(self):
        text = SKILL.read_text()
        for fact in ("It is local.", "It serves this clone.",
                     "It serves the PR head.", "It can be driven."):
            assert f"**{fact}**" in text


class TestExecutionConsent:
    """The run builds and drives the PR's code where sign-ins and keys live.
    Someone else's fork PR runs only after the user says yes."""

    def test_consent_is_settled_in_step_one_before_anything_runs(self):
        text = SKILL.read_text()
        consent = text.index("**Execution consent.**")
        assert text.index("### 1. Resolve the PR and establish consent") < consent
        assert consent < text.index("### 2. Put the commit to test in the working tree")

    def test_it_applies_the_existing_rule_and_widens_the_question(self):
        text = SKILL.read_text()
        assert "$PLUGIN_ROOT/commands/switch-to.md" in text
        assert "built and run in this clone's local environment" in text
        assert "Denied or unanswered means STOP" in text

    def test_the_pr_lookup_asks_who_can_change_the_code(self):
        assert "author,isCrossRepository" in SKILL.read_text()

    def test_a_command_from_a_pr_changed_file_is_read_before_it_runs(self):
        assert "A command from a file this PR changes" in SKILL.read_text()


class TestDraftContract:
    @pytest.mark.parametrize("key", sorted(result.DRAFT_FILES))
    def test_the_procedure_spells_every_draft_filename(self, key):
        # The orchestrator writes run.json itself and names the other three
        # by path in the briefs it hands out, so all four are spelled here.
        assert f"tmp/{result.DRAFT_FILES[key]}" in SKILL.read_text()

    def test_stage_t_shows_every_step_result_and_only_those(self):
        text = STAGE_T.read_text()
        assert f"<{' | '.join(result.STEP_RESULTS)}>" in text
        for value in result.STEP_RESULTS:
            assert f"| `{value}` |" in text

    def test_stage_b_shows_every_attack_result_and_only_those(self):
        text = STAGE_B.read_text()
        assert f"<{' | '.join(result.ATTACK_RESULTS)}>" in text
        for value in result.ATTACK_RESULTS:
            assert f"| `{value}` |" in text

    def test_stage_b_names_the_reviews_severities(self):
        text = STAGE_B.read_text()
        for severity in result.VALID_SEVERITIES:
            assert f"`{severity}`" in text

    @pytest.mark.parametrize(("path", "allowed"), [
        (STAGE_T, result._STAGE_T_FIELDS + result._SCENARIO_FIELDS
         + result._STEP_FIELDS + result._DEFECT_FIELDS),
        (STAGE_B, result._STAGE_B_FIELDS + result._ATTACK_FIELDS),
    ], ids=["stage-t", "stage-b"])
    def test_a_stage_example_uses_exactly_the_fields_save_accepts(
        self, path, allowed
    ):
        (block,) = _json_blocks(path)
        assert _keys(json.loads(block)) == set(allowed)

    def test_the_run_draft_example_uses_exactly_the_fields_save_accepts(self):
        (block,) = _json_blocks(SKILL)
        allowed = (
            result._RUN_FIELDS + result._PR_FIELDS + result._ENVIRONMENT_FIELDS
        )
        assert _keys(json.loads(block)) == set(allowed)

    def test_the_confirmer_brief_uses_the_fields_save_accepts(self):
        text = SKILL.read_text()
        for field in result._CONFIRMATION_FIELDS + result._CLAIM_FIELDS:
            assert f'"{field}"' in text


class TestProcedureCanBeFollowed:
    """Defects an independent read of the skill found on 2026-11-28. Each
    would have stopped or misled a real run, and none showed in a test that
    only checked vocabulary."""

    def test_the_run_draft_exists_before_any_command_that_reads_it(self):
        # `claims` and `save` both read run.json first. Written at save
        # time, it made the confirmation step fail on every completed run.
        text = SKILL.read_text()
        written = text.index("tmp/run.json")
        assert written < text.index("result.py\" claims --run-dir")
        assert written < text.index("### 6. Stage T")

    def test_values_printed_by_commands_are_carried_literally(self):
        text = SKILL.read_text()
        assert "Shell variables do not survive between commands" in text
        assert "RUN_DIR=$(" not in text and "REVIEW_RUN=$(" not in text

    def test_a_url_must_belong_to_this_repository(self):
        assert "nameWithOwner" in SKILL.read_text()

    def test_local_edits_stop_the_run_and_nothing_is_stashed(self):
        """Testing a tree with local edits records them against the PR's
        head, and a stash with untracked files can take the clone's own
        environment instructions away just before preflight reads them."""
        text = SKILL.read_text()
        assert "git status --porcelain --untracked-files=no" in text
        assert "workspace_setup.py" not in text
        assert "git stash" not in text

    def test_a_caller_can_say_the_head_is_already_checked_out(self):
        assert "already checked out" in SKILL.read_text()

    def test_without_a_review_the_diff_comes_from_the_pr_itself(self):
        # A merge base against a stale or wrong remote adds commits the PR
        # never made to what the battle stage attacks.
        text = SKILL.read_text()
        assert "gh pr diff" in text
        assert "git merge-base" not in text

    def test_untrusted_text_is_not_put_in_a_briefs_first_sentence(self):
        text = SKILL.read_text()
        assert "<title>" not in text

    def test_an_environment_that_was_never_set_up_is_not_provisioned(self):
        """"Down" must not stretch to "does not exist yet": provisioning one
        installs dependencies, creates containers and takes ports on a
        machine that may already run a dozen environments."""
        text = SKILL.read_text()
        assert "has never been set up" in text
        assert "Do not provision one" in text

    def test_the_brief_carries_the_clones_cautions_and_a_repeatable_build_check(self):
        """Participants see the brief and nothing else. In the first live
        run the clone's instructions warned that updating a plugin deletes
        the mounted clone; nothing told the orchestrator to pass that on."""
        text = SKILL.read_text()
        assert "every caution the clone's instructions give" in text
        assert "the exact check that re-proves the build" in text

    def test_a_conditional_step_whose_condition_fails_is_not_a_defect(self):
        """First live run: "If Payments > Reports is available, ..." on a
        store without that menu came back blocked with an instruction
        defect, charging the author for a step they had made optional."""
        text = STAGE_T.read_text()
        assert "made the step conditional" in text
        assert "its condition did not hold" in text

    def test_going_back_also_rebuilds(self):
        # A build made for the PR outlives the checkout. Left alone, the
        # environment serves the PR's assets on the branch the user returns to.
        text = SKILL.read_text()
        finish = text[text.index("### 11. Finish"):]
        assert "rebuild" in finish

    def test_a_failed_restore_stops_the_run(self):
        assert "If a restore fails, STOP" in SKILL.read_text()

    def test_there_is_a_path_when_a_participant_cannot_do_its_work(self):
        text = SKILL.read_text()
        assert "## When a participant cannot do its work" in text
        assert "perform its brief yourself" in text

    def test_the_confirmer_is_told_where_evidence_goes(self):
        text = SKILL.read_text()
        brief = text[text.index("You are confirming claims"):text.index("### 9. Save")]
        assert "Save evidence under" in brief
        assert '"evidence"' in brief

    def test_a_step_with_no_stated_result_has_a_form(self):
        text = STAGE_T.read_text()
        assert "(none stated)" in text

    def test_lacking_the_means_is_not_an_instruction_defect(self):
        assert "record no defect" in STAGE_T.read_text()
        assert "do not record an instruction defect" in RULES.read_text()

    def test_the_projects_own_tooling_may_run_and_write_its_output(self):
        text = RULES.read_text()
        assert "the project's own tooling" in text
        assert "You author nothing in the clone" in text


class TestProcedureCallsTheScripts:
    def test_it_allocates_confirms_and_saves_through_the_scripts(self):
        text = SKILL.read_text()
        assert "run_paths.py\" allocate-pr-test" in text
        assert "pr_test/result.py\" claims --run-dir" in text
        assert "pr_test/result.py\" save --run-dir" in text

    def test_it_never_tells_the_orchestrator_to_compute_a_verdict(self):
        assert "never compute one yourself" in SKILL.read_text()
