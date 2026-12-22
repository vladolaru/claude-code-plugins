#!/usr/bin/env python3
"""Validate, settle and publish one runtime-verification result.

The one write path of ``runtime-result.json``. No subagent of a
``/pr-test`` run writes the result: each leaves a draft under the run's
``tmp/``, and ``save`` validates the drafts, joins them, counts what
happened and computes the overall verdict.

    tmp/run.json           the orchestrator: status, PR, review run,
                           environment, and whether a battle test was asked
    tmp/stage-testing.json
                           Stage Testing: scenarios and instruction defects
    tmp/stage-experiments.json
                           Stage Experiments: what it tried. Required when the
                           battle test ran or the attached review has a
                           finding rated medium or higher; refused otherwise
    tmp/confirmation.json  the confirmer: one claim per failed step and per
                           reproduced experiment
    tmp/reconciliation.json  the reconciler: the cause of each confirmed
                           claim, and what the run showed about every review
                           finding and every claim the review rests on

Agents judge the facts (did the step fail, is the defect real, how severe).
This module does only the arithmetic, and only on confirmed facts. It holds
no severity threshold: reproduced defects go through
``verdict_rules.verdict_for_counts()`` and ``publish_verdict()``, the same
two functions the review uses.

A claim has three answers, not two. ``confirmed`` is true when a second
tester saw the claimed behavior, false when it repeated the claim and did
not, and null when nobody independent could repeat it. A null claim cannot
request changes, because nobody confirmed it, and it keeps the run from
approving, because nobody ruled it out.

A stage that was asked for and did not run is a recorded fact, never an
absence. ``run.json`` says whether a battle test was asked for and, when it
could not run, why; a missing ``stage-experiments.json`` is then an error,
not a run that reads as if it had never been asked.

Stage Experiments owes a findings pass whenever a review is attached: one
attempt for every finding rated medium or higher, or a stated reason running
cannot show it. The ledger decides what is owed, and this module reads the ledger,
so the pass does not depend on anyone remembering to ask for it.

One verdict is settled over both halves. The review's ladder counts
(five mediums request changes), so it runs once over the union: every ledger
finding, at the stricter of its own severity and that of a confirmed defect
that is the same issue, plus every confirmed defect that is no finding. Only
what the PR's change caused raises it. Nothing the run shows lowers a
finding: one contradicted at runtime keeps counting and is flagged.

``claims`` lists what the confirmer must repeat and writes its brief, so the
orchestrator never assembles one by hand and the stage's reasoning never
reaches the confirmer. ``reconcile`` does the same for the reconciler: it
lists every id that needs a judgement, and ``save`` refuses a judgement
that contradicts the facts.

No telemetry: nothing here imports the telemetry modules or the manifest
builders, and ``tests/pr_test/test_no_telemetry.py`` keeps it that way.
How the pieces fit is in ``docs/pr-test.md``.
"""

import argparse
import os
import re
import sys
from pathlib import Path

_SCRIPTS_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, _SCRIPTS_DIR)

from git_paths import FULL_SHA_RE  # noqa: E402
from pr_test import report  # noqa: E402
from pr_test.report import one_line as _one_line  # noqa: E402
from review.atomic_io import (  # noqa: E402
    atomic_write_json,
    atomic_write_text,
    collect_json_object,
)
from review.change_purpose import parse_change_purpose  # noqa: E402
from review.critic_adjustments import (  # noqa: E402
    FINDINGS_READ_OK,
    read_findings_file,
)
from review.run_paths import (  # noqa: E402
    PR_TEST_ARTIFACTS,
    SCRATCH_SUBDIR,
    artifact_path,
    pr_test_artifact_path,
)
from review.verdict_rules import (  # noqa: E402
    PUBLISHED_NOT_APPLICABLE,
    PUBLISHED_VERDICTS,
    SEVERITY_RANK,
    VALID_SEVERITIES,
    derive_review_state,
    publish_verdict,
)

RESULT_SCHEMA = 2
RUN_STATUSES = ("completed", "blocked")
STEP_RESULTS = ("pass", "fail", "blocked", "skipped")
# An experiment shows a defect, shows none, or could not be performed. Whose
# defect it is, is not Stage Experiments' to say: it would be saying it
# alone, before anyone repeated the experiment. Every defect is confirmed first
# and then given a cause by the reconciler.
EXPERIMENT_RESULTS = ("reproduced", "held", "not_runnable")
# These vocabularies are the keys of the names `report.py` shows for them, so
# a value cannot be accepted here that the report has no name for.
#
# How an experiment was driven, strongest evidence first. A probe calls the
# product's code directly: it shows what the code does, not that a user can
# reach it, and a reader has to be able to tell the two apart.
ROUTES = tuple(report.ROUTE_LABELS)
# The only reasons an experiment may be planned and not run. There is no fixed
# number of experiments, and "it would take long" is not among these.
SKIP_REASONS = tuple(report.SKIP_LABELS)
# What caused a confirmed claim. Only the first raises the verdict.
CAUSES = tuple(report.CAUSE_LABELS)
# How a cause of `pre_existing` is known. It excuses the PR entirely, and the
# reconciler drives nothing, so the result records whether a tester saw the
# failure with the PR's change out of the way or the reconciler read the code.
BASES = tuple(report.BASIS_LABELS)
PR_CAUSED = report.PR_CAUSED
# What the run showed about a review finding or a claim the review rests
# on. One vocabulary for both: for a finding, `supported` means the run
# showed the defect; for a claim, that it showed the claimed behavior.
RUNTIME_STATUSES = tuple(report.STATUS_LABELS)
# A finding rated one of these gets an attempt to reproduce it by running,
# with or without a battle test. Lows are left to the battle test: they
# cannot move the verdict unless the run shows them worse than rated.
FINDINGS_PASS_SEVERITIES = tuple(
    severity for severity in VALID_SEVERITIES
    if SEVERITY_RANK[severity] >= SEVERITY_RANK["medium"]
)
# With no review attached a runtime run can comment or request changes,
# never approve: nobody read the code.
NO_REVIEW_FLOOR = "COMMENT"
# The published verdicts a review run may be attached with. NOT_APPLICABLE
# (no changed file was reviewable) is attached but sets no floor; the
# skill's attach rule names the same set (tests/pr_test/test_skill_contract.py).
ATTACHABLE_REVIEW_VERDICTS = PUBLISHED_VERDICTS + (PUBLISHED_NOT_APPLICABLE,)
# Draft filenames under the run's tmp/. The skill's reference files spell
# the same names; tests/pr_test/test_skill_contract.py holds them together.
DRAFT_FILES = {
    "run": "run.json",
    "stage_testing": "stage-testing.json",
    "stage_experiments": "stage-experiments.json",
    "confirmation": "confirmation.json",
    "reconciliation": "reconciliation.json",
}
CLAIMS_BRIEF = "claims.md"
RECONCILE_BRIEF = "reconcile.md"
# The part of the report a PR comment may carry, written beside the drafts
# for the orchestrator to copy whole into the merged comment.
COMMENT_SECTIONS = "runtime-sections.md"
MAX_ATTENTION_LINES = 40

_RUN_FIELDS = (
    "status", "blocked_reason", "pr", "review_run", "battle", "battle_skipped",
    "stood_in_for", "environment",
)
_PR_FIELDS = ("number", "head_sha")
_ENVIRONMENT_FIELDS = ("address", "sources", "serves_clone_proof", "build_proof")
_STAGE_TESTING_FIELDS = ("scenarios", "instruction_defects", "left_changed")
_SCENARIO_FIELDS = ("id", "title", "steps")
_STEP_FIELDS = ("n", "action", "expected", "observed", "result", "evidence")
_DEFECT_FIELDS = ("id", "scenario", "step", "problem")
_STAGE_EXPERIMENTS_FIELDS = (
    "experiments", "skipped", "findings_not_attempted", "left_changed",
)
_NOT_ATTEMPTED_FIELDS = ("id", "reason")
_SKIPPED_FIELDS = ("experiment", "reason", "by", "detail")
_EXPERIMENT_FIELDS = (
    "id", "target", "hypothesis", "method", "source", "route", "changes",
    "result", "observed", "defect", "severity", "repro_steps", "evidence",
)
_CONFIRMATION_FIELDS = ("claims", "left_changed")
_CLAIM_FIELDS = ("id", "confirmed", "observed", "evidence")
_RECONCILIATION_FIELDS = ("claims", "findings", "verify")
_JUDGED_CLAIM_FIELDS = ("id", "cause", "same_as", "basis", "reason")
_STATUS_FIELDS = ("id", "runtime", "by", "reason")

_ID_RES = {
    "scenario": (re.compile(r"T[1-9][0-9]*"), "T1"),
    "defect": (re.compile(r"D[1-9][0-9]*"), "D1"),
    "experiment": (report.EXPERIMENT_ID_RE, "E1"),
}
_EXPERIMENT_SOURCE_RE = re.compile(r"(?:f|V|T)[1-9][0-9]*|diff")


# ---------------------------------------------------------------------------
# Arithmetic
# ---------------------------------------------------------------------------

def _stricter(first, second):
    return first if SEVERITY_RANK[first] >= SEVERITY_RANK[second] else second


def _ranked_review_verdict(review_verdict):
    """The review's verdict when it carries a rank, else None.

    A NOT_APPLICABLE review read nothing, so it sets no floor and sets
    nothing aside: the run settles as if no review were attached, while
    the result still records that one was.
    """
    return review_verdict if review_verdict in PUBLISHED_VERDICTS else None


def summarize(scenarios, experiments, findings=None, review_verdict=None):
    """Count what happened, and settle the union the verdict is read from.

    Only confirmed claims the PR's change caused reach the verdict counts
    (`report.cause_of()` says whose a claim is).

    A claim nobody could repeat (`confirmed` is null) is counted apart from
    one that was repeated and did not recur (`confirmed` is false).

    Defects are counted, not experiments. Confirmed experiments with one cause and
    one `report.defect_key()` are one defect, at the strictest severity any
    of them found: several routes to one thing to fix. `confirmed_experiments`
    keeps the number of experiments, for the verdict line. Counted per experiment,
    five routes to one medium defect read as five mediums, which is the
    count the ladder asks for changes at.

    `findings` is the attached review's ledger. The union is every finding,
    at the stricter of its own severity and that of a confirmed defect that
    is the same issue, plus every confirmed defect that is no finding. A
    finding the run showed to do harm stops being advisory: the repository
    marked its rule as one that does not gate, and the run saw it hurt
    someone. A finding shown at `info`, true and harming nobody, moves
    nothing: it keeps its channel and its severity.

    `review_verdict` is what that review published. A review whose critic
    escalated publishes COMMENT over a stricter ledger: it set its findings
    aside. The union then holds only the findings the run showed, so that
    nothing but what the run confirmed makes the overall verdict stricter
    than the review's.
    """
    steps = {result: 0 for result in STEP_RESULTS}
    failed_by_cause = {cause: 0 for cause in CAUSES}
    unrepeated_failed_steps = 0
    for scenario in scenarios:
        for step in scenario["steps"]:
            steps[step["result"]] += 1
            if step["result"] == "fail":
                if step.get("confirmed") is True:
                    failed_by_cause[report.cause_of(step)] += 1
                unrepeated_failed_steps += step.get("confirmed") is None
    experiment_counts = {result: 0 for result in EXPERIMENT_RESULTS}
    by_other_cause = {cause: 0 for cause in ("pre_existing", "environment")}
    confirmed_experiments = {PR_CAUSED: 0, **by_other_cause}
    unrepeated_defects = 0
    defects = {}  # (cause, defect key) -> the strictest severity found
    for experiment in experiments or []:
        experiment_counts[experiment["result"]] += 1
        if experiment["result"] != "reproduced":
            continue
        unrepeated_defects += experiment.get("confirmed") is None
        if experiment.get("confirmed") is not True:
            continue
        cause = report.cause_of(experiment)
        confirmed_experiments[cause] += 1
        defect = (cause, report.defect_key(experiment["id"], experiment))
        defects[defect] = _stricter(
            experiment["severity"], defects.get(defect, experiment["severity"])
        )
    by_severity = {severity: 0 for severity in VALID_SEVERITIES}
    finding_ids = {finding["id"] for finding in findings or []}
    shown = {}  # finding id -> the strictest severity the run showed it at
    union = []
    for (cause, key), severity in defects.items():
        if cause != PR_CAUSED:
            by_other_cause[cause] += 1
        else:
            by_severity[severity] += 1
            if key not in finding_ids:
                union.append({"id": key, "severity": severity})
            elif severity != "info":
                shown[key] = severity
    ledger_verdict = publish_verdict(derive_review_state(findings or [])["verdict"])
    ranked = _ranked_review_verdict(review_verdict)
    set_aside = ranked is not None and (
        PUBLISHED_VERDICTS.index(ledger_verdict)
        > PUBLISHED_VERDICTS.index(ranked)
    )
    for finding in findings or []:
        entry = {"id": finding["id"], "severity": finding["severity"],
                 "channel": finding.get("channel")}
        if finding["id"] in shown:
            entry["severity"] = _stricter(entry["severity"], shown[finding["id"]])
            entry["channel"] = None
        elif set_aside:
            continue
        union.append(entry)
    return {
        "steps": steps,
        "experiments": experiment_counts,
        "failed_steps_by_cause": failed_by_cause,
        "confirmed_defects_by_severity": by_severity,
        "defects_by_other_cause": by_other_cause,
        "confirmed_experiments": confirmed_experiments,
        "union_verdict": derive_review_state(union)["verdict"],
        "unrepeated_failed_steps": unrepeated_failed_steps,
        "unrepeated_defects": unrepeated_defects,
        "findings_at_runtime": _status_counts(findings),
    }


def _status_counts(entries):
    """How many entries have each runtime status, or None when none was judged."""
    if not entries or "runtime" not in entries[0]:
        return None
    counts = {status: 0 for status in RUNTIME_STATUSES}
    for entry in entries:
        counts[entry["runtime"]] += 1
    return counts


def overall_verdict(review_verdict, summary):
    """The strictest of the floor, the union's ladder and the step rules.

    Nothing lowers the review's verdict, and a clean run never approves on
    its own. The union goes through the review's own ladder, so a reproduced
    low changes nothing, as it would in the review. A failed step requests
    changes only when the PR's change caused it.

    The run never approves over a failure it has not put to rest. That is a
    claim nobody could repeat, and a confirmed claim attributed to the
    instructions or the environment: two testers saw it fail, and it judged
    nothing about the PR. Such a claim asks for no change and keeps the
    verdict at COMMENT or stricter. A defect that predates the PR moves
    nothing; `save` names it for follow-up instead.
    """
    candidates = [
        _ranked_review_verdict(review_verdict) or NO_REVIEW_FLOOR,
        publish_verdict(summary["union_verdict"]),
    ]
    by_cause = summary["failed_steps_by_cause"]
    if by_cause[PR_CAUSED]:
        candidates.append("REQUEST_CHANGES")
    if (
        by_cause["instructions"]
        or by_cause["environment"]
        or summary["defects_by_other_cause"]["environment"]
        or summary["unrepeated_failed_steps"]
        or summary["unrepeated_defects"]
    ):
        candidates.append(NO_REVIEW_FLOOR)
    return max(candidates, key=PUBLISHED_VERDICTS.index)


def _plural(count, noun):
    return f"{count} {noun}" if count == 1 else f"{count} {noun}s"


_OTHER_CAUSE_WORDING = (
    ("instructions", "because of the instructions"),
    ("environment", "because of the environment"),
    ("pre_existing", "on a defect this PR did not cause"),
)
_STATUS_WORDING = (
    ("supported", "supported"), ("contradicted", "contradicted"),
    ("not_exercised", "not exercised"), ("not_observable", "not observable"),
)


def _steps_clause(summary):
    steps = summary["steps"]
    total = sum(steps.values())
    if not total:
        return "no steps were run"
    parts = [f"{steps['pass']} of {_plural(total, 'step')} passed"]
    by_cause = summary["failed_steps_by_cause"]
    if by_cause[PR_CAUSED]:
        parts.append(f"{by_cause[PR_CAUSED]} failed")
    for cause, wording in _OTHER_CAUSE_WORDING:
        if by_cause[cause]:
            parts.append(f"{by_cause[cause]} failed {wording}")
    unrepeated = summary["unrepeated_failed_steps"]
    if unrepeated:
        parts.append(f"{unrepeated} failed and could not be independently repeated")
    did_not_recur = steps["fail"] - sum(by_cause.values()) - unrepeated
    if did_not_recur:
        parts.append(f"{did_not_recur} failed once and did not recur")
    not_judged = steps["blocked"] + steps["skipped"]
    if not_judged:
        parts.append(f"{not_judged} not judged")
    return ", ".join(parts)


def _battle_skipped_clause(battle_skipped):
    if not battle_skipped:
        return ""
    return f"battle test not run ({_one_line(battle_skipped)})"


def _experiments_clause(summary, experiments_ran):
    if not experiments_ran:
        return ""
    experiments = summary["experiments"]
    total = sum(experiments.values())
    if not total:
        return "no experiments were run"
    by_severity = summary["confirmed_defects_by_severity"]
    confirmed = summary["confirmed_experiments"]
    defects = sum(by_severity.values())
    if defects:
        detail = ", ".join(
            f"{count} {severity}" for severity, count in by_severity.items() if count
        )
        clause = (
            f"{confirmed[PR_CAUSED]} of {_plural(total, 'experiment')} reproduced "
            f"{_plural(defects, 'defect')} of this PR ({detail})"
        )
    else:
        clause = (
            f"none of {_plural(total, 'experiment')} reproduced a defect of this PR"
        )
    other = summary["defects_by_other_cause"]
    if other["pre_existing"]:
        clause += (
            f", {confirmed['pre_existing']} reproduced "
            f"{_plural(other['pre_existing'], 'older defect')}"
        )
    if other["environment"]:
        clause += (
            f", {confirmed['environment']} reproduced "
            f"{_plural(other['environment'], 'defect')} of the environment"
        )
    unrepeated = summary["unrepeated_defects"]
    if unrepeated:
        clause += f", {unrepeated} could not be independently repeated"
    did_not_recur = experiments["reproduced"] - sum(confirmed.values()) - unrepeated
    if did_not_recur:
        clause += f", {did_not_recur} did not recur"
    return clause


def _findings_clause(summary):
    counts = summary["findings_at_runtime"]
    if not counts:
        return ""
    return "review findings at runtime: " + ", ".join(
        f"{counts[status]} {wording}"
        for status, wording in _STATUS_WORDING if counts[status]
    )


def verdict_line(status, blocked_reason, review_verdict, summary, overall, *,
                 experiments_ran=False, battle_skipped=None):
    """The one line both reports open with.

    It says what ran as well as what went wrong. "Nothing failed" over a
    run that judged nothing would read as a clean bill of health at the top
    of a PR comment, and so would a run whose battle test was asked for and
    never ran. `experiments_ran` is true whenever Stage Experiments wrote a
    draft, for the findings pass alone as much as for a battle test.
    """
    review = (
        f"Review: {review_verdict}." if review_verdict else "Review: none attached."
    )
    if status == "blocked":
        runtime = f"blocked ({_one_line(blocked_reason)})"
    else:
        runtime = "; ".join(
            clause
            for clause in (
                _steps_clause(summary),
                _experiments_clause(summary, experiments_ran),
                _battle_skipped_clause(battle_skipped),
                _findings_clause(summary),
            )
            if clause
        )
    return f"{review} Runtime: {runtime}. Overall: {overall}."


# ---------------------------------------------------------------------------
# Draft validation. Every problem names the file, the field and what is
# accepted, so the subagent that wrote the draft can fix it in one try.
# ---------------------------------------------------------------------------

def _text(value, where, problems):
    if not isinstance(value, str) or not value.strip():
        problems.append(f"{where} must be a non-empty string")


# The result every step and experiment has in a tester's first draft, written
# before it starts. It is no answer: a draft that still holds it was not
# finished, and no command accepts one. A result of its own, because the
# values an unreached entry could otherwise carry (`blocked`,
# `not_runnable`) are answers, and would count as one.
PENDING = "pending"


def _refuse_pending(pending, where, final, problems):
    """Refuse a stage draft whose tester stopped before the end."""
    if pending:
        problems.append(
            f"{where}: {', '.join(pending)} still "
            f"{'has' if len(pending) == 1 else 'have'} the result `{PENDING}`, "
            "so this draft was not finished. Dispatch its subagent once "
            "more with the same brief; it continues from this file. If it has "
            "already been dispatched twice, perform what is left yourself and "
            f"add the stage to {DRAFT_FILES['run']}.stood_in_for, or give each "
            f"one the result `{final}` and say in its observed why it was not "
            "reached"
        )


def _text_list(value, where, problems, *, non_empty=False):
    if not isinstance(value, list) or any(
        not isinstance(item, str) or not item.strip() for item in value
    ):
        problems.append(f"{where} must be a list of non-empty strings")
    elif non_empty and not value:
        problems.append(f"{where} must not be empty")


def _one_of(value, allowed, where, problems):
    if not isinstance(value, str) or value not in allowed:
        problems.append(f"{where} is {value!r} (allowed: {', '.join(allowed)})")


def _positive_int(value):
    return isinstance(value, int) and not isinstance(value, bool) and value >= 1


def _fields(value, allowed, where, problems):
    """True when `value` is an object holding exactly the `allowed` keys.

    Every field of a draft is required, the ones that may be null included.
    A key left out reads as null through `.get()`, passes a check that
    accepts null, and then fails as a KeyError where the result is built,
    with nothing naming the draft. So a missing key is a problem here, and
    the entry is not looked at further.
    """
    if not isinstance(value, dict):
        problems.append(f"{where} must be an object")
        return False
    for key in sorted(set(value) - set(allowed)):
        problems.append(
            f"{where}.{key} is not a draft field (allowed: {', '.join(allowed)})"
        )
    missing = [key for key in allowed if key not in value]
    if missing:
        problems.append(
            f"{where} is missing: {', '.join(missing)}. Every field is required; "
            "write null or an empty list where there is nothing to say"
        )
        return False
    return True


def _entries(value, where, problems):
    if not isinstance(value, list):
        problems.append(f"{where} must be a list")
        return []
    return list(enumerate(value))


def _check_id(value, kind, where, seen, problems):
    pattern, example = _ID_RES[kind]
    if not isinstance(value, str) or not pattern.fullmatch(value):
        problems.append(f"{where}.id is {value!r}; it must look like {example}")
    elif value in seen:
        problems.append(f"{where}.id {value} is used twice")
    else:
        seen.add(value)


def _validate_run(run, problems):
    where = DRAFT_FILES["run"]
    if not _fields(run, _RUN_FIELDS, where, problems):
        return
    _one_of(run.get("status"), RUN_STATUSES, f"{where}.status", problems)
    blocked = run.get("status") == "blocked"
    if blocked:
        _text(run.get("blocked_reason"), f"{where}.blocked_reason", problems)
    elif run.get("blocked_reason") is not None:
        problems.append(f"{where}.blocked_reason is only for a blocked run; use null")
    pr = run.get("pr")
    if _fields(pr, _PR_FIELDS, f"{where}.pr", problems):
        if not _positive_int(pr.get("number")):
            problems.append(f"{where}.pr.number must be the PR number")
        head = pr.get("head_sha")
        if not isinstance(head, str) or not FULL_SHA_RE.fullmatch(head):
            problems.append(
                f"{where}.pr.head_sha must be the full commit id of the tested "
                "head (git rev-parse HEAD)"
            )
    if run.get("review_run") is not None:
        _text(run.get("review_run"), f"{where}.review_run", problems)
    if not isinstance(run.get("battle"), bool):
        problems.append(
            f"{where}.battle must be true or false: whether a battle test "
            "was asked for"
        )
    elif run.get("battle_skipped") is not None:
        if run["battle"]:
            _text(run.get("battle_skipped"), f"{where}.battle_skipped", problems)
        else:
            problems.append(
                f"{where}.battle_skipped is only for a run asked for a battle "
                "test that could not run; use null"
            )
    stood_in = run.get("stood_in_for")
    if (
        not isinstance(stood_in, list)
        or len(set(map(str, stood_in))) != len(stood_in)
        or any(who not in report.STOOD_IN for who in stood_in)
    ):
        problems.append(
            f"{where}.stood_in_for must list, once each, the stages you "
            f"performed yourself, and `{report.RECONCILER}` when no reconciler "
            f"produced a draft (allowed: {', '.join(report.STOOD_IN)}; [] for "
            "none). Nobody stands in for the confirmer: record its claims as null"
        )
    environment = run.get("environment")
    if environment is None and blocked:
        return
    if _fields(environment, _ENVIRONMENT_FIELDS, f"{where}.environment", problems):
        for key in ("address", "serves_clone_proof", "build_proof"):
            _text(environment.get(key), f"{where}.environment.{key}", problems)
        _text_list(
            environment.get("sources"), f"{where}.environment.sources", problems,
            non_empty=True,
        )


def _validate_stage_testing(stage, problems):
    where = DRAFT_FILES["stage_testing"]
    if not _fields(stage, _STAGE_TESTING_FIELDS, where, problems):
        return
    scenario_ids, pending = set(), []
    for index, scenario in _entries(
        stage.get("scenarios"), f"{where}.scenarios", problems
    ):
        here = f"{where}.scenarios[{index}]"
        if not _fields(scenario, _SCENARIO_FIELDS, here, problems):
            continue
        _check_id(scenario.get("id"), "scenario", here, scenario_ids, problems)
        _text(scenario.get("title"), f"{here}.title", problems)
        numbers = set()
        for position, step in _entries(
            scenario.get("steps"), f"{here}.steps", problems
        ):
            at = f"{here}.steps[{position}]"
            if not _fields(step, _STEP_FIELDS, at, problems):
                continue
            number = step.get("n")
            if not _positive_int(number) or number in numbers:
                problems.append(
                    f"{at}.n must be a step number used once in its scenario"
                )
            else:
                numbers.add(number)
            for key in ("action", "expected", "observed"):
                _text(step.get(key), f"{at}.{key}", problems)
            if step.get("result") == PENDING:
                pending.append(f"{scenario.get('id')}.{number}")
            else:
                _one_of(step.get("result"), STEP_RESULTS, f"{at}.result", problems)
            _text_list(step.get("evidence"), f"{at}.evidence", problems)
    defect_ids = set()
    for index, defect in _entries(
        stage.get("instruction_defects"), f"{where}.instruction_defects", problems
    ):
        here = f"{where}.instruction_defects[{index}]"
        if not _fields(defect, _DEFECT_FIELDS, here, problems):
            continue
        _check_id(defect.get("id"), "defect", here, defect_ids, problems)
        _text(defect.get("problem"), f"{here}.problem", problems)
        scenario = defect.get("scenario")
        if scenario is not None and not (
            isinstance(scenario, str) and scenario in scenario_ids
        ):
            problems.append(
                f"{here}.scenario is {scenario!r}; use null or the id of a "
                "scenario in this draft"
            )
        if defect.get("step") is not None and not _positive_int(defect.get("step")):
            problems.append(f"{here}.step must be null or a step number")
    _text_list(stage.get("left_changed"), f"{where}.left_changed", problems)
    _refuse_pending(pending, where, "blocked", problems)


def _validate_stage_experiments(stage, problems):
    where = DRAFT_FILES["stage_experiments"]
    if not _fields(stage, _STAGE_EXPERIMENTS_FIELDS, where, problems):
        return
    experiment_ids, pending = set(), []
    for index, experiment in _entries(
        stage.get("experiments"), f"{where}.experiments", problems
    ):
        here = f"{where}.experiments[{index}]"
        if not _fields(experiment, _EXPERIMENT_FIELDS, here, problems):
            continue
        _check_id(experiment.get("id"), "experiment", here, experiment_ids, problems)
        for key in ("target", "hypothesis", "method", "observed"):
            _text(experiment.get(key), f"{here}.{key}", problems)
        source = experiment.get("source")
        if not isinstance(source, str) or not _EXPERIMENT_SOURCE_RE.fullmatch(source):
            problems.append(
                f"{here}.source is {source!r}; use a review finding id (f3), a "
                "Verify item (V2), a scenario (T1) or diff"
            )
        _one_of(experiment.get("route"), ROUTES, f"{here}.route", problems)
        _text_list(experiment.get("changes"), f"{here}.changes", problems)
        result = experiment.get("result")
        if result == PENDING:
            pending.append(str(experiment.get("id")))
        else:
            _one_of(result, EXPERIMENT_RESULTS, f"{here}.result", problems)
        _text_list(experiment.get("evidence"), f"{here}.evidence", problems)
        # What a defect carries. Steps to repeat an experiment that held are
        # welcome too, so only the other two are refused without a defect.
        if result == "reproduced":
            _one_of(
                experiment.get("severity"), VALID_SEVERITIES, f"{here}.severity",
                problems,
            )
            _text(experiment.get("defect"), f"{here}.defect", problems)
            _text_list(
                experiment.get("repro_steps"), f"{here}.repro_steps", problems,
                non_empty=True,
            )
            continue
        for key in ("severity", "defect"):
            if experiment.get(key) is not None:
                problems.append(
                    f"{here}.{key} is only for a reproduced experiment; use null"
                )
        if experiment.get("repro_steps") is not None:
            _text_list(experiment.get("repro_steps"), f"{here}.repro_steps", problems)
    for index, entry in _entries(stage.get("skipped"), f"{where}.skipped", problems):
        here = f"{where}.skipped[{index}]"
        if not _fields(entry, _SKIPPED_FIELDS, here, problems):
            continue
        _text(entry.get("experiment"), f"{here}.experiment", problems)
        _text(entry.get("detail"), f"{here}.detail", problems)
        _one_of(entry.get("reason"), SKIP_REASONS, f"{here}.reason", problems)
        by = entry.get("by")
        if entry.get("reason") == "shown_by":
            if not isinstance(by, str) or not by.strip():
                problems.append(
                    f"{here}.by must name the step or experiment that shows it "
                    "(T1, T1.2 or E3)"
                )
        elif by is not None:
            problems.append(f"{here}.by is only for shown_by; use null")
    _text_list(stage.get("left_changed"), f"{where}.left_changed", problems)
    for index, entry in _entries(
        stage.get("findings_not_attempted"), f"{where}.findings_not_attempted",
        problems,
    ):
        here = f"{where}.findings_not_attempted[{index}]"
        if _fields(entry, _NOT_ATTEMPTED_FIELDS, here, problems):
            _text(entry.get("id"), f"{here}.id", problems)
            _text(entry.get("reason"), f"{here}.reason", problems)
    _refuse_pending(pending, where, "not_runnable", problems)


def _validate_findings_pass(stage, ledger, battle_ran, problems):
    """Stage Experiments against the ledger: every owed finding is accounted for.

    A finding rated medium or higher has an experiment sourced from it, or an
    entry saying why running cannot show it, and never both. Without a
    battle test there is no exploration, so every experiment comes from a
    finding.

    Called only on a draft `_validate_stage_experiments()` found no problem in: this
    compares values across drafts and relies on their types.
    """
    where = DRAFT_FILES["stage_experiments"]
    known = {finding["id"]: finding for finding in ledger or []}
    sourced = {}
    for index, experiment in enumerate(stage["experiments"]):
        source = experiment.get("source")
        if source in known:
            sourced.setdefault(source, []).append(experiment.get("id"))
        elif not battle_ran:
            problems.append(
                f"{where}.experiments[{index}].source is {source!r}, and no battle "
                "test ran: without `battle` every experiment reproduces a finding "
                f"of the attached review (one of: {', '.join(known) or 'none'})"
            )
    listed = set()
    for index, entry in enumerate(stage["findings_not_attempted"]):
        here = f"{where}.findings_not_attempted[{index}]"
        entry_id = entry.get("id")
        if entry_id not in known:
            problems.append(
                f"{here}.id is {entry_id!r}, which is not a finding in the "
                "attached review"
            )
        elif entry_id in sourced:
            problems.append(
                f"{here}.id is {entry_id}, and {', '.join(sourced[entry_id])} is "
                "sourced from it: a finding is attempted or it is not"
            )
        else:
            listed.add(entry_id)
    for finding_id in _owed_findings(ledger):
        if finding_id not in sourced and finding_id not in listed:
            problems.append(
                f"{where} has no experiment sourced from {finding_id}, a finding "
                f"rated {known[finding_id]['severity']}. Attempt it, or list it "
                "in findings_not_attempted with the reason running cannot show it"
            )


def _validate_skipped(stage_experiments, stage_testing, problems):
    """A skipped experiment that says another step or experiment shows the
    same thing names one that ran: a step that passed or failed, an
    experiment that held or was reproduced, or a scenario with such a step.
    One that was skipped, blocked or not runnable shows nothing. Called only
    on drafts with no problem of their own."""
    ran = {
        experiment["id"] for experiment in stage_experiments["experiments"]
        if experiment["result"] in ("held", "reproduced")
    }
    for scenario in stage_testing["scenarios"]:
        steps = {
            report.step_id(scenario["id"], step["n"])
            for step in scenario["steps"] if step["result"] in ("pass", "fail")
        }
        if steps:
            ran |= steps | {scenario["id"]}
    for index, entry in enumerate(stage_experiments["skipped"]):
        if entry["reason"] == "shown_by" and entry["by"] not in ran:
            problems.append(
                f"{DRAFT_FILES['stage_experiments']}.skipped[{index}].by is "
                f"{entry['by']!r}, which is not a step or an experiment that ran "
                "in this run"
            )


def _owed_findings(ledger):
    """Ids of the findings the findings pass must account for."""
    return [
        finding["id"] for finding in ledger or []
        if finding["severity"] in FINDINGS_PASS_SEVERITIES
    ]


def claims_to_confirm(stage_testing, stage_experiments):
    """Ids of every claim that can raise the verdict, in draft order: failed
    steps, then reproduced experiments. Both drafts must already have passed
    validation."""
    return [
        claim_id for claim_id, _, _ in report.entries(
            stage_testing["scenarios"],
            (stage_experiments or {}).get("experiments"), report.CLAIMED,
        )
    ]


def _validate_confirmation(confirmation, expected, problems):
    """The confirmer's answers by claim id, and what it left changed."""
    where = DRAFT_FILES["confirmation"]
    if confirmation is None:
        if expected:
            problems.append(
                f"{where} is missing, and {len(expected)} claim(s) can raise the "
                f"verdict: {', '.join(expected)}. Run the confirmation pass, "
                "then save again"
            )
        return {}, []
    if not _fields(confirmation, _CONFIRMATION_FIELDS, where, problems):
        return {}, []
    answered = {}
    for index, claim in _entries(
        confirmation.get("claims"), f"{where}.claims", problems
    ):
        here = f"{where}.claims[{index}]"
        if not _fields(claim, _CLAIM_FIELDS, here, problems):
            continue
        claim_id = claim.get("id")
        if claim_id not in expected:
            problems.append(
                f"{here}.id is {claim_id!r}, which is not a failed step or a "
                "reproduced experiment in the stage drafts (expected: "
                f"{', '.join(expected) or 'none'})"
            )
        elif claim_id in answered:
            problems.append(f"{here}.id {claim_id} is answered twice")
        else:
            answered[claim_id] = claim
        confirmed = claim.get("confirmed")
        if confirmed is not None and not isinstance(confirmed, bool):
            problems.append(
                f"{here}.confirmed must be true, false or null (null: the "
                "claim could not be repeated, and observed says why)"
            )
        _text(claim.get("observed"), f"{here}.observed", problems)
        _text_list(claim.get("evidence"), f"{here}.evidence", problems)
    missing = [claim_id for claim_id in expected if claim_id not in answered]
    if missing:
        problems.append(
            f"{where}.claims has no entry for {', '.join(missing)}; every failed "
            "step and every reproduced experiment needs one. If the second tester "
            "stopped before the end, dispatch it once more with the same brief; "
            "it continues from this file. If it has already been dispatched "
            "twice, add each entry yourself with confirmed null and an observed "
            "that says why no second tester repeated it"
        )
    left_changed = confirmation.get("left_changed")
    _text_list(left_changed, f"{where}.left_changed", problems)
    return answered, left_changed if isinstance(left_changed, list) else []


def _review_verdict(review_run, head_sha, problems):
    """The attached review's published verdict; None when no review is attached.

    A review counts only for the commit it reviewed. The procedure attaches
    one on that condition, and this checks it, since both ids are at hand
    and a stale verdict would otherwise become the floor unnoticed.
    """
    if review_run is None:
        return None
    payload = collect_json_object(
        artifact_path(review_run, "pipeline_result"), "review_run result", problems
    )
    context = collect_json_object(
        artifact_path(review_run, "review_context"), "review_run context", problems
    )
    if payload is None or context is None:
        return None
    git = context.get("git")
    reviewed = git.get("head_sha") if isinstance(git, dict) else None
    if reviewed != head_sha:
        problems.append(
            f"review_run reviewed {reviewed}, and this run tested {head_sha}; "
            "a review of another commit is not attached. Set "
            f"{DRAFT_FILES['run']}.review_run to null"
        )
        return None
    verdict = payload.get("verdict")
    if verdict not in ATTACHABLE_REVIEW_VERDICTS:
        allowed = ", ".join(ATTACHABLE_REVIEW_VERDICTS)
        problems.append(
            f"review_run verdict is {verdict!r} (allowed: {allowed}); attach "
            "only a review that published one, or set "
            f"{DRAFT_FILES['run']}.review_run to null"
        )
        return None
    return verdict


def _review_ledger(review_run, problems):
    """The attached review's findings, reduced to what settling needs.

    None when no review is attached. The file goes through
    `read_findings_file()`, the review's one reader of its ledger, so a
    ledger of another schema, or one with no `findings`, is refused here
    instead of read as a review with nothing to reproduce. A review that
    cannot be reconciled with is not attached.
    """
    if review_run is None:
        return None
    read = read_findings_file(artifact_path(review_run, "review_findings_json"))
    if read.status != FINDINGS_READ_OK:
        problems.append(
            f"review_run ledger cannot be read ({read.status}: {read.error}); a "
            "review whose findings cannot be read is not attached. Set "
            f"{DRAFT_FILES['run']}.review_run to null"
        )
        return None
    return [
        {
            "id": finding["id"],
            "title": str(finding.get("title") or ""),
            "severity": finding["severity"],
            "channel": finding.get("channel"),
        }
        for finding in read.findings["findings"]
    ]


def _verify_items(review_run):
    """The claims the review rests on, from its change purpose: the Verify
    items. Some are the author's and some the review's own; `came_from` is
    what the review wrote of where it took each from. The review calls that
    the item's source. Here `source` is already an experiment's field, what the
    experiment was aimed at, so the claim's field has a name of its own.

    Empty with no review, and with a purpose that has no Verify tier: those
    are facts about the review, not faults in this run.
    """
    if review_run is None:
        return []
    try:
        text = Path(artifact_path(review_run, "change_purpose")).read_text(
            encoding="utf-8"
        )
    except (OSError, UnicodeDecodeError):
        return []
    return [
        {"id": item["id"], "text": item["text"], "came_from": item["source"]}
        for item in parse_change_purpose(text)["verify"]
    ]


def to_reconcile(stage_testing, stage_experiments, claims, ledger, verify):
    """Every id that needs a judgement, by list, in draft order.

    Claims are the confirmed ones only: a claim that did not recur is
    settled, and one nobody could repeat is an open question already.
    """
    return {
        "claims": [
            claim_id
            for claim_id in claims_to_confirm(stage_testing, stage_experiments)
            if (claims.get(claim_id) or {}).get("confirmed") is True
        ],
        "findings": [finding["id"] for finding in ledger or []],
        "verify": [item["id"] for item in verify],
    }


def _passing_evidence(stage_testing, stage_experiments):
    """Ids of what behaved correctly: passed steps and held experiments."""
    return [
        entry_id for entry_id, _, _ in report.entries(
            stage_testing["scenarios"],
            (stage_experiments or {}).get("experiments"), report.BEHAVED,
        )
    ]


def _judged_entries(draft, key, fields, expected, what, problems):
    """One list of the reconciliation, as {id: entry}; every expected id once."""
    where = f"{DRAFT_FILES['reconciliation']}.{key}"
    judged = {}
    for index, entry in _entries(draft.get(key), where, problems):
        here = f"{where}[{index}]"
        if not _fields(entry, fields, here, problems):
            continue
        entry_id = entry.get("id")
        if entry_id not in expected:
            problems.append(
                f"{here}.id is {entry_id!r}, which is not {what} (expected: "
                f"{', '.join(expected) or 'none'})"
            )
        elif entry_id in judged:
            problems.append(f"{here}.id {entry_id} is judged twice")
        else:
            judged[entry_id] = (here, entry)
        _text(entry.get("reason"), f"{here}.reason", problems)
    for missing in (entry_id for entry_id in expected if entry_id not in judged):
        problems.append(
            f"{where} has no entry for {missing}; every id `reconcile` listed "
            "needs one"
        )
    return judged


def _validate_statuses(judged, supporting, contradicting, kind, named_by, problems):
    """Runtime statuses, each consistent with the evidence it cites.

    `supporting` and `contradicting` are the ids `by` may name for those two
    statuses. For a finding, `named_by` maps its id to the confirmed claims
    that name it in `same_as`, and it is supported exactly when one does.
    """
    for entry_id, (here, entry) in judged.items():
        runtime = entry.get("runtime")
        _one_of(runtime, RUNTIME_STATUSES, f"{here}.runtime", problems)
        by = entry.get("by")
        _text_list(by, f"{here}.by", problems)
        if (
            runtime not in RUNTIME_STATUSES
            or not isinstance(by, list)
            or not all(isinstance(cited, str) for cited in by)
        ):
            continue
        if named_by is not None:
            naming = named_by.get(entry_id, [])
            if naming and runtime != "supported":
                problems.append(
                    f"{here} is {entry_id}, which {', '.join(naming)} names in "
                    "same_as, so its runtime is supported"
                )
                continue
            if runtime == "supported":
                if not naming:
                    problems.append(
                        f"{here}.runtime is supported, and no confirmed claim "
                        f"names {entry_id} in same_as"
                    )
                elif sorted(by) != sorted(naming):
                    problems.append(
                        f"{here}.by must be exactly the confirmed claims that "
                        f"name {entry_id}: {', '.join(naming)}"
                    )
                continue
        if runtime in ("not_exercised", "not_observable"):
            if by:
                problems.append(f"{here}.by must be empty for {runtime}")
            continue
        if not by:
            problems.append(
                f"{here}.by must name at least one step or experiment for {runtime}"
            )
        allowed, described = (
            (supporting, kind["supporting"]) if runtime == "supported"
            else (contradicting, kind["contradicting"])
        )
        for cited in by:
            if cited not in allowed:
                problems.append(f"{here}.by has {cited!r}, which is not {described}")


_PASSED = "a passed step or a held experiment"
_CONFIRMED = "a confirmed claim"
_CITABLE = "a step or an experiment this run can cite"


def _check_first_experiment(here, claim_id, entry, earlier, claims, problems):
    """An experiment's `same_as` that is no finding: the first experiment that found
    the same defect.

    It names a confirmed experiment listed before it, and that experiment names
    nothing itself, so every defect has one first experiment and no chain. Both
    have one cause: a defect the diff caused and did not cause is two.
    """
    same_as = entry["same_as"]
    if same_as not in earlier:
        problems.append(
            f"{here}.same_as is {same_as!r}, which is neither a finding in the "
            f"attached review nor a confirmed experiment listed before {claim_id} "
            "(use null when it is neither)"
        )
        return
    if same_as not in claims:
        return  # its own entry is missing, which is reported as that
    first = claims[same_as][1]
    if first.get("same_as") is not None:
        problems.append(
            f"{here}.same_as is {same_as!r}, and {same_as} is itself the same "
            f"as {first['same_as']}: name {first['same_as']}"
        )
    elif first.get("cause") != entry.get("cause"):
        problems.append(
            f"{here}.cause is {entry.get('cause')!r}, and {same_as}, the same "
            f"defect, has {first.get('cause')!r}: one defect has one cause"
        )


NOBODY_JUDGED = "No reconciler produced a draft, so nobody judged this."


def _validate_reconciliation(
    draft, expected, stage_testing, stage_experiments, unjudged, problems
):
    """The reconciler's judgements, checked against the facts.

    `unjudged` is true when the run draft says no reconciler produced a
    draft. Then there is none to check, and the plain reading is recorded
    here: every confirmed claim is the PR's, and nothing was exercised.
    Nobody writes that draft by hand, so nobody but a reconciler can put a
    cause that excuses the PR in it. One thing is a fact and no judgement:
    a confirmed experiment planned from a finding is that finding, shown.
    Counted apart, a finding and its own experiment are two defects, and three
    such mediums asked for changes on a review that had only commented.

    Returns ({claim id: entry}, {finding id: entry}, {Verify id: entry}).
    """
    where = DRAFT_FILES["reconciliation"]
    asked = [entry_id for ids in expected.values() for entry_id in ids]
    if unjudged:
        if draft is not None:
            problems.append(
                f"{where} exists, and {DRAFT_FILES['run']}.stood_in_for says no "
                "reconciler judged this run. Remove the draft, or remove "
                f"`{report.RECONCILER}` from stood_in_for if a reconciler wrote it"
            )
            return {}, {}, {}
        planned_from = {
            experiment["id"]: experiment["source"]
            for experiment in (stage_experiments or {}).get("experiments", [])
            if experiment["source"] in expected["findings"]
        }
        claims = {
            claim_id: {"id": claim_id, "cause": PR_CAUSED,
                       "same_as": planned_from.get(claim_id), "basis": None,
                       "reason": NOBODY_JUDGED}
            for claim_id in expected["claims"]
        }
        findings = {}
        for finding_id in expected["findings"]:
            by = [c for c, entry in claims.items() if entry["same_as"] == finding_id]
            findings[finding_id] = {
                "id": finding_id, "by": by, "reason": NOBODY_JUDGED,
                "runtime": "supported" if by else "not_exercised",
            }
        verify = {
            item_id: {"id": item_id, "runtime": "not_exercised", "by": [],
                      "reason": NOBODY_JUDGED}
            for item_id in expected["verify"]
        }
        return claims, findings, verify
    if draft is None:
        if asked:
            problems.append(
                f"{where} is missing, and {len(asked)} id(s) need a judgement: "
                f"{', '.join(asked)}. Run the reconciliation pass, then save again"
            )
        return {}, {}, {}
    if not asked:
        problems.append(
            f"{where} exists, and this run has nothing to reconcile (no "
            "confirmed claim and no review attached). Remove it"
        )
        return {}, {}, {}
    if not _fields(draft, _RECONCILIATION_FIELDS, where, problems):
        return {}, {}, {}
    claims = _judged_entries(
        draft, "claims", _JUDGED_CLAIM_FIELDS, expected["claims"],
        "a confirmed claim", problems,
    )
    named_by = {}
    experiments = [
        claim_id for claim_id in expected["claims"] if not report.is_step(claim_id)
    ]
    earlier_experiments = {
        claim_id: experiments[:index] for index, claim_id in enumerate(experiments)
    }
    for claim_id, (here, entry) in claims.items():
        cause = entry.get("cause")
        _one_of(cause, CAUSES, f"{here}.cause", problems)
        if cause == "instructions" and not report.is_step(claim_id):
            problems.append(
                f"{here}.cause is 'instructions', which is a cause for a step "
                "only; an experiment follows no instructions"
            )
        basis = entry.get("basis")
        if cause == "pre_existing":
            _one_of(basis, BASES, f"{here}.basis", problems)
        elif basis is not None:
            problems.append(
                f"{here}.basis is {basis!r}, and it says how a cause of "
                "pre_existing is known; with any other cause it is null"
            )
        same_as = entry.get("same_as")
        if same_as is None:
            continue
        if same_as in expected["findings"]:
            named_by.setdefault(same_as, []).append(claim_id)
        elif report.is_step(claim_id):
            problems.append(
                f"{here}.same_as is {same_as!r}, which is not a finding in the "
                "attached review (a failed step names a finding or null)"
            )
        else:
            _check_first_experiment(
                here, claim_id, entry, earlier_experiments[claim_id], claims, problems
            )
    passing = _passing_evidence(stage_testing, stage_experiments)
    findings = _judged_entries(
        draft, "findings", _STATUS_FIELDS, expected["findings"],
        "a finding in the attached review", problems,
    )
    _validate_statuses(
        findings, expected["claims"], passing,
        {"supporting": _CONFIRMED, "contradicting": _PASSED}, named_by, problems,
    )
    verify = _judged_entries(
        draft, "verify", _STATUS_FIELDS, expected["verify"],
        "a claim in the attached review's change purpose", problems,
    )
    # A claim can be false with nothing broken: a held experiment may show that
    # the product changed where the claim said it would not, for the better.
    # So anything that ran may contradict a claim, not only a defect.
    _validate_statuses(
        verify, passing, passing + expected["claims"],
        {"supporting": _PASSED, "contradicting": _CITABLE}, None, problems,
    )
    return tuple(
        {entry_id: entry for entry_id, (_, entry) in judged.items()}
        for judged in (claims, findings, verify)
    )


# ---------------------------------------------------------------------------
# Loading, settling, publishing
# ---------------------------------------------------------------------------

def _optional_draft(run_dir, key, problems):
    """A draft that exists only when its subagent had work, or None."""
    path = Path(run_dir) / SCRATCH_SUBDIR / DRAFT_FILES[key]
    if not path.exists():
        return None
    return collect_json_object(path, DRAFT_FILES[key], problems)


def _load_drafts(run_dir, problems):
    """(run, stage_testing, stage_experiments, ledger), each validated.

    The stages are None when unread, and the ledger when no review is
    attached. The ledger is read here because it decides whether Stage
    Experiments was owed: a finding rated medium or higher needs an attempt.
    """
    drafts = Path(run_dir) / SCRATCH_SUBDIR
    run = collect_json_object(
        drafts / DRAFT_FILES["run"], DRAFT_FILES["run"], problems
    )
    if run is None:
        return None, None, None, None
    _validate_run(run, problems)
    if problems:
        return run, None, None, None
    ledger = _review_ledger(run.get("review_run"), problems)
    if run["status"] == "blocked":
        return run, None, None, ledger
    stage_testing = collect_json_object(
        drafts / DRAFT_FILES["stage_testing"], DRAFT_FILES["stage_testing"], problems
    )
    stage_testing_sound = False
    if stage_testing is not None:
        before = len(problems)
        _validate_stage_testing(stage_testing, problems)
        stage_testing_sound = len(problems) == before
    owed = _owed_findings(ledger)
    battle_ran = run["battle"] and run.get("battle_skipped") is None
    stage_experiments = None
    stage_experiments_path = drafts / DRAFT_FILES["stage_experiments"]
    if (battle_ran or owed) and not stage_experiments_path.exists():
        why = []
        if battle_ran:
            why.append(f"{DRAFT_FILES['run']} says a battle test was asked for and ran")
        if owed:
            why.append(
                "the attached review has findings rated medium or higher that "
                f"each need an attempt ({', '.join(owed)})"
            )
        problems.append(
            f"{DRAFT_FILES['stage_experiments']} is missing, and "
            f"{'; and '.join(why)}. Run Stage Experiments" + (
                f", or set {DRAFT_FILES['run']}.battle_skipped to the reason the "
                "battle test could not run" if battle_ran and not owed else ""
            )
        )
    elif not (battle_ran or owed) and stage_experiments_path.exists():
        problems.append(
            f"{DRAFT_FILES['stage_experiments']} exists, and nothing asked "
            "for Stage Experiments: no "
            "battle test ran (battle is false, or battle_skipped gives a reason) "
            "and no attached review has a finding rated medium or higher. "
            f"Correct {DRAFT_FILES['run']}, or remove the draft"
        )
    elif stage_experiments_path.exists():
        stage_experiments = collect_json_object(
            stage_experiments_path, DRAFT_FILES["stage_experiments"], problems
        )
        if stage_experiments is not None:
            well_formed = len(problems)
            _validate_stage_experiments(stage_experiments, problems)
            if len(problems) == well_formed:
                _validate_findings_pass(
                    stage_experiments, ledger, battle_ran, problems
                )
                if stage_testing_sound:
                    _validate_skipped(stage_experiments, stage_testing, problems)
    return run, stage_testing, stage_experiments, ledger


def _load_facts(run_dir, problems):
    """Everything settled before reconciliation, or None when a draft is bad.

    The drafts, the confirmer's answers, and what the attached review holds.
    `save` and `reconcile` both start here, so they cannot disagree about
    what there is to judge.
    """
    run, stage_testing, stage_experiments, ledger = _load_drafts(run_dir, problems)
    if problems:
        return None
    facts = {
        "run": run, "stage_testing": stage_testing,
        "stage_experiments": stage_experiments, "claims": {},
        "confirmer_left_changed": [], "ledger": ledger, "verify": [],
        "expected": {"claims": [], "findings": [], "verify": []},
    }
    completed = run["status"] == "completed"
    if completed:
        confirmation = _optional_draft(run_dir, "confirmation", problems)
        if not problems:
            facts["claims"], facts["confirmer_left_changed"] = _validate_confirmation(
                confirmation,
                claims_to_confirm(stage_testing, stage_experiments), problems,
            )
    facts["review_verdict"] = _review_verdict(
        run.get("review_run"), run["pr"]["head_sha"], problems
    )
    if problems:
        return None
    if completed:
        facts["verify"] = _verify_items(run.get("review_run"))
        facts["expected"] = to_reconcile(
            stage_testing, stage_experiments, facts["claims"],
            facts["ledger"], facts["verify"],
        )
    return facts


def _with_claim(entry, claim, judged=None):
    settled = dict(entry)
    if claim is not None:
        settled["confirmed"] = claim["confirmed"]
        settled["confirmer_observed"] = claim["observed"]
        settled["confirmer_evidence"] = list(claim["evidence"])
    if judged is not None:
        settled["cause"] = judged["cause"]
        settled["same_as"] = judged["same_as"]
        settled["cause_reason"] = judged["reason"]
        settled["cause_basis"] = judged["basis"]
    return settled


def _with_status(entry, status):
    return {**entry, "runtime": status["runtime"], "by": list(status["by"]),
            "reason": status["reason"]}


def build_result(facts, judgements):
    """Join validated drafts into the canonical result and settle the verdict."""
    run, stage_testing = facts["run"], facts["stage_testing"]
    stage_experiments = facts["stage_experiments"]
    claims, review_verdict = facts["claims"], facts["review_verdict"]
    judged, finding_status, verify_status = judgements
    scenarios, defects, experiments, skipped, left_changed = [], [], None, [], []
    review_findings, verify_items, not_attempted = None, [], []
    if run["status"] == "completed":
        for scenario in stage_testing["scenarios"]:
            ids = [
                report.step_id(scenario["id"], step["n"])
                for step in scenario["steps"]
            ]
            scenarios.append({
                "id": scenario["id"],
                "title": scenario["title"],
                "steps": [
                    _with_claim(step, claims.get(step_id), judged.get(step_id))
                    for step, step_id in zip(scenario["steps"], ids)
                ],
            })
        defects = [dict(defect) for defect in stage_testing["instruction_defects"]]
        left_changed.extend(stage_testing["left_changed"])
        if stage_experiments is not None:
            experiments = [
                _with_claim(
                    experiment, claims.get(experiment["id"]),
                    judged.get(experiment["id"]),
                )
                for experiment in stage_experiments["experiments"]
            ]
            skipped = [dict(entry) for entry in stage_experiments["skipped"]]
            not_attempted = [
                {"id": entry["id"], "reason": entry["reason"]}
                for entry in stage_experiments["findings_not_attempted"]
            ]
            left_changed.extend(stage_experiments["left_changed"])
        left_changed.extend(facts["confirmer_left_changed"])
        if facts["ledger"] is not None:
            review_findings = [
                _with_status(finding, finding_status[finding["id"]])
                for finding in facts["ledger"]
            ]
        verify_items = [
            _with_status(item, verify_status[item["id"]]) for item in facts["verify"]
        ]
    summary = summarize(scenarios, experiments, review_findings, review_verdict)
    overall = overall_verdict(review_verdict, summary)
    return {
        "schema": RESULT_SCHEMA,
        "status": run["status"],
        "blocked_reason": run.get("blocked_reason"),
        "pr": dict(run["pr"]),
        "review_run": run.get("review_run"),
        "battle": run["battle"],
        "battle_skipped": run.get("battle_skipped"),
        "stood_in_for": list(run["stood_in_for"]),
        "environment": run.get("environment"),
        "scenarios": scenarios,
        "instruction_defects": defects,
        "experiments": experiments,
        "experiments_skipped": skipped,
        "findings_not_attempted": not_attempted,
        "review_findings": review_findings,
        "verify_items": verify_items,
        "left_changed": left_changed,
        "summary": summary,
        "review_verdict": review_verdict,
        "verdict_line": verdict_line(
            run["status"], run.get("blocked_reason"), review_verdict, summary,
            overall, experiments_ran=stage_experiments is not None,
            battle_skipped=run.get("battle_skipped"),
        ),
        "overall_verdict": overall,
    }


def save(run_dir):
    """Validate the drafts, settle, publish. Returns (result, problems).

    Nothing is written when there is any problem.
    """
    problems = []
    facts = _load_facts(run_dir, problems)
    if problems:
        return None, problems
    judgements = ({}, {}, {})
    if facts["run"]["status"] == "completed":
        draft = _optional_draft(run_dir, "reconciliation", problems)
        if not problems:
            judgements = _validate_reconciliation(
                draft, facts["expected"], facts["stage_testing"],
                facts["stage_experiments"],
                report.RECONCILER in facts["run"]["stood_in_for"], problems,
            )
    if problems:
        return None, problems
    result = build_result(facts, judgements)
    atomic_write_json(pr_test_artifact_path(run_dir, "runtime_result"), result)
    return result, []


FIRST_ACCOUNT = "The first tester's account, to compare with yours:"
EARLIER_SCENARIOS = (
    "The scenarios before this one, as the first tester walked them. Perform "
    "first whatever this scenario builds on (a setup, or steps it says to "
    "repeat), and leave the rest:"
)


def claims_brief(stage_testing, stage_experiments):
    """What the confirmer needs to repeat each claim, and nothing else.

    The claim is one sentence and comes before the steps: for an experiment,
    the defect its tester stated. The first tester's whole observation
    follows the steps as an account to compare with, never as the thing to
    match. Handed the account as the claim, a confirmer that saw the harm
    answered no because a detail of the page differed.

    A failed step carries its scenario's steps up to and including it, as
    the first tester walked them, and the scenarios before it: instructions
    put the setup in a scenario of its own and say "repeat steps 3 and 4",
    and a confirmer handed only the failing scenario cannot reach the
    failure, so a real one would count as not repeated. A step that tester did not perform (it was
    blocked or skipped) is named as not performed and its text is withheld,
    so a refused command does not come back as an instruction. A reproduced
    experiment carries its repro steps. The stage's hypothesis and method stay
    out: the confirmer must not inherit the stage's reasoning. Every value
    is folded onto one line, so nothing a draft holds can add a section.
    """
    def walked(scenario, last):
        """A scenario's steps up to `last`, as the first tester walked them."""
        return [
            f"{step['n']}. (Not performed by the first tester: "
            f"{step['result']}. Do not perform it.)"
            if step["result"] in ("blocked", "skipped") else
            f"{step['n']}. {_one_line(step['action'])} Expected: "
            f"{_one_line(step['expected'])}"
            for step in scenario["steps"] if step["n"] <= last
        ]

    lines = ["# Claims to confirm", ""]
    for position, scenario in enumerate(stage_testing["scenarios"]):
        for step in scenario["steps"]:
            if step["result"] != "fail":
                continue
            lines += [
                f"## {report.step_id(scenario['id'], step['n'])}: "
                f"{_one_line(scenario['title'])}", "",
                f"Claim: step {step['n']} did not meet its expected result.", "",
            ]
            if position:
                lines += [EARLIER_SCENARIOS, ""]
                for earlier in stage_testing["scenarios"][:position]:
                    lines.append(
                        f"{earlier['id']}: {_one_line(earlier['title'])}"
                    )
                    lines += walked(earlier, float("inf")) + [""]
            lines += ["Perform these steps in order:", ""]
            lines += walked(scenario, step["n"])
            lines += ["", f"{FIRST_ACCOUNT} {_one_line(step['observed'])}", ""]
    for experiment in (stage_experiments or {}).get("experiments", []):
        if experiment["result"] != "reproduced":
            continue
        lines.append(f"## {experiment['id']}: {_one_line(experiment['defect'])}")
        lines.append("")
        lines.append(f"Claim: {_one_line(experiment['defect'])}")
        lines.append("")
        lines.append(f"Driven through: {report.ROUTE_LABELS[experiment['route']]}")
        lines.append("")
        if experiment["changes"]:
            lines.append("Make these changes first, and put them back afterwards:")
            lines.append("")
            lines += [f"- {_one_line(change)}" for change in experiment["changes"]]
            lines.append("")
        lines.append("Perform these steps in order:")
        lines.append("")
        for number, repro_step in enumerate(experiment["repro_steps"], start=1):
            lines.append(f"{number}. {_one_line(repro_step)}")
        lines.append("")
        lines.append(f"{FIRST_ACCOUNT} {_one_line(experiment['observed'])}")
        lines.append("")
    return "\n".join(lines)


def reconcile_brief(facts):
    """What the reconciler must judge, and the facts it judges from.

    Ids and facts only, each on one line. How to judge is in the skill's
    reference file; what was written by a PR author or a subagent is data
    here and can start no section of its own.
    """
    stage_testing, claims = facts["stage_testing"], facts["claims"]
    stage_experiments = facts["stage_experiments"]
    expected = facts["expected"]
    lines = [
        "# What to reconcile", "",
        "Write one entry for every id under a heading below, and none for any "
        "other.", "",
    ]
    if expected["claims"]:
        lines += ["## Confirmed claims", ""]
        for scenario in stage_testing["scenarios"]:
            for step in scenario["steps"]:
                claim_id = report.step_id(scenario["id"], step["n"])
                if claim_id not in expected["claims"]:
                    continue
                lines += [
                    f"### {claim_id} (a failed step of {scenario['id']}: "
                    f"{_one_line(scenario['title'])})", "",
                    f"- Action: {_one_line(step['action'])}",
                    f"- Expected: {_one_line(step['expected'])}",
                    f"- The first tester observed: {_one_line(step['observed'])}",
                    "- The confirmer observed: "
                    f"{_one_line(claims[claim_id]['observed'])}", "",
                ]
        for experiment in (stage_experiments or {}).get("experiments", []):
            if experiment["id"] not in expected["claims"]:
                continue
            lines += [
                f"### {experiment['id']} (a reproduced experiment, rated "
                f"{experiment['severity']}, aimed at: {_one_line(experiment['source'])})", "",
                f"- Defect, as its tester stated it: {_one_line(experiment['defect'])}",
                f"- Target: {_one_line(experiment['target'])}",
                f"- Hypothesis: {_one_line(experiment['hypothesis'])}",
                f"- Method: {_one_line(experiment['method'])}",
                f"- Driven through: {report.ROUTE_LABELS[experiment['route']]}",
                "- Changed for it: " + (
                    " ".join(_one_line(change) for change in experiment["changes"])
                    or "nothing"
                ),
                f"- The first tester observed: {_one_line(experiment['observed'])}",
                "- The confirmer observed: "
                f"{_one_line(claims[experiment['id']]['observed'])}", "",
            ]
    if expected["findings"]:
        lines += ["## Review findings", ""]
        lines += [
            f"- {finding['id']} ({finding['severity']}): "
            f"{_one_line(finding['title'])}"
            for finding in facts["ledger"]
        ] + [""]
    if expected["verify"]:
        lines += ["## The claims the review rests on", ""]
        lines += [
            f"- {item['id']}: {_one_line(item['text'])} "
            f"(came from: {_one_line(item['came_from'] or 'not stated')})"
            for item in facts["verify"]
        ] + [""]
    lines += ["## Evidence you may cite", ""]
    lines.append(
        "- Confirmed claims: " + (", ".join(expected["claims"]) or "none")
    )
    for scenario in stage_testing["scenarios"]:
        for step in scenario["steps"]:
            if step["result"] == "pass":
                lines.append(
                    f"- {report.step_id(scenario['id'], step['n'])} (a passed step): "
                    f"{_one_line(step['action'])} Observed: "
                    f"{_one_line(step['observed'])}"
                )
    for experiment in (stage_experiments or {}).get("experiments", []):
        if experiment["result"] == "held":
            lines.append(
                f"- {experiment['id']} (a held experiment on "
                f"{_one_line(experiment['target'])}): {_one_line(experiment['method'])} "
                f"Observed: {_one_line(experiment['observed'])}"
            )
    lines.append("")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def _report_problems(problems, run_dir):
    for problem in problems:
        print(f"INVALID runtime result: {problem}", file=sys.stderr)
    print(
        f"Nothing was written. The drafts are under "
        f"{Path(run_dir) / SCRATCH_SUBDIR}; have the subagent that wrote "
        "the named file fix it, then run this command again.",
        file=sys.stderr,
    )
    return 1


def run_save(args):
    result, problems = save(args.run_dir)
    if problems:
        return _report_problems(problems, args.run_dir)
    print(f"SAVED {PR_TEST_ARTIFACTS['runtime_result']}")
    print(f"OVERALL_VERDICT: {result['overall_verdict']}")
    # As a comment may open with it: the same replacements as the sections.
    print(f"VERDICT_LINE: {report.comment_verdict_line(result)}")
    # Defects that predate the PR move no verdict, so nothing above mentions
    # them by name. They are named here, where the run is closed, so they
    # are recorded and followed up instead of being lost in a table.
    for claim_id, label, basis in report.follow_ups(result):
        print(f"FOLLOW_UP: {claim_id}: {label} ({report.BASIS_LABELS[basis]})")
    # The report is derived from the result just saved. If rendering fails,
    # the result stands and no report is left behind to disagree with it.
    report_path = pr_test_artifact_path(args.run_dir, "runtime_report")
    sections_path = Path(args.run_dir) / SCRATCH_SUBDIR / COMMENT_SECTIONS
    try:
        whole, sections = report.render(result), report.render_sections(result)
        atomic_write_text(sections_path, sections)
        atomic_write_text(report_path, whole)
    except Exception as error:  # noqa: BLE001 - a degradation, reported below
        # Rendering and writing fail the same way for the reader: whatever
        # Markdown is left would describe an earlier result. Both files go,
        # including one the failed pair had already written.
        print(f"REPORT: not rendered ({type(error).__name__}: {error})")
        for stale in (report_path, sections_path):
            try:
                stale.unlink(missing_ok=True)
            except OSError:
                pass
            # Said only when the file is still there: whatever stopped the
            # write may stop the removal too, and an older file left beside
            # the new result must not be taken for its report.
            if stale.exists():
                print(f"STALE: {stale}")
        return 0
    print(f"SECTIONS: {sections_path}")
    print(f"REPORT: {report_path}")
    # What the comment part still holds that only a person can judge. No
    # line here means the script recognised nothing, not that there is
    # nothing: the part is what subagents wrote.
    to_check = report.to_check(result)
    for kind, value in to_check[:MAX_ATTENTION_LINES]:
        print(f"ATTENTION: {kind}: {value}")
    if len(to_check) > MAX_ATTENTION_LINES:
        print(
            f"ATTENTION: and {len(to_check) - MAX_ATTENTION_LINES} more; read "
            "the whole of the SECTIONS file"
        )
    return 0


def run_reconcile(args):
    problems = []
    facts = _load_facts(args.run_dir, problems)
    if problems:
        return _report_problems(problems, args.run_dir)
    asked = [entry_id for ids in facts["expected"].values() for entry_id in ids]
    if not asked:
        print("RECONCILE: none")
        return 0
    brief = Path(args.run_dir) / SCRATCH_SUBDIR / RECONCILE_BRIEF
    atomic_write_text(brief, reconcile_brief(facts))
    print(f"RECONCILE: {' '.join(asked)}")
    print(f"BRIEF: {brief}")
    return 0


def run_claims(args):
    problems = []
    run, stage_testing, stage_experiments, _ = _load_drafts(args.run_dir, problems)
    if problems:
        return _report_problems(problems, args.run_dir)
    ids = (
        [] if run["status"] == "blocked"
        else claims_to_confirm(stage_testing, stage_experiments)
    )
    if not ids:
        print("CLAIMS: none")
        return 0
    brief = Path(args.run_dir) / SCRATCH_SUBDIR / CLAIMS_BRIEF
    atomic_write_text(brief, claims_brief(stage_testing, stage_experiments))
    print(f"CLAIMS: {' '.join(ids)}")
    print(f"BRIEF: {brief}")
    return 0


def _build_parser():
    parser = argparse.ArgumentParser(
        description="Settle a /pr-test run from the subagents' drafts."
    )
    subparsers = parser.add_subparsers(dest="action", required=True)
    for name, handler, help_text in (
        ("claims", run_claims,
         "List the claims the confirmer must repeat and write its brief."),
        ("reconcile", run_reconcile,
         "List what the reconciler must judge and write its brief."),
        ("save", run_save,
         "Validate the drafts, compute the verdict, publish runtime-result.json."),
    ):
        sub = subparsers.add_parser(name, help=help_text)
        sub.add_argument("--run-dir", required=True)
        sub.set_defaults(handler=handler)
    return parser


def main(argv=None):
    args = _build_parser().parse_args(argv)
    return args.handler(args)


if __name__ == "__main__":
    raise SystemExit(main())
