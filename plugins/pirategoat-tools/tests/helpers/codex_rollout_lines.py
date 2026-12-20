"""Hand-built Codex rollout lines, shared by the rollout reader's tests, the
Codex run source's tests and the usage snapshot's tests.

Each line builder returns one line's JSON text (`usage_record` returns
the entry as a dict, `counters` a record's usage block), so a test
spells out the schema it relies on. Every
line is `{"timestamp", "type", "payload"}`; the payload shapes follow
`analysis/codex_rollout.py`'s docstrings.
"""

import json


def meta_line(timestamp="2026-08-18T16:00:00.000Z", **overrides):
    """Build a session_meta line. Overrides are merged into the payload.

    The timestamp defaults to the earliest one used across the reader's
    fixtures, because line 1 is what scan_thread() takes as a thread's
    start time.
    """
    payload = {
        "session_id": "sess-1",
        "id": "thread-1",
        "parent_thread_id": None,
        "cwd": "/work/project",
        "originator": "codex-tui",
        "cli_version": "0.147.0",
    }
    payload.update(overrides)
    return json.dumps({"timestamp": timestamp, "type": "session_meta", "payload": payload})


def subagent_source(role="worker", agent_path="/root/child_1", depth=1, parent_thread_id="thread-root"):
    """A subagent's `session_meta.source`, the block `agent_path` is read from."""
    return {
        "subagent": {
            "thread_spawn": {
                "parent_thread_id": parent_thread_id,
                "depth": depth,
                "agent_path": agent_path,
                "agent_nickname": "Fermat the 3rd",
                "agent_role": role,
            }
        }
    }


def spawn_call(task_name, timestamp="2026-08-18T16:01:20.000Z", call_id="call-spawn"):
    """A `spawn_agent` function call asking for a child under `task_name`."""
    payload = {
        "type": "function_call",
        "name": "spawn_agent",
        "namespace": "collaboration",
        "arguments": json.dumps({"task_name": task_name, "message": "go"}),
        "call_id": call_id,
    }
    return json.dumps({"timestamp": timestamp, "type": "response_item", "payload": payload})


def child_started(thread_id, agent_path, model="gpt-6.3-astra", timestamp="2026-08-18T16:01:21.000Z"):
    """The `SubAgentActivity` `started` item a parent writes when a child starts."""
    return item_line(
        "SubAgentActivity", timestamp=timestamp, kind="started",
        agent_thread_id=thread_id, agent_path=agent_path, model=model,
    )


def item_line(item_type, timestamp="2026-08-18T16:01:30.000Z", **fields):
    """An `event_msg/item_completed` line holding one item of `item_type`."""
    item = {"type": item_type, "id": f"id-{item_type}"}
    item.update(fields)
    return json.dumps(
        {"timestamp": timestamp, "type": "event_msg", "payload": {"type": "item_completed", "item": item}}
    )


def event_line(payload_type, timestamp="2026-08-18T16:01:00.000Z", **fields):
    """An `event_msg` line of `payload_type` with these payload fields."""
    payload = {"type": payload_type}
    payload.update(fields)
    return json.dumps({"timestamp": timestamp, "type": "event_msg", "payload": payload})


def counters(**overrides):
    """A record's six usage counters; an override of None leaves one out."""
    values = {
        "input_tokens": 100,
        "cached_input_tokens": 80,
        "cache_write_input_tokens": 0,
        "output_tokens": 7,
        "reasoning_output_tokens": 3,
        "total_tokens": 107,
    }
    values.update(overrides)
    return {key: value for key, value in values.items() if value is not None}


def usage_record(
    response_id="resp-1",
    timestamp="2026-08-18T16:01:10.000Z",
    model="gpt-6.3-astra",
    turn_id="turn-1",
    **counter_overrides,
):
    """A token_usage_record entry as a dict; one model response's usage."""
    return {
        "timestamp": timestamp,
        "type": "token_usage_record",
        "payload": {
            "model": model,
            "response_id": response_id,
            "thread_id": "thread-1",
            "session_id": "sess-1",
            "turn_id": turn_id,
            "root_turn_id": turn_id,
            "usage": counters(**counter_overrides),
        },
    }


def turn_started(turn_id, initiating_agent_path=None, parent_turn_id=None, timestamp="2026-08-18T16:01:00.000Z"):
    """A `task_started` line; both attribution fields None is a human turn."""
    return event_line(
        "task_started",
        timestamp=timestamp,
        turn_id=turn_id,
        started_at=1_787_068_860,
        turn_attribution={
            "turn_id": turn_id,
            "root_turn_id": turn_id,
            "parent_turn_id": parent_turn_id,
            "initiating_agent_path": initiating_agent_path,
            "turn_trigger": "user",
        },
    )


def write_lines(path, lines):
    """Write the lines as a rollout file, one per line, and return its path."""
    path.write_text("\n".join(lines) + "\n")
    return path
