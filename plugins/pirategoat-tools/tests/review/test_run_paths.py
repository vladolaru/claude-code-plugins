"""run_paths — location, allocation, retention, and internal layout of review run dirs."""

import fcntl
import json
import os
import re
import stat
import subprocess
import sys
import time
from contextlib import ExitStack
from datetime import datetime, timezone
from pathlib import Path

import pytest

from review import run_paths
from helpers.session_ids import UNSAFE_SESSION_IDS


SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "review" / "run_paths.py"


@pytest.fixture
def home(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("PIRATEGOAT_TOOLS_HOME", raising=False)
    return tmp_path


class TestStateRoot:
    @pytest.mark.parametrize(
        "env_value, expect_default",
        [
            (None, True),
            ("elsewhere", False),
            ("relative/path", True),
        ],
        ids=["unset", "absolute-override", "relative-override-ignored"],
    )
    def test_state_root_honors_only_an_absolute_override(
        self, home, monkeypatch, tmp_path, env_value, expect_default
    ):
        if env_value is None:
            monkeypatch.delenv("PIRATEGOAT_TOOLS_HOME", raising=False)
        elif env_value == "elsewhere":
            override = tmp_path / "elsewhere"
            monkeypatch.setenv("PIRATEGOAT_TOOLS_HOME", str(override))
        else:
            monkeypatch.setenv("PIRATEGOAT_TOOLS_HOME", env_value)

        if expect_default:
            assert run_paths.state_root() == home / ".pirategoat-tools"
        else:
            assert run_paths.state_root() == tmp_path / "elsewhere"


class TestSessionDir:
    """One directory per Claude Code session under the state root.

    The plugin-root pointer the PreToolUse hook writes used to be one
    machine-wide file under /tmp, last writer wins across every open
    session. It now lives at sessions/<session id>/plugin-root, and this
    module is the only place Python spells that path.
    """

    def test_session_dir_is_under_the_state_root(self, home):
        assert run_paths.session_dir("abc-123") == home / ".pirategoat-tools" / "sessions" / "abc-123"

    def test_session_dir_honors_an_absolute_override(self, home, monkeypatch, tmp_path):
        monkeypatch.setenv("PIRATEGOAT_TOOLS_HOME", str(tmp_path / "elsewhere"))
        assert run_paths.session_dir("s1") == tmp_path / "elsewhere" / "sessions" / "s1"

    def test_plugin_root_pointer_is_the_fixed_filename_in_the_session_dir(self, home):
        assert run_paths.plugin_root_pointer("s1") == run_paths.session_dir("s1") / "plugin-root"

    @pytest.mark.parametrize("bad", UNSAFE_SESSION_IDS)
    def test_session_dir_refuses_an_unsafe_id(self, home, bad):
        with pytest.raises(ValueError):
            run_paths.session_dir(bad)

    def test_current_session_id_comes_from_the_environment(self, monkeypatch):
        monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "3933e13c-ebc1-4d08-ae95-533307b88d20")
        assert run_paths.current_session_id() == "3933e13c-ebc1-4d08-ae95-533307b88d20"

    @pytest.mark.parametrize("value", [None, *UNSAFE_SESSION_IDS])
    def test_current_session_id_is_none_when_unset_or_unsafe(self, monkeypatch, value):
        # Not stripped (F2): an id with surrounding whitespace (" s1") or a
        # trailing newline ("s1\n") must be refused here exactly as the
        # hook's case refuses it — a reader that stripped first would
        # accept an id the hook never wrote a pointer for.
        if value is None:
            monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)
        else:
            monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", value)
        assert run_paths.current_session_id() is None


class TestSafeSegment:
    def test_keeps_a_readable_prefix_and_stable_digest(self):
        segment = run_paths.safe_segment("feat/x y")

        assert segment.startswith("feat-x-y--")
        digest = segment.rsplit("--", 1)[1]
        assert len(digest) == 12
        assert set(digest) <= set("0123456789abcdef")

    def test_same_identity_is_deterministic(self):
        assert run_paths.safe_segment("a.B_c-1") == run_paths.safe_segment(
            "a.B_c-1"
        )

    def test_sanitization_collisions_keep_distinct_digests(self):
        assert run_paths.safe_segment("feature/foo") != run_paths.safe_segment(
            "feature-foo"
        )

    @pytest.mark.parametrize("bad", ["", ".", "..", "..."])
    def test_rejects_empty_and_dot_only_identities(self, bad):
        with pytest.raises(ValueError, match="empty or dot-only"):
            run_paths.safe_segment(bad)


class TestTargetDir:
    def test_builds_kind_repo_target_hierarchy(self, home):
        d = run_paths.target_dir("pr", "/Users/x/work/repo", "123")
        base = home / ".pirategoat-tools" / "reviews" / "pr"
        assert d.parent.parent == base
        assert d.parent.name.startswith("Users-x-work-repo--")
        assert d.name.startswith("123--")

    def test_target_sanitization_collisions_resolve_to_distinct_paths(self, home):
        slash = run_paths.target_dir("branch", "/repo", "feature/foo")
        hyphen = run_paths.target_dir("branch", "/repo", "feature-foo")

        assert slash != hyphen

    def test_repo_sanitization_collisions_resolve_to_distinct_paths(self, home):
        nested = run_paths.target_dir("branch", "/one/two-three", "main")
        flattened = run_paths.target_dir("branch", "/one-two/three", "main")

        assert nested != flattened

    def test_rejects_a_dot_only_repo_root(self, home):
        """`target`'s own dot-only rejection is `safe_segment`'s table
        (`TestSafeSegment::test_rejects_empty_and_dot_only_identities`);
        this is the pre-check that is `target_dir`'s own."""
        with pytest.raises(ValueError, match="empty or dot-only"):
            run_paths.target_dir("branch", "", "main")

    def test_rejects_a_resolved_target_outside_the_kind_directory(
        self, home, tmp_path
    ):
        repo_root = str(tmp_path / "repo")
        base = home / ".pirategoat-tools" / "reviews" / "branch"
        repo_dir = base / run_paths.safe_segment(str(Path(repo_root).resolve()))
        repo_dir.mkdir(parents=True)
        outside = tmp_path / "outside"
        outside.mkdir()
        (repo_dir / run_paths.safe_segment("main")).symlink_to(
            outside, target_is_directory=True
        )

        with pytest.raises(ValueError, match="escapes review state root"):
            run_paths.target_dir("branch", repo_root, "main")

    def test_rejects_an_unknown_kind(self, home):
        with pytest.raises(ValueError):
            run_paths.target_dir("nope", "/r", "t")


def test_run_tag_is_the_whole_run_id_or_a_stable_hash(tmp_path):
    """Two runs can share the four-hex suffix, so the tag is the whole id."""
    assert run_paths.run_tag(tmp_path / "20261220T141858Z-2d29") == "20261220t141858z_2d29"
    assert run_paths.run_tag(tmp_path / "20261220T110101Z-2d29") != run_paths.run_tag(
        tmp_path / "20261220T120101Z-2d29"
    )
    bare = run_paths.run_tag(tmp_path / "bot-output")
    assert re.fullmatch(r"[0-9a-f]{12}", bare) and bare == run_paths.run_tag(tmp_path / "bot-output")


class TestAllocateRunDir:
    def test_creates_run_dir_with_id_and_the_four_subdirs(self, home):
        target = run_paths.target_dir("branch", "/r", "feat-x")
        run = run_paths.allocate_run_dir(target)
        assert run.parent == target / "runs"
        assert run_paths.RUN_ID_RE.match(run.name)
        for sub in ("pipeline", "reviewers", "synthesis", "tmp"):
            assert (run / sub).is_dir()

    def test_latest_run_dir_is_the_newest_allocation(self, home):
        target = run_paths.target_dir("branch", "/r", "feat-x")
        run = run_paths.allocate_run_dir(target)
        assert run_paths.latest_run_dir(target) == run

    def test_suffix_exhaustion_keeps_run_id_within_four_hex_digits(self, home, monkeypatch):
        class FrozenDateTime(datetime):
            @classmethod
            def now(cls, tz):
                return datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc)

        monkeypatch.setattr(run_paths, "datetime", FrozenDateTime)
        monkeypatch.setattr(run_paths.secrets, "token_hex", lambda _size: "1000")
        target = run_paths.target_dir("branch", "/r", "feat-x")
        runs = target / "runs"
        runs.mkdir(parents=True)
        (runs / "20260102T030405Z-ffff").mkdir()

        run = run_paths.allocate_run_dir(target)

        assert run.name == "20260102T030406Z-1000"

    def test_retries_when_the_selected_run_id_collides(
        self, home, monkeypatch
    ):
        class FrozenDateTime(datetime):
            @classmethod
            def now(cls, tz):
                return datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc)

        target = run_paths.target_dir("branch", "/r", "feat-x")
        real_mkdir = Path.mkdir
        collided = []

        def collide_once(path, *args, **kwargs):
            if run_paths.RUN_ID_RE.match(path.name) and not collided:
                real_mkdir(path, *args, **kwargs)
                collided.append(path)
                raise FileExistsError(path)
            return real_mkdir(path, *args, **kwargs)

        monkeypatch.setattr(run_paths, "datetime", FrozenDateTime)
        monkeypatch.setattr(run_paths.secrets, "token_hex", lambda _size: "1000")
        monkeypatch.setattr(Path, "mkdir", collide_once)

        run = run_paths.allocate_run_dir(target)

        assert collided[0].name == "20260102T030405Z-1000"
        assert run.name == "20260102T030405Z-1001"

    def test_failed_initialization_removes_the_partial_run_and_releases_lock(
        self, home, monkeypatch
    ):
        target = run_paths.target_dir("branch", "/r", "feat-x")
        real_mkdir = Path.mkdir
        failed = False

        def fail_synthesis_once(path, *args, **kwargs):
            nonlocal failed
            if path.name == "synthesis" and not failed:
                failed = True
                raise OSError("injected initialization failure")
            return real_mkdir(path, *args, **kwargs)

        monkeypatch.setattr(Path, "mkdir", fail_synthesis_once)
        with pytest.raises(OSError, match="injected initialization failure"):
            run_paths.allocate_run_dir(target)

        runs_dir = target / "runs"
        assert list(runs_dir.iterdir()) == []

        monkeypatch.setattr(Path, "mkdir", real_mkdir)
        assert run_paths.allocate_run_dir(target).is_dir()

    def test_live_allocator_lock_times_out_and_an_unlocked_file_is_harmless(
        self, home, tmp_path
    ):
        target = run_paths.target_dir("branch", "/r", "feat-x")
        target.mkdir(parents=True)
        lock_path = target / ".run-allocation.lock"
        worker = """
import sys
import time
from pathlib import Path

sys.path.insert(0, sys.argv[1])
from review import run_paths

timeout = run_paths._ALLOCATION_LOCK_TIMEOUT_SECONDS = 0.05
started = time.monotonic()
try:
    run_paths.allocate_run_dir(Path(sys.argv[2]))
except TimeoutError as error:
    elapsed = time.monotonic() - started
    assert "allocator lock" in str(error), error
    assert elapsed >= timeout, "allocator expired before its deadline"
    assert elapsed < 1, f"contended allocator took {elapsed:.3f}s to report its deadline"
else:
    raise AssertionError("allocation succeeded while another process held its lock")
"""

        with lock_path.open("wb") as lock_file:
            fcntl.flock(lock_file, fcntl.LOCK_EX | fcntl.LOCK_NB)
            try:
                result = subprocess.run(
                    [sys.executable, "-c", worker, str(SCRIPT.parents[1]), str(target)],
                    cwd=tmp_path, capture_output=True, text=True, timeout=5,
                )
            except subprocess.TimeoutExpired:
                pytest.fail("contended allocator did not report its deadline within 5 seconds")
            assert result.returncode == 0, result.stderr
            assert not (target / "runs").exists()

        assert run_paths.allocate_run_dir(target).is_dir()

    def test_concurrent_processes_preserve_allocation_order_and_retention(
        self, home, tmp_path
    ):
        target = run_paths.target_dir("branch", "/r", "feat-x")
        (target / "runs").mkdir(parents=True)
        gate = tmp_path / "start"
        ready_dir = tmp_path / "ready"
        ready_dir.mkdir()
        scripts_dir = SCRIPT.parents[1]
        worker = """
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, sys.argv[1])
from review import run_paths

target = Path(sys.argv[2])
gate = Path(sys.argv[3])
ready = Path(sys.argv[4])
suffix = sys.argv[5]
delay = float(sys.argv[6])

class FrozenDateTime(datetime):
    @classmethod
    def now(cls, tz):
        return datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc)

run_paths.datetime = FrozenDateTime
run_paths.secrets.token_hex = lambda _size: suffix
real_iterdir = Path.iterdir
slowed = False

def slow_first_scan(path):
    global slowed
    entries = list(real_iterdir(path))
    if path == target / "runs" and not slowed:
        slowed = True
        time.sleep(delay)
    return iter(entries)

Path.iterdir = slow_first_scan
ready.touch()
deadline = time.monotonic() + 5
while not gate.exists():
    if time.monotonic() >= deadline:
        raise TimeoutError("start gate")
    time.sleep(0.005)
print(run_paths.allocate_run_dir(target))
"""
        suffixes = [
            "f000", "e000", "d000", "c000", "b000", "a000",
            "9000", "8000", "7000", "6000", "5000", "4000",
        ]
        def stop(process):
            if process.poll() is None:
                process.kill()
            process.communicate(timeout=5)

        with ExitStack() as children:
            processes = []
            for index, suffix in enumerate(suffixes):
                process = subprocess.Popen(
                    [
                        sys.executable,
                        "-c",
                        worker,
                        str(scripts_dir),
                        str(target),
                        str(gate),
                        str(ready_dir / str(index)),
                        suffix,
                        str(0.1 + index * 0.01),
                    ],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    cwd=tmp_path,
                )
                children.callback(stop, process)
                processes.append(process)

            deadline = time.monotonic() + 5
            while len(list(ready_dir.iterdir())) != len(processes):
                for process in processes:
                    if process.poll() is not None:
                        _, stderr = process.communicate(timeout=5)
                        pytest.fail(f"allocator exited before reaching the start gate: {stderr}")
                if time.monotonic() >= deadline:
                    pytest.fail("concurrent allocators did not reach the start gate")
                time.sleep(0.005)

            # Every process enters the allocator once. The scan pause under
            # the first acquired lock gives the others a chance to wait.
            gate.touch()
            results = [process.communicate(timeout=15) for process in processes]

        for process, (_stdout, stderr) in zip(processes, results):
            assert process.returncode == 0, stderr
            assert not stderr
        allocated = [Path(stdout.strip()) for stdout, _stderr in results]
        assert len(set(allocated)) == len(processes)
        survivors = sorted(
            path for path in (target / "runs").iterdir()
            if path.is_dir() and run_paths.RUN_ID_RE.match(path.name)
        )
        creation_order = sorted(survivors, key=lambda path: path.stat().st_mtime_ns)
        assert len(survivors) == run_paths.KEEP_RUNS
        assert survivors == sorted(allocated)[-run_paths.KEEP_RUNS:]
        assert creation_order == survivors
        assert run_paths.latest_run_dir(target) == survivors[-1]


class TestPruneRuns:
    def test_keeps_the_newest_ten(self, home):
        target = run_paths.target_dir("branch", "/r", "feat-x")
        previous = [
            target / "runs" / f"20000101T000000Z-{index:04x}" for index in range(11)
        ]
        for run in previous:
            run.mkdir(parents=True)

        allocated = run_paths.allocate_run_dir(target)

        assert sorted((target / "runs").iterdir()) == [*previous[2:], allocated]
        assert run_paths.latest_run_dir(target) == allocated


class TestInternalLayout:
    @pytest.mark.parametrize("bad", ["", ".", "..", "a/b", "a\\b", "a\x00b"])
    def test_reviewer_dir_rejects_unsafe_identities(self, tmp_path, bad):
        with pytest.raises(ValueError):
            run_paths.reviewer_dir(tmp_path, bad)

    def test_artifact_path_resolves_each_group(self, tmp_path):
        assert run_paths.artifact_path(tmp_path, "run_config") == tmp_path / "run-config.json"
        assert run_paths.artifact_path(tmp_path, "pipeline_state") == tmp_path / "pipeline" / "pipeline-state.json"
        assert run_paths.artifact_path(tmp_path, "reconciliation_context") == tmp_path / "synthesis" / "reconciliation-context.json"
        assert run_paths.reviewer_dir(tmp_path, "a11y") == tmp_path / "reviewers" / "a11y"
        assert run_paths.synthesis_started_marker(tmp_path, "decision-reviewer") == tmp_path / "synthesis" / "decision-reviewer.synthesis-started"
        assert run_paths.scratch_dir(tmp_path) == tmp_path / "tmp"

    def test_artifact_registry_is_the_exact_run_contract(self):
        """Only the root (`""`) entries are pinned exactly: they are a
        cross-repo contract (pirategoat-bot reads `pipeline-result.json`
        and `review-report.md` directly). The grouped entries are not —
        every consumer resolves them through `artifact_path`, so a
        rename there is not a break this test needs to catch."""
        root_entries = {
            key: filename
            for key, (subdir, filename) in run_paths.ARTIFACTS.items()
            if subdir == ""
        }
        assert root_entries == {
            "run_config": "run-config.json",
            "review_context": "review-context.json",
            "pipeline_result": "pipeline-result.json",
            "review_report": "review-report.md",
            "review_record": "review-record.md",
            "review_findings_json": "review-findings.json",
            "review_findings_md": "review-findings.md",
        }

    def test_artifact_path_rejects_unknown_keys(self, tmp_path):
        with pytest.raises(KeyError):
            run_paths.artifact_path(tmp_path, "nope")


class TestArtifactLiteralAuthority:
    def test_run_artifact_literals_exist_only_in_path_authorities(self):
        scripts = Path(__file__).resolve().parents[2] / "scripts"
        from iterative_review import paths as iterative_paths

        allowed = {
            scripts / "review" / "run_paths.py",
            scripts / "review" / "reviewer_lifecycle.py",
            scripts / "iterative_review" / "paths.py",
        }
        literals = {
            filename for _subdir, filename in run_paths.ARTIFACTS.values()
        } | {
            filename
            for _subdir, filename in iterative_paths.ITERATIVE_ARTIFACTS.values()
        } | set(iterative_paths.ROUND_ARTIFACTS.values()) | {
            "scope-summary",
            "scoped-diff.patch",
            ".synthesis-started",
        }
        violations = []
        for root in (
            scripts / "review",
            scripts / "analysis",
            scripts / "hosts",
            scripts / "iterative_review",
        ):
            for path in root.rglob("*.py"):
                if path in allowed:
                    continue
                text = path.read_text(encoding="utf-8")
                for literal in sorted(literals):
                    if literal in text:
                        violations.append(f"{path.relative_to(scripts)}: {literal}")
        assert violations == []


class TestCli:
    def _run(self, home, *args):
        return subprocess.run(
            [sys.executable, str(SCRIPT), *args],
            capture_output=True, text=True,
            env={**os.environ, "HOME": str(home), "PIRATEGOAT_TOOLS_HOME": ""},
        )

    def test_allocate_and_latest_report_the_same_configured_run(self, home):
        target_args = ("--kind", "pr", "--repo-root", "/r", "--target", "42")
        allocated = self._run(home, "allocate", *target_args)
        assert allocated.returncode == 0, allocated.stderr
        run_dir = Path(allocated.stdout.strip())
        assert run_dir.is_absolute()
        assert run_dir.parent == run_paths.target_dir("pr", "/r", "42") / "runs"
        assert run_dir.is_dir()
        config = json.loads((run_dir / "run-config.json").read_text())
        assert config == {"target_dir": str(run_dir.parent.parent)}

        latest = self._run(home, "latest", *target_args)

        assert latest.returncode == 0, latest.stderr
        assert latest.stdout.splitlines() == [str(run_dir)]

    def test_allocate_rejects_a_dot_only_direct_cli_target(self, home):
        """The dot-only value table is `TestSafeSegment`'s; this is the
        CLI's own proof of a nonzero exit and no directory created."""
        result = self._run(
            home,
            "allocate",
            "--kind",
            "branch",
            "--repo-root",
            "/r",
            "--target",
            "",
        )

        assert result.returncode != 0
        assert not (home / ".pirategoat-tools" / "reviews").exists()

    def test_latest_on_an_empty_target_exits_1_with_no_runs(self, home):
        result = self._run(home, "latest", "--kind", "pr", "--repo-root", "/r", "--target", "99")
        assert result.returncode == 1
        assert "NO_RUNS" in result.stderr


class TestPrTestTree:
    """Runtime verification runs: a sibling tree no review walker can see."""

    def test_target_is_under_pr_tests_and_never_under_reviews(self, home):
        d = run_paths.pr_test_target_dir("/Users/x/work/repo", "123")
        assert d.parent.parent == home / ".pirategoat-tools" / "pr-tests"
        assert d.parent.name.startswith("Users-x-work-repo--")
        assert d.name.startswith("123--")
        assert "reviews" not in d.parts

    def test_allocation_creates_only_evidence_and_tmp(self, home):
        run = run_paths.allocate_pr_test_run_dir("/r", "7")
        assert run.parent == run_paths.pr_test_target_dir("/r", "7") / "runs"
        assert run_paths.RUN_ID_RE.match(run.name)
        assert sorted(p.name for p in run.iterdir()) == ["evidence", "tmp"]

    def test_only_the_owner_can_enter_a_runtime_run(self, home):
        """It holds signed-in screenshots and, where the clone declares one,
        a snapshot with the environment's secrets. A review run holds
        neither and keeps the mode the umask gives it."""
        old_umask = os.umask(0o022)
        try:
            run = run_paths.allocate_pr_test_run_dir("/r", "7")
            review = run_paths.allocate_run_dir(run_paths.target_dir("pr", "/r", "7"))
        finally:
            os.umask(old_umask)
        assert stat.S_IMODE(run.stat().st_mode) == 0o700
        assert stat.S_IMODE(review.stat().st_mode) == 0o755

    def test_artifacts_resolve_at_the_run_root_from_their_own_registry(self, home):
        run = run_paths.allocate_pr_test_run_dir("/r", "7")
        assert (
            run_paths.pr_test_artifact_path(run, "runtime_result")
            == run / "runtime-result.json"
        )
        with pytest.raises(KeyError):
            run_paths.pr_test_artifact_path(run, "review_report")

    def test_cli_allocates_a_run(self, home):
        allocated = subprocess.run(
            [sys.executable, str(SCRIPT), "allocate-pr-test",
             "--repo-root", "/r", "--target", "7"],
            capture_output=True, text=True, check=True,
        ).stdout.strip()
        assert Path(allocated).is_dir()
        assert "pr-tests" in Path(allocated).parts
