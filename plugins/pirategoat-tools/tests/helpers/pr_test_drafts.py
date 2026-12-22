"""Draft builders for `/pr-test` tests: what each subagent would write.

`review_run()` builds the three files of an attached review that `save`
reads, and `reconciliation()` the reconciler's draft.

Every builder returns a draft `result.py save` accepts as it stands, so a
test changes only the field it is about. `write_drafts()` puts drafts
where `result.py` reads them, `cli()` runs one of its commands, and
`section()` reads one section of what a command rendered.
"""

import contextlib
import io
import json
from types import SimpleNamespace

from helpers.review_fixtures import (
    artifact_file, canonical_findings_ledger, write_artifact,
)
from pr_test import result
from review.run_paths import SCRATCH_SUBDIR
from review.verdict_rules import summary_for


def write_drafts(run_dir, **drafts):
    """Write each draft, named by its `result.DRAFT_FILES` key."""
    for key, payload in drafts.items():
        (run_dir / SCRATCH_SUBDIR / result.DRAFT_FILES[key]).write_text(
            json.dumps(payload)
        )


def cli(action, run_dir):
    """Run `result.py <action>` in this process: its return code and what
    it printed, as a finished subprocess would hand them back. One test in
    `test_report.py` runs the file itself; a process per test bought nothing
    more and cost fifty milliseconds each."""
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = result.main([action, "--run-dir", str(run_dir)])
    return SimpleNamespace(returncode=code, stdout=out.getvalue(),
                           stderr=err.getvalue())


def section(text, heading):
    """The non-empty lines under one `## ` heading of a rendered report or
    brief, up to the next one."""
    lines = text.splitlines()
    start = lines.index(heading) + 1
    end = next(
        (i for i in range(start, len(lines)) if lines[i].startswith("## ")),
        len(lines),
    )
    return [line for line in lines[start:end] if line]


def run_draft(**overrides):
    run = {
        "status": "completed",
        "blocked_reason": None,
        "pr": {"number": 7, "head_sha": "a" * 40},
        "review_run": None,
        "battle": False,
        "battle_skipped": None,
        "stood_in_for": [],
        "environment": {
            "address": "http://localhost:8082",
            "sources": ["docker-compose.yml"],
            "serves_clone_proof": "the mounted plugin path resolves to this clone",
            "build_proof": "the built asset hash matches the checkout",
        },
    }
    run.update(overrides)
    return run


def step(n, outcome="pass"):
    return {
        "n": n, "action": f"Do thing {n}.", "expected": f"Thing {n} shows.",
        "observed": f"Thing {n} showed.", "result": outcome,
        "evidence": [f"evidence/t1-{n}.png"],
    }


def stage_testing(*outcomes):
    steps = [step(n, outcome) for n, outcome in enumerate(outcomes or ("pass",), 1)]
    return {
        "scenarios": [{"id": "T1", "title": "Refund an order", "steps": steps}],
        "instruction_defects": [],
        "left_changed": [],
    }


DEFECT = "A refund of 0.001 makes the order total negative."


def experiment(experiment_id="E1", outcome="held", severity=None, source="diff",
           route="ui", changes=(), defect="default"):
    """One experiment of Stage Experiments. A reproduced one states its defect in one
    sentence; left to the default, that is `DEFECT`."""
    if defect == "default":
        defect = DEFECT if outcome == "reproduced" else None
    return {
        "id": experiment_id, "target": "Refund amount", "hypothesis": "h",
        "method": "m", "source": source, "route": route,
        "changes": list(changes), "result": outcome,
        "observed": "The total went negative.", "defect": defect,
        "severity": severity,
        "repro_steps": ["Open the order.", "Refund 0.001."] if outcome == "reproduced" else None,
        "evidence": [],
    }


def stage_experiments(*experiments):
    return {"experiments": list(experiments), "skipped": [],
            "findings_not_attempted": [], "left_changed": []}


def claims(**answers):
    return {
        "claims": [
            {"id": claim_id.replace("_", "."), "confirmed": confirmed,
             "observed": {True: "Saw it again.", False: "It passed this time.",
                          None: "No browser was available."}[confirmed],
             "evidence": ["evidence/confirm.png"]}
            for claim_id, confirmed in answers.items()
        ],
        "left_changed": [],
    }


def finding(finding_id, severity="low", title="A finding", channel=None):
    entry = {"id": finding_id, "severity": severity, "title": title}
    if channel:
        entry["channel"] = channel
    return entry


def review_run(tmp_path, verdict, head_sha="a" * 40, findings=(), verify=()):
    """An attached review run: its verdict, the head it read, a ledger the
    review's own reader accepts and, when `verify` names claims, its change
    purpose. `findings` come from `finding()`, with ids f1, f2, ... in order.
    Returns the path."""
    review = tmp_path / "review-run"
    write_artifact(review, "pipeline_result", {"verdict": verdict})
    write_artifact(review, "review_context", {"git": {"head_sha": head_sha}})
    ledger = canonical_findings_ledger(tuple(f["severity"] for f in findings))
    for entry, given in zip(ledger["findings"], findings):
        assert entry["id"] == given["id"], "findings must be f1, f2, ... in order"
        entry["title"] = given["title"]
        if given.get("channel"):
            entry["channel"] = given["channel"]
    ledger.update(summary_for(ledger["findings"]))
    write_artifact(review, "review_findings_json", ledger)
    if verify:
        lines = ["## Verify"]
        lines += [f"{item}. {text} — source: PR description"
                  for item, text in verify]
        lines += ["## Context", "none", "## Author's description (extracted)", "none"]
        artifact_file(review, "change_purpose").write_text("\n".join(lines))
    return str(review)


def skipped_experiment(what="Concurrent refunds.", reason="cannot_run", by=None,
        detail="The store has no second session to race against."):
    return {"experiment": what, "reason": reason, "by": by, "detail": detail}


def judged(claim_id, cause="pr_change", same_as=None, basis="default"):
    """A reconciler's entry for one claim. A cause of `pre_existing` says how
    it is known; left to the default, that is by reading."""
    if basis == "default":
        basis = "read" if cause == "pre_existing" else None
    return {"id": claim_id, "cause": cause, "same_as": same_as, "basis": basis,
            "reason": f"Why {claim_id} has this cause."}


def status(item_id, runtime="not_exercised", by=()):
    return {"id": item_id, "runtime": runtime, "by": list(by),
            "reason": f"Why {item_id} has this status."}


def reconciliation(claims=(), findings=(), verify=()):
    return {"claims": list(claims), "findings": list(findings),
            "verify": list(verify)}


def write_default_reconciliation(run_dir):
    """Judge everything the drafts in `run_dir` need judged, the plain way:
    every confirmed claim is the PR's and is no finding, and the run
    exercised no finding and no claim the review rests on. Writes nothing when
    there is nothing to judge, or when the run draft says no reconciler
    judged: `save` records that reading itself then."""
    problems = []
    facts = result._load_facts(run_dir, problems)
    assert not problems, problems
    expected = facts["expected"]
    if not any(expected.values()) or "reconciler" in facts["run"]["stood_in_for"]:
        return
    draft = reconciliation(
        claims=[judged(claim_id) for claim_id in expected["claims"]],
        findings=[status(finding_id) for finding_id in expected["findings"]],
        verify=[status(item_id) for item_id in expected["verify"]],
    )
    write_drafts(run_dir, reconciliation=draft)
