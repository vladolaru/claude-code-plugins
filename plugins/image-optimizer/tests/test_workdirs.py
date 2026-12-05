import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from imgopt_lib import cli
from imgopt_lib import workdirs as W
from imgopt_lib.formats import WORKDIR_MARKER
from imgopt_lib.ladder import UsageError

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "imgopt.py"


def test_cache_root_honours_imgopt_cache(monkeypatch, tmp_path):
    monkeypatch.setenv("IMGOPT_CACHE", str(tmp_path / "c"))
    assert W.cache_root() == tmp_path / "c"


def test_workdir_is_stable_and_slugged(monkeypatch, tmp_path):
    monkeypatch.setenv("IMGOPT_CACHE", str(tmp_path / "c"))
    a = W.workdir("WooCommerce #69539 icons")
    assert a == tmp_path / "c" / "work" / "woocommerce-69539-icons" and (a / WORKDIR_MARKER).is_file()
    assert W.workdir("WooCommerce #69539 icons") == a


def test_a_task_name_without_letters_or_digits_is_refused(monkeypatch, tmp_path):
    monkeypatch.setenv("IMGOPT_CACHE", str(tmp_path / "c"))
    with pytest.raises(UsageError, match="at least one letter or digit"):
        W.workdir("###")


def test_workdir_falls_back_to_tmpdir_when_the_cache_is_not_writable(monkeypatch, tmp_path):
    cache = tmp_path / "cache"
    cache.touch()  # a file cannot contain a working folder, regardless of permissions
    fallback = tmp_path / "fallback"
    fallback.mkdir()
    monkeypatch.setenv("IMGOPT_CACHE", str(cache))
    monkeypatch.setenv("TMPDIR", str(fallback))

    folder = W.workdir("task")

    assert folder == fallback / "image-optimization" / "task"
    assert (folder / WORKDIR_MARKER).is_file()


@pytest.mark.parametrize("keep_picks", [False, True])
@pytest.mark.parametrize("files", [
    ["keep.txt"],
    ["run.json", "app.py"],  # a project folder that happens to hold a run.json
    ["x/metrics.json", "x/notes.txt", "README.md"],  # and one with an experiments/metrics.json
])
def test_clean_refuses_a_folder_without_the_marker_and_leaves_it_intact(tmp_path, files, keep_picks):
    folder = tmp_path / "project"
    for rel in files:
        (folder / rel).parent.mkdir(parents=True, exist_ok=True)
        (folder / rel).write_text("{}")
    with pytest.raises(UsageError, match="not an imgopt working folder.*nothing deleted"):
        W.clean(folder, keep_picks=keep_picks)
    assert sorted(str(p.relative_to(folder)) for p in folder.rglob("*") if p.is_file()) == sorted(files)


def test_clean_keep_picks_leaves_records_sources_and_picks(tmp_path):
    out = tmp_path / "out"
    f = out / "a--1"
    f.mkdir(parents=True)
    (out / "run.json").write_text("{}")
    (out / WORKDIR_MARKER).write_text("")
    (out / ".gitignore").write_text("*\n")
    for name in ("source.png", "reference.png", "pixels.png", "oxipng.png", "pngquant-q80-95.png"):
        (f / name).write_bytes(b"x" * 100)
    (f / "metrics.json").write_text(json.dumps({"pick": "oxipng.png", "candidates": []}))
    (f / "tmpk1ll3d").mkdir()  # the measurement folder of a run that was killed
    (f / "tmpk1ll3d" / "ref-white.png").write_bytes(b"x" * 50)
    freed = W.clean(out, keep_picks=True)
    assert sorted(p.name for p in f.iterdir()) == ["metrics.json", "oxipng.png", "reference.png", "source.png"]
    assert sorted(p.name for p in out.iterdir()) == sorted([WORKDIR_MARKER, ".gitignore", "a--1", "run.json"])
    assert freed == 250
    W.clean(out, keep_picks=False)
    assert not out.exists()


def test_clean_keep_picks_keeps_the_choice_too(tmp_path):
    out = tmp_path / "out"
    f = out / "a--1"
    f.mkdir(parents=True)
    (out / WORKDIR_MARKER).write_text("")
    for name in ("source.png", "reference.png", "prepared.json", "b.png", "c.png", "d.png"):
        (f / name).write_bytes(b"x" * 100)
    (f / "metrics.json").write_text(json.dumps({"pick": "b.png", "choice": "kc", "candidates": [
        {"key": "kb", "file": "b.png"}, {"key": "kc", "file": "c.png"}, {"key": "kd", "file": "d.png"}]}))
    W.clean(out, keep_picks=True)
    assert sorted(p.name for p in f.iterdir()) == ["b.png", "c.png", "metrics.json", "prepared.json", "reference.png",
                                                   "source.png"]


def test_clean_keep_picks_skips_a_record_that_does_not_parse(tmp_path):
    out = tmp_path / "out"
    done, broken = out / "a--1", out / "b--2"
    done.mkdir(parents=True)
    broken.mkdir()
    (out / WORKDIR_MARKER).write_text("")
    for folder in (done, broken):
        (folder / "pixels.png").write_bytes(b"x" * 100)
    (done / "metrics.json").write_text(json.dumps({"pick": None, "candidates": []}))
    (broken / "metrics.json").write_text('{"pick": "oxi')
    assert W.clean(out, keep_picks=True) == 100
    assert not (done / "pixels.png").exists() and (broken / "pixels.png").exists()


def test_the_cli_prints_the_workdir_and_cleans_it(monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("IMGOPT_CACHE", str(tmp_path / "c"))
    assert cli.main(["workdir", "icons"]) == 0
    folder = tmp_path / "c" / "work" / "icons"
    assert capsys.readouterr().out.strip() == str(folder)
    assert cli.main(["clean", str(folder)]) == 0
    assert "Freed" in capsys.readouterr().out and not folder.exists()


def _aged(folder: Path, days: float) -> Path:
    """Make every file and folder in ``folder`` (and itself) look last touched ``days`` ago."""
    when = time.time() - days * 86400
    for p in [*folder.rglob("*"), folder]:
        os.utime(p, (when, when))
    return folder


def test_forgotten_names_marked_folders_left_untouched_for_two_weeks(tmp_path, monkeypatch):
    monkeypatch.setenv("IMGOPT_CACHE", str(tmp_path / "cache"))
    current = W.workdir("today")
    old = W.workdir("last-month")
    (old / "rec--1").mkdir()
    (old / "rec--1" / "metrics.json").write_text("{}")
    (old / "rec--1" / "pick.png").write_bytes(b"x" * 5000)
    _aged(old, 30)
    _aged(W.workdir("last-week"), 7)
    other = tmp_path / "cache" / "work" / "not-ours"
    other.mkdir()
    _aged(other, 30)  # unmarked: not a working folder, never named
    assert [(f.name, size >= 5000) for f, size in W.forgotten(current)] == [("last-month", True)]


def test_the_workdir_command_prints_its_path_alone_and_notes_forgotten_folders(tmp_path):
    env = {**os.environ, "IMGOPT_CACHE": str(tmp_path / "cache")}
    run = lambda task: subprocess.run([sys.executable, str(SCRIPT), "workdir", task], capture_output=True,
                                      text=True, env=env, check=True)
    old = Path(run("last-month").stdout.strip())
    (old / "big.png").write_bytes(b"x" * 2_000_000)
    _aged(old, 30)
    proc = run("today")
    assert proc.stdout.strip() == str(tmp_path / "cache" / "work" / "today")  # `$(imgopt workdir x)` stays a path
    assert "untouched for 14 days or more" in proc.stderr and f"clean {old}" in proc.stderr and "2.0 MB" in proc.stderr
