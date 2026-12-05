"""Tests for the dependency-refresh validating save channel."""

import json
import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest


TESTS_DIR = Path(__file__).resolve().parent.parent
PLUGIN_ROOT = TESTS_DIR.parent
SCRIPTS_DIR = PLUGIN_ROOT / "scripts"
SCRIPT = SCRIPTS_DIR / "review" / "dependency_refresh.py"

from review import dependency_refresh, run_paths


def _canonical(output_dir):
    return run_paths.artifact_path(output_dir, "dependency_refresh")


@pytest.fixture
def empty_git_repo(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", str(repo)], check=True, capture_output=True)
    return repo


@pytest.fixture
def git_repo(empty_git_repo):
    repo = empty_git_repo
    (repo / "tracked.txt").write_text("initial\n", encoding="utf-8")
    subprocess.run(
        ["git", "-C", str(repo), "add", "tracked.txt"],
        check=True,
        capture_output=True,
    )
    subprocess.run(
        [
            "git",
            "-C",
            str(repo),
            "-c",
            "user.name=Dependency Refresh Test",
            "-c",
            "user.email=dependency-refresh@example.com",
            "commit",
            "-m",
            "Initial commit",
        ],
        check=True,
        capture_output=True,
    )
    return repo


def _request(status="completed", commands=None):
    if commands is None:
        commands = [{
            "directory": ".",
            "command": "repo-tool install --locked",
            "exit_status": "ok",
        }]
    return {"schema": 1, "status": status, "commands": commands}


def _write_request(path, payload):
    path.write_text(json.dumps(payload), encoding="utf-8")


class TestObserveTrackedWorktree:
    def test_clean_tracked_worktree_is_false(self, git_repo):
        assert dependency_refresh.observe_tracked_worktree(git_repo) == {
            "tracked_files_dirty": False,
            "dirty_files": [],
        }

    def test_dirty_tracked_paths_are_reported_and_bounded(self, git_repo):
        for index in range(25):
            path = git_repo / f"tracked-{index:02d}.txt"
            path.write_text("initial\n", encoding="utf-8")
        subprocess.run(
            ["git", "-C", str(git_repo), "add", "--all"],
            check=True,
            capture_output=True,
        )
        subprocess.run(
            [
                "git", "-C", str(git_repo),
                "-c", "user.name=Dependency Refresh Test",
                "-c", "user.email=dependency-refresh@example.com",
                "commit", "-m", "Add tracked files",
            ],
            check=True,
            capture_output=True,
        )
        for index in range(25):
            (git_repo / f"tracked-{index:02d}.txt").write_text(
                "changed\n", encoding="utf-8"
            )

        observation = dependency_refresh.observe_tracked_worktree(git_repo)

        assert observation["tracked_files_dirty"] is True
        assert observation["dirty_files"] == [
            f"tracked-{index:02d}.txt" for index in range(20)
        ]

    def test_untracked_files_do_not_make_the_worktree_dirty(self, git_repo):
        (git_repo / "scratch.txt").write_text("untracked\n", encoding="utf-8")

        assert dependency_refresh.observe_tracked_worktree(git_repo) == {
            "tracked_files_dirty": False,
            "dirty_files": [],
        }

    def test_git_failure_is_unknown_evidence(self, tmp_path, monkeypatch):
        monkeypatch.setattr(
            dependency_refresh.subprocess,
            "run",
            lambda *args, **kwargs: subprocess.CompletedProcess(
                args[0], 1, stdout="", stderr="broken"
            ),
        )

        assert dependency_refresh.observe_tracked_worktree(tmp_path) == {
            "tracked_files_dirty": None,
            "dirty_files": [],
        }

    def test_dirty_path_strings_are_bounded(self, tmp_path, monkeypatch):
        monkeypatch.setattr(
            dependency_refresh.subprocess,
            "run",
            lambda *args, **kwargs: subprocess.CompletedProcess(
                args[0], 0, stdout=f" M {'x' * 501}\n", stderr=""
            ),
        )

        assert dependency_refresh.observe_tracked_worktree(tmp_path) == {
            "tracked_files_dirty": True,
            "dirty_files": ["x" * 500],
        }


class TestSaveReport:
    @pytest.mark.parametrize(
        ("status", "commands"),
        [
            ("not_needed", []),
            ("completed", None),
        ],
    )
    def test_all_declared_outcomes_are_publishable(
        self, git_repo, tmp_path, status, commands
    ):
        output_dir = tmp_path / "out"
        output_dir.mkdir()
        report_path = tmp_path / "request.json"
        payload = _request(status=status, commands=commands)
        if commands is None and status != "not_needed":
            payload = _request(status=status)
        _write_request(report_path, payload)

        problems = dependency_refresh.save_report(
            output_dir, report_path, git_repo
        )

        saved = json.loads(
            _canonical(output_dir).read_text(encoding="utf-8")
        )
        assert problems == []
        assert saved == {
            **payload,
            "tracked_files_dirty": False,
            "dirty_files": [],
        }

    def test_failed_refresh_with_dirty_final_state_is_published(
        self, git_repo, tmp_path
    ):
        output_dir = tmp_path / "out"
        output_dir.mkdir()
        report_path = tmp_path / "request.json"
        _write_request(
            report_path,
            _request(
                status="failed",
                commands=[{
                    "directory": ".",
                    "command": "repo-tool install --locked",
                    "exit_status": "failed",
                }],
            ),
        )
        (git_repo / "tracked.txt").write_text("changed\n", encoding="utf-8")

        problems = dependency_refresh.save_report(
            output_dir=output_dir,
            report_path=report_path,
            repo_root=git_repo,
        )

        saved = json.loads(
            _canonical(output_dir).read_text(encoding="utf-8")
        )
        assert problems == []
        assert saved["status"] == "failed"
        assert saved["tracked_files_dirty"] is True
        assert saved["dirty_files"] == ["tracked.txt"]

    def test_unknown_final_state_is_published(self, git_repo, tmp_path, monkeypatch):
        output_dir = tmp_path / "out"
        output_dir.mkdir()
        report_path = tmp_path / "request.json"
        _write_request(report_path, _request())
        monkeypatch.setattr(
            dependency_refresh,
            "observe_tracked_worktree",
            lambda _repo_root: {"tracked_files_dirty": None, "dirty_files": []},
        )

        assert dependency_refresh.save_report(
            output_dir, report_path, git_repo
        ) == []
        saved = dependency_refresh.load_dependency_refresh_report(output_dir)
        assert saved["tracked_files_dirty"] is None
        assert saved["dirty_files"] == []

    def test_arbitrary_printable_command_is_reported_without_policy_parsing(
        self, git_repo, tmp_path
    ):
        output_dir = tmp_path / "out"
        output_dir.mkdir()
        report_path = tmp_path / "request.json"
        command = "custom-runner sync --mode surprising && echo reported"
        _write_request(
            report_path,
            _request(commands=[{
                "directory": "workspace/tools",
                "command": command,
                "exit_status": "ok",
            }]),
        )

        assert dependency_refresh.save_report(
            output_dir, report_path, git_repo
        ) == []
        assert dependency_refresh.load_dependency_refresh_report(output_dir)[
            "commands"
        ][0]["command"] == command

    def test_invalid_request_preserves_previous_canonical_bytes(
        self, tmp_path
    ):
        output_dir = tmp_path / "out"
        output_dir.mkdir()
        canonical = _canonical(output_dir)
        canonical.parent.mkdir(parents=True)
        canonical.write_bytes(b'{"existing":true}\n')
        report_path = tmp_path / "request.json"
        _write_request(
            report_path,
            {**_request(), "tracked_files_dirty": False},
        )

        problems = dependency_refresh.save_report(
            output_dir, report_path, tmp_path
        )

        assert problems == ["'tracked_files_dirty' is script-owned"]
        assert canonical.read_bytes() == b'{"existing":true}\n'

    def test_write_failure_preserves_previous_canonical_bytes(
        self, git_repo, tmp_path, monkeypatch
    ):
        output_dir = tmp_path / "out"
        output_dir.mkdir()
        canonical = _canonical(output_dir)
        canonical.parent.mkdir(parents=True)
        canonical.write_bytes(b'{"existing":true}\n')
        report_path = tmp_path / "request.json"
        _write_request(report_path, _request())

        def fail_replace(source, destination):
            if Path(destination) == canonical:
                raise OSError("disk unavailable")
            real_replace(source, destination)

        real_replace = os.replace
        monkeypatch.setattr(os, "replace", fail_replace)

        with pytest.raises(OSError, match="disk unavailable"):
            dependency_refresh.save_report(output_dir, report_path, git_repo)
        assert canonical.read_bytes() == b'{"existing":true}\n'
        assert list(canonical.parent.iterdir()) == [canonical]

    def test_a_second_save_keeps_the_report_it_replaces(self, git_repo, tmp_path):
        """Run B (2026-09-14) saved a false `failed`, then a `completed`
        that overwrote it; nothing showed the first record ever existed."""
        output_dir = tmp_path / "out"
        output_dir.mkdir()
        report_path = tmp_path / "request.json"
        _write_request(report_path, _request(status="failed"))
        first_clock = datetime(2026, 9, 14, 10, 20, tzinfo=timezone.utc)
        assert dependency_refresh.save_report(output_dir, report_path, git_repo, now=first_clock) == []
        _write_request(report_path, _request(status="completed"))
        second_clock = datetime(2026, 9, 14, 10, 25, tzinfo=timezone.utc)
        assert dependency_refresh.save_report(output_dir, report_path, git_repo, now=second_clock) == []

        canonical = json.loads(_canonical(output_dir).read_text())
        assert canonical["status"] == "completed"
        assert len(canonical["superseded"]) == 1
        assert canonical["superseded"][0]["status"] == "failed"
        assert canonical["superseded"][0]["superseded_at"] == second_clock.isoformat()
        assert "superseded" not in canonical["superseded"][0]
        assert dependency_refresh.validate_canonical_report(canonical) == []
        assert dependency_refresh.load_dependency_refresh_report(output_dir) == canonical

    def test_an_identical_second_save_records_no_supersession(self, git_repo, tmp_path):
        output_dir = tmp_path / "out"
        output_dir.mkdir()
        report_path = tmp_path / "request.json"
        _write_request(report_path, _request())
        dependency_refresh.save_report(output_dir, report_path, git_repo)
        dependency_refresh.save_report(output_dir, report_path, git_repo)
        canonical = json.loads(_canonical(output_dir).read_text())
        assert "superseded" not in canonical

    def test_supersessions_are_bounded_newest_last(self, git_repo, tmp_path):
        output_dir = tmp_path / "out"
        output_dir.mkdir()
        report_path = tmp_path / "request.json"
        statuses = ["failed", "partial", "completed", "failed", "partial", "completed", "failed"]
        for index, status in enumerate(statuses):
            _write_request(report_path, _request(status=status))
            clock = datetime(2026, 9, 14, 10, index, tzinfo=timezone.utc)
            assert dependency_refresh.save_report(output_dir, report_path, git_repo, now=clock) == []
        canonical = json.loads(_canonical(output_dir).read_text())
        assert canonical["status"] == "failed"
        assert [entry["status"] for entry in canonical["superseded"]] == ["partial", "completed", "failed", "partial", "completed"]

    def test_a_request_may_not_carry_superseded(self, tmp_path):
        output_dir = tmp_path / "out"
        output_dir.mkdir()
        report_path = tmp_path / "request.json"
        _write_request(report_path, {**_request(), "superseded": []})
        problems = dependency_refresh.save_report(output_dir, report_path, tmp_path)
        assert problems == ["'superseded' is script-owned"]


class TestRequestValidation:
    @pytest.mark.parametrize(
        ("mutation", "expected"),
        [
            (lambda value: value.update(schema=2), ["'schema' must be 1"]),
            (lambda value: value.update(schema=True), ["'schema' must be 1"]),
            (
                lambda value: value.update(status="ok"),
                ["'status' must be one of: not_needed, completed, partial, failed"],
            ),
            (
                lambda value: value["commands"][0].update(exit_status="unknown"),
                ["commands[0].exit_status must be one of: ok, failed"],
            ),
            (
                lambda value: value.update(commands=["not-an-object"]),
                ["commands[0] must be an object"],
            ),
            (
                lambda value: value.update(commands=_request()["commands"] * 33),
                ["'commands' must contain at most 32 entries"],
            ),
            (
                lambda value: value["commands"][0].update(directory="d" * 201),
                ["commands[0].directory must contain at most 200 characters"],
            ),
            (
                lambda value: value["commands"][0].update(command="x" * 501),
                ["commands[0].command must contain at most 500 characters"],
            ),
            (
                lambda value: value["commands"][0].update(command="bad\ncommand"),
                ["commands[0].command must be printable"],
            ),
            (
                lambda value: value.update(status="not_needed"),
                ["'not_needed' requires an empty 'commands' list"],
            ),
        ],
    )
    def test_invalid_shapes_are_rejected(self, mutation, expected):
        payload = _request()
        mutation(payload)

        assert dependency_refresh.validate_report_request(payload) == expected

    def test_script_owned_and_unknown_fields_are_collected(self):
        payload = {
            **_request(),
            "tracked_files_dirty": False,
            "dirty_files": [],
            "extra": True,
        }
        payload["commands"][0]["manager"] = "custom"

        assert dependency_refresh.validate_report_request(payload) == [
            "'dirty_files' is script-owned",
            "'tracked_files_dirty' is script-owned",
            "unknown top-level field: 'extra'",
            "unknown commands[0] field: 'manager'",
        ]

    def test_missing_required_fields_are_collected(self):
        assert dependency_refresh.validate_report_request({}) == [
            "missing required field: 'schema'",
            "missing required field: 'status'",
            "missing required field: 'commands'",
        ]

    @pytest.mark.parametrize(
        ("raw", "expected_fragment"),
        [
            pytest.param(b"\xff", "valid UTF-8", id="invalid-utf8"),
            pytest.param(b'{"schema":', "valid JSON", id="malformed-json"),
            pytest.param(b"[]", "JSON object", id="non-object"),
            pytest.param(
                b"x" * (1024 * 1024 + 1),
                "at most 1048576 bytes",
                id="oversized",
            ),
        ],
    )
    def test_invalid_report_files_are_rejected(
        self, tmp_path, raw, expected_fragment
    ):
        output_dir = tmp_path / "out"
        output_dir.mkdir()
        report_path = tmp_path / "request.json"
        report_path.write_bytes(raw)

        problems = dependency_refresh.save_report(
            output_dir, report_path, tmp_path
        )

        assert any(expected_fragment in problem for problem in problems)
        assert not _canonical(output_dir).exists()


class TestCanonicalValidation:
    def test_loader_accepts_only_the_complete_canonical_shape(
        self, git_repo, tmp_path
    ):
        output_dir = tmp_path / "out"
        output_dir.mkdir()
        report_path = tmp_path / "request.json"
        _write_request(report_path, _request())
        dependency_refresh.save_report(output_dir, report_path, git_repo)

        assert dependency_refresh.load_dependency_refresh_report(output_dir) == {
            **_request(),
            "tracked_files_dirty": False,
            "dirty_files": [],
        }

    @pytest.mark.parametrize(
        "payload",
        [
            _request(),
            {**_request(), "tracked_files_dirty": "false", "dirty_files": []},
            {**_request(), "tracked_files_dirty": False, "dirty_files": [1]},
            {
                **_request(),
                "tracked_files_dirty": False,
                "dirty_files": ["x" * 501],
            },
            {
                **_request(),
                "tracked_files_dirty": False,
                "dirty_files": [],
                "extra": True,
            },
        ],
    )
    def test_loader_rejects_incomplete_or_invalid_canonical_shapes(
        self, tmp_path, payload
    ):
        canonical = _canonical(tmp_path)
        canonical.parent.mkdir(parents=True)
        canonical.write_text(
            json.dumps(payload), encoding="utf-8"
        )

        assert dependency_refresh.load_dependency_refresh_report(tmp_path) is None


class TestSaveCli:
    def test_invalid_input_prints_each_problem_and_does_not_publish(
        self, empty_git_repo, tmp_path
    ):
        output_dir = tmp_path / "out"
        output_dir.mkdir()
        report_path = tmp_path / "request.json"
        _write_request(report_path, {"extra": True})

        proc = subprocess.run(
            [
                sys.executable,
                str(SCRIPT),
                "save",
                "--output-dir",
                str(output_dir),
                "--report",
                str(report_path),
            ],
            cwd=empty_git_repo,
            capture_output=True,
            text=True,
        )

        assert proc.returncode == 1
        assert proc.stdout == ""
        assert proc.stderr.splitlines() == [
            "INVALID dependency refresh report: missing required field: 'schema'",
            "INVALID dependency refresh report: missing required field: 'status'",
            "INVALID dependency refresh report: missing required field: 'commands'",
            "INVALID dependency refresh report: unknown top-level field: 'extra'",
        ]
        assert not _canonical(output_dir).exists()

    def test_missing_input_is_an_io_failure_not_invalid_report(
        self, empty_git_repo, tmp_path
    ):
        output_dir = tmp_path / "out"
        output_dir.mkdir()
        missing_report = tmp_path / "missing-request.json"

        proc = subprocess.run(
            [
                sys.executable,
                str(SCRIPT),
                "save",
                "--output-dir",
                str(output_dir),
                "--report",
                str(missing_report),
            ],
            cwd=empty_git_repo,
            capture_output=True,
            text=True,
        )

        assert proc.returncode != 0
        assert proc.stdout == ""
        assert "INVALID dependency refresh report:" not in proc.stderr
        assert "No such file or directory" in proc.stderr
        assert dependency_refresh.load_dependency_refresh_report(output_dir) is None

    def test_saved_echo_stays_the_exact_gate_literal(self, git_repo, tmp_path):
        """The step-3 briefing gates on the literal `SAVED
        pipeline/dependency-refresh.json` line; a suffix on a re-save would
        make exactly this task's supersession miss the gate."""
        output_dir = tmp_path / "out"
        output_dir.mkdir()
        report_path = tmp_path / "request.json"

        def _save(status):
            _write_request(report_path, _request(status=status))
            return subprocess.run(
                [
                    sys.executable,
                    str(SCRIPT),
                    "save",
                    "--output-dir",
                    str(output_dir),
                    "--report",
                    str(report_path),
                ],
                cwd=git_repo,
                capture_output=True,
                text=True,
            )

        first = _save("failed")
        assert first.returncode == 0, first.stderr
        assert first.stdout.splitlines() == ["SAVED pipeline/dependency-refresh.json"]

        second = _save("completed")
        assert second.returncode == 0, second.stderr
        assert second.stdout.splitlines() == [
            "SAVED pipeline/dependency-refresh.json",
            "SUPERSEDED: 1 earlier report(s)",
        ]
