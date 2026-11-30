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

import re
from pathlib import Path

EVIDENCE_HEADING = "## Evidence"
ATTACKS_HEADING = "## Attacks"
# Whose brief the orchestrator may perform itself. The confirmer is absent on
# purpose: nobody who saw the run confirms its claims. The reconciler is
# apart for the same reason: the orchestrator does not judge in its place,
# it records that nobody judged.
STAGE_LABELS = {"stage_t": "Stage T", "stage_b": "Stage B"}
RECONCILER = "reconciler"
STOOD_IN = (*STAGE_LABELS, RECONCILER)
_HOW_SETTLED = {True: "confirmed", False: "did not recur", None: "not repeated"}
PR_CAUSED = "pr_change"
CAUSE_LABELS = {
    PR_CAUSED: "this PR's change",
    "pre_existing": "a defect this PR did not cause",
    "instructions": "the testing instructions",
    "environment": "the environment",
}
STATUS_LABELS = {
    "supported": "supported", "contradicted": "contradicted",
    "not_exercised": "not exercised", "not_observable": "not observable by running",
}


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
    how = _HOW_SETTLED[entry.get("confirmed")]
    if entry.get("confirmed") is True and not _pr_caused(entry):
        how += f"; cause: {CAUSE_LABELS[entry['cause']]}"
    return f"{claimed} ({how})"


def _pr_caused(entry):
    """True for a claim the PR's change caused, and for one nobody judged."""
    return entry.get("cause") in (None, PR_CAUSED)


def _judgement(entry):
    """The cause of a confirmed claim and the finding it is, as a sentence or two."""
    if entry.get("cause") is None:
        return ""
    text = f" Cause: {CAUSE_LABELS[entry['cause']]}. {one_line(entry['cause_reason'])}"
    if entry.get("same_as"):
        text += f" The same issue as review finding {entry['same_as']}."
    return text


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
            f"{one_line(step['confirmer_observed'])}{_judgement(step)}"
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
    lines += [
        f"- {claim_id} (a confirmed failed step): {one_line(step['cause_reason'])}"
        for claim_id, step in _confirmed(result)
        if step.get("cause") == "instructions"
    ]
    if len(lines) == 2:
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


def _attacks(result):
    """Stage B: the findings pass, and the battle test when one was asked.

    Shown whenever stage B ran, and also when a battle test was asked for
    and could not run, so that its absence is stated.
    """
    if result["attacks"] is None and not result["battle_skipped"]:
        return []
    lines = [ATTACKS_HEADING, ""]
    if result["battle_skipped"]:
        lines += [
            "The battle test was asked for and did not run: "
            f"{one_line(result['battle_skipped'])}",
            "",
        ]
    if result["attacks"] is None:
        return lines
    attacks = result["attacks"]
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
        and _pr_caused(attack)
    ]
    if confirmed:
        lines += ["### Confirmed defects", ""]
        for attack in confirmed:
            lines += _defect(
                attack,
                f"The confirmer observed: {one_line(attack['confirmer_observed'])}"
                f"{_judgement(attack)}",
            )
    pre_existing = [attack for attack in attacks if attack["result"] == "pre_existing"]
    if pre_existing:
        lines += ["### Defects this PR did not cause", ""]
        for attack in pre_existing:
            lines += _defect(attack)
    if result["findings_not_attempted"]:
        lines += ["### Findings not attempted", ""]
        lines += [
            f"- {entry['id']}: {one_line(entry['reason'])}"
            for entry in result["findings_not_attempted"]
        ] + [""]
    if result["attacks_cut"]:
        lines += ["### Attacks planned and cut", ""]
        lines += [f"- {one_line(cut)}" for cut in result["attacks_cut"]] + [""]
    return lines


def _all_claims(result):
    """Every failed step and reproduced attack, as (id, entry)."""
    claims = [
        (f"{scenario_id}.{step['n']}", step)
        for scenario_id, step in _steps(result)
        if step["result"] == "fail"
    ]
    return claims + [
        (attack["id"], attack)
        for attack in result["attacks"] or []
        if attack["result"] == "reproduced"
    ]


def _claims(result):
    """Every claim that was not confirmed, as (id, entry)."""
    return [(claim_id, entry) for claim_id, entry in _all_claims(result)
            if entry.get("confirmed") is not True]


def _confirmed(result):
    return [(claim_id, entry) for claim_id, entry in _all_claims(result)
            if entry.get("confirmed") is True]


def _statuses(heading, header, rows):
    return [heading, ""] + _table(header, rows) + [""]


def _review_findings(result):
    if not result["review_findings"]:
        return []
    return _statuses(
        "## Review findings at runtime",
        ("Finding", "Title", "Severity", "At runtime", "Shown by", "Why"),
        [
            (finding["id"], finding["title"], finding["severity"],
             STATUS_LABELS[finding["runtime"]], ", ".join(finding["by"]),
             finding["reason"])
            for finding in result["review_findings"]
        ],
    )


def _verify_items(result):
    if not result["verify_items"]:
        return []
    return _statuses(
        "## The PR's claims at runtime",
        ("Claim", "Text", "At runtime", "Shown by", "Why"),
        [
            (item["id"], item["text"], STATUS_LABELS[item["runtime"]],
             ", ".join(item["by"]), item["reason"])
            for item in result["verify_items"]
        ],
    )


def _not_caused(result):
    """Confirmed claims the reconciler attributed to something outside the PR.

    They ask for no change and keep the run from approving, so they get a
    section of their own instead of a line among the defects.
    """
    items = [
        f"- {claim_id}: {CAUSE_LABELS[entry['cause']]}. "
        f"{one_line(entry['cause_reason'])}"
        for claim_id, entry in _confirmed(result)
        if entry.get("cause") in ("pre_existing", "environment")
    ]
    if not items:
        return []
    return ["## Confirmed, and not caused by this PR's change", ""] + items + [""]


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
        items.append(f"- Battle test: {one_line(result['battle_skipped'])}")
    for entry in result["findings_not_attempted"]:
        items.append(
            f"- Finding {entry['id']} was not attempted: {one_line(entry['reason'])}"
        )
    for who in result["stood_in_for"]:
        if who == RECONCILER:
            items.append(
                "- The reconciliation: no reconciler produced a draft. Every "
                "confirmed claim is recorded as this PR's, and no finding or "
                "claim of the PR's as exercised."
            )
        else:
            items.append(
                f"- {STAGE_LABELS[who]} was performed by the orchestrator, "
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


def render_sections(result, home=None):
    """The part of the report a PR comment may carry, as Markdown.

    Everything a reader needs to judge the run, and nothing that belongs to
    this machine. The sections leave out the address and the evidence files
    by construction. What a participant wrote is free text and may still
    name a local file, so every path under the home directory is replaced:
    that is where a person's name and their clones' names appear. A path
    elsewhere on the machine is not recognised, and a product path such as
    `/wp-admin/...` is never touched; the skill tells the orchestrator to
    look for the first kind.
    """
    text = _shared_sections(result)
    if home is None:
        try:
            home = Path.home()
        except (RuntimeError, OSError):  # no home directory to recognise
            return text
    home = str(home).rstrip("/")
    return _local_path_re(home).sub(LOCAL_PATH, text) if home else text


LOCAL_PATH = "[local path]"


def _local_path_re(home):
    """A path under `home`: the prefix, then everything up to what ends a path
    in prose (whitespace, a quote, a backtick, a closing bracket), less any
    sentence punctuation it ended on.

    The prefix must end at a path component. `/Users/alex2`, `/Users/alex-old`
    and `/Users/alex.bak` are other directories: cutting them at the prefix
    would mangle the text and still leave a name in it.
    """
    return re.compile(
        re.escape(home) + r"(?![\w-]|\.\w)(?:/[^\s`'\")\]>|]*)?(?<![.,;:])"
    )


def _shared_sections(result):
    """The sections between the environment and the evidence, unredacted."""
    if result["status"] == "blocked":
        return "\n".join(_not_run(result))
    return "\n".join(
        _testing_instructions(result) + _instruction_defects(result)
        + _attacks(result) + _review_findings(result) + _verify_items(result)
        + _not_caused(result) + _unconfirmed(result) + _left_changed(result)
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
        head + _environment(result) + [_shared_sections(result)] + _evidence(result)
    )
