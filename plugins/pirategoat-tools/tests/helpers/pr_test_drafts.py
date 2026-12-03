"""Draft builders for `/pr-test` tests: what each participant would write.

`review_run()` builds the three files of an attached review that `save`
reads, and `reconciliation()` the reconciler's draft.

Every builder returns a draft `result.py save` accepts as it stands, so a
test changes only the field it is about.
"""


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


def stage_t(*outcomes):
    steps = [step(n, outcome) for n, outcome in enumerate(outcomes or ("pass",), 1)]
    return {
        "scenarios": [{"id": "T1", "title": "Refund an order", "steps": steps}],
        "instruction_defects": [],
        "left_changed": [],
    }


DEFECT = "A refund of 0.001 makes the order total negative."


def attack(attack_id="B1", outcome="held", severity=None, source="diff",
           route="ui", changes=(), defect="default"):
    """One attack of stage B. A reproduced one states its defect in one
    sentence; left to the default, that is `DEFECT`."""
    if defect == "default":
        defect = DEFECT if outcome == "reproduced" else None
    return {
        "id": attack_id, "target": "Refund amount", "hypothesis": "h",
        "method": "m", "source": source, "route": route,
        "changes": list(changes), "result": outcome,
        "observed": "The total went negative.", "defect": defect,
        "severity": severity,
        "repro_steps": ["Open the order.", "Refund 0.001."] if outcome == "reproduced" else None,
        "evidence": [],
    }


def stage_b(*attacks):
    return {"attacks": list(attacks), "cut": [], "findings_not_attempted": [],
            "left_changed": []}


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
    import json

    from helpers.review_fixtures import canonical_findings_ledger
    from review.verdict_rules import summary_for

    review = tmp_path / "review-run"
    (review / "pipeline").mkdir(parents=True)
    (review / "pipeline-result.json").write_text(json.dumps({"verdict": verdict}))
    (review / "review-context.json").write_text(
        json.dumps({"git": {"head_sha": head_sha}})
    )
    ledger = canonical_findings_ledger(tuple(f["severity"] for f in findings))
    for entry, given in zip(ledger["findings"], findings):
        assert entry["id"] == given["id"], "findings must be f1, f2, ... in order"
        entry["title"] = given["title"]
        if given.get("channel"):
            entry["channel"] = given["channel"]
    ledger.update(summary_for(ledger["findings"]))
    (review / "review-findings.json").write_text(json.dumps(ledger))
    if verify:
        lines = ["## Verify"]
        lines += [f"{item}. {text} — source: PR description"
                  for item, text in verify]
        lines += ["## Context", "none", "## Author's description (extracted)", "none"]
        (review / "pipeline" / "change-purpose.md").write_text("\n".join(lines))
    return str(review)


def cut(what="Concurrent refunds.", reason="cannot_run", by=None,
        detail="The store has no second session to race against."):
    return {"attack": what, "reason": reason, "by": by, "detail": detail}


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
    exercised no finding and no claim of the PR's. Writes nothing when
    there is nothing to judge."""
    import json

    from pr_test import result

    problems = []
    facts = result._load_facts(run_dir, problems)
    assert not problems, problems
    expected = facts["expected"]
    if not any(expected.values()):
        return
    draft = reconciliation(
        claims=[judged(claim_id) for claim_id in expected["claims"]],
        findings=[status(finding_id) for finding_id in expected["findings"]],
        verify=[status(item_id) for item_id in expected["verify"]],
    )
    (run_dir / "tmp" / result.DRAFT_FILES["reconciliation"]).write_text(
        json.dumps(draft)
    )
