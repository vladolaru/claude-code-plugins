#!/usr/bin/env python3
"""Validate, settle and publish one runtime-verification result.

The one write path of ``runtime-result.json``. No participant of a
``/pr-test`` run writes the result: each leaves a draft under the run's
``tmp/``, and ``save`` validates the drafts, joins them, counts what
happened and computes the overall verdict.

    tmp/run.json           the orchestrator: status, PR, review run,
                           environment, and whether a battle stage was asked
    tmp/stage-t.json       stage T: scenarios and instruction defects
    tmp/stage-b.json       stage B: attacks (required when run.json says the
                           battle stage ran, refused when it says it did not)
    tmp/confirmation.json  the confirmer: one claim per failed step and per
                           reproduced attack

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
absence. ``run.json`` says whether a battle stage was asked for and, when it
could not run, why; a missing ``stage-b.json`` is then an error, not a run
that reads as if it had never been asked.

``claims`` lists what the confirmer must repeat and writes its brief, so the
orchestrator never assembles one by hand and the stage's reasoning never
reaches the confirmer.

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

from pr_test import report  # noqa: E402
from pr_test.report import one_line as _one_line  # noqa: E402
from review.atomic_io import (  # noqa: E402
    atomic_write_json,
    atomic_write_text,
    collect_json_object,
)
from review.run_paths import (  # noqa: E402
    PR_TEST_ARTIFACTS,
    SCRATCH_SUBDIR,
    artifact_path,
    pr_test_artifact_path,
)
from review.verdict_rules import (  # noqa: E402
    VALID_SEVERITIES,
    publish_verdict,
    verdict_for_counts,
)

RESULT_SCHEMA = 1
RUN_STATUSES = ("completed", "blocked")
STEP_RESULTS = ("pass", "fail", "blocked", "skipped")
ATTACK_RESULTS = ("reproduced", "pre_existing", "held", "not_runnable")
# Ascending strictness: the three verdicts publish_verdict() can return.
PUBLISHED_VERDICTS = ("APPROVE", "COMMENT", "REQUEST_CHANGES")
# With no review attached a runtime run can comment or request changes,
# never approve: nobody read the code.
NO_REVIEW_FLOOR = "COMMENT"
# Draft filenames under the run's tmp/. The skill's reference files spell
# the same names; tests/pr_test/test_skill_contract.py holds them together.
DRAFT_FILES = {
    "run": "run.json",
    "stage_t": "stage-t.json",
    "stage_b": "stage-b.json",
    "confirmation": "confirmation.json",
}
CLAIMS_BRIEF = "claims.md"
# The part of the report a PR comment may carry, written beside the drafts
# for the orchestrator to copy whole into the merged comment.
COMMENT_SECTIONS = "runtime-sections.md"

_RUN_FIELDS = (
    "status", "blocked_reason", "pr", "review_run", "battle", "battle_skipped",
    "stood_in_for", "environment",
)
_PR_FIELDS = ("number", "head_sha")
_ENVIRONMENT_FIELDS = ("address", "sources", "serves_clone_proof", "build_proof")
_STAGE_T_FIELDS = ("scenarios", "instruction_defects", "left_changed")
_SCENARIO_FIELDS = ("id", "title", "steps")
_STEP_FIELDS = ("n", "action", "expected", "observed", "result", "evidence")
_DEFECT_FIELDS = ("id", "scenario", "step", "problem")
_STAGE_B_FIELDS = ("attacks", "cut", "left_changed")
_ATTACK_FIELDS = (
    "id", "target", "hypothesis", "method", "source", "result", "observed",
    "severity", "repro_steps", "evidence",
)
_CONFIRMATION_FIELDS = ("claims", "left_changed")
_CLAIM_FIELDS = ("id", "confirmed", "observed", "evidence")

_ID_RES = {
    "scenario": (re.compile(r"T[1-9][0-9]*"), "T1"),
    "defect": (re.compile(r"D[1-9][0-9]*"), "D1"),
    "attack": (re.compile(r"B[1-9][0-9]*"), "B1"),
}
_ATTACK_SOURCE_RE = re.compile(r"(?:f|V|T)[1-9][0-9]*|diff")
_HEAD_SHA_RE = re.compile(r"[0-9a-f]{40,64}")


# ---------------------------------------------------------------------------
# Arithmetic
# ---------------------------------------------------------------------------

def summarize(scenarios, attacks):
    """Count what happened. Only confirmed claims reach the verdict counts.

    A claim nobody could repeat (`confirmed` is null) is counted apart from
    one that was repeated and did not recur (`confirmed` is false).
    """
    steps = {result: 0 for result in STEP_RESULTS}
    confirmed_failed_steps = unrepeated_failed_steps = 0
    for scenario in scenarios:
        for step in scenario["steps"]:
            steps[step["result"]] += 1
            if step["result"] == "fail":
                confirmed_failed_steps += step.get("confirmed") is True
                unrepeated_failed_steps += step.get("confirmed") is None
    attack_counts = {result: 0 for result in ATTACK_RESULTS}
    by_severity = {severity: 0 for severity in VALID_SEVERITIES}
    unrepeated_defects = 0
    for attack in attacks or []:
        attack_counts[attack["result"]] += 1
        if attack["result"] == "reproduced":
            if attack.get("confirmed") is True:
                by_severity[attack["severity"]] += 1
            unrepeated_defects += attack.get("confirmed") is None
    return {
        "steps": steps,
        "attacks": attack_counts,
        "confirmed_failed_steps": confirmed_failed_steps,
        "confirmed_defects_by_severity": by_severity,
        "unrepeated_failed_steps": unrepeated_failed_steps,
        "unrepeated_defects": unrepeated_defects,
    }


def overall_verdict(review_verdict, summary):
    """The strictest of the floor, the failed-step rule and the defect ladder.

    Nothing lowers the review's verdict, and a clean run never approves on
    its own. Defects raise the floor by severity through the review's own
    ladder, so a reproduced low changes nothing, as it would in the review.
    A claim nobody could repeat is an open question: it asks for no change,
    and the run does not approve over it.
    """
    candidates = [review_verdict or NO_REVIEW_FLOOR]
    if summary["confirmed_failed_steps"]:
        candidates.append("REQUEST_CHANGES")
    if summary["unrepeated_failed_steps"] or summary["unrepeated_defects"]:
        candidates.append(NO_REVIEW_FLOOR)
    candidates.append(
        publish_verdict(verdict_for_counts(summary["confirmed_defects_by_severity"]))
    )
    return max(candidates, key=PUBLISHED_VERDICTS.index)


def _plural(count, noun):
    return f"{count} {noun}" if count == 1 else f"{count} {noun}s"


def _steps_clause(summary):
    steps = summary["steps"]
    total = sum(steps.values())
    if not total:
        return "no steps were run"
    parts = [f"{steps['pass']} of {_plural(total, 'step')} passed"]
    confirmed = summary["confirmed_failed_steps"]
    if confirmed:
        parts.append(f"{confirmed} failed")
    unrepeated = summary["unrepeated_failed_steps"]
    if unrepeated:
        parts.append(f"{unrepeated} failed and could not be independently repeated")
    if steps["fail"] - confirmed - unrepeated:
        parts.append(
            f"{steps['fail'] - confirmed - unrepeated} failed once and did not recur"
        )
    not_judged = steps["blocked"] + steps["skipped"]
    if not_judged:
        parts.append(f"{not_judged} not judged")
    return ", ".join(parts)


def _attacks_clause(summary, battle, battle_skipped):
    if not battle:
        return ""
    if battle_skipped:
        return f"battle stage not run ({_one_line(battle_skipped)})"
    attacks = summary["attacks"]
    total = sum(attacks.values())
    if not total:
        return "no attacks were run"
    by_severity = summary["confirmed_defects_by_severity"]
    defects = sum(by_severity.values())
    if defects:
        detail = ", ".join(
            f"{count} {severity}" for severity, count in by_severity.items() if count
        )
        clause = f"{defects} of {_plural(total, 'attack')} reproduced a defect ({detail})"
    else:
        clause = f"none of {_plural(total, 'attack')} reproduced a defect"
    unrepeated = summary["unrepeated_defects"]
    if unrepeated:
        clause += f", {unrepeated} could not be independently repeated"
    if attacks["reproduced"] - defects - unrepeated:
        clause += f", {attacks['reproduced'] - defects - unrepeated} did not recur"
    return clause


def verdict_line(status, blocked_reason, review_verdict, summary, overall, *,
                 battle=False, battle_skipped=None):
    """The one line both reports open with.

    It says what ran as well as what went wrong. "Nothing failed" over a
    run that judged nothing would read as a clean bill of health at the top
    of a PR comment, and so would a run whose battle stage was asked for and
    never ran.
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
                _attacks_clause(summary, battle, battle_skipped),
            )
            if clause
        )
    return f"{review} Runtime: {runtime}. Overall: {overall}."


# ---------------------------------------------------------------------------
# Draft validation. Every problem names the file, the field and what is
# accepted, so the participant that wrote the draft can fix it in one try.
# ---------------------------------------------------------------------------

def _text(value, where, problems):
    if not isinstance(value, str) or not value.strip():
        problems.append(f"{where} must be a non-empty string")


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
    """True when `value` is an object; keys outside `allowed` are problems."""
    if not isinstance(value, dict):
        problems.append(f"{where} must be an object")
        return False
    for key in sorted(set(value) - set(allowed)):
        problems.append(
            f"{where}.{key} is not a draft field (allowed: {', '.join(allowed)})"
        )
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
        if not isinstance(head, str) or not _HEAD_SHA_RE.fullmatch(head):
            problems.append(
                f"{where}.pr.head_sha must be the full commit id of the tested "
                "head (git rev-parse HEAD)"
            )
    if run.get("review_run") is not None:
        _text(run.get("review_run"), f"{where}.review_run", problems)
    if not isinstance(run.get("battle"), bool):
        problems.append(
            f"{where}.battle must be true or false: whether a battle stage "
            "was asked for"
        )
    elif run.get("battle_skipped") is not None:
        if run["battle"]:
            _text(run.get("battle_skipped"), f"{where}.battle_skipped", problems)
        else:
            problems.append(
                f"{where}.battle_skipped is only for a run asked for a battle "
                "stage that could not run; use null"
            )
    stood_in = run.get("stood_in_for")
    if (
        not isinstance(stood_in, list)
        or len(set(map(str, stood_in))) != len(stood_in)
        or any(stage not in report.STAGE_LABELS for stage in stood_in)
    ):
        problems.append(
            f"{where}.stood_in_for must list each stage you performed yourself, "
            f"once (allowed: {', '.join(report.STAGE_LABELS)}; [] for none). "
            "Nobody stands in for the confirmer: record its claims as null"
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


def _validate_stage_t(stage, problems):
    where = DRAFT_FILES["stage_t"]
    if not _fields(stage, _STAGE_T_FIELDS, where, problems):
        return
    scenario_ids = set()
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


def _validate_stage_b(stage, problems):
    where = DRAFT_FILES["stage_b"]
    if not _fields(stage, _STAGE_B_FIELDS, where, problems):
        return
    attack_ids = set()
    for index, attack in _entries(stage.get("attacks"), f"{where}.attacks", problems):
        here = f"{where}.attacks[{index}]"
        if not _fields(attack, _ATTACK_FIELDS, here, problems):
            continue
        _check_id(attack.get("id"), "attack", here, attack_ids, problems)
        for key in ("target", "hypothesis", "method", "observed"):
            _text(attack.get(key), f"{here}.{key}", problems)
        source = attack.get("source")
        if not isinstance(source, str) or not _ATTACK_SOURCE_RE.fullmatch(source):
            problems.append(
                f"{here}.source is {source!r}; use a review finding id (f3), a "
                "Verify item (V2), a scenario (T1) or diff"
            )
        _one_of(attack.get("result"), ATTACK_RESULTS, f"{here}.result", problems)
        _text_list(attack.get("evidence"), f"{here}.evidence", problems)
        result = attack.get("result")
        if result == "reproduced":
            _one_of(
                attack.get("severity"), VALID_SEVERITIES, f"{here}.severity", problems
            )
        elif attack.get("severity") is not None:
            problems.append(
                f"{here}.severity is only for a reproduced attack; use null"
            )
        if result in ("reproduced", "pre_existing"):
            _text_list(
                attack.get("repro_steps"), f"{here}.repro_steps", problems,
                non_empty=True,
            )
        elif attack.get("repro_steps") is not None:
            _text_list(attack.get("repro_steps"), f"{here}.repro_steps", problems)
    _text_list(stage.get("cut"), f"{where}.cut", problems)
    _text_list(stage.get("left_changed"), f"{where}.left_changed", problems)


def claims_to_confirm(stage_t, stage_b):
    """Ids of every claim that can raise the verdict, in draft order.

    `T1.3` is step 3 of scenario T1; `B2` is an attack. Both drafts must
    already have passed validation.
    """
    ids = []
    for scenario in stage_t["scenarios"]:
        for step in scenario["steps"]:
            if step["result"] == "fail":
                ids.append(f"{scenario['id']}.{step['n']}")
    for attack in (stage_b or {}).get("attacks", []):
        if attack["result"] == "reproduced":
            ids.append(attack["id"])
    return ids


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
                "reproduced attack in the stage drafts (expected: "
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
    for missing in (claim_id for claim_id in expected if claim_id not in answered):
        problems.append(
            f"{where}.claims has no entry for {missing}; every failed step and "
            "every reproduced attack needs one"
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
    if verdict not in PUBLISHED_VERDICTS:
        problems.append(
            f"review_run verdict is {verdict!r} (allowed: "
            f"{', '.join(PUBLISHED_VERDICTS)}); attach only a review that "
            f"published one, or set {DRAFT_FILES['run']}.review_run to null"
        )
        return None
    return verdict


# ---------------------------------------------------------------------------
# Loading, settling, publishing
# ---------------------------------------------------------------------------

def _load_drafts(run_dir, problems):
    """(run, stage_t, stage_b), each validated; stages are None when unread."""
    drafts = Path(run_dir) / SCRATCH_SUBDIR
    run = collect_json_object(
        drafts / DRAFT_FILES["run"], DRAFT_FILES["run"], problems
    )
    if run is None:
        return None, None, None
    _validate_run(run, problems)
    if problems or run["status"] == "blocked":
        return run, None, None
    stage_t = collect_json_object(
        drafts / DRAFT_FILES["stage_t"], DRAFT_FILES["stage_t"], problems
    )
    if stage_t is not None:
        _validate_stage_t(stage_t, problems)
    stage_b = None
    stage_b_path = drafts / DRAFT_FILES["stage_b"]
    ran = run["battle"] and run.get("battle_skipped") is None
    if ran and not stage_b_path.exists():
        problems.append(
            f"{DRAFT_FILES['stage_b']} is missing, and {DRAFT_FILES['run']} says "
            "a battle stage was asked for and ran. Run stage B, or set "
            f"{DRAFT_FILES['run']}.battle_skipped to the reason it could not run"
        )
    elif not ran and stage_b_path.exists():
        problems.append(
            f"{DRAFT_FILES['stage_b']} exists, and {DRAFT_FILES['run']} says the "
            "battle stage did not run (battle is false, or battle_skipped gives "
            f"a reason). Correct {DRAFT_FILES['run']}, or remove the draft"
        )
    elif ran:
        stage_b = collect_json_object(stage_b_path, DRAFT_FILES["stage_b"], problems)
        if stage_b is not None:
            _validate_stage_b(stage_b, problems)
    return run, stage_t, stage_b


def _with_claim(entry, claim):
    settled = dict(entry)
    if claim is not None:
        settled["confirmed"] = claim["confirmed"]
        settled["confirmer_observed"] = claim["observed"]
        settled["confirmer_evidence"] = list(claim["evidence"])
    return settled


def build_result(run, stage_t, stage_b, claims, confirmer_left_changed, review_verdict):
    """Join validated drafts into the canonical result and settle the verdict."""
    scenarios, defects, attacks, cut, left_changed = [], [], None, [], []
    if run["status"] == "completed":
        for scenario in stage_t["scenarios"]:
            scenarios.append({
                "id": scenario["id"],
                "title": scenario["title"],
                "steps": [
                    _with_claim(step, claims.get(f"{scenario['id']}.{step['n']}"))
                    for step in scenario["steps"]
                ],
            })
        defects = [dict(defect) for defect in stage_t["instruction_defects"]]
        left_changed.extend(stage_t["left_changed"])
        if stage_b is not None:
            attacks = [
                _with_claim(attack, claims.get(attack["id"]))
                for attack in stage_b["attacks"]
            ]
            cut = list(stage_b["cut"])
            left_changed.extend(stage_b["left_changed"])
        left_changed.extend(confirmer_left_changed)
    summary = summarize(scenarios, attacks)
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
        "attacks": attacks,
        "attacks_cut": cut,
        "left_changed": left_changed,
        "summary": summary,
        "review_verdict": review_verdict,
        "verdict_line": verdict_line(
            run["status"], run.get("blocked_reason"), review_verdict, summary,
            overall, battle=run["battle"], battle_skipped=run.get("battle_skipped"),
        ),
        "overall_verdict": overall,
    }


def save(run_dir):
    """Validate the drafts, settle, publish. Returns (result, problems).

    Nothing is written when there is any problem.
    """
    problems = []
    run, stage_t, stage_b = _load_drafts(run_dir, problems)
    if problems:
        return None, problems
    claims, confirmer_left_changed = {}, []
    if run["status"] == "completed":
        path = Path(run_dir) / SCRATCH_SUBDIR / DRAFT_FILES["confirmation"]
        confirmation = (
            collect_json_object(path, DRAFT_FILES["confirmation"], problems)
            if path.exists()
            else None
        )
        if not problems:
            claims, confirmer_left_changed = _validate_confirmation(
                confirmation, claims_to_confirm(stage_t, stage_b), problems
            )
    review_verdict = _review_verdict(
        run.get("review_run"), run["pr"]["head_sha"], problems
    )
    if problems:
        return None, problems
    result = build_result(
        run, stage_t, stage_b, claims, confirmer_left_changed, review_verdict
    )
    atomic_write_json(pr_test_artifact_path(run_dir, "runtime_result"), result)
    return result, []


def claims_brief(stage_t, stage_b):
    """What the confirmer needs to repeat each claim, and nothing else.

    A failed step carries its scenario's steps up to and including it, as
    the first tester walked them: a step that tester did not perform (it was
    blocked or skipped) is named as not performed and its text is withheld,
    so a refused command does not come back as an instruction. A reproduced
    attack carries its repro steps. The stage's hypothesis and method stay
    out: the confirmer must not inherit the stage's reasoning. Every value
    is folded onto one line, so nothing a draft holds can add a section.
    """
    lines = ["# Claims to confirm", ""]
    for scenario in stage_t["scenarios"]:
        for step in scenario["steps"]:
            if step["result"] != "fail":
                continue
            lines.append(
                f"## {scenario['id']}.{step['n']}: {_one_line(scenario['title'])}"
            )
            lines.append("")
            lines.append("Perform these steps in order:")
            lines.append("")
            for earlier in scenario["steps"]:
                if earlier["n"] > step["n"]:
                    continue
                if earlier["result"] in ("blocked", "skipped"):
                    lines.append(
                        f"{earlier['n']}. (Not performed by the first tester: "
                        f"{earlier['result']}. Do not perform it.)"
                    )
                    continue
                lines.append(
                    f"{earlier['n']}. {_one_line(earlier['action'])} Expected: "
                    f"{_one_line(earlier['expected'])}"
                )
            lines.append("")
            lines.append(
                f"Claim: step {step['n']} did not meet its expected result. "
                f"Claimed observation: {_one_line(step['observed'])}"
            )
            lines.append("")
    for attack in (stage_b or {}).get("attacks", []):
        if attack["result"] != "reproduced":
            continue
        lines.append(f"## {attack['id']}: {_one_line(attack['target'])}")
        lines.append("")
        lines.append("Perform these steps in order:")
        lines.append("")
        for number, repro_step in enumerate(attack["repro_steps"], start=1):
            lines.append(f"{number}. {_one_line(repro_step)}")
        lines.append("")
        lines.append(f"Claimed observation: {_one_line(attack['observed'])}")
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
        f"{Path(run_dir) / SCRATCH_SUBDIR}; have the participant that wrote "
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
    print(f"VERDICT_LINE: {result['verdict_line']}")
    # The report is derived from the result just saved. If rendering fails,
    # the result stands and no report is left behind to disagree with it.
    report_path = pr_test_artifact_path(args.run_dir, "runtime_report")
    sections_path = Path(args.run_dir) / SCRATCH_SUBDIR / COMMENT_SECTIONS
    try:
        whole, sections = report.render(result), report.render_sections(result)
    except Exception as error:  # noqa: BLE001 - a degradation, reported below
        for stale in (report_path, sections_path):
            stale.unlink(missing_ok=True)
        print(f"REPORT: not rendered ({type(error).__name__}: {error})")
        return 0
    atomic_write_text(sections_path, sections)
    atomic_write_text(report_path, whole)
    print(f"SECTIONS: {sections_path}")
    print(f"REPORT: {report_path}")
    return 0


def run_claims(args):
    problems = []
    run, stage_t, stage_b = _load_drafts(args.run_dir, problems)
    if problems:
        return _report_problems(problems, args.run_dir)
    ids = [] if run["status"] == "blocked" else claims_to_confirm(stage_t, stage_b)
    if not ids:
        print("CLAIMS: none")
        return 0
    brief = Path(args.run_dir) / SCRATCH_SUBDIR / CLAIMS_BRIEF
    atomic_write_text(brief, claims_brief(stage_t, stage_b))
    print(f"CLAIMS: {' '.join(ids)}")
    print(f"BRIEF: {brief}")
    return 0


def _build_parser():
    parser = argparse.ArgumentParser(
        description="Settle a /pr-test run from the participants' drafts."
    )
    subparsers = parser.add_subparsers(dest="action", required=True)
    for name, handler, help_text in (
        ("claims", run_claims,
         "List the claims the confirmer must repeat and write its brief."),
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
