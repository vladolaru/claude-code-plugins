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
subagent's words, so every value is folded onto one line, and a table
cell also has its pipes escaped: a draft cannot add a row, a section or a
heading. ``one_line()`` is the one folding rule; ``result.py`` uses it for
the verdict line and the claims brief as well.
"""

import re
from pathlib import Path

EVIDENCE_HEADING = "## Evidence"
EXPERIMENTS_HEADING = "## Experiments"
# Whose brief the orchestrator may perform itself. The confirmer is absent on
# purpose: nobody who saw the run confirms its claims. The reconciler is
# apart for the same reason: the orchestrator does not judge in its place,
# it records that nobody judged.
STAGE_LABELS = {
    "stage_testing": "Stage Testing",
    "stage_experiments": "Stage Experiments",
}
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
ROUTE_LABELS = {
    "ui": "the UI", "api": "the API", "cli": "the command line",
    "probe": "a code-level probe",
}
SKIP_LABELS = {
    "cannot_run": "Cannot be run", "out_of_scope": "Outside this PR",
    "shown_by": "Shown by",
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


def cause_of(entry):
    """The cause of a confirmed claim. One with no `cause` comes from a run
    that had nothing to reconcile, and counts as the PR's everywhere."""
    return entry.get("cause") or PR_CAUSED


def _pr_caused(entry):
    return cause_of(entry) == PR_CAUSED


EXPERIMENT_ID_RE = re.compile(r"E[1-9][0-9]*")
SAME_DEFECT = "The same defect as {first}, and counted once with it."


def defect_key(claim_id, entry):
    """What a confirmed claim is counted under.

    The reconciler's `same_as` names the review finding a claim is, or the
    first experiment that found the same defect. A claim that names neither is
    a defect of its own. The verdict counts keys, never experiments: several
    routes to one defect are one thing to fix.
    """
    return entry.get("same_as") or claim_id


def _judgement(entry):
    """The cause of a confirmed claim and what it is the same as, as a sentence or two."""
    if entry.get("cause") is None:
        return ""
    text = f" Cause: {CAUSE_LABELS[entry['cause']]}. {one_line(entry['cause_reason'])}"
    same_as = entry.get("same_as")
    if same_as and EXPERIMENT_ID_RE.fullmatch(same_as):
        text += " " + SAME_DEFECT.format(first=same_as)
    elif same_as:
        text += f" The same issue as review finding {same_as}."
    return text


def _numbered(items):
    return [f"{number}. {one_line(item)}" for number, item in enumerate(items, 1)]


def step_id(scenario_id, number):
    """`T1.3` is step 3 of scenario T1. An experiment's id (`E2`) has no dot."""
    return f"{scenario_id}.{number}"


def is_step(claim_id):
    return "." in claim_id


# The results that make a step or an experiment a claim, and the ones that say
# the product behaved. The two vocabularies share no word.
CLAIMED = ("fail", "reproduced")
BEHAVED = ("pass", "held")


def entries(scenarios, experiments, results=None):
    """Every step, then every experiment, as (id, entry, scenario), in order.

    `scenario` is None for an experiment. `results` keeps only the entries with
    one of those results. Drafts and the saved result hold the same two
    lists, so this is the one walk over them for both.
    """
    found = [
        (step_id(scenario["id"], step["n"]), step, scenario)
        for scenario in scenarios
        for step in scenario["steps"]
    ] + [(experiment["id"], experiment, None) for experiment in experiments or []]
    return [
        item for item in found if results is None or item[1]["result"] in results
    ]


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


def _defect(experiment, note=None, level="####"):
    """One reproduced experiment, titled by the defect its tester stated.

    The target says what was tested, which for an experiment on a claim is
    the PR author's own sentence; a defect titled with it read as the
    opposite of what was found.
    """
    title = f"{level} {experiment['id']}: {one_line(experiment['defect'])}"
    if experiment.get("severity"):
        title += f" ({experiment['severity']})"
    lines = [
        title, "", f"Tested: {one_line(experiment['target'])}", "",
        f"Observed: {one_line(experiment['observed'])}", "",
    ]
    if note:
        lines += [note, ""]
    if experiment["changes"]:
        lines += [
            "Changed for this experiment: "
            + " ".join(one_line(change) for change in experiment["changes"]),
            "",
        ]
    return lines + _numbered(experiment["repro_steps"]) + [""]


def _skipped(entry):
    """One planned experiment that was not run, with the reason it was skipped."""
    why = SKIP_LABELS[entry["reason"]]
    if entry["by"]:
        why += f" {one_line(entry['by'])}"
    return f"- {one_line(entry['experiment'])} {why}: {one_line(entry['detail'])}"


def _experiments(result):
    """Stage Experiments: the findings pass, and the battle test when one was asked.

    Shown whenever Stage Experiments ran, and also when a battle test was asked for
    and could not run, so that its absence is stated.
    """
    if result["experiments"] is None and not result["battle_skipped"]:
        return []
    lines = [EXPERIMENTS_HEADING, ""]
    if result["battle_skipped"]:
        lines += [
            "The battle test was asked for and did not run: "
            f"{one_line(result['battle_skipped'])}",
            "",
        ]
    if result["experiments"] is None:
        return lines
    experiments = result["experiments"]
    if not experiments:
        lines += ["No experiments were run.", ""]
    else:
        lines += _table(
            ("Id", "Target", "Source", "Driven through", "Result", "Severity"),
            [
                (experiment["id"], experiment["target"], experiment["source"],
                 ROUTE_LABELS[experiment["route"]],
                 _settled(experiment, "reproduced"), experiment["severity"] or "")
                for experiment in experiments
            ],
        )
        lines.append("")
    confirmed = [
        experiment for experiment in experiments
        if experiment["result"] == "reproduced" and experiment.get("confirmed") is True
        and _pr_caused(experiment)
    ]
    if confirmed:
        lines += ["### Confirmed defects", ""]
        for experiment in confirmed:
            lines += _defect(
                experiment,
                f"The confirmer observed: {one_line(experiment['confirmer_observed'])}"
                f"{_judgement(experiment)}",
            )
    if result["findings_not_attempted"]:
        lines += ["### Findings not attempted", ""]
        lines += [
            f"- {entry['id']}: {one_line(entry['reason'])}"
            for entry in result["findings_not_attempted"]
        ] + [""]
    if result["experiments_skipped"]:
        lines += ["### Experiments planned and skipped", ""]
        lines += [_skipped(entry) for entry in result["experiments_skipped"]] + [""]
    return lines


def _all_claims(result):
    """Every failed step and reproduced experiment, as (id, entry)."""
    return [
        (claim_id, entry)
        for claim_id, entry, _ in entries(
            result["scenarios"], result["experiments"], CLAIMED
        )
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
        "## The claims the review rests on, at runtime",
        ("Claim", "Text", "Came from", "At runtime", "Shown by", "Why"),
        [
            (item["id"], item["text"], item["came_from"] or "not stated",
             STATUS_LABELS[item["runtime"]], ", ".join(item["by"]),
             item["reason"])
            for item in result["verify_items"]
        ],
    )


def _older(result):
    """Confirmed claims the reconciler found to predate the PR, as
    (id, label, entry, scenario or None), in order."""
    return [
        (
            claim_id,
            f"{one_line(scenario['title'])}, step {entry['n']}" if scenario
            else one_line(entry["defect"]),
            entry, scenario,
        )
        for claim_id, entry, scenario in entries(
            result["scenarios"], result["experiments"], CLAIMED
        )
        if entry.get("confirmed") is True and entry.get("cause") == "pre_existing"
    ]


BASIS_LABELS = {
    "run": "a tester saw it with this PR's change out of the way",
    "read": "read from the code; nobody ran it without this PR's change",
}


def follow_ups(result):
    """(ids, label, basis) for every confirmed defect that predates the PR.

    These never move the verdict, by the maintainer's rule, so nothing in
    the verdict names them. `save` prints one line for each from this list,
    and the run's closing message repeats them: they are to be recorded and
    followed up, not left in a table.

    One entry for each defect, not for each claim: claims with one
    `defect_key` are named together, under the first one's sentence, and
    the defect is known by a run when any of them was seen with the PR's
    change out of the way.
    """
    defects = {}
    for claim_id, label, entry, _ in _older(result):
        defects.setdefault(defect_key(claim_id, entry), []).append(
            (claim_id, label, entry["cause_basis"])
        )
    found = []
    for claims in defects.values():
        first, label, basis = claims[0]
        others = [claim_id for claim_id, _, _ in claims[1:]]
        if any(known == "run" for _, _, known in claims):
            basis = "run"
        found.append(
            (f"{first} (with {', '.join(others)})" if others else first, label, basis)
        )
    return found


FOLLOW_UP_HEADING = "## To follow up: defects that predate this PR"


def _follow_up(result):
    older = _older(result)
    if not older:
        return []
    lines = [
        FOLLOW_UP_HEADING, "",
        "The run confirmed these, and they were there before this PR. They do "
        "not count against it and did not move the verdict. Each is worth "
        "recording where the project tracks its defects.", "",
    ]
    for claim_id, label, entry, scenario in older:
        note = (
            f"The confirmer observed: {one_line(entry['confirmer_observed'])}"
            f"{_judgement(entry)} How that is known: "
            f"{BASIS_LABELS[entry['cause_basis']]}."
        )
        if scenario is None:
            lines += _defect(entry, note, level="###")
            continue
        lines += [
            f"### {claim_id}: {label}", "",
            f"- Action: {one_line(entry['action'])}",
            f"- Expected: {one_line(entry['expected'])}",
            f"- Observed: {one_line(entry['observed'])}",
            f"- {note}", "",
        ]
    return lines


def _environment_caused(result):
    """Confirmed claims the reconciler attributed to the environment. They
    ask the PR for no change, and the run does not approve over them: a
    step that failed because of the store judged nothing about the PR.
    """
    items = [
        f"- {claim_id}: {CAUSE_LABELS[entry['cause']]}. "
        f"{one_line(entry['cause_reason'])}"
        for claim_id, entry in _confirmed(result)
        if entry.get("cause") == "environment"
    ]
    if not items:
        return []
    return ["## Confirmed, and caused by the environment", ""] + items + [""]


def _unconfirmed(result):
    did_not_recur = ["## Claims that did not recur", ""]
    unrepeated = ["## Claims nobody could repeat", ""]
    for claim_id, entry in _claims(result):
        first = one_line(entry["observed"])
        second = one_line(entry.get("confirmer_observed", ""))
        if entry.get("defect"):
            claim_id = f"{claim_id} ({one_line(entry['defect'])})"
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
    for experiment in result["experiments"] or []:
        if experiment["result"] == "not_runnable":
            items.append(
                f"- {experiment['id']} (not runnable): {one_line(experiment['observed'])}"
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
                "confirmed claim is recorded as this PR's. A finding is "
                "recorded as shown only where a confirmed experiment was planned "
                "from it; nothing else was judged."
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
        add(f"{step_id(scenario_id, step['n'])} (confirmer)",
            step.get("confirmer_evidence"))
    for experiment in result["experiments"] or []:
        add(experiment["id"], experiment["evidence"])
        add(f"{experiment['id']} (confirmer)", experiment.get("confirmer_evidence"))
    return lines + (items or ["None."]) + [""]


def _home(home):
    """The home directory as a path prefix, or "" when there is none to know."""
    if home is None:
        try:
            home = Path.home()
        except (RuntimeError, OSError):
            return ""
    return str(home).rstrip("/")


_ORIGIN_RE = re.compile(r"(https?://)?([\w.-]+)(:\d+)?")


def _store_origins(result):
    """How the test store's own address may be written: its origin, and its
    host with its port. A bare host name is left alone: `localhost` alone
    says nothing a reader could use. The address is whatever the run draft
    holds, so it is matched, never parsed: text after it, or no address at
    all, yields what can be recognised and never an error."""
    environment = result.get("environment") or {}
    match = _ORIGIN_RE.match(str(environment.get("address") or "").strip())
    if not match:
        return []
    scheme, host, port = match.groups()
    origins = [f"{scheme}{host}{port or ''}"] if scheme else []
    return origins + ([f"{host}{port}"] if port else [])


def _whole_origin_re(origin):
    """`origin` where it is all of an address's host and port. A longer one
    that starts or ends with it is another address: `localhost:81810`, a
    port where the store has none, `localhost.example.com`,
    `shop.localhost:8181`. Cut at the store's, it would read as an address
    nobody opened, and the real one would be gone from what `to_check()`
    names."""
    return re.compile(
        r"(?<![\w.-])" + re.escape(origin) + r"(?![\w-]|\.\w|:\d)"
    )


def _redacted(text, result, home):
    """`text` with everything the script can recognise for certain replaced:
    paths under the home directory, the test store's own address, and keys
    of a known shape."""
    home = _home(home)
    if home:
        text = _local_path_re(home).sub(LOCAL_PATH, text)
    text = _TILDE_PATH_RE.sub(LOCAL_PATH, text)
    for origin in _store_origins(result):
        text = _whole_origin_re(origin).sub(TEST_STORE, text)
    return _SECRET_RE.sub(REDACTED_SECRET, text)


def render_sections(result, home=None):
    """The part of the report a PR comment may carry, as Markdown.

    It leaves out the environment's address and the evidence files by
    construction. The rest is largely what subagents wrote, and free text
    can name anything. Three things are replaced because the script can
    recognise them for certain: a path under the home directory, where a
    person's name and their clones' names appear; the test store's own
    address, known from the run; and a key of a known shape.

    That does not make this text safe to post. An internal host, a path
    elsewhere on the machine, a password in a sentence or a real person's
    data cannot be told from what a step is legitimately about, so
    `to_check()` only names them. The skill has the orchestrator settle each
    and then read the draft, and the user reads it before it is posted.
    """
    return _redacted(_shared_sections(result), result, home)


def comment_verdict_line(result, home=None):
    """The verdict line as a comment may open with it. The reason a run was
    blocked, or a battle test skipped, is a subagent's sentence too. The
    sections repeat both, so `to_check()` already names what is in them."""
    return _redacted(result["verdict_line"], result, home)


def to_check(result, home=None):
    """What a person must judge before the comment part is posted.

    (kind, value) pairs, in order of first appearance, each once. A secret's
    value is never returned: its presence is the finding, and it has already
    been replaced in the comment part. It is still in the local report and
    in the result, which is why it is named at all.
    """
    found = []

    def add(kind, value):
        if (kind, value) not in found:
            found.append((kind, value))

    shared = _shared_sections(result)
    if _SECRET_RE.search(shared):
        add("a secret was written into a draft",
            "replaced in the comment part; still in runtime-report.md and "
            "runtime-result.json")
    text = _redacted(shared, result, home)
    for match in _CREDENTIAL_RE.finditer(text):
        add("what looks like a credential", f"{match.group(1)}: (value not shown)")
    for match in _MACHINE_PATH_RE.finditer(text):
        add("a path on this machine", match.group(0))
    for match in _URL_HOST_RE.finditer(text):
        add("a web address", match.group(1))
    for match in _EMAIL_RE.finditer(text):
        add("an email address", match.group(0))
    return found


LOCAL_PATH = "[local path]"
TEST_STORE = "[test store]"
REDACTED_SECRET = "[redacted secret]"

# Keys whose shape is their issuer's: a prefix nobody else uses, then the key.
_SECRET_RE = re.compile(
    r"\b(?:(?:sk|pk|rk)_(?:live|test)_[A-Za-z0-9]{10,}"
    r"|whsec_[A-Za-z0-9]{10,}"
    r"|gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}"
    r"|xox[abprs]-[A-Za-z0-9-]{10,}"
    r"|AKIA[0-9A-Z]{16})\b"
)
# A word that names a credential, then a value: suspected, never certain.
_CREDENTIAL_RE = re.compile(
    r"(?i)\b(password|passwd|secret|token|api[ _-]?key)\b\s*(?:is|was|[:=])\s*\S+"
)
# A path under a directory only an operating system has. A product path
# such as `/wp-admin/...` starts with none of these.
_MACHINE_PATH_RE = re.compile(
    r"(?<![\w/.])(?:/(?:tmp|var|private|Volumes|home|Users|opt|etc|mnt|srv|root)"
    r"(?:/[^\s`'\")\]>|]+)+|[A-Za-z]:\\\\?[^\s`'\")\]>|]+)(?<![.,;:])"
)
# A path written from the home directory's shorthand, wherever home is.
_TILDE_PATH_RE = re.compile(r"(?<![\w/.~])~/[^\s`'\")\]>|]*(?<![.,;:])")
_URL_HOST_RE = re.compile(r"https?://([A-Za-z0-9.-]+(?::\d+)?)")
_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")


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
        + _experiments(result) + _review_findings(result) + _verify_items(result)
        + _follow_up(result) + _environment_caused(result) + _unconfirmed(result)
        + _left_changed(result)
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
