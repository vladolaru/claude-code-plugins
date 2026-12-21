#!/usr/bin/env python3
"""One authority for review run directories: location, allocation, layout.

Sole authority for durable review locations, fresh run allocation, the
retention sweep and the target-versus-run boundary. Its `ARTIFACTS` registry
owns every shared filename; `reviewer_lifecycle.py` owns the fixed
per-reviewer filenames.

External layout (under state_root()):
    reviews/<kind>/<safe-repo>/<safe-target>/     the *target dir*, cross-run state:
        .branch-review-baseline.json              incremental baseline
        runs/<run-id>/                            one run's artifacts
                                                  (run ids sort lexically; the
                                                  newest-named dir is the latest)
    sessions/<session id>/plugin-root             this session's plugin root, written by the hook
    pr-tests/<safe-repo>/<safe-target>/runs/<run-id>/
                                                  one `/pr-test` runtime verification run:
                                                  the PR_TEST_ARTIFACTS at the root, plus
                                                  evidence/ and tmp/. A sibling of reviews/
                                                  on purpose: it is not a review kind, and
                                                  nothing that walks review runs sees it.

Internal layout (inside a run dir): boundary files at the root, plus
pipeline/ (orchestration state), reviewers/<reviewer>/ (per-reviewer
artifacts, fixed filenames), synthesis/ (reconciliation + critic), tmp/
(sanctioned scratch).

`telemetry_log_path()` and `SAFE_RUN_ID_SEGMENT_RE` live here because the
telemetry producer and the uploader must agree on them and cannot import
each other.

Leaf module: stdlib only.
"""

import argparse
import errno
import fcntl
import hashlib
import json
import os
import re
import secrets
import shutil
import sys
import time
import unicodedata
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

# The format this module allocates: a run id it minted itself.
RUN_ID_RE = re.compile(r"^\d{8}T\d{6}Z-[0-9a-f]{4}$")
# The wider grammar a reader may accept as ONE safe path segment — used
# wherever a run id becomes part of a path built from data another machine
# produced (shared telemetry publication and loading). Deliberately looser
# than RUN_ID_RE, which only describes ids this allocator mints, and
# deliberately strict about traversal: no "..", no separators.
SAFE_RUN_ID_SEGMENT_RE = re.compile(r"(?!.*\.\.)[A-Za-z0-9][A-Za-z0-9._-]{0,255}\Z")
KEEP_RUNS = 10
KINDS = ("pr", "branch", "iterative")

PIPELINE_SUBDIR = "pipeline"
REVIEWERS_SUBDIR = "reviewers"
SYNTHESIS_SUBDIR = "synthesis"
SCRATCH_SUBDIR = "tmp"
_RUN_SUBDIRS = (PIPELINE_SUBDIR, REVIEWERS_SUBDIR, SYNTHESIS_SUBDIR, SCRATCH_SUBDIR)

# Runtime verification runs (`/pr-test`) live in a sibling tree, never under
# reviews/: nothing that walks review runs may see one, and KINDS stays the
# review vocabulary. A runtime run has no pipeline, reviewers or synthesis.
PR_TESTS_SUBDIR = "pr-tests"
EVIDENCE_SUBDIR = "evidence"
_PR_TEST_RUN_SUBDIRS = (EVIDENCE_SUBDIR, SCRATCH_SUBDIR)
PR_TEST_RUN_MODE = 0o700
PR_TEST_ARTIFACTS = {
    # key -> filename at the runtime run's root. Scripts resolve the two
    # they write through pr_test_artifact_path; the other two are written
    # by the orchestrator, and the verifying-prs-at-runtime skill spells them.
    "environment_brief": "environment-brief.md",
    "runtime_result": "runtime-result.json",
    "runtime_report": "runtime-report.md",
    "review_comment": "review-comment.md",
}
_IDENTITY_DIGEST_LENGTH = 12
_READABLE_SEGMENT_LENGTH = 80
_RUN_TIMESTAMP_FORMAT = "%Y%m%dT%H%M%SZ"
_ALLOCATION_LOCK_FILENAME = ".run-allocation.lock"
_ALLOCATION_LOCK_TIMEOUT_SECONDS = 10.0
_ALLOCATION_LOCK_POLL_SECONDS = 0.01

# Per-session state. `hooks/init-plugin-root.sh` writes this session's
# plugin root at sessions/<session id>/plugin-root before every Bash call
# (every shell in a session, a subagent's included, carries the same
# CLAUDE_CODE_SESSION_ID). One directory per session so the hook's sweep
# has one unit to remove and any later per-session fact has a home. The
# shell readers in agents/*.md spell the same path from
# ${PIRATEGOAT_TOOLS_HOME:-$HOME/.pirategoat-tools}.
SESSIONS_SUBDIR = "sessions"
PLUGIN_ROOT_POINTER_FILENAME = "plugin-root"
# The hook refuses to write any other id, so nothing else is ever read.
SESSION_ID_RE = re.compile(r"[A-Za-z0-9._-]+")


def run_tag(output_dir: str | Path) -> str:
    """Return a tag that tells this run from others, made of `[a-z0-9_]` only.

    Codex task names carry it, and Codex refuses a second spawn under a
    task name already used in the thread, so the tag must differ between
    any two runs. For a run directory this module allocated (its name
    matches `RUN_ID_RE`) the tag is the whole run id, lowercased with `-`
    replaced by `_` (`20261220T141858Z-2d29` gives `20261220t141858z_2d29`):
    the four-hex suffix alone is unique only within one timestamp, so two
    runs can share it, while the whole id carries the allocator's own
    uniqueness. Any other directory, such as the bare output directory
    pirategoat-bot passes, gets the first 12 hex characters of the SHA-256
    of its absolute path, so the same directory always yields the same tag.

    Such a directory is the run's only identity, so a second run in it has
    the first run's task names, and in the same Codex thread Codex would
    refuse them. No caller reaches that: the review commands allocate a
    run directory, and pirategoat-bot runs Claude Code, where no task
    name is used.
    """
    name = Path(output_dir).name
    if RUN_ID_RE.match(name):
        return name.lower().replace("-", "_")
    absolute = os.path.abspath(os.fspath(output_dir))
    return hashlib.sha256(absolute.encode("utf-8")).hexdigest()[:12]


def state_root() -> Path:
    override = os.environ.get("PIRATEGOAT_TOOLS_HOME", "")
    if override and os.path.isabs(override):
        return Path(override)
    return Path(os.path.expanduser("~")) / ".pirategoat-tools"


def _is_safe_session_id(session_id: str) -> bool:
    return (
        bool(session_id)
        and SESSION_ID_RE.fullmatch(session_id) is not None
        and session_id not in (".", "..")
    )


def current_session_id() -> str | None:
    """This process's Claude Code session id, or None when absent or unsafe.

    Not stripped: the hook's `case` and the shell readers never strip
    surrounding whitespace either, so an id like " s1" must be refused
    here exactly as it is refused there — stripping it would make this
    reader accept an id the hook never wrote a pointer for.
    """
    session = os.environ.get("CLAUDE_CODE_SESSION_ID", "")
    return session if _is_safe_session_id(session) else None


def session_dir(session_id: str) -> Path:
    """sessions/<session id>/ under state_root(); refuses an unsafe id."""
    if not _is_safe_session_id(session_id):
        raise ValueError(f"session id is not a safe path segment: {session_id!r}")
    return state_root() / SESSIONS_SUBDIR / session_id


def plugin_root_pointer(session_id: str) -> Path:
    """The file the hook writes this session's plugin root into."""
    return session_dir(session_id) / PLUGIN_ROOT_POINTER_FILENAME


def safe_segment(text: str) -> str:
    if not isinstance(text, str) or not text or not text.strip("."):
        raise ValueError("path identity must not be empty or dot-only")
    identity = unicodedata.normalize("NFC", text)
    readable = re.sub(r"[^a-zA-Z0-9._-]", "-", identity)
    readable = re.sub(r"-+", "-", readable).strip("-")
    readable = readable[:_READABLE_SEGMENT_LENGTH].rstrip("-") or "identity"
    digest = hashlib.sha256(identity.encode("utf-8")).hexdigest()[
        :_IDENTITY_DIGEST_LENGTH
    ]
    return f"{readable}--{digest}"


def _contained_target(base: Path, repo_root: str, target: str) -> Path:
    """<base>/<safe-repo>/<safe-target>, refused when it resolves outside base."""
    repo_identity = str(repo_root)
    if not repo_identity or not repo_identity.strip("."):
        raise ValueError("path identity must not be empty or dot-only")
    canonical_repo = str(Path(repo_identity).expanduser().resolve())
    candidate = base / safe_segment(canonical_repo) / safe_segment(target)
    try:
        candidate.resolve().relative_to(base.resolve())
    except ValueError as exc:
        raise ValueError("review target escapes review state root") from exc
    return candidate


def target_dir(kind: str, repo_root: str, target: str) -> Path:
    if kind not in KINDS:
        raise ValueError(f"unknown review kind: {kind!r}")
    return _contained_target(state_root() / "reviews" / kind, repo_root, target)


def pr_test_target_dir(repo_root: str, target: str) -> Path:
    """The target dir of a PR's runtime verification runs, outside reviews/."""
    return _contained_target(state_root() / PR_TESTS_SUBDIR, repo_root, target)


@contextmanager
def _allocation_lock(target: Path):
    target.mkdir(parents=True, exist_ok=True)
    lock_path = target / _ALLOCATION_LOCK_FILENAME
    lock_fd = os.open(lock_path, os.O_RDWR | os.O_CREAT, 0o600)
    acquired = False
    deadline = time.monotonic() + _ALLOCATION_LOCK_TIMEOUT_SECONDS
    try:
        while True:
            try:
                fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                acquired = True
                break
            except OSError as exc:
                if exc.errno not in {errno.EACCES, errno.EAGAIN}:
                    raise
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError(
                        f"timed out waiting for allocator lock: {lock_path}"
                    ) from exc
                time.sleep(min(_ALLOCATION_LOCK_POLL_SECONDS, remaining))
        yield
    finally:
        if acquired:
            fcntl.flock(lock_fd, fcntl.LOCK_UN)
        os.close(lock_fd)


def _next_timestamp(timestamp: str) -> str:
    current = datetime.strptime(timestamp, _RUN_TIMESTAMP_FORMAT)
    return (current + timedelta(seconds=1)).strftime(_RUN_TIMESTAMP_FORMAT)


def _next_run_id(target: Path) -> str:
    children = _run_dirs(target)
    timestamp = datetime.now(timezone.utc).strftime(_RUN_TIMESTAMP_FORMAT)
    if children:
        timestamp = max(timestamp, children[-1].name[:16])
    while True:
        suffixes = [
            int(child.name[-4:], 16)
            for child in children
            if child.name.startswith(timestamp + "-")
        ]
        random_suffix = int(secrets.token_hex(2), 16)
        if not suffixes:
            return f"{timestamp}-{random_suffix:04x}"
        greatest_suffix = max(suffixes)
        if greatest_suffix < 0xFFFF:
            suffix = max(random_suffix, greatest_suffix + 1)
            return f"{timestamp}-{suffix:04x}"
        timestamp = _next_timestamp(timestamp)


def allocate_run_dir(target: Path, subdirs=None, mode: int = 0o777) -> Path:
    """A fresh run directory under `target`, created with `mode`.

    The mode is given to `mkdir`, so a private directory is private from the
    moment it exists; the default leaves it to the umask, as before.
    """
    target = Path(target)
    subdirs = _RUN_SUBDIRS if subdirs is None else subdirs
    with _allocation_lock(target):
        runs = target / "runs"
        runs.mkdir(parents=True, exist_ok=True)
        while True:
            run_dir = runs / _next_run_id(target)
            try:
                run_dir.mkdir(mode=mode)
            except FileExistsError:
                continue
            try:
                for sub in subdirs:
                    (run_dir / sub).mkdir()
                _prune_runs_unlocked(target, KEEP_RUNS)
            except Exception:
                shutil.rmtree(run_dir, ignore_errors=True)
                raise
            return run_dir


def allocate_pr_test_run_dir(repo_root: str, target: str) -> Path:
    """A fresh runtime verification run: evidence/ and tmp/, newest ten kept.

    Only its owner can enter it. A run holds screenshots and request logs
    from signed-in sessions and, where the clone declares one, a snapshot of
    the environment with its secrets, and `~/.pirategoat-tools` is readable
    by other accounts on a shared machine. A review run holds neither and
    keeps the umask's mode.
    """
    return allocate_run_dir(
        pr_test_target_dir(repo_root, target), _PR_TEST_RUN_SUBDIRS,
        mode=PR_TEST_RUN_MODE,
    )


def pr_test_artifact_path(run_dir, key: str) -> Path:
    return Path(run_dir) / PR_TEST_ARTIFACTS[key]


def _run_dirs(target: Path) -> list[Path]:
    runs = target / "runs"
    if not runs.is_dir():
        return []
    return sorted(c for c in runs.iterdir() if c.is_dir() and RUN_ID_RE.match(c.name))


def latest_run_dir(target: Path) -> Path | None:
    target = Path(target)
    if not (target / "runs").is_dir():
        return None
    with _allocation_lock(target):
        children = _run_dirs(target)
        return children[-1] if children else None


def _prune_runs_unlocked(target: Path, keep: int) -> list[Path]:
    children = _run_dirs(target)
    deleted = children[:-keep] if keep > 0 else children
    for child in deleted:
        shutil.rmtree(child)
    return deleted


def prune_runs(target: Path, keep: int = KEEP_RUNS) -> list[Path]:
    target = Path(target)
    if not (target / "runs").is_dir():
        return []
    with _allocation_lock(target):
        return _prune_runs_unlocked(target, keep)


def reviewer_dir(run_dir, reviewer: str) -> Path:
    if (
        not isinstance(reviewer, str)
        or not reviewer
        or reviewer in {".", ".."}
        or "/" in reviewer
        or "\\" in reviewer
        or "\x00" in reviewer
    ):
        raise ValueError(f"invalid reviewer identity: {reviewer!r}")
    return Path(run_dir) / REVIEWERS_SUBDIR / reviewer


ARTIFACTS = {
    # key -> (subdir or "" for root, filename). The ONLY place these
    # filenames exist; every consumer resolves through artifact_path.
    "run_config": ("", "run-config.json"),
    "review_context": ("", "review-context.json"),
    "pipeline_result": ("", "pipeline-result.json"),
    "review_report": ("", "review-report.md"),
    "review_record": ("", "review-record.md"),
    "review_findings_json": ("", "review-findings.json"),
    "review_findings_md": ("", "review-findings.md"),
    "pipeline_state": (PIPELINE_SUBDIR, "pipeline-state.json"),
    "review_intake": (PIPELINE_SUBDIR, "review-intake.json"),
    "dispatch_plan": (PIPELINE_SUBDIR, "dispatch-plan.json"),
    "dispatch_plan_initial": (PIPELINE_SUBDIR, "dispatch-plan.initial.json"),
    "change_purpose": (PIPELINE_SUBDIR, "change-purpose.md"),
    "dependency_refresh": (PIPELINE_SUBDIR, "dependency-refresh.json"),
    "synthesis_agents": (PIPELINE_SUBDIR, "synthesis-agents.json"),
    "usage_snapshot": (PIPELINE_SUBDIR, "usage-snapshot.json"),
    "worktree_hygiene": (PIPELINE_SUBDIR, "worktree-hygiene.json"),
    "telemetry_log_path": (PIPELINE_SUBDIR, ".telemetry-log-path"),
    "worktree_baseline": (PIPELINE_SUBDIR, ".worktree-baseline.json"),
    "reconciliation_context": (SYNTHESIS_SUBDIR, "reconciliation-context.json"),
    "critic_adjustments": (SYNTHESIS_SUBDIR, "decision-critic-adjustments.json"),
    "critic_findings": (SYNTHESIS_SUBDIR, "decision-critic-findings.md"),
    "critic_verdict": (SYNTHESIS_SUBDIR, "decision-critic-verdict.json"),
}


def artifact_path(run_dir, key: str) -> Path:
    subdir, name = ARTIFACTS[key]
    base = Path(run_dir) / subdir if subdir else Path(run_dir)
    return base / name


def telemetry_manifest_path(log_path: str) -> str:
    """Return the manifest that sits beside a telemetry JSONL log.

    The one spelling of the ``.jsonl`` -> ``.manifest.json`` sibling rule,
    shared by the producer (``telemetry.py``) and the uploader
    (``telemetry_share.py``), which cannot import the producer.
    """
    if log_path.endswith(".jsonl"):
        return f"{log_path[:-len('.jsonl')]}.manifest.json"
    return f"{log_path}.manifest.json"


def telemetry_log_path(run_dir) -> str:
    """Return the telemetry JSONL path a run recorded in its marker, or "".

    The one spelling of the marker's location and read, shared by the
    producer (``telemetry.py``) and the uploader (``telemetry_share.py``),
    which cannot import the producer.

    A missing marker answers ""; an unreadable or non-UTF-8 one RAISES, so
    callers can tell "this run recorded no log" from "this run's marker is
    damaged" and choose their own failure policy.
    """
    marker = artifact_path(run_dir, "telemetry_log_path")
    if not marker.is_file():
        return ""
    return marker.read_text(encoding="utf-8").strip()


def synthesis_started_marker(run_dir, agent: str) -> Path:
    return Path(run_dir) / SYNTHESIS_SUBDIR / f"{agent}.synthesis-started"


def scratch_dir(run_dir) -> Path:
    return Path(run_dir) / SCRATCH_SUBDIR


def _cmd_allocate(args) -> int:
    target = target_dir(args.kind, args.repo_root, args.target)
    run_dir = allocate_run_dir(target)
    # The run dir is always freshly created — a directory is one run.
    artifact_path(run_dir, "run_config").write_text(
        json.dumps({"target_dir": str(target)}, indent=2) + "\n"
    )
    print(run_dir)
    return 0


def _cmd_latest(args) -> int:
    run_dir = latest_run_dir(target_dir(args.kind, args.repo_root, args.target))
    if run_dir is None:
        print("NO_RUNS", file=sys.stderr)
        return 1
    print(run_dir)
    return 0


def _cmd_allocate_pr_test(args) -> int:
    print(allocate_pr_test_run_dir(args.repo_root, args.target))
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("allocate-pr-test")
    p.add_argument("--repo-root", required=True)
    p.add_argument("--target", required=True)
    p.set_defaults(handler=_cmd_allocate_pr_test)
    for name, handler in (("allocate", _cmd_allocate), ("latest", _cmd_latest)):
        p = sub.add_parser(name)
        p.add_argument("--kind", required=True, choices=KINDS)
        p.add_argument("--repo-root", required=True)
        p.add_argument("--target", required=True)
        p.set_defaults(handler=handler)
    args = parser.parse_args(argv)
    return args.handler(args)


if __name__ == "__main__":
    raise SystemExit(main())
