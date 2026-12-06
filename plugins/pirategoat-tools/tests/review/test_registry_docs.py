"""The plugin AGENTS.md agent-registry reference stays pinned to the registry.

The `model_tier` row documented `"inherit"`/`"sonnet"`/`"haiku"` while five
registry agents legitimately ran at `opus` — nothing tied the prose to
`scripts/review/agent_registry.json`, so a cold agent reading the doc would
learn a vocabulary the machine does not use (found by the 2026-08-14
live-fire audit). The guard checks that every tier the registry uses is
documented; AGENTS.md is agent-facing instruction, so this is a contract.
README.md is human documentation and is left to docs-drift review.

The agent-definition contract pins live here too, under their own heading
comment: prose on `agents/*.md` and the shared protocol, one pin per contract.
"""

import json
import re
from pathlib import Path

import pytest

from review.reconciliation_context import FLOOR_MIN_CONFIDENCE

TESTS_DIR = Path(__file__).resolve().parent.parent  # review/ -> tests/
PLUGIN_ROOT = TESTS_DIR.parent
REGISTRY = PLUGIN_ROOT / "scripts" / "review" / "agent_registry.json"
AGENTS_MD = PLUGIN_ROOT / "AGENTS.md"
AGENTS_DIR = PLUGIN_ROOT / "agents"


# =============================================================================
# Agent-definition contract pins (one per contract)
# =============================================================================
# Each pin checks an instruction marker where the agent or shared protocol
# teaches it. Protocol delivery is guarded in review/agent/test_bootstrap_integration.py.


def _agent_definition(relpath):
    return (AGENTS_DIR / relpath).read_text(encoding="utf-8")


def test_reviewer_protocol_says_a_mounted_host_is_not_always_upstream():
    """Run e08e: a WooCommerce core review listed WooPayments as a runtime
    host because the clone's local wp-env override mounts it. A mapping
    proves co-installation, not direction; the reviewer decides that from
    the diff, so the protocol has to say so instead of calling every host
    upstream."""
    protocol = _agent_definition("shared/reviewer-protocol.md")
    section = protocol.split("## Host Context Usage", 1)[1].split("\n## ", 1)[0]

    assert "downstream" in section


# woo-regression-reviewer: each invariant is a real corpus miss, pinned on its
# per-hunk self-audit row (the row is what lets the self-audit catch a
# dismissal). The floors row pins the structured argument that replaced the
# "Severity-floor:" description marker.
WOO_INVARIANT_ROWS = [
    pytest.param('severity_floor="high"', id="structured-severity-floor"),
    pytest.param(
        "Heuristics — proxy predicate vs. configuration variance",
        id="proxy-predicate-woocommerce-66613",
    ),
    pytest.param(
        "Markup — removed/renamed selector surface",
        id="markup-selector-contract-woocommerce-55669",
    ),
    pytest.param(
        "Hooks - late transform over foreign collection entries",
        id="late-transform-woocommerce-subscriptions-5575",
    ),
    pytest.param(
        "Settings - form-only invariant vs. REST/CLI writers",
        id="settings-write-surface-woocommerce-subscriptions-4612",
    ),
    pytest.param(
        "Hooks - required callback argument on a foreign hook",
        id="short-fired-hook-woocommerce-subscriptions-5779",
    ),
]


@pytest.mark.parametrize("row", WOO_INVARIANT_ROWS)
def test_woo_invariant_rows(row):
    assert row in _agent_definition("woo-regression-reviewer.md")


def test_woo_floors_paragraph_states_the_confidence_the_pipeline_enforces():
    """The reviewer tells a self-audit promotion which confidence earns a
    floor; `reconciliation_context` is what strips the ones below it. Run
    #66900 locked two 0.5-confidence promotions at medium, so the prose and
    the constant must not be able to drift apart."""
    text = _agent_definition("woo-regression-reviewer.md")
    floors = text.split(
        "**Structured floors (do not breach):**", 1
    )[1].split("\n## ", 1)[0]

    assert str(FLOOR_MIN_CONFIDENCE) in floors


def test_wp_architecture_reviewer_audits_half_deprecations():
    """Deprecation Rule addition (regression guard for the
    woocommerce/woocommerce-subscriptions#5692 rework): a `@deprecated`
    tag added without the runtime notice, or the reverse, is an
    incomplete deprecation the removal-gated rule above never reaches."""
    prompt = (PLUGIN_ROOT / "agents/wp-architecture-reviewer.md").read_text()

    # The invariant, and why the removal-gated rule above does not reach it.
    assert "**Half-deprecations count.**" in prompt
    assert "the rule above does not cover it because nothing was removed" in prompt
    # Both halves named as the mechanisms they are. The bare function names
    # also appear in the removal-gated rule above, so they are asserted in
    # this paragraph's phrasing - a bare name would pass with the paragraph
    # deleted.
    assert "`@deprecated` tag, which speaks to" in prompt
    assert "runtime `_deprecated_function()` / `_deprecated_hook()` call" in prompt
    # Both directions of the incompleteness.
    assert "A tag with no notice means no consumer is ever told" in prompt
    assert "a notice with no tag" in prompt
    # The evidence the reviewer is sent to gather.
    assert "Check the sibling deprecated symbols in the same file" in prompt
    # The dismissal this closes.
    assert "An author's stated reason for the omission does not settle it" in prompt
    # Both false-positive gates, so a planned second half and genuinely
    # internal symbols stay unflagged.
    assert "when the diff names the version the missing half lands in" in prompt
    assert "provably unreachable from outside the codebase" in prompt


class TestAPIContractReviewerReturnSideHooks:
    """Regression guard for caller-side handling of filter return values: a
    change to what callers do with a filter's result breaks extensions even
    when the apply_filters() call itself is untouched."""

    def test_compares_caller_handling_of_filter_results(self):
        body = _agent_definition("api-contract-reviewer.md").split("---", 2)[2]
        consumer_test = body.partition("**The Consumer Test:**")[2].partition(
            "**What counts as"
        )[0]

        assert "established runtime behavior" in body.lower()
        assert "returned value" in consumer_test


class TestDismissalDisciplineContract:
    """Regression guard for the woocommerce/woocommerce#66488 miss: a detected
    concern was demoted to "narrow and acceptable corner" tradeoff prose on
    an unverified frequency claim, because the verification rules were scoped
    to floored findings and three regression categories only."""

    def test_dismissal_on_frequency_claim_requires_structural_evidence(self):
        discipline = _agent_definition("review-reconciliator.md").split(
            "## Dismissal & Mitigation Discipline (ALL findings)", 1
        )[1].split("\n## ", 1)[0]
        frequency_rule = discipline.partition("**Frequency claims")[2].partition("\n")[0]

        assert "file:line structural reason" in frequency_rule


class TestConfirmedNoteMovesSeverity:
    """Regression guard for the 2026-09-10 review of
    woocommerce/woocommerce#12089: note n2 said the finding was a goal
    misalignment on a pre-existing race, not a regression. The
    reconciliator resolved n2 `confirmed` and left the finding at high,
    which published request_changes; the critic then demoted it on n2's
    own framing. Confirming a note and acting on it are one pass."""

    def test_the_notes_item_says_a_confirmed_note_moves_the_severity(self):
        item = _agent_definition("review-reconciliator.md").split(
            "9. **`orchestrator_notes`**", 1
        )[1].split("\n10. ", 1)[0]

        assert "moves that severity in this same pass" in item


class TestVerificationMethodContract:
    """Regression guard for the 2026-07-16 run: three agents 'cleared' the
    blast radius of a removed <label> with the same wrong grep, the raw
    signal read as 3-clear-vs-1-found, and the reconciliator then verified
    from a 37-line window of a 5,900-line stylesheet. Two contracts: the
    reconciliator weighs checks by method, and reviewers record absence
    claims as checks."""

    def test_repeated_verification_methods_count_as_one_probe(self):
        weighting = _agent_definition("review-reconciliator.md").split(
            "## Verification-Method Weighting & Conflicts", 1
        )[1].split("\n## ", 1)[0]
        correlated_rule = weighting.partition("**Correlated signals")[2].partition("\n")[0]

        assert "**one probe**" in correlated_rule

    def test_protocol_requires_checks_for_material_absence_claims(self):
        absence_claims = _agent_definition("shared/reviewer-protocol.md").split(
            "## Absence Claims", 1
        )[1].split("\n## ", 1)[0]

        assert "`builder.record_check(" in absence_claims


class TestUnchangedCallerScopeContract:
    """A hunk that changes a function's contract puts the callers that relied
    on the old contract in scope, even in a file with no diff (fix 38ab4b6b),
    and a debug-only log is a resilience gap, not detection (fix 993a2ca8).
    Since 1.127.1 the caller is one case of a wider rule: anything a hunk
    breaks, orphans or falsifies on a line the change did not touch."""

    @pytest.mark.parametrize(
        "case",
        [
            "contract the hunk changed",
            "last caller",
            "document",
            "renamed or removed",
            # What the reconciliator's scope step also lets through
            # (WooCommerce #71556: a reset a base class now does for all).
            "what the hunk now does",
            # Both places an untouched line can be: the scope check marks
            # either one out of scope when a finding is anchored there.
            "a file with no diff",
            "untouched line of a changed file",
        ],
    )
    def test_protocol_exception_names_each_outside_consequence(self, case):
        protocol = _agent_definition("shared/reviewer-protocol.md")
        exception = protocol.partition(
            "**Exception — a consequence of a changed hunk on a line the change did not touch.**"
        )[2].partition("\n")[0]

        assert case in exception

    def test_reconciliator_judges_scope_by_cause_not_by_where_the_fix_lands(self):
        """The rule has two readers: the reviewer who anchors a consequence at
        the hunk that caused it, and the reconciliator who judges the finding.
        A field run on 1.127.1 (WooCommerce PR #71556) dropped a correctly
        anchored finding as out of scope because its fix landed in a file the
        change did not touch."""
        text = _agent_definition("review-reconciliator.md")
        scope_step = text.partition("1. **Scope check")[2].partition("2. **Fact verification")[0]
        out_of_scope_mark = text.partition("- **OUT OF SCOPE** —")[2].partition("\n")[0]

        assert "line the change did not touch" in scope_step
        assert "not a scope reason" in scope_step
        assert "not caused by the diff" in out_of_scope_mark

    def test_reliability_observable_rule_rejects_debug_only_signal(self):
        text = _agent_definition("reliability-reviewer.md")
        rule0 = text[text.index("## RULE 0"):text.index("## Core Mission")]
        observable = rule0.partition("**Observable**")[2].partition("\n")[0]

        assert "`debug`" in observable
        assert "not detection" in observable
        assert "invisible unless" in observable


# The cross-validators, codex-reviewer.md and gemini-reviewer.md, carry a
# document-level HIGH/MEDIUM/LOW label instead of a percent confidence
# scale and need no exemption: the guard below matches no line in either.
_PERCENT_SCALE = re.compile(
    r"(?:\b\d{2}-\d{2,3}\b(?!%)"     # a band: 80-100, 60-79 (not a percent)
    r"|\b\d{2}–\d{2,3}\b(?!%)"       # the same band with an en dash
    r"|\b[Bb]elow \d{2}\b"           # below 60 / Below 85
    r"|\bfloor: \d{2}\b"             # Hard floor: 85
    r"|(?<![.\d])\d{2} or above\b"    # 85 or above (not the 85 in 0.85)
    r"|\(\d{2}\+\)"                  # a threshold in a description: (85+)
    r"|>= \d{2}\b(?!%)"              # >= 75 (not a percent)
    r"|\bat \d{2}\b"                 # start at 70
    r"|\bby \d{2}\b"                 # reduce by 20
    r"|\| [+\-−]\d{1,2} \|"          # a modifier cell: | +15 |
    r"|\([+\-−]\d{2}[-–]\d{2}\)"     # (+10-20)
    r"|\bConfidence: \[?\d{2}"       # Confidence: 85 / [0-100]
    r"|\*\*\d{2}\*\*"                # Final: **85**
    r"|\b0[-–]100\b"
    r"|\| 0[-–]\d{2} \|"             # a floor cell: | 0-59 |
    r"|→ [+\-−]\d{1,2}\b(?![.\d])"   # a worked-example step: → +15
    r"|[+\-−]\d{1,2} confidence\b)"  # get -10 confidence
)


def test_no_definition_teaches_a_percent_confidence_scale():
    """review_document validates confidence as 0.0–1.0 and the protocol's
    API says set_confidence(0.0-1.0); eighteen definitions taught 0–100.
    Reviewers normalized at the call in every 2026 field run, so the
    defect was latent, and a new definition copied from one of these
    tables would have shipped it; devils-advocate-reviewer.md, which the
    rewrite's file list missed, was converted in the same change.

    The line filter and the regex were both narrower than the docstring's
    claim until the 2026-09-15 final review: 38 of the 133 lines the
    Phase 1 D rewrite actually changed carried no "confiden"/"scor" and no
    leading "|" (every Boosters/Reducers row, both "Start at 70" lines,
    and toolchain's "Hard cutoff: drop findings below 60."), and another
    20 matched no regex alternative at all (every floor cell like
    "| 0-59 |", architecture's "get -10 confidence", and dead-code's
    "→ +15" worked-example steps), and devils-advocate's "(85+)",
    "Hard floor: 85" and "85 or above" matched nothing until its
    conversion added them. A new reviewer definition written with any of
    those shapes would have passed this guard silently."""
    offenders = []
    for path in sorted(AGENTS_DIR.rglob("*.md")):
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            lowered = line.lower()
            if not (
                any(
                    word in lowered
                    for word in (
                        "confiden",
                        "scor",
                        "boost",
                        "reduc",
                        "start at",
                        "cutoff",
                        "floor",
                    )
                )
                or line.startswith("|")
                or "→" in line
            ):
                continue
            if _PERCENT_SCALE.search(line):
                offenders.append(f"{path.name}:{number}: {line.strip()[:80]}")
    assert not offenders, "\n".join(offenders)


# One noun per fact (Phase 2, 2026-09-16): `budget` is the reviewer's
# tool-call allowance and nothing else. The diff-line allowance is
# `diff_line_cap`, the tier order is `inline_priority`, and a file whose
# diff was withheld is `review_claimable`. CHANGELOG.md is history and
# this file spells the old words on purpose.
_OLD_SCOPE_WORDS = re.compile(
    r"NOT DIFFED|budget_exceeded|BUDGET_EXCEEDED|budget_max|budget_priority"
    r"|\bmax_lines\b|--max-lines|context budget|diff budget"
)
_OLD_SCOPE_WORDS_EXEMPT = {"CHANGELOG.md", "test_registry_docs.py", "BACKLOG.md"}


def test_no_scope_text_calls_the_diff_line_cap_a_budget():
    offenders = []
    for pattern in ("*.py", "*.md", "*.json"):
        for path in sorted(PLUGIN_ROOT.rglob(pattern)):
            if path.name in _OLD_SCOPE_WORDS_EXEMPT or ".codex-plugin" in path.parts or "codex-skills" in path.parts:
                continue
            for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
                if _OLD_SCOPE_WORDS.search(line):
                    offenders.append(f"{path.relative_to(PLUGIN_ROOT)}:{number}: {line.strip()[:90]}")
    assert offenders == [], "\n".join(offenders)


def _registry_tiers():
    registry = json.loads(REGISTRY.read_text(encoding="utf-8"))
    return {agent["model_tier"] for agent in registry["agents"].values()}


def _documented_tiers():
    rows = [
        line
        for line in AGENTS_MD.read_text(encoding="utf-8").splitlines()
        if line.startswith("| `model_tier` |")
    ]
    assert rows, "AGENTS.md no longer documents the model_tier field"
    assert len(rows) == 1, (
        f"{len(rows)} model_tier rows in AGENTS.md — the guard would read "
        "an ambiguous vocabulary"
    )
    documented = set(re.findall(r'"([a-z]+)"', rows[0]))
    assert documented, (
        "no quoted tier values parsed from the model_tier row — did the "
        "row format change?"
    )
    return documented


def test_model_tier_doc_vocabulary_covers_registry():
    """Every tier the registry actually uses must be documented."""
    missing = _registry_tiers() - _documented_tiers()
    assert not missing, (
        f"registry uses model tiers {sorted(missing)} that the AGENTS.md "
        f"model_tier row does not document "
        f"(documented: {sorted(_documented_tiers())})"
    )


def test_definition_model_matches_registry_model_tier():
    """The host routes on a definition's `model:` frontmatter; telemetry
    records the registry's `model_tier`. A definition with no `model:`
    line inherits the caller's model."""
    registry = json.loads(REGISTRY.read_text(encoding="utf-8"))["agents"]
    mismatched = {}
    for name, config in registry.items():
        if not (AGENTS_DIR / f"{name}.md").exists():
            continue
        match = re.search(r"^model:\s*(\S+)", _agent_definition(f"{name}.md"), re.M)
        model = match.group(1) if match else "inherit"
        if model != config["model_tier"]:
            mismatched[name] = (model, config["model_tier"])
    assert not mismatched, f"definition model vs registry model_tier: {mismatched}"


def test_readme_model_tier_counts_match_the_definitions():
    """The README's Model Tiers section states how many agents run on each
    tier; moving one agent to another tier made two of the counts false."""
    actual = {}
    for path in sorted(AGENTS_DIR.glob("*.md")):
        frontmatter = path.read_text(encoding="utf-8").split("---")[1]
        match = re.search(r"^model:\s*(\S+)", frontmatter, re.M)
        if match:
            actual[match.group(1)] = actual.get(match.group(1), 0) + 1
    readme = (PLUGIN_ROOT / "README.md").read_text(encoding="utf-8")
    stated = {
        tier: int(count)
        for tier, count in re.findall(r"^- \*\*(\w+)\*\* \((\d+) agents\)", readme, re.M)
    }
    assert stated, "README.md no longer states per-tier agent counts"
    assert stated == {tier: actual.get(tier, 0) for tier in stated}


def test_dispatch_class_row_says_always_is_gated_and_skippable():
    """plan_dispatch skips an `always` reviewer whose domain has no files,
    and the orchestrator may skip one at step 5 with a reason (run B,
    2026-09-14, skipped simplification-reviewer soundly). The row used to
    say "every review"."""
    row = next(
        line for line in AGENTS_MD.read_text(encoding="utf-8").splitlines()
        if line.startswith("| `dispatch_class` |")
    )
    assert "domain has files" in row
    assert "skip" in row
    assert "every review" not in row

