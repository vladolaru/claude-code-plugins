"""The skill's prose and the save channel's code must name the same things.

Subagents learn the draft filenames, the result vocabulary and the field
names from the skill's files; `result.py` rejects anything else. A rename
on one side with no test would surface only as a rejected draft at the end
of a long run.

What is pinned here is what the other half reads: a path, a flag, a field
name, a vocabulary value, an output marker, or the bold label or heading a
rule sits under. No test pins a sentence, so the prose stays free to be
rewritten (`tests/TESTING.md`, on tests that read prose).
"""

import json
import re
from pathlib import Path

import pytest

from pr_test import report, result
from helpers.pr_test_drafts import (
    experiment, claims, cli, run_draft, stage_experiments, stage_testing, write_drafts,
)

PLUGIN_ROOT = Path(__file__).resolve().parents[2]
SKILL_DIR = PLUGIN_ROOT / "skills" / "verifying-prs-at-runtime"
SKILL = SKILL_DIR / "SKILL.md"
RULES = SKILL_DIR / "references" / "environment-rules.md"
STAGE_TESTING = SKILL_DIR / "references" / "testing-instructions.md"
STAGE_EXPERIMENTS = SKILL_DIR / "references" / "experiments.md"
RECONCILING = SKILL_DIR / "references" / "reconciling.md"
ALL_FILES = (SKILL, RULES, STAGE_TESTING, STAGE_EXPERIMENTS, RECONCILING)


def _json_blocks(path):
    """Every ```json fenced block in a Markdown file, as text."""
    return re.findall(r"```json\n(.*?)\n```", path.read_text(), flags=re.DOTALL)


def _between(text, start, end):
    """The part of `text` from `start` up to `end`."""
    begin = text.index(start)
    return text[begin:text.index(end, begin)]


def _object_keys(node, path="$"):
    """The keys of each object, labeled by its path in the draft."""
    if isinstance(node, dict):
        yield path, node.keys()
        for key, value in node.items():
            yield from _object_keys(value, f"{path}.{key}")
    elif isinstance(node, list):
        for value in node:
            yield from _object_keys(value, f"{path}[]")


class TestSkillFiles:
    def test_the_skill_has_name_and_description_frontmatter(self):
        text = SKILL.read_text()
        assert text.startswith("---\nname: verifying-prs-at-runtime\ndescription: ")

    @pytest.mark.parametrize(
        "path", (RULES, STAGE_TESTING, STAGE_EXPERIMENTS, RECONCILING), ids=lambda p: p.name
    )
    def test_the_procedure_names_each_reference_by_its_path(self, path):
        assert f"references/{path.name}" in SKILL.read_text()

    def test_paths_resolve_through_skill_dir_on_both_hosts(self):
        text = SKILL.read_text()
        assert "$SKILL_DIR" in text
        assert "CLAUDE_SKILL_DIR" not in text and "CLAUDE_PLUGIN_ROOT" not in text


def test_nothing_an_agent_reads_calls_a_test_an_attack():
    """Codex's cybersecurity check stopped two runs that had just read a
    report of ordinary functional tests worded as attacks."""
    shipped = [
        path
        for pattern in (
            "skills/verifying-prs-at-runtime/**/*", "scripts/pr_test/*.py",
            "commands/pr-test.md", "commands/pr-review-and-test.md",
            "codex-skills/verifying-prs-at-runtime/**/*",
            "codex-skills/pr-test/**/*", "codex-skills/pr-review-and-test/**/*",
        )
        for path in PLUGIN_ROOT.glob(pattern)
        if path.suffix in {".md", ".py", ".yaml"}
    ]
    assert {path.suffix for path in shipped} == {".md", ".py", ".yaml"}
    assert [
        f"{path.relative_to(PLUGIN_ROOT)}:{number}: {line.strip()[:120]}"
        for path in shipped
        for number, line in enumerate(path.read_text().splitlines(), 1)
        if re.search(r"attack|adversar|try to break", line, re.IGNORECASE)
    ] == []


class TestNoRequiredEnvironmentFile:
    """The environment is identified by what can be proven, not by a file a
    clone must carry. One maintainer's convention must not become the
    plugin's requirement."""

    def test_no_file_names_an_environment_document(self):
        for path in ALL_FILES:
            text = path.read_text()
            assert "LOCAL_ENVIRONMENT" not in text, path.name
            assert ".agents/" not in text, path.name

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

    def test_it_applies_the_existing_rule_by_reference(self):
        text = SKILL.read_text()
        consent = _between(text, "**Execution consent.**", "### 2. ")
        assert "$PLUGIN_ROOT/commands/switch-to.md" in consent
        assert "STOP" in consent

    def test_the_pr_lookup_asks_who_can_change_the_code(self):
        assert "author,isCrossRepository" in SKILL.read_text()

    def test_a_command_from_a_pr_changed_file_has_its_own_rule(self):
        assert "**A command from a file this PR changes**" in SKILL.read_text()


class TestDraftContract:
    @pytest.mark.parametrize("key", sorted(result.DRAFT_FILES))
    def test_the_procedure_spells_every_draft_filename(self, key):
        # The orchestrator writes run.json itself and names the others by
        # path in the briefs it hands out, so every one is spelled here.
        assert f"tmp/{result.DRAFT_FILES[key]}" in SKILL.read_text()

    @pytest.mark.parametrize(("path", "values"), [
        (STAGE_TESTING, result.STEP_RESULTS), (STAGE_EXPERIMENTS, result.EXPERIMENT_RESULTS),
        (STAGE_EXPERIMENTS, result.ROUTES), (STAGE_EXPERIMENTS, result.SKIP_REASONS),
        (RECONCILING, result.CAUSES), (RECONCILING, result.RUNTIME_STATUSES),
    ], ids=["step results", "experiment results", "routes", "skip reasons",
            "causes", "runtime statuses"])
    def test_a_reference_shows_every_value_save_accepts_and_only_those(
        self, path, values
    ):
        """Once in the draft's example, as the choice, and once as a row
        that says when to use it."""
        text = path.read_text()
        assert f"<{' | '.join(values)}>" in text
        for value in values:
            assert f"| `{value}` |" in text, value

    def test_stage_experiments_names_the_reviews_severities(self):
        text = STAGE_EXPERIMENTS.read_text()
        for severity in result.VALID_SEVERITIES:
            assert f"`{severity}`" in text

    @pytest.mark.parametrize(("path", "allowed"), [
        (SKILL, {
            "$": result._RUN_FIELDS,
            "$.pr": result._PR_FIELDS,
            "$.environment": result._ENVIRONMENT_FIELDS,
        }),
        (STAGE_TESTING, {
            "$": result._STAGE_TESTING_FIELDS,
            "$.scenarios[]": result._SCENARIO_FIELDS,
            "$.scenarios[].steps[]": result._STEP_FIELDS,
            "$.instruction_defects[]": result._DEFECT_FIELDS,
        }),
        (STAGE_EXPERIMENTS, {
            "$": result._STAGE_EXPERIMENTS_FIELDS,
            "$.experiments[]": result._EXPERIMENT_FIELDS,
            "$.findings_not_attempted[]": result._NOT_ATTEMPTED_FIELDS,
            "$.skipped[]": result._SKIPPED_FIELDS,
        }),
        (RECONCILING, {
            "$": result._RECONCILIATION_FIELDS,
            "$.claims[]": result._JUDGED_CLAIM_FIELDS,
            "$.findings[]": result._STATUS_FIELDS,
            "$.verify[]": result._STATUS_FIELDS,
        }),
    ], ids=["run", "stage-testing", "stage-experiments", "reconciliation"])
    def test_a_draft_example_uses_exactly_the_fields_save_accepts(
        self, path, allowed
    ):
        (block,) = _json_blocks(path)
        objects = list(_object_keys(json.loads(block)))
        assert {object_path for object_path, _ in objects} == allowed.keys()
        for object_path, keys in objects:
            assert keys == set(allowed[object_path]), object_path

    def test_the_confirmer_brief_uses_the_fields_save_accepts(self):
        text = SKILL.read_text()
        for field in result._CONFIRMATION_FIELDS + result._CLAIM_FIELDS:
            assert f'"{field}"' in text

    def test_the_confirmer_brief_offers_all_three_answers(self):
        # `save` takes true, false and null. Offered only two, a confirmer
        # that could not perform a claim answered false, and the report said
        # the claim did not recur.
        brief = _between(SKILL.read_text(), "### 8. ", "### 9. ")
        assert '"confirmed": <true | false | null>' in brief

    def test_the_procedure_spells_the_markers_save_and_claims_print(self):
        """The orchestrator acts on these lines, and reads the verdict from
        them instead of computing one."""
        text = SKILL.read_text()
        for marker in ("SAVED runtime-result.json", "OVERALL_VERDICT:",
                       "VERDICT_LINE:", "CLAIMS: none", "CLAIMS: <ids>",
                       "BRIEF: <path>", "INVALID runtime result:",
                       "REPORT: <path>", "SECTIONS: <path>",
                       "REPORT: not rendered", "STALE: <path>",
                       "ATTENTION: <kind>: <value>",
                       "FOLLOW_UP: <ids>: <the defect> (<how it is known>)",
                       "RECONCILE: none",
                       "RECONCILE: <ids>"):
            assert marker in text, marker


    def test_the_attach_rule_names_every_review_verdict_save_accepts(self):
        """A verdict the rule leaves out is never attached, so `save`'s
        acceptance of it is unreachable: a NOT_APPLICABLE review once read
        as "No review of this commit"."""
        rule = _between(SKILL.read_text(), "Attach it only when", "Otherwise run")
        named = set(re.findall(r"`([A-Z_]+)`", rule))
        assert named == set(result.ATTACHABLE_REVIEW_VERDICTS)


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
        assert written < text.index("### 6. Stage Testing")

    def test_values_printed_by_commands_are_carried_literally(self):
        text = SKILL.read_text()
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

    def test_the_diff_is_never_computed_from_a_local_base(self):
        # A merge base against a stale or wrong remote adds commits the PR
        # never made to what Stage Experiments experiments.
        assert "git merge-base" not in SKILL.read_text()

    def test_the_diff_is_asked_for_by_the_tested_commits_id(self):
        """`gh pr diff` follows the PR's head. With an older commit under
        test it returned changes the running environment did not contain,
        and even with the head under test a push between the PR lookup and
        the diff request did the same. One pinned request serves both."""
        text = SKILL.read_text()
        assert "baseRefName" in _between(text, "gh pr view", "```")
        diff = _between(text, "### 4. ", "### 5. ")
        assert "compare/<baseRefName>...<tested commit>" in diff
        assert "application/vnd.github.diff" in diff
        assert "`battle_skipped`" in diff
        assert "gh pr diff" not in text

    def test_untrusted_text_is_not_put_in_a_briefs_first_sentence(self):
        text = SKILL.read_text()
        assert "<title>" not in text

    def test_an_environment_that_was_never_set_up_is_not_provisioned(self):
        """"Down" must not stretch to "does not exist yet": provisioning one
        installs dependencies, creates containers and takes ports on a
        machine that may already run a dozen environments."""
        assert "**The clone has never been set up**" in SKILL.read_text()

    def test_the_brief_carries_the_clones_cautions_and_a_repeatable_build_check(self):
        """Subagents see the brief and nothing else. In the first live
        run the clone's instructions warned that updating a plugin deletes
        the mounted clone; nothing told the orchestrator to pass that on."""
        contents = _between(
            SKILL.read_text(), "`<RUN_DIR>/environment-brief.md`",
            "`<RUN_DIR>/tmp/run.json`",
        )
        assert "caution" in contents
        assert "confirmer" in contents

    def test_a_conditional_step_whose_condition_fails_is_skipped(self):
        """First live run: "If Payments > Reports is available, ..." on a
        store without that menu came back blocked with an instruction
        defect, charging the author for a step they had made optional."""
        (row,) = [
            line for line in STAGE_TESTING.read_text().splitlines()
            if line.startswith("| `skipped` |")
        ]
        assert "condition" in row

    def test_going_back_also_rebuilds(self):
        # A build made for the PR outlives the checkout. Left alone, the
        # environment serves the PR's assets on the branch the user returns to.
        text = SKILL.read_text()
        finish = text[text.index("### 12. Finish"):]
        assert "rebuild" in finish

    def test_the_caller_that_moved_the_checkout_is_told_about_the_build(self):
        # The chain restores the workspace itself. Unless the skill hands it
        # the build command, it goes back with the PR's build still served.
        text = SKILL.read_text()
        finish = text[text.index("### 12. Finish"):]
        assert "build command" in finish

    def test_the_build_is_handed_over_on_every_way_out_including_a_stop(self):
        """A STOP after the build skipped the finish step, where the handoff
        lived. The chain still restored the checkout and had nothing to
        rebuild from. The rule now sits where the build happens."""
        (bullet,) = [
            line for line in SKILL.read_text().splitlines()
            if line.startswith("- **A build is needed:**")
        ]
        assert "STOP" in bullet
        assert "build command" in bullet

    def test_an_environment_the_run_started_is_stopped_at_the_end(self):
        """A live run found the store stopped, started it, and left it
        running. The skill said when to start one and nothing about
        putting it back."""
        text = SKILL.read_text()
        (started,) = [line for line in text.splitlines()
                      if line.startswith("- **The environment exists but is down**")]
        assert "step 12" in started
        finish = text[text.index("### 12. Finish"):]
        (bullet,) = [line for line in finish.splitlines()
                     if line.startswith("- **If step 5 started the environment,**")]
        assert "stop" in bullet

    def test_a_failed_restore_stops_the_run(self):
        restoring = _between(SKILL.read_text(), "**Restoring a snapshot.**", "\n\n")
        assert "STOP" in restoring

    def test_there_is_a_path_when_a_subagent_cannot_do_its_work(self):
        assert "## When a subagent cannot do its work" in SKILL.read_text()

    def test_nobody_who_saw_the_run_confirms_its_claims(self):
        """The orchestrator could stand in for the confirmer, after it had
        written the briefs and perhaps performed a stage itself. That let a
        run confirm its own claims and request changes on them."""
        text = SKILL.read_text()
        section = _between(text, "## When a subagent cannot do its work",
                           "## Procedure")
        assert "**The confirmer is never you.**" in section
        assert "`null`" in section
        assert "stand in for the confirmer" not in text

    def test_the_confirmer_judges_the_claim_line_and_not_the_account(self):
        """The brief `claims` renders puts the claim on a `Claim:` line and
        the first tester's observation after the steps. The dispatch has to
        name the same line, and Stage Experiments has to be asked for the sentence."""
        brief = _between(SKILL.read_text(), "### 8. ", "### 9. ")
        assert "`Claim:`" in brief
        assert "account" in brief
        rules = STAGE_EXPERIMENTS.read_text()
        assert "`defect`" in rules
        assert rules.index("`defect`") < rules.index("## 3. ")

    def test_the_confirmer_is_told_where_evidence_goes(self):
        text = SKILL.read_text()
        brief = _between(text, "### 8. ", "### 9. ")
        assert "Save evidence under" in brief
        assert '"evidence"' in brief

    def test_a_step_with_no_stated_result_has_a_form(self):
        text = STAGE_TESTING.read_text()
        assert "(none stated)" in text

    def test_having_no_browser_is_recorded_with_the_not_judged_values(self):
        # Not as a failure and not as an instruction defect: the values
        # `save` counts as not judged, one for a step and one for an experiment.
        (paragraph,) = [
            line for line in RULES.read_text().splitlines()
            if "`not_runnable`" in line
        ]
        assert "`blocked`" in paragraph and "browser" in paragraph
        assert "blocked" in result.STEP_RESULTS
        assert "not_runnable" in result.EXPERIMENT_RESULTS

    def test_the_rules_say_what_may_be_changed_and_what_never_may(self):
        """The rules once forbade any edit to the clone and were silent on
        code or settings in the store. One run refused to add a file and
        fell back to calling internal code; one added throwaway plugins;
        one skipped an experiment because it needed a setting changed."""
        text = RULES.read_text()
        allowed = _between(text, "## What you may change", "## What every change costs")
        for label in ("**Store settings and data.**", "**Extensions and themes.**",
                      "**Throwaway code in the environment.**",
                      "**The clone itself.**"):
            assert label in allowed, label
        cost = _between(text, "## What every change costs", "## What you may never do")
        assert "git status --porcelain" in cost
        assert "`changes`" in cost and "`left_changed`" in cost
        never = _between(text, "## What you may never do", "## Where you write")
        for word in ("remote", "cautions", "commit", "stash"):
            assert word in never, word

    def test_the_battle_test_has_no_fixed_number_of_experiments(self):
        battle = _between(STAGE_EXPERIMENTS.read_text(), "### The battle test", "## 2. ")
        assert not re.search(r"\b\d+\b[^|\n]*experiments", battle)

    def test_rules_that_apply_between_subagents_sit_between_the_steps(self):
        """They were inside step 5, before any subagent existed, and
        apply while steps 6 to 9 run."""
        text = SKILL.read_text()
        between = _between(text, "### Between subagents", "### 6. ")
        assert "**After every subagent.**" in between
        assert "**Restoring a snapshot.**" in between
        assert text.index("### 5. ") < text.index("### Between subagents")

    def test_subagents_are_told_what_to_read_in_the_ledger(self):
        """Three quarters of the review's ledger is not findings. One live
        Stage Experiments read all 62 KB of it."""
        for reference in (STAGE_EXPERIMENTS, RECONCILING):
            assert "`findings` list" in reference.read_text(), reference.name

    def test_the_plan_is_written_before_the_first_experiment(self):
        """Every live stage wrote its draft in its last calls, so a plan
        that was to be written first was written nowhere."""
        plan = _between(STAGE_EXPERIMENTS.read_text(), "## 1. ", "## 2. ")
        assert "first version of your draft" in plan

    def test_every_tester_writes_its_draft_before_it_starts(self):
        """Stage Experiments was told to and did, three runs of three. Stage Testing and the
        confirmer were told only to "write early", and five of six wrote
        their one draft in their last calls."""
        scenarios = _between(STAGE_TESTING.read_text(), "## 2. ", "## 3. ")
        assert "first version of your draft" in scenarios
        confirmer = _between(SKILL.read_text(), "### 8. ", "### 9. ")
        assert "after each claim" in confirmer

    def test_the_result_a_first_draft_carries_is_the_one_the_scripts_refuse(self):
        """Both stages start from a draft whose entries have the result the
        scripts refuse, and the rule on dispatching again says what an
        unfinished draft is, for the stages and for the confirmer."""
        pending = f"`{result.PENDING}`"
        text = SKILL.read_text()
        again = _between(text, "## When a subagent cannot do its work", "### ")
        for where in (
            _between(STAGE_TESTING.read_text(), "## 2. ", "## 3. "),
            _between(STAGE_EXPERIMENTS.read_text(), "## 1. ", "## 2. "),
            again,
        ):
            assert pending in where
        assert "did not finish" in again and "has no entry" in again

    def test_a_screenshot_the_browser_will_not_save_in_place_is_moved(self):
        """Seven of seven subagents that saved a screenshot were first
        refused the path under `evidence/`. Said after "save it under
        `evidence/`", the rule still lost two of three; it now comes with
        where a browser tool does save."""
        evidence = _between(RULES.read_text(), "## Evidence", "## Driving")
        assert "saves only inside the clone" in evidence and "`evidence/`" in evidence

    def test_the_diff_range_ends_at_the_tested_commit(self):
        """The review records its range with a branch name on the right in
        two runs of three. The tested commit's id is known and does not
        move."""
        text = SKILL.read_text()
        step = _between(text, "### 4. ", "### 5. ")
        assert "`git.git_range`" in step and "tested commit's id" in step
        assert text.count("<the range from step 4, or the file") == 2
        assert "the review's git range" not in text

    def test_the_merged_comment_says_each_thing_once(self):
        """The rule used to be "one item with the repro steps attached", so
        every reproduced finding carried its observation and steps in the
        written part and again in the pasted one."""
        merged = _between(SKILL.read_text(), "### 11. ", "### 12. ")
        assert "**Say each thing once.**" in merged
        assert "`defect`" in merged
        assert "repro steps attached" not in merged

    def test_the_merged_comment_is_built_from_the_sections_file_by_a_command(self):
        """Step 11 said to read the report; no live orchestrator did, and
        all three appended the sections file with a command."""
        merged = _between(SKILL.read_text(), "### 11. ", "### 12. ")
        assert "`cat`" in merged
        assert "Read it" not in merged

    def test_the_clone_is_checked_after_every_subagent(self):
        """Subagents may change the clone while they work. The check
        that they put it back is the orchestrator's, before anyone else
        runs on it."""
        text = SKILL.read_text()
        assert "git status --porcelain" in _between(text, "### 2. ", "### 3. ")
        (paragraph,) = [
            line for line in text.splitlines()
            if line.startswith("**After every subagent.**")
        ]
        assert "git status --porcelain" in paragraph
        assert "git rev-parse HEAD" in paragraph
        assert "STOP" in paragraph


class TestProcedureCallsTheScripts:
    def test_it_allocates_confirms_and_saves_through_the_scripts(self):
        text = SKILL.read_text()
        assert "run_paths.py\" allocate-pr-test" in text
        assert "pr_test/result.py\" claims --run-dir" in text
        assert "pr_test/result.py\" save --run-dir" in text

    def test_the_orchestrator_is_given_no_report_to_write(self):
        """`save` renders `runtime-report.md`. A step telling the
        orchestrator to write it would put a hand-written copy over the
        rendered one."""
        text = SKILL.read_text()
        merged = _between(text, "### 11. ", "### 12. ")
        assert "review-comment.md" in merged
        assert "**`<RUN_DIR>/runtime-report.md`**, always" not in text

    def test_the_merge_has_a_rule_for_each_way_the_two_halves_can_meet(self):
        merged = _between(SKILL.read_text(), "### 11. ", "### 12. ")
        for label in ("**A finding the run reproduced**",
                      "**The two severities differ:**",
                      "**A finding the run contradicted**",
                      "**A defect the run found on its own**"):
            assert label in merged, label
        assert "review-findings.json" in merged

    def test_the_draft_is_settled_before_it_can_be_posted(self):
        """The pasted part is what subagents wrote. The skill once said it
        "names no local path", which was true of its layout and of nothing a
        tester typed."""
        text = SKILL.read_text()
        merged = _between(text, "### 11. ", "### 12. ")
        assert "`SECTIONS:`" in merged and "`ATTENTION:`" in merged
        for placeholder in (report.LOCAL_PATH, report.TEST_STORE,
                            report.REDACTED_SECRET):
            assert f"`{placeholder}`" in merged, placeholder
        assert "**Then make the draft fit to be read by a stranger.**" in merged
        finish = text[text.index("### 12. Finish"):]
        assert "`review-comment.md`" in finish and "`ATTENTION:`" in finish

    def test_subagents_are_told_their_words_may_be_published(self):
        assert "## What you write may be published" in RULES.read_text()

    def test_a_run_with_no_rendered_report_skips_the_merged_comment(self):
        (bullet,) = [
            line for line in SKILL.read_text().splitlines()
            if "`REPORT: not rendered" in line
        ]
        assert "step 11" in bullet and "step 12" in bullet

    def test_an_older_defect_is_handed_to_the_user_and_never_asked_of_the_author(
        self
    ):
        """It does not move the verdict, so nothing in the verdict names it.
        Unless the closing message does, it is lost in a table."""
        text = SKILL.read_text()
        merged = _between(text, "### 11. ", "### 12. ")
        assert "**A defect that predates the PR**" in merged
        assert "`pre_existing`" in merged
        finish = text[text.index("### 12. Finish"):]
        assert "`FOLLOW_UP:`" in finish

    def test_how_an_older_defect_is_known_is_asked_and_can_be_shown(self):
        reconciling = RECONCILING.read_text()
        for token in ("`basis`", "`run`", "`read`", '"basis":'):
            assert token in reconciling, token
        # Stage Experiments is the only one who can run the product without the change.
        whose = _between(STAGE_EXPERIMENTS.read_text(), "**Whose defect it is", "\n\n")
        assert "revert" in whose

    def test_the_merge_reads_the_reconcilers_fields(self):
        # The comment follows the judgements in the result. Matching by what
        # an experiment was aimed at let a defect be filed under a finding it
        # was not.
        merged = _between(SKILL.read_text(), "### 11. ", "### 12. ")
        for field in ("`same_as`", "`runtime`", "`review_findings`", "`cause`"):
            assert field in merged, field
        assert "`source`" not in merged

    def test_the_reconciler_is_told_an_experiment_may_name_an_earlier_experiment(self):
        """`save` counts experiments with one `same_as` as one defect. The
        reconciler is the only one who can say so, and the comment has to
        keep them as one item."""
        text = RECONCILING.read_text()
        (example,) = _json_blocks(RECONCILING)
        same_as = json.loads(example)["claims"][0]["same_as"]
        assert "E1" in same_as and "f3" in same_as and "null" in same_as
        assert "earlier experiment" in text
        merged = _between(SKILL.read_text(), "### 11. ", "### 12. ")
        assert "`same_as` is another experiment" in merged

    def test_the_reconciler_runs_between_confirmation_and_save(self):
        text = SKILL.read_text()
        step = _between(text, "### 9. ", "### 10. ")
        assert "pr_test/result.py\" reconcile --run-dir" in step
        assert "references/reconciling.md" in step
        assert "tmp/reconciliation.json" in step
        assert text.index("result.py\" claims") < text.index("result.py\" reconcile")
        assert text.index("result.py\" reconcile") < text.index("result.py\" save")

    def test_nobody_picks_a_cause_in_the_reconcilers_place(self):
        section = _between(SKILL.read_text(),
                           "## When a subagent cannot do its work", "## Procedure")
        assert "**The reconciler's judgements are not yours either.**" in section
        assert f"`{report.RECONCILER}`" in section
        # The orchestrator writes no draft: `save` records the plain reading
        # and refuses one written beside that entry.
        assert "write no draft" in section

    def test_stage_experiments_runs_for_the_findings_pass_or_the_battle_test(self):
        """Stage Experiments used to run only when `battle` was asked, so no finding
        was tried by running in an ordinary review-and-test."""
        step = _between(SKILL.read_text(), "### 7. ", "### 8. ")
        assert "review-findings.json" in step
        assert "`summary.by_severity`" in step
        for severity in result.FINDINGS_PASS_SEVERITIES:
            assert f"`{severity}`" in step, severity
        assert "`battle`" in step and "`battle_skipped`" in step
        assert "Battle test: <asked | not asked | asked, and not possible:" in step

    def test_stage_experiments_is_told_what_the_findings_pass_covers(self):
        text = STAGE_EXPERIMENTS.read_text()
        covered = _between(text, "### The findings pass", "### The battle test")
        for severity in result.FINDINGS_PASS_SEVERITIES:
            assert f"`{severity}`" in covered, severity
        assert "`low`" not in covered
        assert "`findings_not_attempted`" in covered

    def test_a_raw_settings_write_cannot_pass_as_the_prs_defect(self, run_dir):
        """Two testers once enabled a setting by writing one stored row,
        which skipped the save path that copies it to sibling records; the
        confirmer repeated the write and the reconciler blamed the PR for a
        defect no merchant can reach. The testers are told to use the save
        path, and the reconciler reads what each experiment changed, under the
        label its brief gives it, with the change itself on that line."""
        rules = RULES.read_text()
        assert "**Change a setting through the product's own save path,**" in rules
        reconciling = RECONCILING.read_text()
        assert '"Changed for it"' in reconciling
        assert "`environment`" in _between(
            reconciling, "**Read what each experiment changed", "\n\n")
        write_drafts(
            run_dir, run=run_draft(battle=True), stage_testing=stage_testing("pass"),
            stage_experiments=stage_experiments(experiment(
                "E1", "reproduced", "medium",
                changes=["Wrote the card gateway's settings row directly."])),
            confirmation=claims(E1=True),
        )
        assert cli("reconcile", run_dir).returncode == 0
        brief = (run_dir / "tmp" / result.RECONCILE_BRIEF).read_text()
        assert ("- Changed for it: Wrote the card gateway's settings row directly."
                in brief.splitlines())
