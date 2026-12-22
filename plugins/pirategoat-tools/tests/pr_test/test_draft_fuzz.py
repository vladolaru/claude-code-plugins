"""No draft, however malformed, may crash `save`.

A subagent that gets a field's type wrong must be told which field and
what is accepted. A traceback tells it nothing, and it has ended long runs:
a list where an id belongs raised on a dictionary lookup, a number where a
list belongs raised while iterating, a left-out field raised where the
result was built. Each was found one at a time. This walks every value of
every draft and replaces it with each of a handful of wrong ones.
"""

import copy
import json

import pytest

from pr_test import report, result
from helpers.pr_test_drafts import (
    experiment, claims, skipped_experiment, finding, judged, reconciliation, review_run,
    run_draft, stage_experiments, stage_testing, status, write_drafts,
)
from review.run_paths import SCRATCH_SUBDIR

# One value per way a wrong type has gone wrong: a container where a name
# belongs cannot be looked up, a number cannot be walked, null cannot be
# compared, a string walks as its letters, and true passes for a number.
WRONG = ([], {}, 1, None, "x", True)
# Where a list belongs, a list of the wrong things as well: names where
# objects belong, entries that cannot be looked up, objects with no fields.
# In place of anything else these fail exactly as `[]` does.
WRONG_IN_A_LIST = ([1, "x"], [[]], [{}])
DELETE = object()


def _drafts(tmp_path):
    """One valid set of all five drafts, every list non-empty."""
    review = review_run(
        tmp_path, "COMMENT",
        findings=[finding("f1", "high"), finding("f2", "medium")],
        verify=[("V1", "Refunds round")],
    )
    t = stage_testing("pass", "fail")
    t["instruction_defects"] = [
        {"id": "D1", "scenario": "T1", "step": 1, "problem": "Unclear."}
    ]
    t["left_changed"] = ["Order 41 remains."]
    b = stage_experiments(experiment("E1", "reproduced", "high", source="f1"),
                experiment("E2", "held", source="diff"))
    b["skipped"] = [
        skipped_experiment(),
        skipped_experiment("Refund twice.", "shown_by", "E2", "Same code and input."),
    ]
    b["findings_not_attempted"] = [{"id": "f2", "reason": "A naming issue."}]
    b["left_changed"] = ["A customer remains."]
    c = claims(T1_2=True, E1=True)
    c["left_changed"] = ["Order 42 remains."]
    return {
        "run": run_draft(battle=True, review_run=review, stood_in_for=["stage_testing"]),
        "stage_testing": t, "stage_experiments": b, "confirmation": c,
        "reconciliation": reconciliation(
            claims=[judged("T1.2"), judged("E1", same_as="f1")],
            findings=[status("f1", "supported", ["E1"]), status("f2")],
            verify=[status("V1", "supported", ["T1.1"])],
        ),
    }


def _cases(node, prefix=()):
    """(path, wrong value) for every value in a draft, containers and
    leaves alike."""
    if prefix:
        wrongs = WRONG + (DELETE,)
        if isinstance(node, list):
            wrongs += WRONG_IN_A_LIST
        for wrong in wrongs:
            yield prefix, wrong
    children = (
        node.items() if isinstance(node, dict)
        else enumerate(node) if isinstance(node, list) else ()
    )
    for key, value in children:
        yield from _cases(value, prefix + (key,))


def _settle(run_dir):
    """What `save` and the report must do with any drafts at all: name the
    problems, or save a result the report can be rendered from."""
    saved, problems = result.save(run_dir)
    if saved is None:
        assert problems and all(isinstance(p, str) and p for p in problems)
        return
    # Some replacements are still valid (a reason replaced by "x").
    assert problems == []
    report.render(saved)
    report.render_sections(saved, home="/Users/alex")
    report.to_check(saved, home="/Users/alex")


@pytest.fixture(scope="module")
def start(tmp_path_factory):
    """(run directory, the valid drafts), built once for the module: the
    attached review is only read, and every case writes its draft again."""
    root = tmp_path_factory.mktemp("fuzz")
    run_dir = root / "run"
    (run_dir / SCRATCH_SUBDIR).mkdir(parents=True)
    return run_dir, _drafts(root)


def test_the_drafts_the_fuzz_starts_from_are_valid(start):
    """Were they not, every case below would end in a named problem and
    show nothing."""
    run_dir, drafts = start
    write_drafts(run_dir, **drafts)
    saved, problems = result.save(run_dir)
    assert problems == [], problems
    assert saved["overall_verdict"] == "REQUEST_CHANGES"


@pytest.mark.parametrize("key", sorted(result.DRAFT_FILES))
def test_a_wrong_value_anywhere_is_a_named_problem_or_a_valid_draft(start, key):
    """One test for each draft, and every case in it is tried: a failure
    lists each place and value that broke, with what was raised."""
    run_dir, valid = start
    write_drafts(run_dir, **valid)
    broke = []
    for path, wrong in _cases(valid[key]):
        draft = copy.deepcopy(valid[key])
        target = draft
        for part in path[:-1]:
            target = target[part]
        if wrong is DELETE:
            del target[path[-1]]
        else:
            target[path[-1]] = copy.deepcopy(wrong)
        write_drafts(run_dir, **{key: draft})
        try:
            _settle(run_dir)
        except Exception as error:  # noqa: BLE001 - any crash is the finding
            shown = "<deleted>" if wrong is DELETE else json.dumps(wrong)
            broke.append(
                f"{'.'.join(map(str, path))}={shown}: "
                f"{type(error).__name__}: {error}"
            )
    assert not broke, f"{result.DRAFT_FILES[key]}:\n" + "\n".join(broke)
