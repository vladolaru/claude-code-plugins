import json
import subprocess
import sys
from pathlib import Path

BENCH = Path(__file__).resolve().parents[1] / "bench"
ENTRY = BENCH / "imgbench.py"


def test_build_edge_and_synthetic_categories_twice_gives_identical_bytes(tmp_path):
    env = {"IMGOPT_CACHE": str(tmp_path / "c"), "PATH": "/usr/bin:/bin:/opt/homebrew/bin:/usr/local/bin"}
    cmd = [sys.executable, str(ENTRY), "build", "--only", "edge,icon"]
    first = subprocess.run(cmd, capture_output=True, text=True, env=env)
    assert first.returncode == 0, first.stderr
    corpus = next((tmp_path / "c" / "bench").glob("corpus-v*"))
    a = json.loads((corpus / "corpus.json").read_text())
    subprocess.run(cmd, capture_output=True, text=True, env=env, check=True)
    b = json.loads((corpus / "corpus.json").read_text())
    assert [e["sha256"] for e in a] == [e["sha256"] for e in b] and len(a) >= 20


def run(tmp_path, *args):
    env = {"IMGOPT_CACHE": str(tmp_path / "c"), "PATH": "/usr/bin:/bin:/opt/homebrew/bin:/usr/local/bin"}
    return subprocess.run([sys.executable, str(ENTRY), "build", *args], capture_output=True, text=True, env=env)


def test_an_unknown_category_is_a_usage_error(tmp_path):
    result = run(tmp_path, "--only", "icon,nope")
    assert result.returncode == 2 and "nope" in result.stdout


def test_categories_without_downloads_are_skipped_and_the_rest_are_kept(tmp_path, factory, monkeypatch):
    with monkeypatch.context() as imports:
        imports.syspath_prepend(str(BENCH))
        from imgbench import manifest as MF, paths as P

    monkeypatch.setenv("IMGOPT_CACHE", str(tmp_path / "c"))
    corpus = P.corpus_dir()
    icon = corpus / "icon" / "kept.png"
    icon.parent.mkdir(parents=True)
    factory.logo(size=(16, 16)).rename(icon)
    original = icon.read_bytes()
    entry = MF.entry_for(icon, corpus, category="icon", origin="synthetic", transform="16 px test icon",
                         license="MIT (generated)")
    MF.write([entry], corpus)

    result = run(tmp_path, "--only", "gpl-asset,photo-camera")

    assert result.returncode == 0, result.stderr
    skip_note = "skipped: run fetch first"
    assert result.stdout.count(skip_note) == 7
    skipped = {line.split()[0] for line in result.stdout.splitlines() if skip_note in line}
    assert skipped == {
        "gpl-asset", "jpeg-recompressed", "phone-upload", "photo-camera", "photo-small", "png-master", "product-plain",
    }
    assert MF.read(corpus) == [entry]
    assert icon.read_bytes() == original
