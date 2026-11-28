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
        assert consent < text.index("### 2. Put the PR's head in the working tree")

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


class TestProcedureCallsTheScripts:
    def test_it_allocates_confirms_and_saves_through_the_scripts(self):
        text = SKILL.read_text()
        assert "run_paths.py\" allocate-pr-test" in text
        assert "pr_test/result.py\" claims --run-dir" in text
        assert "pr_test/result.py\" save --run-dir" in text

    def test_it_never_tells_the_orchestrator_to_compute_a_verdict(self):
        assert "never compute one yourself" in SKILL.read_text()
