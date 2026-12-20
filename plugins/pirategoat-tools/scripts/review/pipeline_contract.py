"""Shared vocabulary for the review pipeline modules."""

import hashlib
import re
import subprocess
from pathlib import Path

from .run_paths import artifact_path


SCRIPTS_DIR = Path(__file__).resolve().parent
PLUGIN_ROOT = SCRIPTS_DIR.parents[1]
AGENTS_DIR = PLUGIN_ROOT / "agents"

HOST_CLAUDE = "claude"
HOST_CODEX = "codex"
SUPPORTED_HOSTS = (HOST_CLAUDE, HOST_CODEX)

# The pipeline's machine projection of the reconciliation ledger, assembled
# at step 9 and re-assembled at step 11 after the critic adjustments land.
# Spelled here rather than in `orchestration.py` because BOTH sides need it
# and only one direction of that import is legal: `orchestration` imports
# `briefings` (for the coverage renderer), so `briefings` cannot import back.
# A hand-copied second spelling of an artifact filename is how the writer
# and the briefing that names it come apart.
REVIEW_RECORD_MD = artifact_path("", "review_record").name


def _host(config):
    """Return the persisted orchestration host."""
    host = (config or {}).get("host", HOST_CLAUDE)
    return host if host in SUPPORTED_HOSTS else HOST_CLAUDE


def _agent_definition_path(agent_name):
    """Return the canonical reviewer definition path for either host."""
    return AGENTS_DIR / f"{agent_name}.md"


def _codex_task_name(agent_name, run_tag="", attempt=1):
    """Map a reviewer name to Codex's lowercase task-name contract.

    Codex refuses a second spawn under a task name already used in the same
    thread, so a name must be unique per run and per attempt. With
    `run_tag` (the run's four-hex tag from `run_paths.run_tag()`, passed as
    a plain string) the name gains `_<run_tag>`, and `_<attempt>` when
    `attempt > 1`; without a tag it is the bare agent name and `attempt` is
    ignored. The 64-character limit covers the whole name: an agent part
    too long for the room left is shortened and suffixed with a digest of
    its full form, while the tag and attempt suffix are kept intact.
    """
    normalized = re.sub(r"[^a-z0-9_]", "_", str(agent_name).lower())
    if not normalized:
        normalized = "reviewer"
    if normalized[0] not in "abcdefghijklmnopqrstuvwxyz":
        normalized = f"reviewer_{normalized}"
    suffix = ""
    if run_tag:
        suffix = f"_{run_tag}" + (f"_{attempt}" if attempt > 1 else "")
    room = 64 - len(suffix)
    if len(normalized) > room:
        digest = hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:16]
        prefix_length = room - len(digest) - 1
        normalized = f"{normalized[:prefix_length]}_{digest}"
    return f"{normalized}{suffix}"


def codex_task_attempt(segment, agent_name, run_tag):
    """Return the attempt a Codex task name stands for, or None.

    1 for the bare agent name or the name tagged with `run_tag`; `n` for
    the tagged name followed by `_<n>` with `n >= 2`; None for anything
    else (another agent, another run, `_1`, a zero-padded number). The bare
    name is accepted because runs before task names carried the run tag
    (the three real runs of 20 December 2026) spawned under it. Every
    candidate is computed forward with `_codex_task_name()`; the agent name
    is never parsed back out of `segment`, so shortened long names and
    agent names that share a prefix match only themselves.
    """
    if segment in (_codex_task_name(agent_name), _codex_task_name(agent_name, run_tag)):
        return 1
    match = re.search(r"_(\d+)\Z", segment)
    if match and run_tag:
        attempt = int(match.group(1))
        if attempt >= 2 and segment == _codex_task_name(agent_name, run_tag, attempt):
            return attempt
    return None


def _codex_agent_instruction(agent_name):
    """Describe how Codex should reuse a canonical Claude agent definition."""
    return (
        f"In the message, first read `{_agent_definition_path(agent_name)}` "
        "completely. Treat its YAML frontmatter as Claude Code packaging "
        "metadata, do not translate its model or tool labels, and follow the "
        "Markdown reviewer instructions."
    )


def _stop_operation(config):
    """Return the host-native operation used to stop a subagent."""
    return "interrupt_agent" if _host(config) == HOST_CODEX else "TaskStop"


# ---------------------------------------------------------------------------
# Step Sequence
# ---------------------------------------------------------------------------

# Step 5's settlement of a run whose planner found no reviewable file.
# Orchestration writes the state key; the router reads it through the
# condition, so steps 6, 8, 9 and 10 (dispatch, reconciliation, record,
# critic) are routed around and the run publishes its abstention.
HAS_REVIEWABLE_FILES = "has_reviewable_files"
NOTHING_REVIEWABLE_STATE_KEY = "nothing_reviewable"

STEP_SEQUENCE = [
    {"step": 1,  "title": "Parse Input",            "phase": "SETUP",      "condition": "always"},
    {"step": 2,  "title": "Repo Setup",              "phase": "SETUP",      "condition": "needs_workspace_setup"},
    {"step": 3,  "title": "Gather Context",           "phase": "SETUP",      "condition": "always"},
    {"step": 4,  "title": "Fetch Issue Context",      "phase": "SETUP",      "condition": "has_unfetched_issues"},
    {"step": 5,  "title": "Dispatch Plan + Triage",   "phase": "EXECUTION",  "condition": "always"},
    {"step": 6,  "title": "Dispatch Agents",          "phase": "EXECUTION",  "condition": HAS_REVIEWABLE_FILES},
    {"step": 7,  "title": "Save Review Baseline",     "phase": "EXECUTION",  "condition": "always"},
    {"step": 8,  "title": "Reconcile + Verify",       "phase": "SYNTHESIS",  "condition": HAS_REVIEWABLE_FILES},
    {"step": 9,  "title": "Review Record",            "phase": "SYNTHESIS",  "condition": HAS_REVIEWABLE_FILES},
    {"step": 10, "title": "Decision Critic",          "phase": "VALIDATION", "condition": HAS_REVIEWABLE_FILES},
    {"step": 11, "title": "Author Report + Present Results", "phase": "OUTPUT", "condition": "always"},
    {"step": 12, "title": "Cleanup",                  "phase": "OUTPUT",     "condition": "interactive"},
]

_STEP_MAP = {s["step"]: s for s in STEP_SEQUENCE}

DEFAULT_AGENT_TIMEOUT = 1200  # 20 minutes — matches agents_status.py
CONTEXT_GATHER_TIMEOUT = (2 * 30 * 60) + 60  # two ecosystem-cache refreshes + grace
AGENT_WAIT_GRACE_SECONDS = 60


def _git_output(*args):
    """Return one Git identity value, or an empty string when unavailable."""
    try:
        return subprocess.check_output(
            ["git", *args], text=True, stderr=subprocess.DEVNULL, timeout=5
        ).strip()
    except Exception:
        return ""
