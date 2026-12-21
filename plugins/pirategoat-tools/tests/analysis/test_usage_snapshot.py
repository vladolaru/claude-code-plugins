"""Deterministic tests for the durable token-usage snapshot CLI.

The snapshot is captured at pipeline finalize (step 11). At that moment
every SUBAGENT transcript is closed and completely measurable, while the
ORCHESTRATOR is measuring its own still-open session — so the two halves
carry independent availability labels and the orchestrator's can never
read "complete" from a capture-time run. A Codex run is measured from its
rollouts instead (`--codex-sessions-root`), and a run with nothing to
measure records that absence rather than zeros.
"""

from __future__ import annotations

import importlib.util
import json
import shutil
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from helpers.codex_rollout_lines import (
    child_started,
    event_line,
    item_line,
    meta_line,
    spawn_call,
    subagent_source,
    turn_started,
    usage_record,
    write_lines,
)
from review import run_paths
from review.pipeline_contract import _codex_task_name

TESTS_DIR = Path(__file__).resolve().parent.parent
PLUGIN_ROOT = TESTS_DIR.parent
SCRIPT_PATH = PLUGIN_ROOT / "scripts" / "analysis" / "usage_snapshot.py"

_spec = importlib.util.spec_from_file_location("usage_snapshot", SCRIPT_PATH)
_mod = importlib.util.module_from_spec(_spec)
with pytest.MonkeyPatch.context() as mp:
    mp.setattr(sys, "path", sys.path.copy())
    _spec.loader.exec_module(_mod)

main = _mod.main
SNAPSHOT_FILENAME = _mod.SNAPSHOT_FILENAME
# The MANIFEST's own schema (telemetry's `EVENT_SCHEMA`, currently 3) — a
# different number from `SNAPSHOT_SCHEMA` above, which stamps
# usage-snapshot.json instead. Read through the same exact-path contract
# seam usage_snapshot.py itself uses, so a future EVENT_SCHEMA bump can
# never leave this fixture silently stale the way a hardcoded literal did
# before `reproject_usage()`'s schema gate turned that staleness visible.
_MANIFEST_SCHEMA = _mod._TELEMETRY_CONTRACT.EVENT_SCHEMA

# Deliberately in the past: a capture-time snapshot synthesizes its window
# end from "now", so fixture entries must fall before it on any clock.
_START = datetime(2026, 7, 20, 10, 0, 0, tzinfo=timezone.utc)


# ---------------------------------------------------------------------------
# Fixture helpers — the session-directory shape the correlator reads.
# ---------------------------------------------------------------------------

def _at(entry: dict, seconds: int) -> dict:
    return {
        **entry,
        "timestamp": (_START + timedelta(seconds=seconds)).isoformat(),
    }


def _usage(input_tokens: int, output_tokens: int, create: int = 0,
           read: int = 0) -> dict:
    return {
        "input_tokens": input_tokens,
        "cache_creation_input_tokens": create,
        "cache_read_input_tokens": read,
        "output_tokens": output_tokens,
    }


def _assistant(*blocks: dict, usage: dict | None = None,
               model: str = "claude-sonnet-5") -> dict:
    message = {"role": "assistant", "model": model, "content": list(blocks)}
    if usage is not None:
        message["usage"] = usage
    return {"type": "assistant", "message": message}


def _reasoned(entry: dict, effort: str = "high", thinking: int = 1) -> dict:
    """An assistant entry that also records its effort and thinking tokens,
    as Claude Code writes both."""
    usage = entry["message"]["usage"]
    return {
        **entry,
        "effort": effort,
        "message": {**entry["message"], "usage": {**usage, "output_tokens_details": {"thinking_tokens": thinking}}},
    }


def _call(tool_id: str, name: str, **tool_input: object) -> dict:
    return {"type": "tool_use", "id": tool_id, "name": name, "input": tool_input}


def _result(tool_id: str, *, agent_id: str, model: str) -> dict:
    block = {
        "type": "tool_result",
        "tool_use_id": tool_id,
        "content": "ok",
        "is_error": False,
    }
    return {
        "type": "user",
        "message": {"role": "user", "content": [block]},
        "toolUseResult": {"agentId": agent_id, "resolvedModel": model},
    }


def _bootstrap_prompt(output_dir: Path, agent: str) -> str:
    return (
        "python3 /plugin/review/agent/bootstrap.py "
        f'--agent {agent} --range "base..head" --output-dir "{output_dir}"'
    )


def _write_jsonl(path: Path, entries: list[dict]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "\n".join(json.dumps(entry) for entry in entries) + "\n",
        encoding="utf-8",
    )
    return path


def _manifest(session_id, output_dir: Path, repo: Path, *,
              status: str = "running", ended_at: object = None,
              started: list[str] | None = None) -> dict:
    """A run manifest in the shape telemetry materializes."""
    return {
        "schema": _MANIFEST_SCHEMA,
        "status": status,
        "run": {
            "id": "run-1",
            "session_id": session_id,
            "plugin_version": "1.114.0",
            "mode": "pr",
            "repo_path": str(repo),
            "output_dir": str(output_dir),
            "started_at": _START.isoformat(),
            "ended_at": ended_at,
            "git": {},
        },
        "steps": [],
        "agents": {
            "started": [
                {"agent": agent} for agent in (started if started is not None
                                               else [])
            ],
            "completed": [],
            "incomplete": [],
        },
        "assignment": {"by_agent": {}},
        "outcome": {"summary": {}},
        "availability": {"pipeline": True, "transcript": False},
    }


class Run:
    """One seeded run directory plus its sessions root."""

    def __init__(self, out: Path, sessions: Path, manifest_path: Path):
        self.out = out
        self.sessions = sessions
        self.manifest_path = manifest_path

    def snapshot(self) -> dict:
        return json.loads(
            run_paths.artifact_path(self.out, "usage_snapshot").read_text()
        )


def _seed_run(tmp_path: Path, manifest: dict, *, session_id_in_config=None,
              write_marker: bool = True, write_manifest: bool = True,
              config_host: str = "claude") -> Run:
    out = tmp_path / "run"
    out.mkdir(exist_ok=True)
    logs = tmp_path / "logs"
    logs.mkdir(exist_ok=True)
    log_path = logs / "review.jsonl"
    log_path.write_text("", encoding="utf-8")
    manifest_path = logs / "review.manifest.json"
    if write_marker:
        marker = run_paths.artifact_path(out, "telemetry_log_path")
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.write_text(str(log_path), encoding="utf-8")
    if write_manifest:
        manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    config = {"mode": "pr", "host": config_host, "interactive": True}
    if session_id_in_config is not None:
        config["session_id"] = session_id_in_config
    run_paths.artifact_path(out, "run_config").write_text(
        json.dumps(config), encoding="utf-8"
    )
    return Run(out, tmp_path / "sessions", manifest_path)


def _seed_two_agent_run(
    tmp_path: Path, *, second_agent="code-reviewer",
    second_orchestrator_model="claude-sonnet-5", reasoned: bool = False,
    **manifest_kwargs
) -> Run:
    """A session that dispatched two closed reviewers on two models; with
    `reasoned`, every response also records its effort and thinking tokens."""
    mark = _reasoned if reasoned else (lambda entry: entry)
    out = tmp_path / "run"
    out.mkdir(exist_ok=True)
    sessions = tmp_path / "sessions"
    session_id = "session-1"
    entries = [
        _at(mark(_assistant(
            _call("d-1", "Agent",
                  prompt=_bootstrap_prompt(out, "security-reviewer"),
                  subagent_type="security-reviewer"),
            usage=_usage(10, 20),
        )), 10),
        _at(_result("d-1", agent_id="agent-aaa", model="claude-sonnet-5"), 11),
        _at(mark(_assistant(
            _call("d-2", "Agent",
                  prompt=_bootstrap_prompt(out, second_agent),
                  subagent_type=second_agent),
            usage=_usage(5, 7), model=second_orchestrator_model,
        )), 12),
        _at(_result("d-2", agent_id="agent-bbb",
                    model="claude-opus-5[1m]"), 13),
    ]
    _write_jsonl(sessions / f"{session_id}.jsonl", entries)
    _write_jsonl(
        sessions / session_id / "subagents" / "agent-aaa.jsonl",
        [_at(mark(_assistant(usage=_usage(100, 3, create=50, read=200))), 14)],
    )
    _write_jsonl(
        sessions / session_id / "subagents" / "agent-bbb.jsonl",
        [_at(mark(_assistant(usage=_usage(400, 9, create=10, read=90),
                             model="claude-opus-5")), 15)],
    )
    manifest = _manifest(
        session_id, out, tmp_path,
        started=["security-reviewer", second_agent],
        **manifest_kwargs,
    )
    return _seed_run(tmp_path, manifest)


def _run_cli(run: Run, *extra: str) -> int:
    return main([
        "--output-dir", str(run.out),
        "--sessions-root", str(run.sessions),
        *extra,
    ])


# ---------------------------------------------------------------------------
# Codex: the orchestrator's rollout and one rollout per child, laid out the
# way Codex lays out `~/.codex/sessions` (`YYYY/MM/DD/rollout-*.jsonl`).
# ---------------------------------------------------------------------------

CODEX_THREAD = "019b4a5c-0000-7000-8000-00000000abcd"
# Three distinct names, so each map shows which model it is keyed by: the
# orchestrator's records, the spawn of each child, and a child's records.
CODEX_ORCHESTRATOR_MODEL = "gpt-6.4-orbit"
CODEX_SPAWN_MODELS = {"security-reviewer": "gpt-6.2-nova", "code-reviewer": "gpt-6.3-astra"}
CODEX_CHILD_RECORD_MODEL = "gpt-6.1-pebble"
CODEX_CHILD_RESPONSES = {"security-reviewer": 2, "code-reviewer": 1}
# One default record (`usage_record`) mapped by the Codex source.
ONE_CODEX_RESPONSE = {
    "input_tokens": 20,
    "cache_creation_input_tokens": 0,
    "cache_read_input_tokens": 80,
    "effective_input_tokens": 100,
    "output_tokens": 7,
    "reasoning_output_tokens": 3,
}


def _codex_time(seconds: int) -> str:
    return (_START + timedelta(seconds=seconds)).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def _times(usage: dict, count: int) -> dict:
    """`count` responses of `usage`, summed: the sum of none carries a
    reasoning count of 0, since it spent no output."""
    return {key: value * count for key, value in usage.items()}


def _codex_child_id(number: int) -> str:
    return f"019b4a5c-0000-7000-8000-0000000c{number:04d}"


def _codex_turn_context(seconds: int, effort: str) -> str:
    """The `turn_context` a turn writes after its `task_started`."""
    return json.dumps({
        "timestamp": _codex_time(seconds), "type": "turn_context",
        "payload": {"model": CODEX_ORCHESTRATOR_MODEL, "multi_agent_version": "v2", "effort": effort},
    })


def _write_codex_run(root: Path, out: Path, thread: str = CODEX_THREAD, nested: bool = False) -> None:
    """The orchestrator thread `thread`, which spawns both reviewers of
    `CODEX_SPAWN_MODELS` under this run's task names, and their rollouts;
    each child ends its one turn with an error token. With `nested`, the
    first child starts a child of its own, whose rollout is not read."""
    day = root / f"{_START:%Y/%m/%d}"
    day.mkdir(parents=True, exist_ok=True)
    tag = run_paths.run_tag(out)
    lines = [
        meta_line(_codex_time(-60), id=thread, session_id=thread, history_mode="paginated"),
        json.dumps({
            "timestamp": _codex_time(-59), "type": "turn_context",
            "payload": {"model": CODEX_ORCHESTRATOR_MODEL, "multi_agent_version": "v2"},
        }),
        turn_started("turn-1", timestamp=_codex_time(-5)),
        _codex_turn_context(-5, "high"),
        json.dumps(usage_record("resp-1", timestamp=_codex_time(1), model=CODEX_ORCHESTRATOR_MODEL)),
    ]
    for number, agent in enumerate(CODEX_SPAWN_MODELS, 1):
        task = _codex_task_name(agent, tag)
        child = _codex_child_id(number)
        lines += [
            spawn_call(task, _codex_time(10 + number), call_id=f"call-{number}"),
            child_started(child, f"/root/{task}", CODEX_SPAWN_MODELS[agent], _codex_time(10 + number)),
        ]
        child_lines = [
            meta_line(
                _codex_time(10 + number), id=child, session_id=thread, history_mode="paginated",
                source=subagent_source(role=None, agent_path=f"/root/{task}", parent_thread_id=thread),
            ),
            turn_started("child-turn", initiating_agent_path="/root", parent_turn_id="turn-1",
                         timestamp=_codex_time(12 + number)),
            _codex_turn_context(12 + number, "medium"),
            # A failing command, so both hosts' failure rows are compared.
            item_line("CommandExecution", timestamp=_codex_time(13 + number),
                      command=["/bin/zsh", "-lc", "false"], cwd="/work/repo",
                      aggregated_output="boom", exit_code=1),
        ]
        if nested and number == 1:
            child_lines.append(child_started(_codex_child_id(9), f"/root/{task}/helper",
                                             CODEX_SPAWN_MODELS[agent], _codex_time(14)))
        child_lines += [
            json.dumps(usage_record(f"{agent}-resp-{index}", timestamp=_codex_time(20 + index),
                                    model=CODEX_CHILD_RECORD_MODEL))
            for index in range(CODEX_CHILD_RESPONSES[agent])
        ]
        child_lines.append(event_line(
            "task_complete", timestamp=_codex_time(30), turn_id="child-turn",
            error={"codex_error_info": "usage_limit_exceeded"},
        ))
        write_lines(day / f"rollout-2026-07-20T10-00-1{number}-{child}.jsonl", child_lines)
    lines += [
        json.dumps(usage_record("resp-2", timestamp=_codex_time(40), model=CODEX_ORCHESTRATOR_MODEL)),
        event_line("task_complete", timestamp=_codex_time(50), turn_id="turn-1"),
    ]
    write_lines(day / f"rollout-2026-07-20T09-59-00-{thread}.jsonl", lines)


def _seed_codex_run(tmp_path: Path, *, manifest_host: str | None = "codex",
                    config_host: str = "codex", rollouts: bool = True, nested: bool = False,
                    **manifest_kwargs) -> tuple[Run, Path]:
    """A Codex run directory and its sessions root (empty without `rollouts`)."""
    out = tmp_path / "run"
    out.mkdir(exist_ok=True)
    codex_root = tmp_path / "codex-sessions"
    codex_root.mkdir()
    if rollouts:
        _write_codex_run(codex_root, out, nested=nested)
    manifest = _manifest(CODEX_THREAD, out, tmp_path, started=list(CODEX_SPAWN_MODELS), **manifest_kwargs)
    if manifest_host is not None:
        manifest["run"]["host"] = manifest_host
    return _seed_run(tmp_path, manifest, config_host=config_host), codex_root


def _stdout_snapshot(run: Run, codex_root: Path, capsys) -> dict:
    assert _run_cli(run, "--codex-sessions-root", str(codex_root), "--stdout") == 0
    return json.loads(capsys.readouterr().out)


class TestCodexRun:
    """A run on Codex is measured from its rollouts, like a run on Claude
    Code from its transcripts."""

    @pytest.mark.parametrize(
        "manifest_host",
        [
            pytest.param("codex", id="manifest-records-the-host"),
            # A run before `run.host` existed: only its run config says Codex.
            pytest.param(None, id="run-config-records-the-host"),
        ],
    )
    def test_each_child_is_a_row_keyed_by_its_spawns_model(self, tmp_path, capsys, manifest_host):
        run, codex_root = _seed_codex_run(tmp_path, manifest_host=manifest_host)

        snapshot = _stdout_snapshot(run, codex_root, capsys)

        assert snapshot["availability"]["subagents"] == "complete"
        assert snapshot["reason"] is None
        assert {
            row["agent"]: (row["model"], row["usage"]) for row in snapshot["subagent_usage"]
        } == {
            agent: (CODEX_SPAWN_MODELS[agent], _times(ONE_CODEX_RESPONSE, CODEX_CHILD_RESPONSES[agent]))
            for agent in CODEX_SPAWN_MODELS
        }
        assert snapshot["usage_by_model"] == {
            CODEX_SPAWN_MODELS[agent]: _times(ONE_CODEX_RESPONSE, CODEX_CHILD_RESPONSES[agent])
            for agent in CODEX_SPAWN_MODELS
        }
        for field, total in snapshot["subagent_totals"].items():
            assert sum(bucket[field] for bucket in snapshot["usage_by_model"].values()) == total
        assert snapshot["orchestrator_usage_by_model"] == {
            CODEX_ORCHESTRATOR_MODEL: _times(ONE_CODEX_RESPONSE, 2)
        }

    @pytest.mark.parametrize(
        "nested, subagents, usage",
        [
            pytest.param(False, "complete", "complete", id="every-child-measured"),
            # The child's own children spent tokens no row holds.
            pytest.param(True, "partial", "partial", id="a-child-spawned-its-own"),
        ],
    )
    def test_a_child_that_spawned_its_own_is_partial_in_both_measurements(
        self, tmp_path, capsys, nested, subagents, usage
    ):
        """The snapshot and the live metrics read one fact, so a total that
        misses a nested child never enters the complete cohort."""
        run, codex_root = _seed_codex_run(
            tmp_path, nested=nested, status="complete", ended_at=_codex_time(60).replace(".000Z", "+00:00"),
        )

        snapshot = _stdout_snapshot(run, codex_root, capsys)
        measured = _mod.measure_run(
            json.loads(run.manifest_path.read_text()), run.sessions, _mod.DEFAULT_REGISTRY,
            codex_sessions_root=codex_root,
        )

        assert snapshot["availability"]["subagents"] == subagents
        assert measured["metric_availability"]["usage"] == usage

    def test_a_run_whose_rollout_is_not_found_is_missing_with_its_reason(self, tmp_path, capsys):
        run, codex_root = _seed_codex_run(tmp_path, rollouts=False)

        snapshot = _stdout_snapshot(run, codex_root, capsys)

        assert snapshot["availability"] == {"subagents": "missing", "orchestrator": "missing"}
        assert snapshot["reason"] == "rollout_not_found"

    def test_a_claude_code_run_is_not_looked_for_under_the_codex_root(self, tmp_path, capsys):
        """A run with no recorded host is a Claude Code run, measured as
        before even when a rollout of the same id sits under the Codex root."""
        run = _seed_two_agent_run(tmp_path)
        empty_root = tmp_path / "no-codex"
        empty_root.mkdir()
        planted_root = tmp_path / "codex-sessions"
        _write_codex_run(planted_root, run.out, thread="session-1")
        manifest = json.loads(run.manifest_path.read_text())
        assert "host" not in manifest["run"]

        baseline = _stdout_snapshot(run, empty_root, capsys)
        planted = _stdout_snapshot(run, planted_root, capsys)

        for key in ("availability", "subagent_usage", "usage_by_model", "orchestrator_usage"):
            assert planted[key] == baseline[key]
        assert set(planted["usage_by_model"]) == {"claude-sonnet-5", "claude-opus-5[1m]"}


def _shape(value: object, data_keyed: frozenset[str], name: str = "") -> object:
    """The key structure of a payload: a dict's keys, recursively, with the
    maps in `data_keyed` (keyed by a model, a step or a stop reason, not by
    the payload's schema) folded into one `*` entry, and a list as the
    merged shape of its items."""
    if isinstance(value, dict):
        if name in data_keyed:
            return {"*": _merge([_shape(item, data_keyed) for item in value.values()])}
        return {key: _shape(item, data_keyed, key) for key, item in value.items()}
    if isinstance(value, list):
        return [_merge([_shape(item, data_keyed) for item in value])]
    return None


def _merge(shapes: list[object]) -> object:
    dicts = [shape for shape in shapes if isinstance(shape, dict)]
    if not dicts:
        return None
    keys = {key for shape in dicts for key in shape}
    return {key: _merge([shape[key] for shape in dicts if key in shape]) for key in keys}


def test_both_hosts_measure_a_run_into_the_same_keys(tmp_path):
    """A reader of the measured payload cannot tell the host from its keys:
    every level matches, an agent's row, its termination, its effort, the
    reasoning count in every usage map and the failure rows included."""
    (tmp_path / "claude").mkdir()
    (tmp_path / "codex").mkdir()
    claude_run = _seed_two_agent_run(tmp_path / "claude", reasoned=True)
    with (claude_run.sessions / "session-1" / "subagents" / "agent-aaa.jsonl").open("a") as transcript:
        failing = _at(_reasoned(_assistant(_call("b-1", "Bash", command="false"), usage=_usage(1, 1))), 16)
        failed = _at({
            "type": "user", "toolUseResult": "Error: Exit code 1\nboom",
            "message": {"role": "user", "content": [
                {"type": "tool_result", "tool_use_id": "b-1", "content": "Exit code 1\nboom", "is_error": True},
            ]},
        }, 16)
        ended = _at(_reasoned(_assistant(usage=_usage(1, 1))), 16)
        ended["message"]["stop_reason"] = "end_turn"
        # A synthetic API-error entry, as Claude Code writes it: no output and
        # no thinking count, which leaves the session's count standing.
        api_error = _at({
            "type": "assistant", "isApiErrorMessage": True, "apiErrorStatus": 529, "error": "overloaded",
            "message": {"role": "assistant", "model": "<synthetic>", "stop_reason": "stop_sequence",
                        "content": [], "usage": _usage(0, 0)},
        }, 17)
        transcript.write("".join(json.dumps(entry) + "\n" for entry in (failing, failed, ended, api_error)))
    codex_run, codex_root = _seed_codex_run(tmp_path / "codex")

    measured = {
        host: _mod.measure_run(
            json.loads(run.manifest_path.read_text()), run.sessions, _mod.DEFAULT_REGISTRY,
            codex_sessions_root=codex_root,
        )["transcript"]
        for host, run in (("claude", claude_run), ("codex", codex_run))
    }

    for host, transcript in measured.items():
        assert transcript["available"] is True, host
        first_row = transcript["agent_usage"][0]
        assert first_row["available"] and first_row["termination"]["api_errors"], host
        assert transcript["tool_failures"], host
        assert "reasoning_output_tokens" in transcript["usage"], host
        assert first_row["effort"] is not None and transcript["orchestrator_effort"] == "high", host
    data_keyed = frozenset({"orchestrator_usage_by_model", "orchestrator_usage_by_step", "stop_reasons"})
    assert _shape(measured["codex"], data_keyed) == _shape(measured["claude"], data_keyed)


# ---------------------------------------------------------------------------
# Availability labels — the feature's whole point.
# ---------------------------------------------------------------------------

class TestRowsCarryEvidenceCounts:
    def _snapshot(self, rows):
        return _mod._build_snapshot(
            {"transcript": {
                "available": True, "agent_usage": rows,
                "correlation": {"expected_count": len(rows)},
                "warnings": [], "orchestrator_usage_by_step": {},
                "completeness": {"orchestrator_data": True},
            }},
            "2026-09-05T00:00:00+00:00",
            {"started_at": None, "ended_at": None, "closed": False},
        )

    def test_tool_calls_and_repository_reads_ride_on_each_row(self):
        snapshot = self._snapshot([
            {"agent": "review-reconciliator", "model": "m", "available": True,
             "usage": _usage(1, 2), "tool_calls": 7, "repository_reads": 0},
            {"agent": "security-reviewer", "model": "m", "available": True,
             "usage": _usage(1, 2), "tool_calls": 12, "repository_reads": 4},
        ])
        rows = {row["agent"]: row for row in snapshot["subagent_usage"]}
        assert rows["review-reconciliator"]["tool_calls"] == 7
        assert rows["review-reconciliator"]["repository_reads"] == 0
        assert rows["security-reviewer"]["repository_reads"] == 4

    def test_scoped_diff_and_in_scope_read_counts_ride_on_each_row(self):
        snapshot = self._snapshot([
            {"agent": "security-reviewer", "model": "m", "available": True,
             "usage": _usage(1, 2), "tool_calls": 12, "repository_reads": 4,
             "patch_lines": 120, "patch_lines_read": 118, "in_scope_reads": 3},
        ])
        [row] = snapshot["subagent_usage"]
        assert (row["patch_lines"], row["patch_lines_read"], row["in_scope_reads"]) == (120, 118, 3)

    def test_effort_and_reasoning_ride_on_each_row_and_their_sums(self):
        """A sum holds the reasoning count only when every map summed into it
        carried one: the model whose row lacks it loses it, the others keep
        theirs, and the orchestrator's comes from its steps, among them a
        step with no response, whose count is 0."""
        def reasoned(output, reasoning=None):
            usage = {**_usage(1, output), "effective_input_tokens": 1}
            if reasoning is not None:
                usage["reasoning_output_tokens"] = reasoning
            return usage

        rows = [
            {"agent": "security-reviewer", "model": "a", "available": True, "effort": "high",
             "usage": reasoned(9, 4), "tool_calls": 1},
            {"agent": "code-reviewer", "model": "a", "available": True, "effort": "mixed",
             "usage": reasoned(5, 2), "tool_calls": 1},
            {"agent": "critic", "model": "b", "available": True, "effort": None,
             "usage": reasoned(3), "tool_calls": 1},
        ]
        snapshot = _mod._build_snapshot(
            {"transcript": {
                "available": True, "agent_usage": rows, "orchestrator_effort": "xhigh",
                "correlation": {"expected_count": 3}, "warnings": [],
                "orchestrator_usage_by_step": {
                    "unattributed": {
                        **_usage(0, 0), "effective_input_tokens": 0, "reasoning_output_tokens": 0,
                    },
                    "1": reasoned(6, 1), "2": reasoned(2, 2),
                },
                "completeness": {"orchestrator_data": True},
            }},
            "2026-09-05T00:00:00+00:00",
            {"started_at": None, "ended_at": None, "closed": False},
        )

        assert [(row["agent"], row["effort"]) for row in snapshot["subagent_usage"]] == [
            ("security-reviewer", "high"), ("code-reviewer", "mixed"), ("critic", None),
        ]
        assert snapshot["orchestrator_effort"] == "xhigh"
        assert snapshot["usage_by_model"]["a"]["reasoning_output_tokens"] == 6
        assert "reasoning_output_tokens" not in snapshot["usage_by_model"]["b"]
        assert "reasoning_output_tokens" not in snapshot["subagent_totals"]
        assert snapshot["subagent_totals"]["output_tokens"] == 17
        assert snapshot["orchestrator_usage"]["reasoning_output_tokens"] == 3

    @pytest.mark.parametrize(
        "value",
        [
            True,  # bool is technically an int in Python but is rejected explicitly
            -1,  # negative
            "2",  # not an int at all (None and 1.5 fail the same not-int clause)
        ],
    )
    def test_invalid_counts_report_none_not_zero(self, value):
        [row] = self._snapshot([
            {"agent": "security-reviewer", "available": True,
             "usage": _usage(1, 2), "tool_calls": value,
             "repository_reads": value, "patch_lines": value,
             "patch_lines_read": value, "in_scope_reads": value},
        ])["subagent_usage"]
        assert row["tool_calls"] is None
        assert row["repository_reads"] is None
        assert row["patch_lines"] is None
        assert row["patch_lines_read"] is None
        assert row["in_scope_reads"] is None


@pytest.mark.parametrize(
    "recorded",
    [
        pytest.param(True, id="with-effort-and-reasoning"),
        pytest.param(False, id="a-snapshot-written-before-effort-and-reasoning"),
    ],
)
def test_the_manifest_and_its_reader_keep_a_snapshots_effort_and_reasoning(tmp_path, recorded):
    """A snapshot's effort tokens and reasoning counts reach the manifest
    section and survive its reader; a snapshot written before either key
    existed is still read whole, its efforts unrecorded."""
    usage = {**_usage(4, 9, create=1, read=2), "effective_input_tokens": 7}
    if recorded:
        usage["reasoning_output_tokens"] = 5
    row = {"agent": "security-reviewer", "model": "claude-sonnet-5", "usage": usage, "tool_calls": 3}
    snapshot = {
        "schema": 1, "captured_at": "2026-09-05T00:00:00+00:00",
        "window": {"started_at": None, "ended_at": None, "closed": True},
        "availability": {"subagents": "complete", "orchestrator": "complete"}, "reason": None,
        "agents_measured": {"measured": 1, "expected": 1},
        "subagent_usage": [{**row, "effort": "high"} if recorded else row],
        "subagent_totals": usage, "usage_by_model": {"claude-sonnet-5": usage},
        "orchestrator_usage": usage, "orchestrator_usage_by_model": {"claude-sonnet-5": usage},
    }
    if recorded:
        snapshot["orchestrator_effort"] = "medium"
    path = run_paths.artifact_path(tmp_path, "usage_snapshot")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(snapshot), encoding="utf-8")

    section = _mod._MANIFEST_SECTIONS_CONTRACT.build_usage_manifest(str(tmp_path))
    read_back = importlib.import_module("review_metrics.sanitize")._sanitize_usage_snapshot(section)

    for view in (section, read_back):
        [agent_row] = view["by_agent"]
        assert (agent_row["usage"], agent_row["effort"]) == (usage, "high" if recorded else None)
        assert view["orchestrator_effort"] == ("medium" if recorded else None)
        assert (view["subagent_totals"], view["orchestrator_usage"]) == (usage, usage)
        assert view["usage_by_model"] == view["orchestrator_usage_by_model"] == {"claude-sonnet-5": usage}


class TestStdoutMode:
    def test_stdout_prints_the_snapshot_and_writes_nothing(self, tmp_path, capsys):
        run = _seed_two_agent_run(tmp_path)
        manifest_before = run.manifest_path.read_bytes()
        assert _run_cli(run, "--stdout") == 0
        snapshot = json.loads(capsys.readouterr().out)
        assert snapshot["schema"] == 1
        assert all(row["repository_reads"] == 0 for row in snapshot["subagent_usage"])
        assert not run_paths.artifact_path(run.out, "usage_snapshot").exists()
        assert run.manifest_path.read_bytes() == manifest_before

    def test_stdout_returns_candidate_without_comparing_existing_snapshot(
        self, tmp_path, capsys
    ):
        """--stdout always prints the fresh measurement, even one that ranks
        below the snapshot already on disk — the monotonic no-downgrade
        guard applies only on the write path (TestMonotonicNoDowngrade).

        Reached without a monkeypatch: write once with a closed manifest
        (subagents and orchestrator both "complete"), then point --stdout at
        the empty "gone/" sessions root the monotonic tests use, as if the
        transcripts had since rotated out — a fresh, lower-ranked candidate.
        """
        run = _seed_two_agent_run(tmp_path)
        _close_manifest(run)
        assert _run_cli(run) == 0
        capsys.readouterr()
        snapshot_path = run_paths.artifact_path(run.out, "usage_snapshot")
        before = snapshot_path.read_bytes()
        manifest_before = run.manifest_path.read_bytes()
        assert json.loads(before)["availability"] == {
            "subagents": "complete", "orchestrator": "complete",
        }

        empty_sessions = tmp_path / "gone"
        empty_sessions.mkdir()
        exit_code = main([
            "--output-dir", str(run.out),
            "--sessions-root", str(empty_sessions),
            "--stdout",
        ])

        assert exit_code == 0
        candidate = json.loads(capsys.readouterr().out)
        assert candidate["availability"] == {
            "subagents": "missing", "orchestrator": "missing",
        }
        assert snapshot_path.read_bytes() == before
        assert run.manifest_path.read_bytes() == manifest_before


class TestAvailabilityLabels:
    """Two halves, measured and labelled independently."""

    def test_closed_subagents_read_complete_under_a_running_manifest(
        self, tmp_path
    ):
        """Step 11's structural fact: reviewers are done, the run is not."""
        run = _seed_two_agent_run(tmp_path)

        assert _run_cli(run) == 0
        snapshot = run.snapshot()

        assert snapshot["availability"]["subagents"] == "complete"
        assert snapshot["agents_measured"] == {"measured": 2, "expected": 2}

    def test_orchestrator_is_never_complete_at_capture_time(self, tmp_path):
        """It is measuring its own still-open session — partial by
        construction. A capture that claimed "complete" here would put a
        truncated number into a complete-cohort denominator."""
        run = _seed_two_agent_run(tmp_path)

        _run_cli(run)

        assert run.snapshot()["availability"]["orchestrator"] == "partial"
        assert run.snapshot()["window"]["closed"] is False

    def test_substituted_window_cannot_warrant_complete(self, tmp_path):
        """A settled status is not the same fact as a recorded end.

        Here the manifest calls itself complete but recorded no
        `ended_at`, so the capture still SUBSTITUTES its own instant as
        the window bound. Every other case masks this: while the status
        is "running" the enrichment's own `run_settled` gate already
        forces `orchestrator_data` false, so dropping the `window_closed`
        conjunct changes nothing there. This is the one shape where the
        guard is the only thing standing between a substituted bound and
        a completeness claim.
        """
        run = _seed_two_agent_run(tmp_path, status="complete")

        _run_cli(run)
        snapshot = run.snapshot()

        assert snapshot["window"]["closed"] is False
        assert snapshot["availability"]["orchestrator"] == "partial"

    def test_settled_run_can_upgrade_the_orchestrator_half(self, tmp_path):
        """A post-close re-run measures a window that is actually closed."""
        run = _seed_two_agent_run(
            tmp_path,
            status="complete",
            ended_at=(_START + timedelta(seconds=60)).isoformat(),
        )

        _run_cli(run)
        snapshot = run.snapshot()

        assert snapshot["window"]["closed"] is True
        assert snapshot["availability"]["orchestrator"] == "complete"

    def test_uncorrelated_expected_agent_downgrades_subagents(self, tmp_path):
        """An agent the manifest started but the session never resolved is
        missing evidence — the measured total covers fewer agents than the
        run had, and the label has to say so."""
        run = _seed_two_agent_run(tmp_path)
        manifest = json.loads(run.manifest_path.read_text())
        manifest["agents"]["started"].append({"agent": "reliability-reviewer"})
        run.manifest_path.write_text(json.dumps(manifest))

        _run_cli(run)
        snapshot = run.snapshot()

        assert snapshot["availability"]["subagents"] == "partial"
        assert snapshot["agents_measured"] == {"measured": 2, "expected": 3}

    def test_readable_session_with_no_agents_is_missing_not_complete(
        self, tmp_path
    ):
        """Zero measured agents is an absence, whatever the session said.

        The transcript here is perfectly readable — it just carries no
        dispatch this run can claim. Reading "nothing to correct" as
        "completely measured" would put a zero-token run into a
        complete-cohort denominator.
        """
        sessions = tmp_path / "sessions"
        _write_jsonl(
            sessions / "empty-session.jsonl",
            [_at(_assistant(usage=_usage(10, 20)), 10)],
        )
        run = _seed_run(tmp_path, _manifest(
            "empty-session", tmp_path / "run", tmp_path, started=[],
        ))

        _run_cli(run)
        snapshot = run.snapshot()

        assert snapshot["availability"]["subagents"] == "missing"
        assert snapshot["subagent_totals"] is None
        assert snapshot["usage_by_model"] is None
        assert snapshot["agents_measured"] == {"measured": 0, "expected": 0}
        # The orchestrator half is independent and was observed.
        assert snapshot["availability"]["orchestrator"] == "partial"

    def test_damaged_subagent_transcript_downgrades_subagents(self, tmp_path, capsys):
        """A parse gap in one reviewer's transcript is damaged evidence.

        Only one direction is pinned here: which of the two agents is
        damaged is a row-isolation detail, not a distinct code path. The
        --stdout writes-nothing contract this scenario also exercises is
        pinned once, in TestStdoutMode.
        """
        run = _seed_two_agent_run(tmp_path, second_agent="review-reconciliator")
        transcript = run.sessions / "session-1" / "subagents" / "agent-aaa.jsonl"
        transcript.write_text(
            transcript.read_text() + "{not json\n", encoding="utf-8"
        )

        assert _run_cli(run, "--stdout") == 0
        snapshot = json.loads(capsys.readouterr().out)
        rows = {row["agent"]: row for row in snapshot["subagent_usage"]}
        assert rows["security-reviewer"]["repository_reads"] is None
        assert rows["review-reconciliator"]["repository_reads"] == 0
        assert rows["security-reviewer"]["usage"]["output_tokens"] == 3
        assert rows["review-reconciliator"]["usage"]["output_tokens"] == 9

        assert _run_cli(run) == 0

        assert run.snapshot()["availability"]["subagents"] == "partial"

    def test_unresolved_tool_calls_do_not_downgrade_the_subagent_half(self):
        """Tool evidence and token usage are separate channels.

        `agent_transcript_unresolved_calls` says a tool call's result could
        not be classified. Token usage comes from the messages' own `usage`
        records, guarded by `agent_transcript_usage_missing` and by the
        analyzer's `usage_valid`/`usage_observed`. A reviewer whose usage
        was fully measured must still read `complete`.
        """
        assert "agent_transcript_unresolved_calls" not in (
            _mod._SUBAGENT_EVIDENCE_WARNINGS
        )
        assert _mod._subagent_availability(
            2, 2, {"agent_transcript_unresolved_calls"}
        ) == "complete"

def _absent_session_file_run(tmp_path):
    """A session id whose transcript is not on this machine."""
    manifest = _manifest("nowhere", tmp_path / "run", tmp_path)
    run = _seed_run(tmp_path, manifest)
    (tmp_path / "sessions").mkdir(exist_ok=True)
    return run


def _absent_manifest_run(tmp_path):
    """No telemetry for this run — nothing to bound a window with."""
    return _seed_run(
        tmp_path, _manifest("x", tmp_path / "run", tmp_path),
        write_manifest=False,
    )


def _malformed_manifest_run(tmp_path):
    """Damaged telemetry must not crash the capture, and must not be
    reported as a measurement either."""
    run = _seed_run(tmp_path, _manifest("x", tmp_path / "run", tmp_path))
    run.manifest_path.write_text("[]", encoding="utf-8")
    return run


class TestRecordedAbsence:
    """An absent measurement is never a measured zero."""

    def test_codex_run_without_a_session_records_missing(self, tmp_path):
        """A Codex run with no session id cannot find its rollout. The
        artifact still lands, because "we tried and there was nothing"
        differs from an older run that never tried."""
        manifest = _manifest(None, tmp_path / "run", tmp_path)
        manifest["run"]["host"] = "codex"
        run = _seed_run(tmp_path, manifest, config_host="codex")
        codex_root = tmp_path / "codex-sessions"
        codex_root.mkdir()

        assert _run_cli(run, "--codex-sessions-root", str(codex_root)) == 0
        snapshot = run.snapshot()

        assert snapshot["availability"] == {
            "subagents": "missing", "orchestrator": "missing",
        }
        assert snapshot["subagent_totals"] is None
        assert snapshot["orchestrator_usage"] is None
        assert snapshot["orchestrator_usage_by_model"] is None
        assert snapshot["usage_by_model"] is None
        assert snapshot["subagent_usage"] == []
        assert snapshot["agents_measured"] == {"measured": 0, "expected": None}
        assert snapshot["reason"] == "missing_session_id"

    @pytest.mark.parametrize(
        "build_run",
        [_absent_session_file_run, _absent_manifest_run, _malformed_manifest_run],
        ids=["absent-session-file", "absent-manifest", "malformed-manifest"],
    )
    def test_absence_records_missing(self, tmp_path, build_run):
        run = build_run(tmp_path)

        assert _run_cli(run) == 0

        assert run.snapshot()["availability"] == {
            "subagents": "missing", "orchestrator": "missing",
        }

    def test_run_config_supplies_a_session_the_manifest_lacks(self, tmp_path):
        """The run's own config is the honest fallback identity."""
        run = _seed_two_agent_run(tmp_path)
        manifest = json.loads(run.manifest_path.read_text())
        manifest["run"]["session_id"] = None
        run.manifest_path.write_text(json.dumps(manifest))
        config_path = run_paths.artifact_path(run.out, "run_config")
        config = json.loads(config_path.read_text())
        config["session_id"] = "session-1"
        config_path.write_text(json.dumps(config))

        _run_cli(run)

        assert run.snapshot()["availability"]["subagents"] == "complete"


class TestTotals:
    """The numbers, and the invariant that keeps them readable."""

    def test_subagent_totals_sum_only_subagent_transcripts(self, tmp_path):
        run = _seed_two_agent_run(tmp_path)

        _run_cli(run)
        totals = run.snapshot()["subagent_totals"]

        assert totals["output_tokens"] == 3 + 9
        assert totals["input_tokens"] == 100 + 400
        assert totals["cache_creation_input_tokens"] == 50 + 10
        assert totals["cache_read_input_tokens"] == 200 + 90
        assert totals["effective_input_tokens"] == (
            100 + 50 + 200 + 400 + 10 + 90
        )

    def test_orchestrator_usage_excludes_subagents(self, tmp_path):
        run = _seed_two_agent_run(tmp_path)

        _run_cli(run)
        orchestrator = run.snapshot()["orchestrator_usage"]

        assert orchestrator["output_tokens"] == 20 + 7
        assert orchestrator["input_tokens"] == 10 + 5

    def test_orchestrator_usage_is_split_by_the_model_each_response_reports(
        self, tmp_path
    ):
        """The orchestrator is not dispatched, so no envelope names its
        model: the model each response reports is the only record, and a
        `/model` switch in the middle of a run shows as a second key."""
        run = _seed_two_agent_run(
            tmp_path, second_orchestrator_model="claude-opus-5"
        )

        _run_cli(run)
        by_model = run.snapshot()["orchestrator_usage_by_model"]

        assert set(by_model) == {"claude-sonnet-5", "claude-opus-5"}
        assert by_model["claude-sonnet-5"]["output_tokens"] == 20
        assert by_model["claude-opus-5"]["output_tokens"] == 7

    def test_the_orchestrator_model_map_is_withheld_when_it_misses_a_response(
        self, tmp_path
    ):
        """A response whose model the reader does not accept is in the total
        and in no bucket. A map that cannot account for the total would be
        priced as if it could, so it is recorded as not measured."""
        run = _seed_two_agent_run(
            tmp_path, second_orchestrator_model="<synthetic>"
        )

        _run_cli(run)
        snapshot = run.snapshot()

        assert snapshot["orchestrator_usage_by_model"] is None
        assert snapshot["orchestrator_usage"]["output_tokens"] == 20 + 7

    def test_by_model_keys_on_the_dispatched_model_variant(self, tmp_path):
        """The bracketed variant tag is the priced identity; the per-message
        model inside the transcript drops it, so bucketing on the transcript
        would merge two differently-priced models into one."""
        run = _seed_two_agent_run(tmp_path)

        _run_cli(run)
        by_model = run.snapshot()["usage_by_model"]

        assert set(by_model) == {"claude-sonnet-5", "claude-opus-5[1m]"}
        assert by_model["claude-opus-5[1m]"]["output_tokens"] == 9
        assert by_model["claude-sonnet-5"]["output_tokens"] == 3

    def test_by_model_conserves_the_subagent_totals(self, tmp_path):
        run = _seed_two_agent_run(tmp_path)

        _run_cli(run)
        snapshot = run.snapshot()

        for field, total in snapshot["subagent_totals"].items():
            assert sum(
                bucket[field] for bucket in snapshot["usage_by_model"].values()
            ) == total


class TestCliContract:
    """The seam the pipeline depends on."""

    def test_subprocess_invocation_prints_one_line_and_writes_the_artifact(
        self, tmp_path
    ):
        """Step 11 invokes this as a subprocess and parses one line of
        stdout, so the stdout shape and the artifact are pinned together
        at the level the pipeline actually uses — not once in-process and
        again through a second spawn."""
        run = _seed_two_agent_run(tmp_path)

        completed = subprocess.run(
            [sys.executable, str(SCRIPT_PATH),
             "--output-dir", str(run.out),
             "--sessions-root", str(run.sessions)],
            capture_output=True, text=True,
        )

        assert completed.returncode == 0, completed.stderr
        assert completed.stdout.count("\n") == 1
        result = json.loads(completed.stdout)
        assert result["written"] is True
        assert result["availability"]["subagents"] == "complete"
        assert result["agents_measured"] == "2/2"
        assert run.snapshot()["schema"] == 1

    @pytest.mark.parametrize("broken", ["run_payload.py", "review_transcript.py"])
    def test_a_base_or_source_that_cannot_load_degrades_the_snapshot(self, tmp_path, broken):
        """A session source and the base it imports are optional evidence:
        one that cannot load leaves a snapshot that says why, never a
        failed capture, so the run still carries a usage section. Run from
        a copy of the scripts whose `broken` module raises at import,
        through the real loader."""
        run = _seed_two_agent_run(tmp_path)
        scripts = tmp_path / "plugin" / "scripts"
        shutil.copytree(PLUGIN_ROOT / "scripts", scripts, ignore=shutil.ignore_patterns("__pycache__"))
        module = scripts / "analysis" / broken
        # After the __future__ import, which must stay first: a raise above
        # it would make the module a SyntaxError, not an ImportError.
        future = "from __future__ import annotations\n"
        source = module.read_text()
        assert future in source
        module.write_text(source.replace(future, future + 'raise ImportError("broken")\n', 1))

        completed = subprocess.run(
            [sys.executable, str(scripts / "analysis" / "usage_snapshot.py"),
             "--output-dir", str(run.out), "--sessions-root", str(run.sessions), "--stdout"],
            capture_output=True, text=True, cwd=tmp_path,
        )

        assert completed.returncode == 0, completed.stderr
        snapshot = json.loads(completed.stdout)
        assert snapshot["reason"] == "transcript_analysis_failed"
        assert snapshot["availability"] == {"subagents": "missing", "orchestrator": "missing"}

    def test_unwritable_output_dir_fails_without_raising(self, tmp_path):
        missing = tmp_path / "nope"

        assert main(["--output-dir", str(missing)]) == 1


# ---------------------------------------------------------------------------
# Post-close upgrade: the manifest follows, and the upgrade never regresses.
# ---------------------------------------------------------------------------

def _close_manifest(run: Run, *, seconds: int = 60) -> None:
    """Mutate the seeded manifest in place to a settled, closed run."""
    manifest = json.loads(run.manifest_path.read_text())
    manifest["status"] = "complete"
    manifest["run"]["ended_at"] = (_START + timedelta(seconds=seconds)).isoformat()
    run.manifest_path.write_text(json.dumps(manifest))


class TestManifestReprojection:
    """The durable manifest's own `usage` section follows a re-run.

    Telemetry projects this artifact into the manifest wholesale at
    finalize, but a manual re-run happens out of band, long after finalize
    returned — nothing else revisits that section afterward. The CLI has
    to close that gap itself.
    """

    def test_reprojects_after_the_session_closes(self, tmp_path):
        """The manifest's own upgrade follows the snapshot's."""
        run = _seed_two_agent_run(tmp_path)
        _run_cli(run)  # first pass: mid-run, orchestrator partial

        _close_manifest(run)
        _run_cli(run)

        snapshot = run.snapshot()
        manifest = json.loads(run.manifest_path.read_text())

        assert snapshot["availability"]["orchestrator"] == "complete"
        assert manifest["usage"]["availability"]["orchestrator"] == "complete"
        assert manifest["usage"]["window"]["closed"] is True
        assert manifest["availability"]["usage"] is True


# ---------------------------------------------------------------------------
# Monotonic: a re-run must never replace better evidence with worse.
# ---------------------------------------------------------------------------

class TestMonotonicNoDowngrade:

    def test_expired_transcripts_preserve_existing_snapshot_byte_for_byte(
        self, tmp_path, capsys
    ):
        run = _seed_two_agent_run(tmp_path)
        _close_manifest(run)
        _run_cli(run)  # upgrades to subagents=complete, orchestrator=complete
        before = run.snapshot()
        assert before["availability"] == {
            "subagents": "complete", "orchestrator": "complete",
        }
        snapshot_path = run_paths.artifact_path(run.out, "usage_snapshot")
        before_bytes = snapshot_path.read_bytes()
        capsys.readouterr()

        # Transcripts have since rotated out: point the re-run at an empty
        # sessions root, as if the JSONL files were gone.
        empty_sessions = tmp_path / "gone"
        empty_sessions.mkdir()
        exit_code = main([
            "--output-dir", str(run.out),
            "--sessions-root", str(empty_sessions),
        ])

        assert exit_code == 0
        after_bytes = snapshot_path.read_bytes()
        assert after_bytes == before_bytes
        # The avoided downgrade is reported, not silently swallowed.
        result = json.loads(capsys.readouterr().out)
        assert result["written"] is False
        assert result["downgrade_avoided"] is True
        assert result["availability"] == {
            "subagents": "complete", "orchestrator": "complete",
        }

    def test_equal_rank_candidate_still_refreshes(self, tmp_path, capsys):
        """Same-quality re-measurement is not a downgrade — it refreshes
        rather than getting stuck on the first capture forever."""
        run = _seed_two_agent_run(tmp_path)
        _run_cli(run)
        capsys.readouterr()

        _run_cli(run)
        result = json.loads(capsys.readouterr().out)

        assert result["written"] is True
        assert result["downgrade_avoided"] is False
