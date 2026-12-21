"""
Tests for analysis/codex_rollout.py — Codex rollout discovery and parsing.

Codex stores each conversation thread as a JSONL rollout under
~/.codex/sessions/YYYY/MM/DD/. These tests use hand-built fixtures rather
than real rollouts so the schema expectations are explicit and readable.
"""

import json
import os
from datetime import date, datetime, timedelta, timezone

import pytest

from analysis import codex_rollout
from helpers.codex_rollout_lines import (
    counters,
    event_line,
    item_line,
    meta_line,
    subagent_source,
    turn_started,
    usage_record,
    write_lines,
)

def test_parses_root_thread_when_source_absent(tmp_path):
    path = tmp_path / "rollout-root.jsonl"
    path.write_text(meta_line() + "\n")

    meta = codex_rollout.read_thread_meta(path)

    assert meta.thread_id == "thread-1"
    assert meta.cwd == "/work/project"
    assert meta.agent_role == "root"
    assert meta.agent_path == "/root"
    assert meta.depth == 0


def test_parses_subagent_thread(tmp_path):
    path = tmp_path / "rollout-child.jsonl"
    path.write_text(meta_line(source=subagent_source()) + "\n")

    meta = codex_rollout.read_thread_meta(path)

    assert meta.agent_role == "worker"
    assert meta.agent_path == "/root/child_1"
    assert meta.depth == 1
    assert meta.spawn_parent_thread_id == "thread-root"


def test_tolerates_source_as_bare_string(tmp_path):
    """Roughly 200 of 2069 real August rollouts have a string here, not a dict."""
    path = tmp_path / "rollout-oddsource.jsonl"
    path.write_text(meta_line(source="subagent") + "\n")

    meta = codex_rollout.read_thread_meta(path)

    assert meta.agent_role == "root"
    assert meta.agent_path == "/root"


@pytest.mark.parametrize(
    "first_line",
    [
        pytest.param("{not json\n", id="malformed-json"),
        pytest.param("[" * 200_000 + "]" * 200_000 + "\n", id="nested-past-the-decoder"),
        pytest.param(
            json.dumps({"type": "event_msg", "payload": {"type": "task_started"}}) + "\n",
            id="not-session-meta",
        ),
    ],
)
def test_read_thread_meta_none(tmp_path, first_line):
    path = tmp_path / "rollout-broken.jsonl"
    path.write_text(first_line)

    assert codex_rollout.read_thread_meta(path) is None


DISCOVERY_NOW = 1_787_392_800  # 2026-08-22 10:00 UTC
STALE_OFFSET = 3600  # comfortably outside the active-rollout window


def _write_rollout(sessions_dir, day: date, name: str, mtime=None, **meta_overrides):
    """Write a rollout, aged so discovery treats it as a finished session.

    A file written just now looks like a live session and is skipped by
    design, so any fixture expected to be discovered must be aged first.
    Pass mtime explicitly to control ordering or to simulate a live file.
    """
    day_dir = sessions_dir / f"{day.year:04d}" / f"{day.month:02d}" / f"{day.day:02d}"
    day_dir.mkdir(parents=True, exist_ok=True)
    # Real Codex embeds the thread id in the filename; lookup uses that as a
    # fast path, so fixtures must match the shape.
    thread_id = meta_overrides.get("id", "thread-1")
    path = day_dir / f"rollout-2026-08-22T10-00-00-{thread_id}.jsonl"
    path.write_text(meta_line(**meta_overrides) + "\n")
    stamp = mtime if mtime is not None else DISCOVERY_NOW - STALE_OFFSET
    os.utime(path, (stamp, stamp))
    return path


def test_discovers_only_days_inside_the_window(tmp_path):
    today = date(2026, 8, 22)
    _write_rollout(tmp_path, today, "recent", id="recent")
    _write_rollout(tmp_path, date(2026, 8, 1), "old", id="old")

    found = codex_rollout.discover_threads(tmp_path, since_days=7, today=today, now=DISCOVERY_NOW)

    assert [m.thread_id for m in found] == ["recent"]


def test_filters_by_cwd(tmp_path):
    today = date(2026, 8, 22)
    _write_rollout(tmp_path, today, "a", id="a", cwd="/work/alpha")
    _write_rollout(tmp_path, today, "b", id="b", cwd="/work/beta")

    found = codex_rollout.discover_threads(tmp_path, since_days=7, today=today, now=DISCOVERY_NOW, cwd="/work/beta")

    assert [m.thread_id for m in found] == ["b"]


@pytest.mark.parametrize(
    "agent_filter,expected",
    [
        pytest.param("code-reviewer", ["r"], id="single-role"),
        # The spaces row is the comma row with whitespace — one row proves
        # both split(",") and the per-item strip().
        pytest.param("worker, explorer", ["e", "w"], id="comma-separated-with-spaces"),
    ],
)
def test_agent_filter(tmp_path, agent_filter, expected):
    today = date(2026, 8, 22)
    _write_rollout(tmp_path, today, "root", id="root")
    _write_rollout(tmp_path, today, "w", id="w", source=subagent_source(role="worker"))
    _write_rollout(tmp_path, today, "r", id="r", source=subagent_source(role="code-reviewer"))
    _write_rollout(tmp_path, today, "e", id="e", source=subagent_source(role="explorer"))

    found = codex_rollout.discover_threads(tmp_path, since_days=7, today=today, now=DISCOVERY_NOW, agent=agent_filter)

    assert sorted(m.thread_id for m in found) == sorted(expected)


def test_skips_active_subagents_but_keeps_their_finished_siblings(tmp_path):
    """A rollout still being written grows mid-read, so its numbers are junk."""
    today = date(2026, 8, 22)
    _write_rollout(tmp_path, today, "root", id="root")
    _write_rollout(tmp_path, today, "active", mtime=DISCOVERY_NOW, id="active",
                   source=subagent_source(agent_path="/root/a"))
    _write_rollout(tmp_path, today, "finished", id="finished",
                   source=subagent_source(agent_path="/root/b"))

    stats = codex_rollout.DiscoveryStats()
    found = codex_rollout.discover_threads(tmp_path, since_days=7, today=today, now=DISCOVERY_NOW, stats=stats)
    assert sorted(m.thread_id for m in found) == ["finished", "root"]
    assert stats.skipped_active == 1

    found_all = codex_rollout.discover_threads(
        tmp_path, since_days=7, today=today, now=DISCOVERY_NOW, include_active=True
    )
    assert sorted(m.thread_id for m in found_all) == ["active", "finished", "root"]


def test_a_live_root_still_carries_its_finished_subagents(tmp_path):
    """Dropping a running session's root discarded every completed child.

    One real session had its only root written 0.4 minutes earlier, which
    disqualified the session and threw away 242 finished subagents. Membership
    in the window and trustworthiness of a rollout's own numbers are separate
    questions.
    """
    today = date(2026, 8, 22)
    _write_rollout(tmp_path, today, "live-root", mtime=DISCOVERY_NOW, id="live-root")
    _write_rollout(tmp_path, today, "done-child", id="done-child", source=subagent_source())

    stats = codex_rollout.DiscoveryStats()
    found = codex_rollout.discover_threads(tmp_path, since_days=7, today=today, now=DISCOVERY_NOW, stats=stats)

    assert sorted(m.thread_id for m in found) == ["done-child", "live-root"]
    assert stats.active_roots_included == 1
    assert any("still running" in note for note in stats.notes())
    assert next(m for m in found if m.thread_id == "live-root").is_active is True


def test_respects_limit_newest_first(tmp_path):
    today = date(2026, 8, 22)
    base = DISCOVERY_NOW - STALE_OFFSET - 1000

    for index, name in enumerate(["oldest", "middle", "newest"]):
        _write_rollout(tmp_path, today, name, mtime=base + index * 100, id=name)

    found = codex_rollout.discover_threads(tmp_path, since_days=7, today=today, now=DISCOVERY_NOW, limit=2)

    assert [m.thread_id for m in found] == ["newest", "middle"]


def test_missing_sessions_dir_returns_empty(tmp_path):
    found = codex_rollout.discover_threads(tmp_path / "nope", since_days=7, today=date(2026, 8, 22), now=DISCOVERY_NOW)
    assert found == []


def _token_line(total, timestamp="2026-08-18T16:01:31.000Z"):
    return json.dumps(
        {
            "timestamp": timestamp,
            "type": "event_msg",
            "payload": {
                "type": "token_count",
                "info": {
                    "total_token_usage": {"total_tokens": total, "cached_input_tokens": 10, "input_tokens": 90},
                    "last_token_usage": {"total_tokens": 5},
                },
            },
        }
    )


def _turn_context_line(model="gpt-5.6-terra", timestamp="2026-08-18T16:01:25.000Z"):
    return json.dumps({"timestamp": timestamp, "type": "turn_context", "payload": {"model": model}})


def test_scan_counts_items_and_command_failures(tmp_path):
    path = tmp_path / "rollout-scan.jsonl"
    path.write_text(
        "\n".join(
            [
                meta_line(),
                _turn_context_line(),
                item_line("CommandExecution", exit_code=0, duration=1.5, command="ls"),
                item_line("CommandExecution", exit_code=1, duration=0.5, command="false"),
                item_line(
                    "FileChange",
                    changes={"/w/a.py": {"type": "update"}, "/w/b.py": {"type": "add"}},
                ),
                item_line("AgentMessage", content="done"),
                item_line("ContextCompaction"),
                _token_line(100),
            ]
        )
        + "\n"
    )

    scan = codex_rollout.scan_thread(path)

    assert scan.commands == 2
    assert scan.failed_commands == 1
    assert scan.files_changed == 2
    assert scan.messages == 1
    assert scan.compactions == 1
    assert scan.model == "gpt-5.6-terra"


def test_scan_takes_last_token_count_not_the_sum(tmp_path):
    """total_token_usage is cumulative; summing multiply-counts by ~1900x."""
    path = tmp_path / "rollout-tokens.jsonl"
    path.write_text("\n".join([meta_line(), _token_line(100), _token_line(250)]) + "\n")

    scan = codex_rollout.scan_thread(path)

    assert scan.total_tokens == 250
    assert scan.cached_input_tokens == 10
    assert scan.input_tokens == 90


def test_scan_computes_duration_from_first_and_last_timestamp(tmp_path):
    """Duration spans line 1 to the last entry, so session_meta sets the start."""
    path = tmp_path / "rollout-duration.jsonl"
    path.write_text(
        "\n".join(
            [
                meta_line(timestamp="2026-08-18T16:00:00.000Z"),
                item_line("AgentMessage", timestamp="2026-08-18T16:01:00.000Z", content="start"),
                item_line("AgentMessage", timestamp="2026-08-18T16:02:30.000Z", content="end"),
            ]
        )
        + "\n"
    )

    scan = codex_rollout.scan_thread(path)

    assert scan.duration_seconds == pytest.approx(150.0, abs=1.0)


# Nested deeper than the JSON decoder recurses: `RecursionError`, not `ValueError`.
_TOO_DEEP = "[" * 200_000 + "]" * 200_000


@pytest.mark.parametrize("damaged", [pytest.param(b"{truncated", id="truncated"),
                                     pytest.param(_TOO_DEEP.encode(), id="nested-past-the-decoder"),
                                     # Decoded with replacement, this would read as a sound entry.
                                     pytest.param(b'{"type": "x", "payload": {"text": "\xff"}}',
                                                  id="not-utf-8-inside-a-string")])
def test_scan_counts_malformed_lines_without_raising(tmp_path, damaged):
    path = tmp_path / "rollout-malformed.jsonl"
    path.write_bytes(b"\n".join([meta_line().encode(), damaged, item_line("AgentMessage", content="ok").encode()])
                     + b"\n")

    scan = codex_rollout.scan_thread(path)

    assert scan.malformed_lines == 1
    assert scan.messages == 1


@pytest.mark.parametrize(
    "timestamp",
    [
        # Neither names an instant: one has no offset, the other lies before year 1 in UTC.
        pytest.param("2026-08-18T16:05:00", id="no-utc-offset"),
        pytest.param("0001-01-01T00:00:00+14:00", id="before-year-1-in-utc"),
    ],
)
def test_scan_duration_ignores_a_time_that_names_no_instant(tmp_path, timestamp):
    path = tmp_path / "rollout-duration.jsonl"
    path.write_text("\n".join([
        meta_line(timestamp="2026-08-18T16:00:00.000Z"),
        item_line("AgentMessage", timestamp="2026-08-18T16:02:30.000Z", content="end"),
        item_line("AgentMessage", timestamp=timestamp, content="odd"),
    ]) + "\n")

    scan = codex_rollout.scan_thread(path)

    assert scan.duration_seconds == pytest.approx(150.0, abs=1.0)


def test_scan_keeps_items_when_asked(tmp_path):
    path = tmp_path / "rollout-keep.jsonl"
    path.write_text(
        "\n".join([meta_line(), item_line("CommandExecution", exit_code=0, duration=1.0, command="ls")]) + "\n"
    )

    scan = codex_rollout.scan_thread(path, keep_items=True)

    assert [item["type"] for item in scan.items] == ["CommandExecution"]
    assert scan.items[0]["command"] == "ls"
    # Default (keep_items unset) holds no items.
    assert codex_rollout.scan_thread(path).items == []


def test_build_tree_groups_children_under_parents(tmp_path):
    today = date(2026, 8, 22)

    specs = [
        ("root", None),
        ("child-a", "/root/a"),
        ("child-b", "/root/b"),
        ("grandchild", "/root/a/deep"),
    ]
    for name, agent_path in specs:
        overrides = {"id": name}
        if agent_path:
            overrides["source"] = subagent_source(agent_path=agent_path)
        _write_rollout(tmp_path, today, name, **overrides)

    metas = codex_rollout.discover_threads(tmp_path, since_days=7, today=today, now=DISCOVERY_NOW)
    tree = codex_rollout.build_tree(metas)
    by_id = {m.thread_id: m for m in metas}

    assert [m.thread_id for m in tree.roots] == ["root"]
    assert sorted(m.thread_id for m in tree.children_of(by_id["root"])) == ["child-a", "child-b"]
    assert [m.thread_id for m in tree.children_of(by_id["child-a"])] == ["grandchild"]


def test_threads_are_excluded_when_their_session_is_not_rooted_in_the_window(tmp_path):
    """--since selects whole sessions, so a subagent without its root is not reported.

    Reporting it as a root instead invented a tree that never existed.
    """
    today = date(2026, 8, 22)
    _write_rollout(
        tmp_path, today, "stray", id="stray", session_id="elsewhere",
        source=subagent_source(agent_path="/root/gone/x"),
    )
    _write_rollout(tmp_path, today, "rooted", id="rooted", session_id="here")

    stats = codex_rollout.DiscoveryStats()
    metas = codex_rollout.discover_threads(tmp_path, since_days=7, today=today, now=DISCOVERY_NOW, stats=stats)

    assert [m.thread_id for m in metas] == ["rooted"]
    assert stats.dropped_unrooted_threads == 1
    assert stats.dropped_unrooted_sessions == 1
    assert any("widen --since" in note for note in stats.notes())


def test_a_rooted_session_keeps_subagents_of_any_age(tmp_path):
    """Once a session is rooted in the window, its whole tree comes along."""
    today = date(2026, 8, 22)
    _write_rollout(tmp_path, today - timedelta(days=6), "root", id="root")
    _write_rollout(tmp_path, today, "late-child", id="late-child", source=subagent_source())

    metas = codex_rollout.discover_threads(tmp_path, since_days=7, today=today, now=DISCOVERY_NOW)

    assert sorted(m.thread_id for m in metas) == ["late-child", "root"]


def test_resumes_do_not_split_a_session(tmp_path):
    """Resuming writes another root rollout under the same session_id.

    A resume continues the session rather than starting one, so the session is
    represented once — by its original root, the one whose thread id equals the
    session id — with the rest available as resumes.
    """
    today = date(2026, 8, 22)
    base = DISCOVERY_NOW - STALE_OFFSET - 500
    _write_rollout(tmp_path, today, "orig", mtime=base, id="sess-1", session_id="sess-1")
    _write_rollout(tmp_path, today, "resume-1", mtime=base + 100, id="r1", session_id="sess-1")
    _write_rollout(tmp_path, today, "resume-2", mtime=base + 200, id="r2", session_id="sess-1")
    _write_rollout(
        tmp_path, today, "child", mtime=base + 50, id="kid", session_id="sess-1",
        source=subagent_source(),
    )

    metas = codex_rollout.discover_threads(tmp_path, since_days=7, today=today, now=DISCOVERY_NOW)
    tree = codex_rollout.build_tree(metas)

    assert [m.thread_id for m in tree.roots] == ["sess-1"]
    assert [m.thread_id for m in tree.resumes_of(tree.roots[0])] == ["r1", "r2"]
    assert [m.thread_id for m in tree.children_of(tree.roots[0])] == ["kid"]


def test_session_representative_falls_back_to_earliest_root(tmp_path):
    """Where the original rollout has aged out, the earliest present one stands in."""
    today = date(2026, 8, 22)
    base = DISCOVERY_NOW - STALE_OFFSET - 500
    _write_rollout(tmp_path, today, "r1", mtime=base + 100, id="r1", session_id="sess-1")
    _write_rollout(tmp_path, today, "r2", mtime=base + 200, id="r2", session_id="sess-1")

    tree = codex_rollout.build_tree(
        codex_rollout.discover_threads(tmp_path, since_days=7, today=today, now=DISCOVERY_NOW)
    )

    assert [m.thread_id for m in tree.roots] == ["r1"]


def test_resumed_root_records_what_it_resumed_from(tmp_path):
    """parent_thread_id on a root means "resumed from", not "spawned by".

    4047 of 4290 resumed roots in the sampled corpus carry it, so merging the
    two relations would answer "who spawned this?" with a resume pointer.
    """
    path = tmp_path / "rollout-resumed.jsonl"
    path.write_text(meta_line(id="r2", session_id="sess-1", parent_thread_id="sess-1") + "\n")

    meta = codex_rollout.read_thread_meta(path)

    assert meta.resumed_from_thread_id == "sess-1"
    assert meta.spawn_parent_thread_id is None


def test_build_tree_does_not_merge_separate_sessions(tmp_path):
    """agent_path is session-scoped, not globally unique — every root is "/root".

    Keying the tree on the bare path merged every session in the window into one
    namespace. Against real data that gave the first root 994 "children", all 994
    belonging to other sessions.
    """
    today = date(2026, 8, 22)
    for session in ("sess-a", "sess-b"):
        _write_rollout(tmp_path, today, f"{session}-root", id=f"{session}-root", session_id=session)
        _write_rollout(
            tmp_path,
            today,
            f"{session}-child",
            id=f"{session}-child",
            session_id=session,
            source=subagent_source(agent_path="/root/worker_1"),
        )

    metas = codex_rollout.discover_threads(tmp_path, since_days=7, today=today, now=DISCOVERY_NOW)
    tree = codex_rollout.build_tree(metas)
    by_id = {m.thread_id: m for m in metas}

    assert sorted(m.thread_id for m in tree.roots) == ["sess-a-root", "sess-b-root"]
    for session in ("sess-a", "sess-b"):
        children = tree.children_of(by_id[f"{session}-root"])
        assert [m.thread_id for m in children] == [f"{session}-child"]


def test_window_boundary_is_inclusive_on_both_ends(tmp_path):
    """since_days=7 means today plus the previous seven days — eight directories."""
    today = date(2026, 8, 22)
    _write_rollout(tmp_path, today - timedelta(days=7), "edge", id="edge")
    _write_rollout(tmp_path, today - timedelta(days=8), "beyond", id="beyond")

    found = codex_rollout.discover_threads(tmp_path, since_days=7, today=today, now=DISCOVERY_NOW)

    assert [m.thread_id for m in found] == ["edge"]


def _function_call(name, arguments, call_id, output):
    call = {
        "timestamp": "2026-08-18T16:01:20.000Z",
        "type": "response_item",
        "payload": {
            "type": "function_call",
            "name": name,
            "namespace": "collaboration",
            "arguments": json.dumps(arguments),
            "call_id": call_id,
        },
    }
    result = {
        "timestamp": "2026-08-18T16:01:21.000Z",
        "type": "response_item",
        "payload": {"type": "function_call_output", "call_id": call_id, "output": output},
    }
    return [json.dumps(call), json.dumps(result)]


def _own(path):
    return list(codex_rollout.iter_own_entries(path))


@pytest.mark.parametrize(
    "overrides,expected",
    [
        pytest.param(
            {"forked_from_id": "thread-root", "subagent_history_start_ordinal": 4, "history_mode": "paginated"},
            ("thread-root", 4, "paginated"),
            id="forked-child",
        ),
        pytest.param({}, (None, 0, ""), id="fields-absent"),
        # A fork with no usable start has no own entries to tell apart.
        pytest.param({"forked_from_id": "thread-root"}, ("thread-root", None, ""), id="fork-without-a-start"),
        pytest.param({"forked_from_id": "thread-root", "subagent_history_start_ordinal": "4"},
                     ("thread-root", None, ""), id="fork-with-a-start-that-is-not-a-count"),
        pytest.param({"subagent_history_start_ordinal": "4"}, (None, 0, ""), id="unforked-with-a-start-that-is-not-a-count"),
    ],
)
def test_thread_meta_reads_fork_and_history_fields(tmp_path, overrides, expected):
    path = write_lines(tmp_path / "rollout-meta.jsonl", [meta_line(**overrides)])

    meta = codex_rollout.read_thread_meta(path)

    assert (meta.forked_from_id, meta.own_start_ordinal, meta.history_mode) == expected


@pytest.mark.parametrize(
    "turn_contexts,expected",
    [
        pytest.param([{"model": "m"}, {"model": "m", "multi_agent_version": "v2"}], "v2", id="first-that-carries-it"),
        pytest.param([{"model": "m"}], None, id="none-carries-it"),
        pytest.param([{"multi_agent_version": "disabled"}, {"multi_agent_version": "v2"}], None,
                     id="more-than-one-is-no-one-version"),
        pytest.param([], None, id="no-turn-context"),
    ],
)
def test_multi_agent_version_comes_from_turn_context(tmp_path, turn_contexts, expected):
    """A root's line 1 never carries it, so line 1 is not where to look."""
    lines = [meta_line(multi_agent_version="v1")]
    lines += [json.dumps({"timestamp": "2026-08-18T16:01:00.000Z", "type": "turn_context", "payload": payload})
              for payload in turn_contexts]
    path = write_lines(tmp_path / "rollout-mav.jsonl", lines)

    assert codex_rollout.multi_agent_version(_own(path)) == expected


def test_a_forked_child_reads_only_its_own_entries(tmp_path):
    """A fork opens with its parent's history, ending in the parent's aborted turn."""
    lines = [
        meta_line(id="child", forked_from_id="thread-root", subagent_history_start_ordinal=4),
        meta_line(id="thread-root"),
        turn_started("parent-turn"),
        event_line("turn_aborted", turn_id="parent-turn", reason="interrupted"),
        turn_started("child-turn", initiating_agent_path="/root", parent_turn_id="parent-turn"),
        event_line("task_complete", turn_id="child-turn"),
    ]
    entries = [dict(json.loads(line), ordinal=index) for index, line in enumerate(lines)]
    path = write_lines(tmp_path / "rollout-fork.jsonl", [json.dumps(entry) for entry in entries])

    own = _own(path)

    assert [entry["ordinal"] for entry in own] == [4, 5]
    assert [(turn.turn_id, turn.ending) for turn in codex_rollout.own_turns(own)] == [("child-turn", "task_complete")]


def test_a_line_nested_past_the_decoder_is_yielded_as_none(tmp_path):
    path = tmp_path / "rollout-deep.jsonl"
    path.write_text("\n".join([meta_line(), _TOO_DEEP, turn_started("turn-1")]) + "\n")

    own = _own(path)

    assert own[0] is None
    assert own[1]["payload"]["type"] == "task_started"


def test_a_truncated_last_line_is_yielded_as_none(tmp_path):
    path = tmp_path / "rollout-live.jsonl"
    path.write_text(meta_line() + "\n" + turn_started("turn-1") + "\n" + '{"timestamp": "2026-08-18T16:0')

    own = _own(path)

    assert own[-1] is None
    assert own[0]["payload"]["type"] == "task_started"


_COMPACTED = json.dumps({"timestamp": "2026-08-18T16:01:12.000Z", "type": "compacted", "payload": {"message": ""}})


@pytest.mark.parametrize(
    "lines,expected",
    [
        pytest.param(
            [
                json.dumps(usage_record("resp-1", input_tokens=100, cached_input_tokens=80, total_tokens=107)),
                json.dumps(usage_record("resp-2", input_tokens=50, cached_input_tokens=40, total_tokens=57)),
                _COMPACTED,
                # After a compaction the last token_count keeps the pre-compaction total.
                _token_line(107),
            ],
            (164, 150, 120, 0),
            id="across-a-compaction",
        ),
        pytest.param(
            [
                json.dumps(usage_record("resp-1", input_tokens=100, cached_input_tokens=80, total_tokens=107)),
                json.dumps(usage_record("resp-1", input_tokens=100, cached_input_tokens=80, total_tokens=107)),
            ],
            (107, 100, 80, 0),
            id="repeated-response-id-counted-once",
        ),
        # A rejected record leaves the sum short by its response; the
        # cumulative count still holds it, so the larger of the two stands.
        pytest.param(
            [
                json.dumps(usage_record("resp-1", input_tokens=100, cached_input_tokens=80, total_tokens=107)),
                json.dumps(usage_record("resp-2", input_tokens=-1)),
                _token_line(214),
            ],
            (214, 90, 10, 1),
            id="a-rejected-record-falls-back-to-the-cumulative-count",
        ),
        # A line that does not decode may be a record too, so the sum is short.
        pytest.param(
            [
                json.dumps(usage_record("resp-1", input_tokens=100, cached_input_tokens=80, total_tokens=107)),
                json.dumps(usage_record("resp-2"))[:40],
                _token_line(214),
            ],
            (214, 90, 10, 1),
            id="an-undecodable-line-falls-back-to-the-cumulative-count",
        ),
        pytest.param(
            [
                json.dumps(usage_record("resp-1", input_tokens=100, cached_input_tokens=80, total_tokens=107)),
                json.dumps(usage_record("resp-2", input_tokens=50, cached_input_tokens=40, total_tokens=57)),
                json.dumps(usage_record("resp-3", input_tokens=-1)),
                _COMPACTED,
                _token_line(107),
            ],
            (164, 150, 120, 1),
            id="a-rejected-record-keeps-a-larger-sum",
        ),
    ],
)
def test_scan_totals_the_per_response_records(tmp_path, lines, expected):
    path = write_lines(tmp_path / "rollout-records.jsonl", [meta_line(), *lines])

    scan = codex_rollout.scan_thread(path)

    assert (scan.total_tokens, scan.input_tokens, scan.cached_input_tokens, scan.malformed_lines) == expected


@pytest.mark.parametrize(
    "entry,expected_counters",
    [
        pytest.param(usage_record(), counters(), id="valid-record"),
        pytest.param(usage_record(output_tokens=None), None, id="missing-output-tokens"),
        # The reasoning count is the one optional counter: a record without
        # it is still read, and the count reads as not recorded.
        pytest.param(usage_record(reasoning_output_tokens=None), counters(reasoning_output_tokens=None),
                     id="missing-reasoning-count"),
        # A recorded count that is not usable is still the record's: the
        # five counts stand, and the usage map leaves the sixth out.
        pytest.param(usage_record(reasoning_output_tokens=-1), counters(reasoning_output_tokens=-1),
                     id="negative-reasoning-count"),
        pytest.param(usage_record(input_tokens=-1), None, id="negative-counter"),
        pytest.param(json.loads(_token_line(100)), None, id="not-a-record"),
    ],
)
def test_response_usage(entry, expected_counters):
    usage = codex_rollout.response_usage(entry)

    if expected_counters is None:
        assert usage is None
    else:
        assert (usage.response_id, usage.model, usage.turn_id) == ("resp-1", "gpt-6.3-astra", "turn-1")
        assert usage.counters == expected_counters
        assert usage.timestamp is not None


def test_a_damaged_usage_record_is_still_a_usage_record():
    damaged = usage_record(input_tokens=-1)

    assert codex_rollout.response_usage(damaged) is None
    assert codex_rollout.is_usage_record(damaged) is True
    assert codex_rollout.is_usage_record(json.loads(event_line("token_count"))) is False


def _response_item(**payload):
    return {"timestamp": "2026-08-18T16:01:00.000Z", "type": "response_item", "payload": payload}


@pytest.mark.parametrize(
    "entry,expected",
    [
        pytest.param(_response_item(type="message", role="assistant", content=[]), True, id="assistant-message"),
        pytest.param(_response_item(type="reasoning", summary=[]), True, id="reasoning"),
        pytest.param(_response_item(type="custom_tool_call", name="exec", input=""), True, id="tool-call"),
        pytest.param(_response_item(type="custom_tool_call_output", output=""), False, id="tool-call-output"),
        pytest.param(_response_item(type="message", role="user", content=[]), False, id="user-message"),
        pytest.param(json.loads(event_line("task_started", turn_id="t")), False, id="not-a-response-item"),
    ],
)
def test_model_output_is_what_a_response_emits(entry, expected):
    assert codex_rollout.is_model_output(entry) is expected


@pytest.mark.parametrize(
    "entry,expected",
    [
        pytest.param(_response_item(type="custom_tool_call", name="exec", input=""), True, id="exec-call"),
        pytest.param(_response_item(type="function_call", name="spawn_agent", arguments="{}"), True,
                     id="function-call"),
        pytest.param(_response_item(type="reasoning", summary=[]), False, id="reasoning"),
    ],
)
def test_a_tool_call_is_a_call_the_model_emitted(entry, expected):
    assert codex_rollout.is_tool_call(entry) is expected


@pytest.mark.parametrize(
    "initiating_agent_path,parent_turn_id,human",
    [
        pytest.param("/root", "parent-turn", False, id="agent-started"),
        pytest.param(None, None, True, id="human-started"),
    ],
)
def test_turn_says_whether_a_human_started_it(tmp_path, initiating_agent_path, parent_turn_id, human):
    path = write_lines(
        tmp_path / "rollout-human.jsonl",
        [meta_line(), turn_started("turn-1", initiating_agent_path, parent_turn_id)],
    )

    [turn] = codex_rollout.own_turns(_own(path))

    assert turn.human is human


@pytest.mark.parametrize(
    "end_lines,ending,error",
    [
        pytest.param(
            [event_line("task_complete", turn_id="turn-1",
                         error={"codex_error_info": "server_overloaded", "message": "busy"})],
            "task_complete", "server_overloaded", id="completed-with-error",
        ),
        pytest.param(
            [event_line("task_complete", turn_id="turn-1",
                         error={"codex_error_info": {"http_connection_failed": {"http_status_code": 401}}})],
            "task_complete", "http_connection_failed", id="completed-with-dict-error",
        ),
        pytest.param(
            [event_line("turn_aborted", turn_id="turn-1", reason="interrupted")],
            "turn_aborted_interrupted", None, id="aborted",
        ),
        pytest.param([], "turn_open", None, id="no-end-entry"),
    ],
)
def test_turn_ending_and_error(tmp_path, end_lines, ending, error):
    path = write_lines(tmp_path / "rollout-end.jsonl", [meta_line(), turn_started("turn-1"), *end_lines])

    [turn] = codex_rollout.own_turns(_own(path))

    assert (turn.ending, turn.error) == (ending, error)


@pytest.mark.parametrize(
    "command,script",
    [
        pytest.param(["/bin/zsh", "-lc", "cat a.txt"], "cat a.txt", id="login-shell"),
        # 151 local commands have this shape (2026-12-21).
        pytest.param(["/bin/zsh", "-c", "cat a.txt"], "cat a.txt", id="plain-shell"),
        pytest.param(["git", "status"], "git status", id="bare-argv"),
    ],
)
def test_commands(tmp_path, command, script):
    path = write_lines(
        tmp_path / "rollout-commands.jsonl",
        [
            meta_line(),
            item_line("CommandExecution", command=command, cwd="/work/project", exit_code=1,
                       aggregated_output="cat: a.txt: No such file or directory\n"),
        ],
    )

    [first] = codex_rollout.commands(_own(path))

    assert (first["script"], first["cwd"], first["exit_code"]) == (script, "/work/project", 1)
    assert first["output"] == "cat: a.txt: No such file or directory\n"
    assert first["timestamp"] is not None


_ABSENT = object()


@pytest.mark.parametrize(
    "recorded,cwd",
    [
        # The shape every command of 2026-12-20 records (CLI 0.179.0).
        pytest.param("file:///work/project", "/work/project", id="file-uri"),
        pytest.param("file:///work/my%20project", "/work/my project", id="file-uri-percent-encoded"),
        pytest.param("file://localhost/work/project", "/work/project", id="file-uri-localhost"),
        pytest.param("/work/project", "/work/project", id="absolute-path"),
        pytest.param("file://elsewhere/work/project", None, id="file-uri-of-another-host"),
        pytest.param("https://example.com/work", None, id="another-scheme"),
        pytest.param("work/project", None, id="relative-path"),
        # `urlsplit` raises on an unbalanced bracket in the host.
        pytest.param("file://[", None, id="uri-urlsplit-refuses"),
        pytest.param(_ABSENT, None, id="no-cwd"),
    ],
)
def test_a_commands_cwd_is_its_absolute_directory(tmp_path, recorded, cwd):
    fields = {} if recorded is _ABSENT else {"cwd": recorded}
    path = write_lines(
        tmp_path / "rollout-cwd.jsonl",
        [meta_line(), item_line("CommandExecution", command=["/bin/zsh", "-lc", "pwd"], exit_code=0, **fields)],
    )

    [first] = codex_rollout.commands(_own(path))

    assert first["cwd"] == cwd


@pytest.mark.parametrize(
    "recorded,output",
    [
        pytest.param("", "", id="printed-nothing"),
        pytest.param("x" * (codex_rollout.OUTPUT_CAP_BYTES - 1), "x" * (codex_rollout.OUTPUT_CAP_BYTES - 1),
                     id="one-byte-under-the-cap"),
        # 32,768 two-byte characters: at the cap in UTF-8 bytes, half of it in characters.
        pytest.param("\u00e9" * (codex_rollout.OUTPUT_CAP_BYTES // 2), None, id="at-the-cap"),
        pytest.param(_ABSENT, None, id="no-output-recorded"),
        # A `\ud800` escape in a damaged file: strict UTF-8 cannot measure it.
        pytest.param("ok \ud800", "ok \ud800", id="lone-surrogate"),
    ],
)
def test_command_output_is_everything_printed_or_none(tmp_path, recorded, output):
    fields = {} if recorded is _ABSENT else {"aggregated_output": recorded}
    path = write_lines(
        tmp_path / "rollout-output.jsonl",
        [meta_line(), item_line("CommandExecution", command=["/bin/zsh", "-lc", "cat a.txt"], exit_code=0, **fields)],
    )

    [command] = codex_rollout.commands(_own(path))

    assert command["output"] == output


def test_other_tool_items(tmp_path):
    path = write_lines(
        tmp_path / "rollout-tools.jsonl",
        [
            meta_line(),
            item_line("FileChange", status="failed", changes={"/w/a.py": {"type": "update"}}),
            item_line("McpToolCall", status="completed", server="linear", tool="get_issue", result={"content": []}),
            item_line("McpToolCall", status="completed", result={"content": [], "isError": True}),
            item_line("Extension", kind="web.search", query="q"),
            item_line("Extension", kind="clock.sleep", durationMs=10),
        ],
    )

    items = [(item["name"], item["failed"]) for item in codex_rollout.other_tool_items(_own(path))]

    assert items == [
        ("apply_patch", True), ("mcp__linear__get_issue", False), ("mcp", True), ("web_search", False),
    ]


def test_spawn_requests_include_a_refused_spawn(tmp_path):
    """A refused spawn writes no child, so only the call says it was asked for."""
    path = write_lines(
        tmp_path / "rollout-spawns.jsonl",
        [
            meta_line(),
            *_function_call("spawn_agent", {"task_name": "code_reviewer", "message": "go"}, "call-1",
                            json.dumps({"task_name": "code_reviewer"})),
            *_function_call("spawn_agent", {"task_name": "code_reviewer", "message": "again"}, "call-2",
                            "agent path already exists"),
            *_function_call("wait_agent", {"timeout_ms": 1000}, "call-3", "{}"),
        ],
    )

    assert codex_rollout.spawn_requests(_own(path)) == ["code_reviewer", "code_reviewer"]


def test_spawn_arguments_nested_past_the_decoder_name_no_spawn():
    entry = _response_item(type="function_call", name="spawn_agent", arguments=_TOO_DEEP, call_id="call-1")

    assert codex_rollout.spawn_requests([entry]) == []


@pytest.mark.parametrize("kind", [pytest.param([], id="a-list"), pytest.param({}, id="an-object")])
def test_an_event_whose_type_is_not_text_ends_no_turn(kind):
    reasoning = _response_item(type="reasoning", summary=[])
    odd_event = {"timestamp": "2026-08-18T16:01:01.000Z", "type": "event_msg", "payload": {"type": kind}}

    assert codex_rollout.uncovered_output([reasoning, odd_event]) == ([], [0])


def test_child_spawns(tmp_path):
    path = write_lines(
        tmp_path / "rollout-children.jsonl",
        [
            meta_line(),
            item_line("SubAgentActivity", kind="started", agent_thread_id="child-1",
                       agent_path="/root/code_reviewer", model="gpt-6.3-astra", reasoning_effort="high"),
            item_line("SubAgentActivity", kind="completed", agent_thread_id="child-1",
                       agent_path="/root/code_reviewer"),
        ],
    )

    [spawn] = codex_rollout.child_spawns(_own(path))

    assert (spawn.thread_id, spawn.agent_path, spawn.model) == ("child-1", "/root/code_reviewer", "gpt-6.3-astra")
    assert spawn.started_at is not None


def test_limit_zero_returns_nothing(tmp_path):
    """`if limit else` treated 0 as "unlimited" and returned every thread."""
    today = date(2026, 8, 22)
    _write_rollout(tmp_path, today, "a", id="a")
    _write_rollout(tmp_path, today, "b", id="b")

    assert codex_rollout.discover_threads(tmp_path, since_days=7, today=today, now=DISCOVERY_NOW, limit=0) == []
    assert len(codex_rollout.discover_threads(tmp_path, since_days=7, today=today, now=DISCOVERY_NOW, limit=None)) == 2


# Noon, local time, on 20 December: day directories go by Codex's local date.
_CHILD_STARTED = datetime(2026, 12, 20, 12, 0).astimezone()


def _misnamed_rollout(sessions_dir, day, thread_id):
    """A rollout of `thread_id` whose file name does not carry the id."""
    day_dir = sessions_dir / f"{day.year:04d}" / f"{day.month:02d}" / f"{day.day:02d}"
    day_dir.mkdir(parents=True, exist_ok=True)
    (day_dir / "rollout-2026-12-20T12-00-00-elsewhere.jsonl").write_text(meta_line(id=thread_id) + "\n")


@pytest.mark.parametrize(
    "write,started_at,found",
    [
        pytest.param(lambda root: _write_rollout(root, date(2026, 12, 20), "c", id="child"), _CHILD_STARTED, True,
                     id="in-its-start-day"),
        # Created just before midnight, started just after.
        pytest.param(lambda root: _write_rollout(root, date(2026, 12, 19), "c", id="child"), _CHILD_STARTED, True,
                     id="in-the-day-before"),
        pytest.param(lambda root: _write_rollout(root, date(2026, 12, 18), "c", id="child"), _CHILD_STARTED, False,
                     id="two-days-away"),
        pytest.param(lambda root: _write_rollout(root, date(2026, 12, 18), "c", id="child"), None, True,
                     id="no-start-instant"),
        # `find_thread` would find it by reading line 1 of every rollout.
        pytest.param(lambda root: _misnamed_rollout(root, date(2026, 12, 20), "child"), _CHILD_STARTED, False,
                     id="file-name-without-the-id"),
    ],
)
def test_a_child_is_looked_for_only_where_its_start_says(tmp_path, write, started_at, found):
    write(tmp_path)

    meta = codex_rollout.find_child_thread(tmp_path, "child", started_at)

    assert (meta is not None and meta.thread_id == "child") is found


@pytest.mark.parametrize(
    "started_at",
    [
        # Its local day, or the day after it, is past what a `date` holds.
        pytest.param(datetime.max.replace(tzinfo=timezone.utc), id="last-instant"),
        pytest.param(datetime.min.replace(tzinfo=timezone.utc), id="first-instant"),
    ],
)
def test_a_child_started_at_the_edge_of_the_calendar_is_looked_for_without_raising(tmp_path, started_at):
    _write_rollout(tmp_path, date(2026, 12, 18), "c", id="other")

    assert codex_rollout.find_child_thread(tmp_path, "child", started_at) is None
