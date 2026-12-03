"""No draft, however malformed, may crash `save`.

A participant that gets a field's type wrong must be told which field and
what is accepted. A traceback tells it nothing, and it has ended long runs:
a list where an id belongs raised on a dictionary lookup, a number where a
list belongs raised while iterating, a left-out field raised where the
result was built. Each was found one at a time. This walks every value of
every draft and replaces it with each of a handful of wrong ones.
"""

import copy
import json

import pytest

from pr_test import result
from helpers.pr_test_drafts import (
    attack, claims, cut, finding, judged, reconciliation, review_run,
    run_draft, stage_b, stage_t, status,
)

WRONG = ([], {}, 1, None, "x", [1, "x"], [[]], [{}], True)
DELETE = object()


def _drafts(tmp_path):
    """One valid set of all five drafts, every list non-empty."""
    review = review_run(
        tmp_path, "COMMENT",
        findings=[finding("f1", "high"), finding("f2", "medium")],
        verify=[("V1", "Refunds round")],
    )
    t = stage_t("pass", "fail")
    t["instruction_defects"] = [
        {"id": "D1", "scenario": "T1", "step": 1, "problem": "Unclear."}
    ]
    t["left_changed"] = ["Order 41 remains."]
    b = stage_b(attack("B1", "reproduced", "high", source="f1"),
                attack("B2", "held", source="diff"))
    b["cut"] = [cut(), cut("Refund twice.", "shown_by", "B2", "Same code and input.")]
    b["findings_not_attempted"] = [{"id": "f2", "reason": "A naming issue."}]
    b["left_changed"] = ["A customer remains."]
    c = claims(T1_2=True, B1=True)
    c["left_changed"] = ["Order 42 remains."]
    return {
        "run": run_draft(battle=True, review_run=review, stood_in_for=["stage_t"]),
        "stage_t": t, "stage_b": b, "confirmation": c,
        "reconciliation": reconciliation(
            claims=[judged("T1.2"), judged("B1", same_as="f1")],
            findings=[status("f1", "supported", ["B1"]), status("f2")],
            verify=[status("V1", "supported", ["T1.1"])],
        ),
    }


def _paths(node, prefix=()):
    """The path of every value in a draft, containers and leaves alike."""
    yield prefix
    if isinstance(node, dict):
        for key, value in node.items():
            yield from _paths(value, prefix + (key,))
    elif isinstance(node, list):
        for index, value in enumerate(node):
            yield from _paths(value, prefix + (index,))


def _cases():
    import pathlib
    import tempfile

    with tempfile.TemporaryDirectory() as scratch:
        drafts = _drafts(pathlib.Path(scratch))
    for key, draft in drafts.items():
        for path in _paths(draft):
            if not path:
                continue
            for wrong in WRONG + (DELETE,):
                yield key, path, wrong


def _label(case):
    key, path, wrong = case
    shown = "<deleted>" if wrong is DELETE else json.dumps(wrong)
    return f"{key}:{'.'.join(map(str, path))}={shown}"


def _save_with(tmp_path, key, path, wrong):
    run_dir = tmp_path / "run"
    (run_dir / "tmp").mkdir(parents=True)
    drafts = _drafts(tmp_path)
    target = drafts[key]
    for part in path[:-1]:
        target = target[part]
    if wrong is DELETE:
        del target[path[-1]]
    else:
        target[path[-1]] = copy.deepcopy(wrong)
    for name, draft in drafts.items():
        (run_dir / "tmp" / result.DRAFT_FILES[name]).write_text(json.dumps(draft))
    return result.save(run_dir)


def test_the_drafts_the_fuzz_starts_from_are_valid(tmp_path):
    run_dir = tmp_path / "run"
    (run_dir / "tmp").mkdir(parents=True)
    for name, draft in _drafts(tmp_path).items():
        (run_dir / "tmp" / result.DRAFT_FILES[name]).write_text(json.dumps(draft))
    saved, problems = result.save(run_dir)
    assert problems == [], problems
    assert saved["overall_verdict"] == "REQUEST_CHANGES"


@pytest.mark.parametrize("case", list(_cases()), ids=_label)
def test_a_wrong_value_anywhere_is_a_named_problem_or_a_valid_draft(tmp_path, case):
    key, path, wrong = case
    saved, problems = _save_with(tmp_path, key, path, wrong)
    if saved is None:
        assert problems and all(isinstance(p, str) and p for p in problems)
    else:
        # Some replacements are still valid (a reason replaced by "x").
        assert problems == []
