"""Draft builders for `/pr-test` tests: what each participant would write.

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


def attack(attack_id="B1", outcome="held", severity=None):
    return {
        "id": attack_id, "target": "Refund amount", "hypothesis": "h",
        "method": "m", "source": "diff", "result": outcome,
        "observed": "The total went negative.", "severity": severity,
        "repro_steps": ["Open the order.", "Refund 0.001."] if outcome in (
            "reproduced", "pre_existing") else None,
        "evidence": [],
    }


def stage_b(*attacks):
    return {"attacks": list(attacks), "cut": [], "left_changed": []}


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
