import hashlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

BENCH = Path(__file__).resolve().parents[1] / "bench"
ENTRY = BENCH / "imgbench.py"


def test_build_edge_and_synthetic_categories_twice_gives_identical_bytes(tmp_path):
    env = {"IMGOPT_CACHE": str(tmp_path / "c"), "PATH": os.environ.get("PATH", "")}
    cmd = [sys.executable, str(ENTRY), "build", "--only", "edge,icon"]
    expected = {
        "edge/accessible.svg", "edge/anim.gif", "edge/anim.png", "edge/cmyk.jpg", "edge/deep16.png",
        "edge/gamma10.png", "edge/gray.jpg", "edge/huge-24mp.jpg", "edge/jpeg-named.png",
        "edge/lfs-pointer.png", "edge/tiny-16.png",
        *(f"edge/orient-{tag}.jpg" for tag in range(2, 9)),
    }
    renderer = shutil.which("rsvg-convert", path=env["PATH"])
    if not renderer and sys.platform == "darwin":
        bundle = ("/Applications/ImageOptim.app/Contents/Frameworks/"
                  "ImageOptimGPL.framework/Versions/A/Resources")
        renderer = shutil.which(str(Path(bundle) / "rsvg-convert"))
    if renderer:
        expected.update(f"icon/icon-{seed:02d}-{width}.png"
                        for seed in range(1, 9) for width in (64, 128, 256, 512))

    def build():
        result = subprocess.run(cmd, capture_output=True, text=True, env=env)
        assert result.returncode == 0, result.stderr
        missing_renderer = "rsvg-convert not found"
        if renderer:
            assert missing_renderer not in result.stdout
        else:
            assert any(line.startswith("icon ") and missing_renderer in line for line in result.stdout.splitlines())

        [corpus] = (tmp_path / "c" / "bench").glob("corpus-v*")
        manifest = corpus / "corpus.json"
        entries = json.loads(manifest.read_text())
        assert sorted(entry["path"] for entry in entries) == sorted(expected)
        digests = {path.relative_to(corpus).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
                   for path in corpus.rglob("*") if path.is_file() and path != manifest}
        assert digests == {entry["path"]: entry["sha256"] for entry in entries}
        return corpus, digests

    corpus, first = build()
    # Keep the existing manifest and require the second build to actually recreate its files.
    for path in first:
        (corpus / path).unlink()
    _, second = build()
    assert first == second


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
