"""The payload assembly driven by a source that reads no session file.

`test_review_transcript.py` proves the assembly through the real Claude
Code source; this proves what a second source relies on: the interface
alone is enough to build the payload, with the same keys, and the
`"missing"` and `"duplicate"` answers and a source's own warning codes
land where the docstring says.
"""

from __future__ import annotations

import importlib.util
import sys
import types
from collections import Counter
from pathlib import Path

import pytest

# Imported by name, the way the sources import it: its dataclasses need
# the module registered in sys.modules. The module's own sys.path inserts
# are undone afterwards.
with pytest.MonkeyPatch.context() as mp:
    mp.setattr(sys, "path", sys.path.copy())
    from analysis import run_payload
from review.reviewer_lifecycle import scoped_diff_path  # noqa: E402
from review.reviewer_names import derive_reviewer_name  # noqa: E402

# The keys `enrich_run_transcript` returned before the assembly moved out.
PAYLOAD_KEYS = {
    "available", "reason", "warnings", "correlation", "agent_data_complete",
    "usage_complete", "completeness", "orchestrator_usage_by_step",
    "orchestrator_usage_by_model", "agent_usage", "usage", "tool_failures",
    "artifact_writes", "observed_reads", "orchestrator_effort",
}
REASONING = "reasoning_output_tokens"
MEASURED = "security-reviewer"
MISSING = "patterns-reviewer"
DUPLICATE = "code-reviewer"


def _usage(tokens: int) -> dict[str, int]:
    usage = run_payload._empty_usage()
    usage["input_tokens"] = usage["effective_input_tokens"] = tokens
    return usage


def _analysis(repo: Path, tokens: int) -> dict:
    usage = _usage(tokens)
    return run_payload.analyze_calls(
        [], (usage, {"claude-opus-5": usage}, True, True), repo, []
    )


class FakeSource:
    def __init__(self, repo: Path):
        self.repo = repo
        self.received: dict[str, tuple] = {}

    def main(self, repo_path):
        return run_payload.SessionFacts(
            analysis=_analysis(self.repo, 100),
            parse_gap=False,
            time_gap=False,
            usage_by_step={"unattributed": _usage(0), "1": _usage(100)},
            stage_timeline_complete=True,
            effort="high",
        )

    def expected_calls(self, output_dir, recognized):
        return Counter({MEASURED: 1, MISSING: 1, DUPLICATE: 1}), set()

    def dispatches(self, output_dir, recognized):
        return [
            run_payload.Dispatch(agent, f"id-{agent}", None, None, agent)
            for agent in (MEASURED, MISSING, DUPLICATE)
        ]

    def dispatch_facts(self, dispatch, repo_path, scope_paths, patch):
        self.received[dispatch.agent] = (scope_paths, patch)
        if dispatch.handle == MISSING:
            return "missing"
        if dispatch.handle == DUPLICATE:
            return "duplicate"
        # A source that cannot tell how the session ended.
        return run_payload.SessionFacts(
            analysis=_analysis(self.repo, 40),
            parse_gap=False,
            time_gap=False,
            termination=None,
            effort="mixed",
        )

    def extra_warnings(self):
        return [{"code": "source_specific_code"}]


@pytest.fixture
def run(tmp_path):
    output_dir = tmp_path / "run"
    patch = Path(scoped_diff_path(str(output_dir), derive_reviewer_name(MEASURED)))
    patch.parent.mkdir(parents=True)
    patch.write_text("diff --git a/src/a.py b/src/a.py\n+one\n+two\n")
    manifest = {
        "status": "complete",
        "run": {
            "id": "run-1",
            "started_at": "2026-12-01T10:00:00Z",
            "ended_at": "2026-12-01T11:00:00Z",
            "output_dir": str(output_dir),
            "repo_path": str(tmp_path),
        },
        "steps": [],
        "agents": {"started": [{"agent": MEASURED}, {"agent": MISSING}, {"agent": DUPLICATE}]},
        "assignment": {
            "assigned_files_by_agent": {MEASURED: ["src/a.py"], MISSING: [], DUPLICATE: []}
        },
    }
    source = FakeSource(tmp_path)
    payload = run_payload.assemble_run_payload(
        manifest, {MEASURED, MISSING, DUPLICATE}, source
    )
    return payload, source, str(patch.resolve())


def test_a_source_alone_builds_the_payload_with_its_established_keys(run):
    payload, _, _ = run
    assert set(payload) == PAYLOAD_KEYS
    assert payload["available"] is True
    assert payload["usage"]["input_tokens"] == 140


def test_a_source_is_handed_the_agents_scope_and_scoped_diff(run):
    _, source, patch_path = run
    assert source.received[MEASURED] == (["src/a.py"], (patch_path, 3))


def test_a_session_that_cannot_say_how_it_ended_has_no_termination(run):
    payload, _, _ = run
    row = next(row for row in payload["agent_usage"] if row["agent"] == MEASURED)

    assert row["available"] is True
    assert row["termination"] is None
    assert not any(w["code"] == "agent_api_error" for w in payload["warnings"])


def test_a_missing_session_keeps_an_unmeasured_row_and_says_so(run):
    payload, _, _ = run
    row = next(row for row in payload["agent_usage"] if row["agent"] == MISSING)

    assert row["available"] is False
    assert all(
        row[key] is None
        for key in ("usage", "usage_by_model", "tool_calls", "repository_reads",
                    "patch_lines", "patch_lines_read", "in_scope_reads", "termination",
                    "effort")
    )
    assert {"code": "agent_transcript_missing", "agent": MISSING} in payload["warnings"]


def test_the_sessions_effort_reaches_the_orchestrator_and_each_measured_row(run):
    payload, _, _ = run
    efforts = {row["agent"]: row["effort"] for row in payload["agent_usage"]}

    assert payload["orchestrator_effort"] == "high"
    assert efforts == {MEASURED: "mixed", MISSING: None}


def _response(output: int, reasoning: object = None, tokens: int = 1) -> dict[str, int]:
    return run_payload._usage_from_counts(tokens, 0, 0, output, reasoning)


@pytest.mark.parametrize(
    "responses,total_reasoning,bucket_reasoning",
    [
        pytest.param([], 0, {}, id="no-response-spent-no-reasoning"),
        pytest.param([(_response(5, 2), "a"), (_response(4, 0), "a")], 2, {"a": 2},
                     id="every-response-carried-one"),
        pytest.param([(_response(5, 2), "a"), (_response(4), "b")], None, {"a": 2, "b": None},
                     id="a-response-with-output-and-no-count-leaves-its-sums-without"),
        pytest.param([(_response(5, 2), "a"), (_response(4, 1), None)], 3, {"a": 2},
                     id="a-response-in-no-bucket-still-counts-in-the-total"),
        pytest.param([(_response(5, 6), "a")], None, {"a": None},
                     id="a-count-above-the-output-is-no-count"),
        pytest.param([(_response(5, 2), "a"), (_response(0, tokens=0), "a")], 2, {"a": 2},
                     id="a-response-with-no-output-and-no-count-leaves-the-count-standing"),
        pytest.param([(_response(5, 2), "a"), (_response(0, 290, tokens=0), "a")], None,
                     {"a": None}, id="a-count-above-no-output-leaves-every-sum-without"),
        pytest.param([(_response(5, 2), "a"), (_response(0, 290, tokens=0), "b")], None,
                     {"a": 2, "b": None}, id="the-unusable-count-vetoes-only-its-own-bucket"),
        pytest.param([(_response(5, 2), "a"), (_response(0, -1, tokens=0), "a")], None,
                     {"a": None}, id="a-negative-count-is-recorded-and-unusable"),
    ],
)
def test_a_usage_sum_carries_the_reasoning_count_only_when_every_response_did(
    responses, total_reasoning, bucket_reasoning
):
    """The reasoning count is a part of the output, never added to it, and
    a sum holds it only when every response summed into it carried a
    usable one: a response with no output and no count carries 0, and an
    unusable recorded count makes every sum the response enters, per
    model and per step too, lose the key (missing, never short)."""
    total, by_model = run_payload._usage_totals(responses)
    steps, _ = run_payload.usage_by_step(
        [(None, None, usage) for usage, _ in responses], {}
    )

    assert total.get(REASONING) == total_reasoning
    assert (REASONING in total) is (total_reasoning is not None)
    assert {model: usage.get(REASONING) for model, usage in by_model.items()} == bucket_reasoning
    assert steps["unattributed"].get(REASONING) == total_reasoning
    assert total["output_tokens"] == sum(usage["output_tokens"] for usage, _ in responses)


def test_each_step_sums_its_own_responses_by_the_same_rule():
    """A step keeps its count when another step's response vetoes, and a
    step with no response carries 0, which leaves its run's count
    standing."""
    manifest = {
        "run": {"id": "run-1", "started_at": "2026-12-01T10:00:00Z",
                "ended_at": "2026-12-01T11:00:00Z"},
        "steps": [
            {"event": "step", "run_id": "run-1", "step": 2, "timestamp": "2026-12-01T10:20:00Z"},
            {"event": "step", "run_id": "run-1", "step": 3, "timestamp": "2026-12-01T10:40:00Z"},
            {"event": "step", "run_id": "run-1", "step": 4, "timestamp": "2026-12-01T10:41:00Z"},
        ],
    }
    at = run_payload._aware_timestamp
    records = [
        (at("2026-12-01T10:10:00Z"), "r1", _response(5, 2)),
        (at("2026-12-01T10:30:00Z"), "r2", _response(5, 3)),
        (at("2026-12-01T10:31:00Z"), "r3", _response(0, 290, tokens=0)),
        (at("2026-12-01T10:50:00Z"), "r4", _response(4, 1)),
    ]

    steps, complete = run_payload.usage_by_step(records, manifest)

    assert complete is True
    assert {step: usage.get(REASONING) for step, usage in steps.items()} == {
        "unattributed": 0, "1": 2, "2": None, "3": 0, "4": 1,
    }
    assert REASONING not in run_payload._sum_usage(steps.values())
    assert run_payload._sum_usage(
        usage for step, usage in steps.items() if step != "2"
    )[REASONING] == 3


@pytest.mark.parametrize(
    "sums,reasoning",
    [
        pytest.param([(_response(5, 2),), ()], 2, id="an-empty-sum-leaves-a-count-standing"),
        pytest.param([(_response(5, 2),), (_response(0, 290, tokens=0),)], None,
                     id="a-vetoed-sum-with-no-output-still-vetoes"),
        pytest.param([(_response(5, 2),), (_response(4),)], None,
                     id="a-sum-without-a-count-vetoes"),
    ],
)
def test_a_sum_of_sums_keeps_every_veto(sums, reasoning):
    """A sum that lost the count is a map without the key, so summing it
    again (the payload total over its sessions, a snapshot over its
    rows) loses it too, even when it recorded no output."""
    inner = [run_payload._sum_usage(responses) for responses in sums]
    assert run_payload._sum_usage(inner).get(REASONING) == reasoning


def test_a_duplicate_session_is_ignored_without_a_row(run):
    payload, _, _ = run
    assert DUPLICATE not in {row["agent"] for row in payload["agent_usage"]}
    assert {"code": "duplicate_transcript_ignored", "agent": DUPLICATE} in payload["warnings"]


def test_a_sources_own_warning_codes_follow_the_assemblys(run):
    payload, _, _ = run
    assert payload["warnings"][-1] == {"code": "source_specific_code"}


_LONE_SEARCHES = ['rg -n foo src', 'grep -rn "a b" .', "git grep -n foo", "git -C sub grep foo"]


@pytest.mark.parametrize(
    "command,exit_code,output,expected",
    [
        *(pytest.param(command, 1, "", True, id=f"miss:{command}") for command in _LONE_SEARCHES),
        *(
            pytest.param(command, code, "", False, id=f"exit-{code}:{command}")
            for command in _LONE_SEARCHES
            for code in (0, 2, None)
        ),
        pytest.param("rg -n foo src", 1, " \n\t", True, id="whitespace-only-output"),
        pytest.param("rg -n foo src", 1, None, False, id="output-not-recorded"),
        pytest.param("rg -n foo src", 1, "rg: x: No such file or directory\n", False, id="output-says-why"),
        pytest.param("rg foo *.zzz", 1, "zsh:1: no matches found: *.zzz\n", False, id="zsh-glob-abort"),
        pytest.param('rg "a|b" src', 1, "", True, id="quoted-alternation"),
        pytest.param("rg 'foo(bar)' src", 1, "", True, id="quoted-parentheses"),
        pytest.param("rg foo | head", 1, "", False, id="pipe"),
        pytest.param("cd src && rg foo", 1, "", False, id="and-list"),
        pytest.param("rg foo; echo done", 1, "", False, id="sequence"),
        pytest.param("rg foo src 2>/dev/null", 1, "", False, id="redirection"),
        pytest.param("LC_ALL=C grep foo x", 1, "", False, id="environment-assignment"),
        pytest.param("rg foo $(cat list)", 1, "", False, id="unquoted-substitution"),
        pytest.param('rg "$(cat p)" src', 1, "", False, id="quoted-substitution"),
        pytest.param("rg `cat p` src", 1, "", False, id="unquoted-backticks"),
        pytest.param('rg "`cat p`" src', 1, "", False, id="quoted-backticks"),
        pytest.param('rg "|" src', 1, "", False, id="quoted-operator-unquotes-to-a-pipe-lower-bound"),
        pytest.param("rg 'foo src", 1, "", False, id="unbalanced-quote"),
        # shlex reads `$'\''` as `$` and an open quote, so the pipe hides in one word.
        pytest.param("grep $'\\'' a.txt | false #'", 1, "", False, id="ansi-c-quoting-hides-a-pipe"),
        pytest.param("rg $'a\\tb' src", 1, "", True, id="ansi-c-quoting-without-an-escaped-quote"),
        pytest.param("rg 'cost$' src", 1, "", True, id="end-of-line-anchor"),
        pytest.param("rg 'a$' 'b' src", 1, "", True, id="end-of-line-anchor-before-another-word"),
        pytest.param("rg '\\$' src", 1, "", True, id="escaped-dollar"),
        pytest.param("rg 'a$' 'it'\\''s' src", 1, "", False,
                     id="anchor-beside-an-escaped-quote-is-refused-lower-bound"),
        pytest.param("rg ${PATTERN} ~/src/{a,b}", 1, "", True, id="parameter-tilde-and-brace-expansion"),
        pytest.param("cat a.py", 1, "", False, id="not-a-search"),
        pytest.param("rg foo src\nrg bar src", 1, "", False, id="two-line-script"),
        pytest.param(None, 1, "", False, id="no-command"),
    ],
)
def test_a_lone_search_that_exits_1_and_prints_nothing_is_a_search_miss(command, exit_code, output, expected):
    assert run_payload._is_search_miss(command, exit_code, output) is expected


def test_a_base_module_from_another_directory_fails_the_readers_load(tmp_path, monkeypatch):
    """The reader imports its base modules by name, so a copy another
    checkout already loaded would answer; it must fail the exact-path load
    (which `measure.py` reports as unavailable transcripts) rather than
    measure with that copy's semantics. The stand-in carries every real
    name, so only the identity check can refuse it."""
    stand_in = types.ModuleType("run_payload")
    stand_in.__dict__.update(vars(run_payload))
    stand_in.__file__ = str(tmp_path / "other-checkout" / "run_payload.py")
    monkeypatch.setitem(sys.modules, "run_payload", stand_in)
    monkeypatch.setattr(sys, "path", sys.path.copy())
    reader = Path(run_payload.__file__).with_name("review_transcript.py")
    spec = importlib.util.spec_from_file_location("review_transcript_identity_probe", reader)

    # The guard's own wording, which Python's "cannot import name" never uses.
    with pytest.raises(ImportError, match=r"run_payload was loaded from \S*other-checkout"):
        spec.loader.exec_module(importlib.util.module_from_spec(spec))


PLUGIN_ROOT = Path(__file__).resolve().parents[2]


def _documented_allocations() -> list[str]:
    """Every allocator line the commands and skills, both hosts', tell an
    orchestrator to run."""
    paths = [*PLUGIN_ROOT.glob("commands/*.md"), *PLUGIN_ROOT.glob("skills/*/SKILL.md"),
             *PLUGIN_ROOT.glob("codex-skills/*/SKILL.md")]
    return [
        line.strip()
        for path in sorted(paths)
        for line in path.read_text(encoding="utf-8").splitlines()
        if "run_paths.py" in line and " allocate" in line
    ]


def test_every_documented_allocation_allocates_a_run():
    documented = _documented_allocations()

    # The review commands' `allocate` and the /pr-test skill's `allocate-pr-test`.
    assert len(documented) >= 9
    assert {"allocate", "allocate-pr-test"} <= {
        word for line in documented for word in line.replace('"', " ").split()
    }
    assert [line for line in documented if not run_payload._allocates_run(line)] == []


@pytest.mark.parametrize(
    "command,allocates",
    [
        # A substitution inside double quotes is one word to the tokenizer.
        pytest.param('OUTPUT_DIR="$(python3 /p/scripts/review/run_paths.py allocate --kind pr --target 7)"', True,
                     id="quoted-substitution"),
        pytest.param('cd /repo && OUTPUT_DIR=$(python3 /p/run_paths.py allocate --kind branch) && echo "$OUTPUT_DIR"',
                     True, id="inside-a-compound-command"),
        # The reviewer's reproduction: a search for the allocator after the run.
        pytest.param("rg 'run_paths.py allocate' README.md", False, id="quoted-mention"),
        pytest.param('grep -n "run_paths.py allocate-pr-test" docs/x.md', False, id="double-quoted-mention"),
        pytest.param("python3 /p/run_paths.py latest --kind pr", False, id="the-subcommand-that-allocates-nothing"),
        # A script handed to a shell is read as words, as a substitution is.
        pytest.param("bash -lc 'python3 /plugin/run_paths.py allocate-pr-test --target 123'", True,
                     id="script-of-a-shell"),
        pytest.param("""bash -c 'rg "run_paths.py allocate" README.md'""", False, id="quoted-mention-in-a-shell-script"),
        # Single quotes keep a `$(` literal: the shell searches for this text.
        pytest.param("""rg -F 'OUTPUT_DIR=$(python3 "/plugin/run_paths.py" "allocate")' docs/""", False,
                     id="substitution-inside-single-quotes"),
        pytest.param("python3 /p/run_paths.py allocated", False, id="a-longer-word"),
        # Unbalanced quote: unreadable, so the text match stands.
        pytest.param("python3 /p/run_paths.py allocate --target 'oops", True, id="untokenizable"),
        pytest.param("echo 'unclosed mention of run_paths.py", False, id="untokenizable-without-the-pattern"),
    ],
)
def test_a_command_allocates_a_run_by_its_shell_words(command, allocates):
    assert run_payload._allocates_run(command) is allocates
