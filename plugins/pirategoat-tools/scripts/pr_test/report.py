#!/usr/bin/env python3
"""Render a saved runtime-verification result as Markdown for a person.

``runtime-report.md`` is a projection of ``runtime-result.json`` and nothing
else: every line comes from the result, and ``result.py save`` writes the
report in the same call that writes the result. Nobody authors it. An
orchestrator that wrote it by hand could drop a step, misquote the verdict
line or let a PR author's text break a table, and no check would notice.

Two renderings, one source:

    render(result)           the whole report
    render_sections(result)  the part a PR comment may carry: everything
                             between the environment and the evidence

The split exists because the report is local and a comment is public. The
environment's address and the evidence files' paths belong to this machine,
so they sit in the first and last sections and the shared part names
neither.

Text from drafts is data. Steps quote the PR's author and observations are a
participant's words, so every value is folded onto one line, and a table
cell also has its pipes escaped: a draft cannot add a row, a section or a
heading. ``one_line()`` is the one folding rule; ``result.py`` uses it for
the verdict line and the claims brief as well.
"""

EVIDENCE_HEADING = "## Evidence"
STAGE_LABELS = {"stage_t": "Stage T", "stage_b": "Stage B"}
_HOW_SETTLED = {True: "confirmed", False: "did not recur", None: "not repeated"}


def one_line(text):
    """Text from a draft, on one line.

    Folded onto a line, it cannot start a heading or a new section, and a
    reason cannot break a sentence in two.
    """
    return " ".join(str(text).split())


def _cell(text):
    return one_line(text).replace("|", "\\|")


def _table(header, rows):
    lines = [f"| {' | '.join(header)} |", f"|{'---|' * len(header)}"]
    lines += [f"| {' | '.join(_cell(value) for value in row)} |" for row in rows]
    return lines


def _settled(entry, claimed):
    """`fail` or `reproduced`, with how the confirmation pass settled it."""
    if entry["result"] != claimed:
        return entry["result"]
    return f"{claimed} ({_HOW_SETTLED[entry.get('confirmed')]})"


def _numbered(items):
    return [f"{number}. {one_line(item)}" for number, item in enumerate(items, 1)]


def _steps(result):
    """(scenario id, step) for every step, in order."""
    return [
        (scenario["id"], step)
        for scenario in result["scenarios"]
        for step in scenario["steps"]
    ]


def _testing_instructions(result):
    lines = ["## Testing instructions", ""]
    if not result["scenarios"]:
        return lines + ["No steps were run.", ""]
    for scenario in result["scenarios"]:
        lines += [f"### {scenario['id']}: {one_line(scenario['title'])}", ""]
        lines += _table(
            ("Step", "Action", "Expected", "Observed", "Result"),
            [
                (step["n"], step["action"], step["expected"], step["observed"],
                 _settled(step, "fail"))
                for step in scenario["steps"]
            ],
        )
        lines.append("")
        confirmed = [
            f"- Step {step['n']}, repeated by the confirmer: "
            f"{one_line(step['confirmer_observed'])}"
            for step in scenario["steps"]
            if step["result"] == "fail" and step.get("confirmed") is True
        ]
        if confirmed:
            lines += confirmed + [""]
    return lines


def _instruction_defects(result):
    lines = ["## Instruction defects", ""]
    for defect in result["instruction_defects"]:
        where = defect["scenario"] or "the instructions as a whole"
        if defect["step"] is not None:
            where += f", step {defect['step']}"
        lines.append(f"- {defect['id']} ({where}): {one_line(defect['problem'])}")
    if not result["instruction_defects"]:
        lines.append("None.")
    return lines + [""]


def _defect(attack, note=None):
    title = f"#### {attack['id']}: {one_line(attack['target'])}"
    if attack.get("severity"):
        title += f" ({attack['severity']})"
    lines = [title, "", f"Observed: {one_line(attack['observed'])}", ""]
    if note:
        lines += [note, ""]
    return lines + _numbered(attack["repro_steps"]) + [""]


def _battle(result):
    if not result["battle"]:
        return []
    lines = ["## Battle testing", ""]
    if result["battle_skipped"]:
        return lines + [
            "The battle stage was asked for and did not run: "
            f"{one_line(result['battle_skipped'])}",
            "",
        ]
    attacks = result["attacks"] or []
    if not attacks:
        lines += ["No attacks were run.", ""]
    else:
        lines += _table(
            ("Id", "Target", "Source", "Result", "Severity"),
            [
                (attack["id"], attack["target"], attack["source"],
                 _settled(attack, "reproduced"), attack["severity"] or "")
                for attack in attacks
            ],
        )
        lines.append("")
    confirmed = [
        attack for attack in attacks
        if attack["result"] == "reproduced" and attack.get("confirmed") is True
    ]
    if confirmed:
        lines += ["### Confirmed defects", ""]
        for attack in confirmed:
            lines += _defect(
                attack,
                f"The confirmer observed: {one_line(attack['confirmer_observed'])}",
            )
    pre_existing = [attack for attack in attacks if attack["result"] == "pre_existing"]
    if pre_existing:
        lines += ["### Defects this PR did not cause", ""]
        for attack in pre_existing:
            lines += _defect(attack)
    if result["attacks_cut"]:
        lines += ["### Attacks planned and cut", ""]
        lines += [f"- {one_line(cut)}" for cut in result["attacks_cut"]] + [""]
    return lines


def _claims(result):
    """Every claim that was not confirmed, as (id, entry)."""
    claims = [
        (f"{scenario_id}.{step['n']}", step)
        for scenario_id, step in _steps(result)
        if step["result"] == "fail"
    ]
    claims += [
        (attack["id"], attack)
        for attack in result["attacks"] or []
        if attack["result"] == "reproduced"
    ]
    return [(claim_id, entry) for claim_id, entry in claims
            if entry.get("confirmed") is not True]


def _unconfirmed(result):
    did_not_recur = ["## Claims that did not recur", ""]
    unrepeated = ["## Claims nobody could repeat", ""]
    for claim_id, entry in _claims(result):
        first = one_line(entry["observed"])
        second = one_line(entry.get("confirmer_observed", ""))
        if entry.get("confirmed") is False:
            did_not_recur.append(
                f"- {claim_id}: the first tester observed: {first} "
                f"The confirmer repeated it and observed: {second}"
            )
        else:
            unrepeated.append(
                f"- {claim_id}: the first tester observed: {first} "
                f"Nobody independent repeated it: {second}"
            )
    for section in (did_not_recur, unrepeated):
        if len(section) == 2:
            section.append("None.")
        section.append("")
    return did_not_recur + unrepeated


def _left_changed(result):
    lines = ["## Left changed", ""]
    lines += [f"- {one_line(item)}" for item in result["left_changed"]] or ["Nothing."]
    return lines + [""]


def _not_run(result):
    lines = ["## Not run", ""]
    items = []
    if result["status"] == "blocked":
        items.append(f"- Nothing ran: {one_line(result['blocked_reason'])}")
    for scenario_id, step in _steps(result):
        if step["result"] in ("blocked", "skipped"):
            items.append(
                f"- {scenario_id} step {step['n']} ({step['result']}): "
                f"{one_line(step['observed'])}"
            )
    for attack in result["attacks"] or []:
        if attack["result"] == "not_runnable":
            items.append(
                f"- {attack['id']} (not runnable): {one_line(attack['observed'])}"
            )
    if result["battle_skipped"]:
        items.append(f"- Battle stage: {one_line(result['battle_skipped'])}")
    for stage in result["stood_in_for"]:
        items.append(
            f"- {STAGE_LABELS[stage]} was performed by the orchestrator, "
            "because its subagent could not."
        )
    return lines + (items or ["Everything asked for was run."]) + [""]


def _environment(result):
    lines = ["## Environment", ""]
    environment = result["environment"]
    if environment is None:
        return lines + ["Not identified.", ""]
    return lines + [
        f"- Address: {one_line(environment['address'])}",
        "- Identified from: "
        + "; ".join(one_line(source) for source in environment["sources"]),
        f"- Serves this clone: {one_line(environment['serves_clone_proof'])}",
        f"- Build: {one_line(environment['build_proof'])}",
        "",
    ]


def _evidence(result):
    lines = [EVIDENCE_HEADING, ""]
    items = []

    def add(label, files):
        if files:
            items.append(f"- {label}: {', '.join(one_line(name) for name in files)}")

    for scenario_id, step in _steps(result):
        add(f"{scenario_id} step {step['n']}", step["evidence"])
        add(f"{scenario_id}.{step['n']} (confirmer)", step.get("confirmer_evidence"))
    for attack in result["attacks"] or []:
        add(attack["id"], attack["evidence"])
        add(f"{attack['id']} (confirmer)", attack.get("confirmer_evidence"))
    return lines + (items or ["None."]) + [""]


def render_sections(result):
    """The part of the report a PR comment may carry, as Markdown.

    Everything a reader needs to judge the run, and nothing that belongs to
    this machine: no address, no file path.
    """
    if result["status"] == "blocked":
        return "\n".join(_not_run(result))
    return "\n".join(
        _testing_instructions(result) + _instruction_defects(result)
        + _battle(result) + _unconfirmed(result) + _left_changed(result)
        + _not_run(result)
    )


def render(result):
    """The whole report, as Markdown."""
    review = result["review_run"]
    head = [
        f"# Runtime verification of PR #{result['pr']['number']}",
        "",
        result["verdict_line"],
        "",
        f"Tested commit `{result['pr']['head_sha']}`. "
        + (f"Review run: `{one_line(review)}`." if review else "No review attached."),
        "",
    ]
    return "\n".join(
        head + _environment(result) + [render_sections(result)] + _evidence(result)
    )
