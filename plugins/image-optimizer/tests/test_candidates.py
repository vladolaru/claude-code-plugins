import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from PIL import Image, ImageChops, ImageOps, ImageStat, PngImagePlugin

from imgopt_lib import applying as AP
from imgopt_lib import candidates as C
from imgopt_lib import gates as G
from imgopt_lib import imaging as I
from imgopt_lib import ladder
from imgopt_lib import sheet as S
from imgopt_lib import store as ST
from imgopt_lib import workdirs as W
from imgopt_lib.formats import WORKDIR_MARKER
from imgopt_lib.tools import Tool

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "imgopt.py"


def opts(out, profile="lossless", **kw):
    return C.Options(profile=profile, out=out, gates=G.gates_for(profile), **kw)


def quiet(_):
    return None


def test_the_summary_leads_with_the_whole_batch(factory, toolset, tmp_path):
    tools = toolset("recompress", "lossless", {"png", "jpeg"})
    lines = []
    C.run([factory.logo().resolve(), factory.photo().resolve()], opts(tmp_path / "out"), tools, log=lines.append)
    summary = next(l for l in lines if "file(s)," in l)
    assert "overall;" in summary and "to apply" in summary


def test_a_lossless_job_writes_no_pixel_dumps(factory, toolset, tmp_path):
    tools = toolset("recompress", "lossless", {"jpeg"})
    C.run([factory.photo(size=(400, 300)).resolve()], opts(tmp_path / "out"), tools, log=quiet)
    folder = C.load_records(tmp_path / "out")[0][0]
    assert not any((folder / n).exists() for n in ("pixels.png", "pixels_flat.png", "pixels.ppm", "pixels_gray.png"))
    assert (folder / "reference.png").exists()


def test_a_resize_writes_the_pixel_files_its_rungs_read(factory, toolset, tmp_path):
    tools = toolset("prepare", "high", {"jpeg"})
    C.run([factory.photo(size=(800, 600)).resolve()], opts(tmp_path / "out", "high", resize=400), tools, log=quiet)
    folder, record = C.load_records(tmp_path / "out")[0]
    assert any(c["kind"] == "lossy" and "file" in c for c in record["candidates"])
    assert (folder / "pixels.ppm").exists() and (folder / "pixels_flat.png").exists()
    assert not (folder / "pixels.png").exists()


def test_candidates_marks_its_out_folder_so_clean_accepts_it(factory, toolset, tmp_path):
    tools = toolset("recompress", "lossless", {"jpeg"})
    out = tmp_path / "out"
    C.run([factory.photo().resolve()], opts(out), tools, log=quiet)
    assert (out / WORKDIR_MARKER).read_text().startswith("Made by `imgopt candidates`")
    assert W.clean(out, keep_picks=True) >= 0 and W.clean(out, keep_picks=False) > 0 and not out.exists()


def test_the_summary_names_the_working_folder_and_when_to_offer_its_removal(factory, toolset, tmp_path):
    tools = toolset("recompress", "lossless", {"jpeg"})
    lines = []
    out = tmp_path / "out dir"
    C.run([factory.photo().resolve()], opts(out), tools, log=lines.append, script=Path("/x y/imgopt.py"))
    line = next(l for l in lines if l.startswith("Working folder:"))
    assert line.startswith(f"Working folder: '{out}' (") and " MB); once its files are placed, offer " in line
    assert line.endswith(f"python3 '/x y/imgopt.py' clean '{out}'")
    assert lines.index(line) < next(i for i, l in enumerate(lines) if l.startswith("Next:"))


def test_next_commands_quote_paths_with_spaces(factory, toolset, tmp_path):
    tools = toolset("recompress", "lossless", {"png"})
    lines = []
    out = tmp_path / "out with space"
    C.run([factory.logo().resolve()], opts(out), tools, log=lines.append, script=Path("/a b/imgopt.py"))
    nxt = next(l for l in lines if l.startswith("Next:"))
    assert "'/a b/imgopt.py'" in nxt or "nothing to apply" in nxt
    if "apply" in nxt:
        assert f"'{out}'" in nxt


def test_lossless_default_on_a_folder(factory, toolset, tmp_path):
    tools = toolset("recompress", "lossless", {"jpeg", "png"})
    factory.photo()
    factory.logo()
    from imgopt_lib.formats import expand_inputs
    records = C.run(expand_inputs([factory.root]), opts(tmp_path / "out"), tools, log=quiet)
    assert len(records) == 2
    for r in records:
        chosen = C.pick_of(r)
        if chosen:
            assert chosen["kind"] == "lossless" and chosen["identical"]
        assert (tmp_path / "out").exists()
    assert len(C.load_records(tmp_path / "out")) == 2


def test_lossless_jpeg_keeps_orientation(factory, toolset, tmp_path):
    tools = toolset("recompress", "lossless", {"jpeg"})
    src = factory.photo(orientation=6, quality=95)
    [r] = C.run([src.resolve()], opts(tmp_path / "out"), tools, log=quiet)
    assert not any(c.get("discarded") for c in r["candidates"] if c["label"] == "lossless-jpegoptim")
    chosen = C.pick_of(r)
    assert chosen, "a lossless rung keeps the tag, so one passes"
    folder = C.load_records(tmp_path / "out")[0][0]
    with Image.open(folder / chosen["file"]) as im:
        assert im.getexif().get(0x0112) == 6


def test_few_colour_gradient_keeps_the_lossless_floor(factory, toolset, tmp_path):
    tools = toolset("recompress", "high", {"png"})
    src = factory.gradient(colors=24)
    [r] = C.run([src.resolve()], opts(tmp_path / "out", "high"), tools, log=quiet)
    assert [c["label"] for c in r["candidates"]] == ["oxipng", "oxipng-zopfli"]
    assert any("palette candidates skipped" in n for n in r["notes"])


def test_banded_palettes_fail_the_gate(factory, toolset, tmp_path):
    tools = toolset("recompress", "high", {"png"})
    src = factory.gradient(size=(480, 60), lo=20, hi=230)
    Image.open(src).save(src, compress_level=0)  # big enough that every palette candidate is smaller, so measured
    [r] = C.run([src.resolve()], opts(tmp_path / "out", "high"), tools, log=quiet)
    palette = [c for c in r["candidates"] if c.get("band_gated") and "band" in c]
    assert palette, "expected palette candidates"
    assert all(c["band"] <= 3 for c in palette if c["pass"])
    assert any("banding" in c["reason"] for c in palette)


def test_cache_reuses_unchanged_candidates_and_invalidates_on_tool_version(factory, toolset, tmp_path, monkeypatch):
    tools = toolset("recompress", "lossless", {"png"})
    src = factory.logo().resolve()
    C.run([src], opts(tmp_path / "out"), tools, log=quiet)

    def boom(*a, **k):
        raise AssertionError("re-encoded a cached candidate")

    monkeypatch.setattr(ladder, "generate", boom)
    C.run([src], opts(tmp_path / "out"), tools, log=quiet)
    bumped = dict(tools)
    bumped["oxipng"] = type(tools["oxipng"])("oxipng", tools["oxipng"].path, "99.0", "path")
    with pytest.raises(AssertionError, match="re-encoded"):
        C.run([src], opts(tmp_path / "out"), bumped, log=quiet)


def counting_generate(monkeypatch):
    """Wrap ladder.generate; the returned list records the label of every rung actually encoded, in the order
    they started, which a file's parallel rungs make arbitrary: compare it sorted when it holds more than one."""
    real, calls = ladder.generate, []

    def spy(rung, **kw):
        calls.append(rung.label)
        return real(rung, **kw)

    monkeypatch.setattr(ladder, "generate", spy)
    return calls


def with_version(tools, name, version):
    bumped = dict(tools)
    bumped[name] = Tool(name, tools[name].path, version, tools[name].source)
    return bumped


def test_cache_invalidates_when_pillow_changes(factory, toolset, tmp_path, monkeypatch):
    tools = toolset("recompress", "lossless", {"png"})
    src = factory.logo().resolve()
    C.run([src], opts(tmp_path / "out"), tools, log=quiet)
    calls = counting_generate(monkeypatch)
    C.run([src], opts(tmp_path / "out"), tools, log=quiet)
    assert calls == []
    C.run([src], opts(tmp_path / "out"), with_version(tools, "pillow", "99.0"), log=quiet)
    assert sorted(calls) == ["oxipng", "oxipng-zopfli"]  # in parallel, so in either order


def test_cache_invalidates_when_rsvg_convert_changes(tmp_path, toolset, monkeypatch):
    tools = toolset("recompress", "lossless", {"svg"})
    src = tmp_path / "images" / "dot.svg"
    src.parent.mkdir()
    src.write_text('<svg xmlns="http://www.w3.org/2000/svg" width="20" height="20">'
                   '<!-- a comment --><circle cx="10" cy="10" r="8" fill="#c8285a"/></svg>')
    C.run([src.resolve()], opts(tmp_path / "out"), tools, log=quiet)
    calls = counting_generate(monkeypatch)
    C.run([src.resolve()], opts(tmp_path / "out"), tools, log=quiet)
    assert calls == []
    C.run([src.resolve()], opts(tmp_path / "out"), with_version(tools, "rsvg-convert", "99.0"), log=quiet)
    assert calls == ["svgo"]


def test_svgo_keeps_ids_and_role(factory, toolset, tmp_path):
    tools = toolset("recompress", "lossless", {"svg"})
    src = factory.accessible_svg()
    [r] = C.run([src.resolve()], opts(tmp_path / "out"), tools, log=quiet)
    [cand] = r["candidates"]
    assert "discarded" not in cand, cand.get("discarded")
    folder = C.load_records(tmp_path / "out")[0][0]
    text = (folder / cand["file"]).read_text()
    assert 'role="img"' in text and 'id="t"' in text and 'id="cart-body"' in text


def test_svgo_keeps_classes_of_a_style_block(factory, toolset, tmp_path):
    tools = toolset("recompress", "lossless", {"svg"})
    src = factory.styled_svg()
    [r] = C.run([src.resolve()], opts(tmp_path / "out"), tools, log=quiet)
    [cand] = r["candidates"]
    assert "discarded" not in cand, cand.get("discarded")
    folder = C.load_records(tmp_path / "out")[0][0]
    text = (folder / cand["file"]).read_text()
    assert 'class="a"' in text and 'class="b"' in text


def test_a_sketch_export_keeps_its_desc_and_empty_group_and_gets_a_pick(factory, toolset, tmp_path):
    tools = toolset("recompress", "lossless", {"svg"})
    src = factory.sketch_svg()
    [r] = C.run([src.resolve()], opts(tmp_path / "out"), tools, log=quiet)
    [cand] = r["candidates"]
    assert "discarded" not in cand, cand.get("discarded")
    assert C.pick_of(r) is cand and cand["size"] < src.stat().st_size
    text = (C.load_records(tmp_path / "out")[0][0] / cand["file"]).read_text()
    assert "<desc>Created with Sketch.</desc>" in text and 'id="empty"' in text


def test_svg_pick_that_loses_semantics_is_discarded_with_the_reason(factory, toolset, tmp_path, monkeypatch):
    tools = toolset("recompress", "lossless", {"svg"})
    monkeypatch.setattr(C.metrics, "svg_semantics_lost", lambda a, b: "removed id='t'")
    [r] = C.run([factory.accessible_svg().resolve()], opts(tmp_path / "out"), tools, log=quiet)
    [cand] = r["candidates"]
    assert "removed id='t'" in cand["discarded"]


def test_cache_regenerates_a_candidate_whose_file_was_deleted(factory, toolset, tmp_path, monkeypatch):
    tools = toolset("recompress", "lossless", {"png"})
    src = factory.logo().resolve()
    [first] = C.run([src], opts(tmp_path / "out", use_store=False), tools, log=quiet)
    picked = C.pick_of(first)
    folder = C.load_records(tmp_path / "out")[0][0]
    (folder / picked["file"]).unlink()
    calls = counting_generate(monkeypatch)
    [r] = C.run([src], opts(tmp_path / "out", use_store=False), tools, log=quiet)
    assert calls == [picked["label"]]
    assert (folder / picked["file"]).is_file() and C.pick_of(r)["file"] == picked["file"]


def test_a_candidate_whose_file_was_deleted_comes_back_from_the_store(factory, toolset, tmp_path, monkeypatch):
    tools = toolset("recompress", "lossless", {"png"})
    src = factory.logo().resolve()
    [first] = C.run([src], opts(tmp_path / "out"), tools, log=quiet)
    picked = C.pick_of(first)
    folder = C.load_records(tmp_path / "out")[0][0]
    (folder / picked["file"]).unlink()
    calls = counting_generate(monkeypatch)
    [r] = C.run([src], opts(tmp_path / "out"), tools, log=quiet)
    assert calls == []
    assert (folder / picked["file"]).is_file() and C.pick_of(r)["file"] == picked["file"]


def test_same_format_conversion_of_an_optimized_png_is_left_untouched(factory, toolset, tmp_path):
    tools = toolset("convert", "lossless", {"png"}, "png")
    src = factory.logo().resolve()
    subprocess.run([tools["oxipng"].path, "-o", "max", "--strip", "safe", "-q", str(src)], check=True)
    [r] = C.run([src], opts(tmp_path / "out", out_format="png"), tools, log=quiet)
    assert r["verdict"] == "untouched", r["verdict_reason"]
    assert r["target"] == str(src)


def test_gif_under_ref_names_the_real_reason(factory, toolset, tmp_path):
    tools = toolset("recompress", "lossless", {"gif"})
    frames = [Image.new("RGB", (40, 40), c) for c in ((250, 0, 0), (0, 250, 0), (0, 0, 250))]
    src, ref = factory.root / "a.gif", factory.root / "b.gif"
    for path, ordered in ((src, frames), (ref, frames[::-1])):
        ordered[0].save(path, save_all=True, append_images=ordered[1:], duration=100, loop=0)
    [r] = C.run([src.resolve()], opts(tmp_path / "out", refs={src.resolve(): ref.resolve()}), tools, log=quiet)
    [gif] = r["candidates"]
    assert "reference is not the source" in gif["reason"]


def test_ref_with_an_svg_input_is_a_usage_error(factory, tmp_path):
    svg = factory.root / "dot.svg"
    svg.write_text('<svg xmlns="http://www.w3.org/2000/svg" width="4" height="4"/>')
    ref = factory.logo()
    proc = subprocess.run([sys.executable, str(SCRIPT), "candidates", str(svg), "--ref", str(ref),
                           "--out", str(tmp_path / "o")], capture_output=True, text=True)
    assert proc.returncode == 2, proc.stdout + proc.stderr
    assert "--ref" in proc.stderr and "SVG" in proc.stderr
    assert not (tmp_path / "o").exists()


def test_summary_names_the_tools_even_when_every_input_was_skipped(factory, toolset, tmp_path):
    tools = toolset("recompress", "lossless", {"png"})
    bad = factory.photo(name="bad.png", icc=b"not an ICC profile")
    lines = []
    assert C.run([bad.resolve()], opts(tmp_path / "out"), tools, log=lines.append) == []
    assert any(line.startswith("tools: ") and "oxipng" in line for line in lines)


def test_ref_measures_lossless_candidates_against_the_baseline(factory, toolset, tmp_path):
    tools = toolset("recompress", "high", {"jpeg"})
    original = factory.photo(name="orig.jpg", quality=95)
    current = factory.photo(name="current.jpg", quality=50)
    refs = {current.resolve(): original.resolve()}
    [r] = C.run([current.resolve()], opts(tmp_path / "out", "high", refs=refs), tools, log=quiet)
    lossless = [c for c in r["candidates"] if c["label"].startswith("lossless-") and "ssim" in c]
    assert lossless and all(not c["identical"] and c["kind"] == "lossy" for c in lossless)
    assert r["ref"]["path"] == str(original.resolve())


def test_webp_output_is_labelled_uncalibrated(factory, toolset, tmp_path):
    tools = toolset("convert", "high", {"png"}, "webp")
    src = factory.logo().resolve()
    [r] = C.run([src], opts(tmp_path / "out", "high", out_format="webp"), tools, log=quiet)
    assert r["uncalibrated"] and r["format"] == "webp"
    assert r["target"].endswith(".webp")


def test_png_to_jpeg_flattens_alpha_with_a_note(factory, toolset, tmp_path):
    tools = toolset("convert", "high", {"png"}, "jpeg")
    src = factory.logo().resolve()
    [r] = C.run([src], opts(tmp_path / "out", "high", out_format="jpeg"), tools, log=quiet)
    assert any("flattened onto white" in n for n in r["notes"])


def test_cli_candidates_prints_tools_and_next_step(factory, tmp_path):
    src = factory.logo()
    proc = subprocess.run([sys.executable, str(SCRIPT), "candidates", str(src), "--out", str(tmp_path / "o")],
                          capture_output=True, text=True)
    if proc.returncode == 2 and "BLOCKED" in proc.stdout:
        pytest.skip("tools missing: " + proc.stdout.splitlines()[-1])
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "tools:" in proc.stdout and "Next:" in proc.stdout


def test_unconvertible_colour_profile_skips_that_file_and_continues(factory, toolset, tmp_path):
    tools = toolset("recompress", "lossless", {"png"})
    bad = factory.photo(name="bad.png", icc=b"not an ICC profile")
    good = factory.logo()
    lines = []
    records = C.run([bad.resolve(), good.resolve()], opts(tmp_path / "out"), tools, log=lines.append)
    assert [r["source"]["path"] for r in records] == [str(good.resolve())]
    assert any(f"== {bad.resolve()}: skipped:" in line for line in lines)
    assert [r["source"]["path"] for _, r in C.load_records(tmp_path / "out")] == [str(good.resolve())]
    assert not list((tmp_path / "out").glob("*/metrics.json.tmp"))
    assert len([d for d in (tmp_path / "out").iterdir() if d.is_dir()]) == 1, "the skipped source left a folder behind"


def test_cli_exits_1_when_a_file_was_skipped(factory, tmp_path):
    factory.photo(name="bad.png", icc=b"not an ICC profile")
    factory.logo()
    proc = subprocess.run([sys.executable, str(SCRIPT), "candidates", str(factory.root), "--out", str(tmp_path / "o")],
                          capture_output=True, text=True)
    if proc.returncode == 2 and "BLOCKED" in proc.stdout:
        pytest.skip("tools missing: " + proc.stdout.splitlines()[-1])
    assert proc.returncode == 1, proc.stdout + proc.stderr
    assert "skipped:" in proc.stdout and "Next:" in proc.stdout
    assert len(C.load_records(tmp_path / "o")) == 1


def test_unreadable_source_skips_that_file_and_continues(factory, toolset, tmp_path):
    tools = toolset("recompress", "lossless", {"jpeg", "png"})
    bad = factory.truncated_jpeg()
    good = factory.logo()
    lines = []
    records = C.run([bad.resolve(), good.resolve()], opts(tmp_path / "out"), tools, log=lines.append)
    assert [r["source"]["path"] for r in records] == [str(good.resolve())]
    assert any(f"== {bad.resolve()}: skipped:" in line for line in lines)
    assert len([d for d in (tmp_path / "out").iterdir() if d.is_dir()]) == 1, "the skipped source left a folder behind"


def test_cli_exits_1_when_a_source_is_unreadable(factory, tmp_path):
    factory.truncated_jpeg()
    factory.logo()
    proc = subprocess.run([sys.executable, str(SCRIPT), "candidates", str(factory.root), "--out", str(tmp_path / "o")],
                          capture_output=True, text=True)
    if proc.returncode == 2 and "BLOCKED" in proc.stdout:
        pytest.skip("tools missing: " + proc.stdout.splitlines()[-1])
    assert proc.returncode == 1, proc.stdout + proc.stderr
    assert "skipped:" in proc.stdout
    assert len(C.load_records(tmp_path / "o")) == 1


def test_unreadable_candidate_output_becomes_that_candidates_error(factory, toolset, tmp_path, monkeypatch):
    tools = toolset("recompress", "lossless", {"png"})
    src = factory.logo().resolve()
    real = C.read_facts

    def flaky(path, **kw):
        if Path(path).name.startswith("oxipng"):
            raise OSError("image file is truncated")
        return real(path, **kw)

    monkeypatch.setattr(C, "read_facts", flaky)
    [r] = C.run([src], opts(tmp_path / "out"), tools, log=quiet)
    assert [c["label"] for c in r["candidates"]] == ["oxipng", "oxipng-zopfli"]
    assert all("truncated" in c["error"] and not c["pass"] for c in r["candidates"])
    assert r["pick"] is None


def test_pick_of_is_none_without_a_pick_even_when_a_candidate_has_no_file():
    record = {"pick": None, "candidates": [{"label": "pngquant-c8", "error": "encoder failed"}]}
    assert C.pick_of(record) is None


def _refused_without_approval(out, src):
    before = src.read_bytes()
    logs = []
    assert AP.apply(out, tools={}, log=logs.append) == 1
    assert "record the human's verdicts" in "\n".join(logs)
    assert src.read_bytes() == before


def test_display_p3_png_under_high_keeps_its_profile_or_waits_for_approval(factory, device_icc, toolset, tmp_path):
    tools = toolset("recompress", "high", {"png"})
    src = factory.photo(name="p3.png", icc=device_icc).resolve()
    [r] = C.run([src], opts(tmp_path / "out", "high"), tools, log=quiet)
    assert any("device colour profile" in n and "shifts mean" in n for n in r["notes"])
    oxipng = next(c for c in r["candidates"] if c["label"] == "oxipng")
    assert oxipng["kind"] == "lossless" and oxipng["pass"], oxipng
    folder = C.load_records(tmp_path / "out")[0][0]
    for c in r["candidates"]:  # whatever is called lossless kept the profile
        if c["kind"] == "lossless" and c.get("file"):
            assert I.read_facts(folder / c["file"]).icc == device_icc, c["label"]
    chosen = C.pick_of(r)
    assert chosen, "the profile-keeping lossless rung passes, so there is a pick"
    if chosen["label"] == "oxipng":
        assert I.read_facts(folder / chosen["file"]).icc == device_icc
    else:  # a pixel rung won on size: it is lossy, so it is tiled and waits for approval
        assert chosen["kind"] == "lossy" and S.needs_tiles(r)
        if r["verdict"] == "apply":
            _refused_without_approval(tmp_path / "out", src)


def test_a_resized_png_is_a_lossy_pick_that_waits_for_approval(factory, toolset, tmp_path):
    tools = toolset("prepare", "high", {"png"})
    src = factory.logo(size=(300, 300)).resolve()
    [r] = C.run([src], opts(tmp_path / "out", "high", resize=150), tools, log=quiet)
    oxipng = next(c for c in r["candidates"] if c["label"] == "oxipng")
    assert oxipng["identical"] and oxipng["kind"] == "lossy"
    chosen = C.pick_of(r)
    assert chosen and chosen["kind"] == "lossy" and r["verdict"] == "apply" and S.needs_tiles(r)
    _refused_without_approval(tmp_path / "out", src)


def test_rotated_jpeg_under_high_bakes_the_orientation_into_pixel_rungs(factory, toolset, tmp_path):
    tools = toolset("recompress", "high", {"jpeg"})
    src = factory.photo(name="rot.jpg", size=(160, 120), orientation=6, quality=95).resolve()
    [r] = C.run([src], opts(tmp_path / "out", "high"), tools, log=quiet)
    folder = C.load_records(tmp_path / "out")[0][0]
    reference = Image.open(folder / "reference.png")
    assert reference.size == (120, 160)
    jpegli = [c for c in r["candidates"] if c["label"].startswith("cjpegli-") and c.get("file")]
    assert jpegli, "cjpegli reads oriented pixels on a rotated source"
    upside_down = ImageOps.flip(ImageOps.mirror(reference.convert("RGB")))
    for c in jpegli:
        out = I.read_facts(folder / c["file"])
        assert (out.orientation, out.width, out.height) == (1, 120, 160), c["label"]
        assert c["kind"] == "lossy", c
        shown = I.display_pixels(folder / c["file"]).convert("RGB")
        assert _mean_diff(shown, reference.convert("RGB")) < _mean_diff(shown, upside_down), c["label"]
    assert C.pick_of(r), "a rotated JPEG still gets a pick"


def _mean_diff(a, b):
    return sum(ImageStat.Stat(ImageChops.difference(a, b)).mean)


def test_cli_lossless_resize_of_a_png_is_a_usage_error_and_writes_nothing(factory, tmp_path):
    src = factory.logo()
    proc = subprocess.run([sys.executable, str(SCRIPT), "candidates", str(src), "--resize", "60",
                           "--out", str(tmp_path / "o")], capture_output=True, text=True)
    assert proc.returncode == 2, proc.stdout + proc.stderr
    assert "lossless profile cannot re-encode pixels" in proc.stderr and src.name in proc.stderr
    assert not (tmp_path / "o").exists()


@pytest.mark.parametrize("name", ["photo.jpeg", "photo.JPG"])
def test_a_same_format_resize_targets_the_source_itself(factory, toolset, tmp_path, name):
    tools = toolset("prepare", "high", {"jpeg"})
    src = factory.root / name  # a smooth JPEG: the noisy test photo finds no pick once halved
    Image.open(factory.gradient(size=(320, 240))).save(src, "JPEG", quality=95)
    [r] = C.run([src.resolve()], opts(tmp_path / "out", "high", resize=160), tools, log=quiet)
    assert r["target"] == str(src.resolve())
    assert r["verdict"] == "apply" and "replaces the original" in r["verdict_reason"], r["verdict_reason"]


def test_a_file_whose_content_does_not_match_its_name_is_skipped_and_the_run_goes_on(factory, toolset, tmp_path):
    """The tool check reads extensions and the ladder the decoded format, so a JPEG named .png must not
    reach the ladder: it would ask for JPEG encoders nobody checked for and abort the whole batch."""
    tools = toolset("recompress", "high", {"png"})
    bad = factory.photo(name="b.jpg").rename(factory.root / "b.png").resolve()
    good = factory.logo(size=(200, 200)).resolve()
    lines = []
    records = C.run([bad, good], opts(tmp_path / "out", "high"), tools, log=lines.append)
    assert [r["source"]["path"] for r in records] == [str(good)]
    assert any(f"== {bad}: skipped:" in line and "its content is JPEG" in line for line in lines), lines


def _without(tools, name):
    return {**tools, name: Tool(name, None, note="not installed")}


def test_the_waived_note_names_only_tools_the_human_waived(factory, toolset, tmp_path):
    tools = _without(toolset("recompress", "high", {"jpeg"}), "jpegoptim")
    src = factory.photo().resolve()
    [r] = C.run([src], opts(tmp_path / "out", "high", waived=("jpegoptim",)), tools, log=quiet)
    assert any("tools waived:" in n and "jpegoptim" in n for n in r["notes"])
    assert not any(c["label"].startswith("jpegoptim") for c in r["candidates"])


def test_a_missing_tool_nobody_waived_is_a_bug_not_a_note(factory, toolset, tmp_path):
    tools = _without(toolset("recompress", "high", {"jpeg"}), "cjpegli")
    with pytest.raises(RuntimeError, match="cjpegli"):
        C.run([factory.photo().resolve()], opts(tmp_path / "out", "high"), tools, log=quiet)


@pytest.mark.parametrize("make_bad, reason", [
    (lambda f: f.deep_png(), "16-bit images are not supported yet"),
    (lambda f: f.photo(name="small.png", size=(40, 30)), "would upscale"),
])
def test_a_file_the_job_cannot_serve_is_skipped_and_the_run_goes_on(factory, toolset, tmp_path, make_bad, reason):
    tools = toolset("prepare", "high", {"png"})
    bad = make_bad(factory).resolve()
    good = factory.logo(size=(200, 200)).resolve()
    lines = []
    records = C.run([bad, good], opts(tmp_path / "out", "high", resize=100), tools, log=lines.append)
    assert [r["source"]["path"] for r in records] == [str(good)]
    assert any(f"== {bad}: skipped:" in line and reason in line for line in lines), lines


def _encoders_fail(monkeypatch):
    def boom(rung, **kw):
        raise ladder.EncodeError(f"{rung.label}: encoder crashed")
    monkeypatch.setattr(ladder, "generate", boom)


def test_a_file_whose_every_candidate_errored_is_a_problem_not_a_verdict(factory, toolset, tmp_path, monkeypatch):
    tools = toolset("recompress", "lossless", {"png"})
    _encoders_fail(monkeypatch)
    lines = []
    [r] = C.run([factory.logo().resolve()], opts(tmp_path / "out"), tools, log=lines.append)
    assert C.all_errored(r)
    assert any("problem:" in line and "encoder crashed" in line for line in lines), lines


def test_cli_exits_1_when_every_candidate_of_a_file_errored(factory, tmp_path, monkeypatch, capsys):
    from imgopt_lib import cli
    _encoders_fail(monkeypatch)
    code = cli.main(["candidates", str(factory.logo()), "--out", str(tmp_path / "o")])
    if code == 2 and "BLOCKED" in capsys.readouterr().out:
        pytest.skip("tools missing")
    assert code == 1


@pytest.mark.parametrize("inside", ["", "work/deeper"])
def test_cli_refuses_an_out_folder_inside_an_input_folder(factory, inside):
    factory.logo()
    out = factory.root / inside if inside else factory.root
    proc = subprocess.run([sys.executable, str(SCRIPT), "candidates", str(factory.root), "--out", str(out)],
                          capture_output=True, text=True)
    assert proc.returncode == 2, proc.stdout + proc.stderr
    assert "--out" in proc.stderr and str(factory.root.resolve()) in proc.stderr
    assert sorted(p.name for p in factory.root.iterdir()) == ["logo.png"]


def test_a_gif_in_a_convert_batch_is_skipped_not_the_batch(factory, toolset, tmp_path):
    tools = toolset("convert", "high", {"jpeg"}, "webp")
    photo = factory.photo(size=(200, 150))
    gif = factory.root / "a.gif"
    Image.new("P", (10, 10)).save(gif)
    lines = []
    records = C.run([photo.resolve(), gif.resolve()], opts(tmp_path / "out", "high", out_format="webp"), tools,
                    log=lines.append)
    assert len(records) == 1
    assert any("a.gif: skipped: GIF supports only in-place lossless optimization" in l for l in lines)


def test_a_batch_where_every_file_is_refused_is_a_usage_error(factory, tmp_path):
    gif = factory.root / "a.gif"
    factory.root.mkdir(parents=True, exist_ok=True)
    Image.new("P", (10, 10)).save(gif)
    with pytest.raises(ladder.UsageError, match="a.gif"):
        C.run([gif.resolve()], opts(tmp_path / "out", "high", out_format="webp"), {}, log=quiet)


def test_a_file_input_may_sit_above_the_working_folder(factory):
    # ~/hero.png with the cache under ~/Library/Caches: only a folder input is walked, and a walk skips working folders
    from imgopt_lib import cli
    src = factory.logo().resolve()
    out = src.parent / "Library" / "Caches" / "imgopt" / "work" / "hero"
    cli._refuse_out_inside_inputs(out, [src])
    with pytest.raises(ladder.UsageError, match="inside the input folder"):
        cli._refuse_out_inside_inputs(out, [src.parent])


def test_out_inside_the_git_work_tree_of_a_file_input_is_refused(factory, tmp_path):
    repo = tmp_path / "repo"
    (repo / "img").mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    src = repo / "img" / "a.png"
    src.write_bytes(factory.logo().read_bytes())
    proc = subprocess.run([sys.executable, str(SCRIPT), "candidates", str(src), "--out", str(repo / "work")],
                          capture_output=True, text=True)
    assert proc.returncode == 2 and "inside the git work tree" in proc.stderr
    assert not (repo / "work").exists()


def test_the_cache_working_folder_is_accepted_inside_a_home_that_is_a_git_repo(factory, tmp_path, monkeypatch):
    # a dotfiles repository at ~ holds ~/Library/Caches: the folder `workdir` makes is marked .gitignore'd, so
    # it is never committed, while a folder of one's own inside the repository still is refused
    from imgopt_lib import cli
    from imgopt_lib import workdirs as Wd
    home = tmp_path / "home"
    home.mkdir()
    subprocess.run(["git", "init", "-q", str(home)], check=True)
    monkeypatch.setenv("IMGOPT_CACHE", str(home / "Library" / "Caches" / "imgopt"))
    src = home / "Desktop" / "hero.png"
    src.parent.mkdir()
    src.write_bytes(factory.logo().read_bytes())
    cli._refuse_out_inside_inputs(Wd.workdir("hero").resolve(), [src])
    with pytest.raises(ladder.UsageError, match="inside the git work tree"):
        cli._refuse_out_inside_inputs((home / "work").resolve(), [src])


def test_the_out_check_asks_git_once_per_folder(factory, tmp_path, monkeypatch):
    from imgopt_lib import cli
    from imgopt_lib import formats as F
    files = [tmp_path / f"{n}.png" for n in "abc"]
    for f in files:
        f.write_bytes(b"x")
    asked, real = [], F.repo_root
    monkeypatch.setattr(F, "repo_root", lambda folder: (asked.append(folder), real(folder))[1])
    cli._refuse_out_inside_inputs((tmp_path.parent / "elsewhere").resolve(), files)
    assert len(asked) == 1


def test_out_gets_a_gitignore(factory, toolset, tmp_path):
    tools = toolset("recompress", "lossless", {"png"})
    C.run([factory.logo().resolve()], opts(tmp_path / "out"), tools, log=quiet)
    assert (tmp_path / "out" / ".gitignore").read_text() == "*\n"


def test_the_pick_records_the_ssim_a_reviewer_will_see(factory, toolset, tmp_path):
    tools = toolset("recompress", "high", {"jpeg"})
    [r] = C.run([factory.photo(quality=95).resolve()], opts(tmp_path / "out", "high"), tools, log=quiet)
    chosen = C.pick_of(r)
    assert chosen and chosen["kind"] == "lossy", r["verdict_reason"]
    assert chosen["ssim_evidence"] >= 0.98
    assert abs(chosen["ssim_evidence"] - chosen["ssim"]) < 2e-3  # the decoders differ by up to about 1e-3


def test_a_pick_the_reviewer_check_fails_gives_way_to_the_next(factory, toolset, tmp_path, monkeypatch):
    from imgopt_lib import compare as CP
    tools = toolset("recompress", "high", {"jpeg"})
    calls = []

    def reviewer(ffmpeg, ref, new, ri, ni):
        calls.append(new.name)
        return (0.97 if len(calls) == 1 else 0.99), "graph"
    monkeypatch.setattr(CP, "reviewer_check", reviewer)
    src = factory.photo(quality=95).resolve()
    [r] = C.run([src], opts(tmp_path / "out", "high"), tools, log=quiet)
    first = next(c for c in r["candidates"] if c.get("file") == calls[0])
    assert not first["pass"] and first["reason"] == "Evidence SSIM 0.970000 < 0.98"
    chosen = C.pick_of(r)
    assert chosen["file"] != calls[0] and chosen["size"] >= first["size"]
    assert chosen.get("identical") or chosen["ssim_evidence"] == 0.99

    def no_more(*a):
        raise AssertionError("a cached pick is not re-checked")
    monkeypatch.setattr(CP, "reviewer_check", no_more)
    [again] = C.run([src], opts(tmp_path / "out", "high"), tools, log=quiet)
    assert again["pick"] == r["pick"]


def test_a_pick_ffmpeg_cannot_reproduce_says_why(factory, toolset, tmp_path):
    tools = toolset("recompress", "high", {"jpeg"})
    [r] = C.run([factory.photo(quality=95, orientation=6).resolve()], opts(tmp_path / "out", "high"), tools,
                log=quiet)
    chosen = C.pick_of(r)
    assert chosen and chosen["kind"] == "lossy", r["verdict_reason"]
    assert chosen["ssim_evidence"] is None and "EXIF orientation" in chosen["evidence_note"]


def test_the_summary_flags_picks_larger_than_their_original(tmp_path):
    def record(name, before, after):
        return {"source": {"path": f"/x/{name}", "size": before}, "ref": {"path": f"/x/{name}", "size": before},
                "verdict": "apply", "pick": "p",
                "candidates": [{"file": "p", "size": after, "kind": "lossy"}], "uncalibrated": False,
                "waived": []}
    lines = []
    C.summarize([record("a.png", 100, 120), record("b.png", 100, 80)], tmp_path, Path("imgopt.py"), {},
                log=lines.append)
    assert any(line.startswith("LARGER: 1 pick(s)") and line.endswith("a.png") for line in lines), lines


def test_a_resize_that_finds_no_pick_names_the_closest_and_suggests_medium(factory, toolset, tmp_path):
    tools = toolset("prepare", "high", {"jpeg"})
    src = factory.photo(size=(320, 240), quality=95).resolve()  # noisy: nothing passes once halved
    [r] = C.run([src], opts(tmp_path / "out", "high", resize=160), tools, log=quiet)
    assert r["pick"] is None
    assert r["verdict_reason"].startswith("no candidate passed the gates; closest: ")
    assert "SSIM 0." in r["verdict_reason"] and "--profile medium" in r["verdict_reason"]


def test_a_resize_to_the_width_both_images_already_have_is_skipped(factory, toolset, tmp_path):
    tools = toolset("prepare", "high", {"jpeg"})
    src = factory.photo(size=(160, 120), quality=95).resolve()
    lines = []
    assert C.run([src], opts(tmp_path / "out", "high", resize=160), tools, log=lines.append) == []
    assert any("already displays 160 px wide" in line for line in lines), lines


def test_a_file_already_resized_can_be_measured_against_its_larger_original(factory, toolset, tmp_path):
    """The Baselines follow-up: the merged file is 160 px, --ref is the 320 px pre-merge original."""
    tools = toolset("prepare", "high", {"jpeg"})
    original = factory.photo(name="original.jpg", size=(320, 240), quality=95).resolve()
    merged = factory.root / "merged.jpg"
    I.resize_width(Image.open(original), 160).save(merged, "JPEG", quality=90)
    refs = {merged.resolve(): original}
    [r] = C.run([merged.resolve()], opts(tmp_path / "out", "high", resize=160, refs=refs), tools, log=quiet)
    assert r["candidates"] and r["ref"]["path"] == str(original)


def test_an_mpo_phone_jpeg_gets_the_reviewer_check(factory, toolset, tmp_path):
    tools = toolset("recompress", "high", {"jpeg"})
    first = Image.open(factory.photo(name="a.jpg", quality=95))
    src = factory.root / "phone.jpg"
    first.save(src, "MPO", save_all=True, append_images=[first.copy()], quality=95)
    [r] = C.run([src.resolve()], opts(tmp_path / "out", "high"), tools, log=quiet)
    chosen = C.pick_of(r)
    assert chosen and chosen["kind"] == "lossy", r["verdict_reason"]
    assert chosen["ssim_evidence"] is not None, chosen.get("evidence_note")


def test_a_failed_ffmpeg_run_is_noted_and_checked_again_next_run(factory, toolset, tmp_path, monkeypatch):
    from imgopt_lib import compare as CP
    from imgopt_lib.metrics import MetricError
    tools = toolset("recompress", "high", {"jpeg"})

    def broken(*a):
        raise MetricError("ffmpeg timed out")
    monkeypatch.setattr(CP, "reviewer_check", broken)
    src = factory.photo(quality=95).resolve()
    [r] = C.run([src], opts(tmp_path / "out", "high"), tools, log=quiet)
    chosen = C.pick_of(r)
    assert chosen["ssim_evidence"] is None and "ffmpeg timed out" in chosen["evidence_note"]
    calls = []
    monkeypatch.setattr(CP, "reviewer_check", lambda *a: calls.append(1) or (0.99, "graph"))
    [again] = C.run([src], opts(tmp_path / "out", "high"), tools, log=quiet)
    assert calls and C.pick_of(again)["ssim_evidence"] == 0.99
    assert "evidence_failed" not in C.pick_of(again)


def test_no_pick_reason_names_why_the_closest_failed_and_skips_hints_for_tool_failures():
    o = opts(Path("out"), "high", resize=100)
    close = {"label": "cjpeg-q95", "ssim": 0.97, "ss2": 85.0, "reason": "SSIM 0.9700 < 0.98", "pass": False}
    assert "(failed: SSIM 0.9700 < 0.98)" in C._no_pick_reason([close], o)
    errored = [{"label": "a", "error": "crashed", "pass": False}]
    assert C._no_pick_reason(errored, o) == "no candidate passed the gates; every candidate errored"


def test_the_cache_key_changes_when_a_versionless_tool_is_replaced(tmp_path):
    exe = tmp_path / "ssimulacra2"
    exe.write_bytes(b"old build")
    rung = ladder.Rung("oxipng", "oxipng", "lossless", "source", ".png", ())
    tools = {"ssimulacra2": Tool("ssimulacra2", str(exe), "unknown", "path")}
    before = C._key("src", "ref", opts(tmp_path / "o"), rung, tools)
    exe.write_bytes(b"a newer build")
    assert C._key("src", "ref", opts(tmp_path / "o"), rung, tools) != before


def test_a_gray_source_gets_a_one_channel_pixels_file(factory, toolset, tmp_path):
    tools = toolset("recompress", "high", {"jpeg"})
    src = factory.photo(gray=True).resolve()
    C.run([src], opts(tmp_path / "out", "high"), tools, log=quiet)
    folder = C.load_records(tmp_path / "out")[0][0]
    assert Image.open(folder / "pixels_gray.png").mode == "L"


def test_an_apng_keeps_every_frame_under_high(factory, toolset, tmp_path):
    tools = toolset("recompress", "high", {"png"})
    src = factory.apng(frames=3, photo=True)
    [r] = C.run([src.resolve()], opts(tmp_path / "out", "high"), tools, log=quiet)
    chosen = C.pick_of(r)
    assert r["source"]["frames"] == 3
    assert r["candidates"] and all(c["kind"] == "lossless" for c in r["candidates"])  # no pixel rung, no palette
    if chosen:
        folder = C.load_records(tmp_path / "out")[0][0]
        with Image.open(folder / chosen["file"]) as im:
            assert im.n_frames == 3


def test_a_lossless_pick_keeps_the_gamma_chunk(factory, toolset, tmp_path):
    tools = toolset("recompress", "lossless", {"png"})
    src = factory.gamma_png(size=(400, 300))
    [r] = C.run([src.resolve()], opts(tmp_path / "out"), tools, log=quiet)
    made = [c for c in r["candidates"] if c.get("file")]
    assert made
    folder = C.load_records(tmp_path / "out")[0][0]
    for c in made:
        assert I.read_facts(folder / c["file"]).colour_chunks == I.read_facts(src).colour_chunks


def test_a_lossless_jpeg_pick_lists_removed_metadata(factory, toolset, tmp_path):
    tools = toolset("recompress", "lossless", {"jpeg"})
    src = factory.root / "c.jpg"
    Image.open(factory.photo(size=(400, 300), quality=95)).save(src, "JPEG", quality=95, comment=b"(c) Someone")
    lines = []
    [r] = C.run([src.resolve()], opts(tmp_path / "out"), tools, log=lines.append)
    stripped = [c for c in r["candidates"] if c.get("metadata_removed")]
    assert stripped and all("comment" in c["metadata_removed"] for c in stripped)
    if C.pick_of(r) and C.pick_of(r).get("metadata_removed"):
        assert any("removes metadata: " in line for line in lines)


def test_a_lossy_pixel_candidate_lists_removed_metadata(factory, toolset, tmp_path):
    tools = toolset("recompress", "high", {"png"})
    info = PngImagePlugin.PngInfo()
    info.add_text("Copyright", "Someone")
    src = factory.root / "t.png"
    Image.open(factory.gradient(colors=200)).save(src, pnginfo=info)
    [r] = C.run([src.resolve()], opts(tmp_path / "out", "high"), tools, log=quiet)
    plan = ladder.plan(I.read_facts(src), profile="high")
    from_pixels = {rung.label for rung in plan.rungs if rung.input.startswith("pixels")}
    made = [c for c in r["candidates"] if c["label"] in from_pixels and "file" in c]
    assert made and all(c.get("metadata_removed") == ["text"] for c in made)


def test_print_record_names_the_metadata_the_pick_removes():
    record = {"source": {"path": "a.jpg", "size": 2048, "width": 10, "height": 10, "format": "jpeg", "colors": None},
              "ref": {"path": "a.jpg", "size": 2048}, "notes": [], "verdict": "apply", "verdict_reason": "smaller", "pick": "a.jpg",
              "candidates": [{"label": "x", "file": "a.jpg", "size": 1024, "pass": True, "metadata_removed": ["exif"]}]}
    lines = []
    C.print_record(record, log=lines.append)
    assert any("pick removes metadata: exif" in line for line in lines)


def test_records_from_an_earlier_run_are_ignored(factory, toolset, tmp_path):
    tools = toolset("recompress", "lossless", {"png", "jpeg"})
    a, b = factory.logo(), factory.photo()
    out = tmp_path / "out"
    C.run([a.resolve(), b.resolve()], opts(out), tools, log=quiet)
    C.run([a.resolve()], opts(out), tools, log=quiet)
    assert [Path(r["source"]["path"]).name for _, r in C.load_records(out)] == ["logo.png"]
    assert any("photo.jpg" in s and "not in the last run" in s for s in C.stale_records(out))


def test_records_made_with_other_settings_are_ignored(factory, toolset, tmp_path):
    tools = toolset("recompress", "high", {"png"})
    src = factory.logo().resolve()
    out = tmp_path / "out"
    C.run([src], opts(out, "high"), tools, log=quiet)
    (folder, record), = C.load_records(out)
    record["profile"] = "medium"
    (folder / "metrics.json").write_text(json.dumps(record))
    assert C.load_records(out) == []
    assert any("other settings" in s for s in C.stale_records(out))


def test_an_interrupted_record_is_reused_and_not_applied(factory, toolset, tmp_path, monkeypatch):
    tools = toolset("recompress", "lossless", {"png"})
    src = factory.logo()
    out = tmp_path / "out"
    calls = {"n": 0}
    real = ladder.generate

    def die_on_second(rung, **kw):
        calls["n"] += 1
        if calls["n"] == 2:
            raise KeyboardInterrupt
        return real(rung, **kw)

    monkeypatch.setattr(ladder, "generate", die_on_second)
    with pytest.raises(KeyboardInterrupt):
        C.run([src.resolve()], opts(out), tools, log=quiet)
    [meta] = list(out.glob("*/metrics.json"))
    partial = json.loads(meta.read_text())
    assert partial["complete"] is False and len(partial["candidates"]) == 1
    assert C.load_records(out) == []
    assert any("interrupted" in s for s in C.stale_records(out))
    # rungs run in parallel, so whichever finished before the interrupt is the one the re-run must not redo
    done_key = partial["candidates"][0]["key"]
    encoded = []
    monkeypatch.setattr(ladder, "generate", lambda rung, **kw: (encoded.append(rung.label), real(rung, **kw))[1])
    [r] = C.run([src.resolve()], opts(out), tools, log=quiet)
    assert r["complete"] and done_key in [c["key"] for c in r["candidates"]]
    assert len(encoded) == len(r["candidates"]) - 1
    assert len(C.load_records(out)) == 1 and C.stale_records(out) == []


@pytest.mark.parametrize("command", ["sheet", "apply"])
def test_the_cli_names_the_folders_it_ignores(factory, toolset, tmp_path, command):
    tools = toolset("recompress", "lossless", {"png", "jpeg"})
    a, b = factory.logo(), factory.photo()
    out = tmp_path / "out"
    C.run([a.resolve(), b.resolve()], opts(out), tools, log=quiet)
    C.run([a.resolve()], opts(out), tools, log=quiet)
    proc = subprocess.run([sys.executable, str(SCRIPT), command, str(out)], capture_output=True, text=True)
    assert any(l.startswith("  ignored:") and "photo.jpg" in l for l in proc.stdout.splitlines()), proc.stdout


def test_an_encoder_refusal_is_cached(factory, toolset, tmp_path, monkeypatch):
    tools = toolset("recompress", "lossless", {"png"})
    src = factory.logo()
    real = ladder.generate
    calls = []

    def refuse_oxipng(rung, **kw):
        calls.append(rung.label)
        if rung.label == "oxipng":
            raise ladder.EncoderRefused("oxipng: oxipng exited 1: unsupported")
        return real(rung, **kw)

    monkeypatch.setattr(ladder, "generate", refuse_oxipng)
    C.run([src.resolve()], opts(tmp_path / "out"), tools, log=quiet)
    C.run([src.resolve()], opts(tmp_path / "out"), tools, log=quiet)
    assert calls.count("oxipng") == 1


def test_an_unreachable_pngquant_range_is_not_encoded_again(factory, toolset, tmp_path, monkeypatch):
    tools = toolset("recompress", "high", {"png"})
    src = factory.photo(name="textured.png", size=(160, 120)).resolve()  # thousands of colours
    [first] = C.run([src], opts(tmp_path / "out", "high", use_store=False), tools, log=quiet)
    unreachable = [c["label"] for c in first["candidates"] if "could not reach" in c.get("error", "")]
    assert unreachable  # pngquant exits 99 for the tightest ranges
    calls = counting_generate(monkeypatch)
    C.run([src], opts(tmp_path / "out", "high", use_store=False), tools, log=quiet)
    assert not set(calls) & set(unreachable)


def test_an_encoder_killed_by_a_signal_is_not_cached_as_a_refusal(factory, toolset, tmp_path, monkeypatch):
    tools = toolset("recompress", "lossless", {"png"})
    src = factory.logo()
    real = ladder._run
    calls = []

    def kill_oxipng(argv, label, tool):
        if label == "oxipng":
            calls.append(label)
            return subprocess.CompletedProcess(argv, -9, "", "")
        return real(argv, label, tool)

    monkeypatch.setattr(ladder, "_run", kill_oxipng)
    out = tmp_path / "out"
    C.run([src.resolve()], opts(out), tools, log=quiet)
    C.run([src.resolve()], opts(out), tools, log=quiet)
    assert calls.count("oxipng") == 2
    [record] = [json.loads(p.read_text()) for p in out.glob("*/metrics.json")]
    failed = next(c for c in record["candidates"] if c["label"] == "oxipng")
    assert "exited -9" in failed["error"] and "error_kind" not in failed


def test_a_file_written_by_a_lossy_pick_is_not_measured_again_without_a_baseline(factory, toolset, tmp_path):
    tools = toolset("recompress", "high", {"jpeg"})
    src = factory.photo(size=(200, 150))
    ST.mark_produced(C.sha256(src), "lossy", "0" * 64)
    lines = []
    records = C.run([src.resolve()], opts(tmp_path / "out", "high"), tools, log=lines.append)
    assert records == [] and any("its bytes match a lossy variant imgopt produced" in l for l in lines)
    original = factory.photo(name="orig.jpg", size=(200, 150), quality=98)
    lines = []
    [r] = C.run([src.resolve()], opts(tmp_path / "out2", "high", refs={src.resolve(): original.resolve()}), tools,
                log=lines.append)
    assert r["ref"]["size"] == original.stat().st_size
    assert any(f"baseline: {original.resolve()}" in l for l in lines)
    assert any(l.startswith("Against the baselines: ") and "for 1 file(s)" in l for l in lines)


@pytest.mark.parametrize("jobs", [1, 2])
def test_a_file_skipped_in_a_rerun_leaves_the_last_run(factory, toolset, tmp_path, jobs, keep):
    tools = toolset("recompress", "high", {"jpeg"})
    a = factory.photo(name="a.jpg", size=(200, 150), quality=95).resolve()
    b = factory.photo(name="b.jpg", size=(180, 140), quality=95).resolve()
    out = tmp_path / "out"
    first = C.run([a, b], opts(out, "high"), tools, log=quiet, jobs=jobs)
    assert [S.needs_tiles(r) for r in first] == [True, True]  # both lossy picks wait for approval
    keep(out, a)
    assert AP.apply(out, tools=tools, log=quiet) == 0  # a is rewritten; its bytes are a
    # produced lossy variant
    second = C.run([a, b], opts(out, "high"), tools, log=quiet, jobs=jobs)
    assert [r["source"]["path"] for r in second] == [str(b)]
    assert [r["source"]["path"] for _, r in C.load_records(out)] == [str(b)]
    assert any("a.jpg" in s and "its bytes match a lossy variant imgopt produced" in s for s in C.stale_records(out))
    lines = []
    keep(out, b)
    assert AP.apply(out, tools=tools, log=lines.append) == 0
    assert not any("a.jpg" in line for line in lines), lines


@pytest.mark.parametrize("ref_rev, named", [(None, "orig.jpg"), ("HEAD", "its content at HEAD")])
def test_a_baseline_an_earlier_lossy_pick_wrote_is_refused(factory, toolset, tmp_path, ref_rev, named):
    tools = toolset("recompress", "high", {"jpeg"})
    src = factory.photo(size=(200, 150)).resolve()
    original = factory.photo(name="orig.jpg", size=(200, 150), quality=60).resolve()
    ST.mark_produced(C.sha256(original), "lossy", "0" * 64)
    lines = []
    records = C.run([src], opts(tmp_path / "out", "high", refs={src: original}, ref_rev=ref_rev), tools,
                    log=lines.append)
    assert records == []
    [skip] = [l for l in lines if "matches a lossy variant imgopt produced" in l]
    assert named in skip


def test_a_lossless_job_may_run_on_a_file_a_lossy_pick_wrote(factory, toolset, tmp_path):
    tools = toolset("recompress", "lossless", {"png"})
    src = factory.logo()
    ST.mark_produced(C.sha256(src), "lossy", "0" * 64)
    assert len(C.run([src.resolve()], opts(tmp_path / "out"), tools, log=quiet)) == 1


def _commit_two_versions(repo, factory):
    run = lambda *a: subprocess.run(["git", "-C", str(repo), *a], check=True, capture_output=True)
    repo.mkdir()
    run("init", "-q")
    run("config", "user.email", "t@example.com")
    run("config", "user.name", "t")
    a = repo / "a.png"
    first = factory.logo().read_bytes()
    a.write_bytes(first)
    run("add", "a.png")
    run("commit", "--no-gpg-sign", "-qm", "base")
    a.write_bytes(factory.logo(name="l2.png", size=(60, 60)).read_bytes())
    return a, first


def test_baselines_extracts_each_input_as_of_the_revision(factory, tmp_path):
    from imgopt_lib import cli
    a, first = _commit_two_versions(tmp_path / "repo", factory)
    refs = cli._baselines([a.resolve()], "HEAD", tmp_path / "out")
    assert refs[a.resolve()].read_bytes() == first
    assert (tmp_path / "out" / WORKDIR_MARKER).is_file()


def test_baselines_names_a_file_the_revision_lacks(factory, tmp_path):
    from imgopt_lib import cli
    a, _ = _commit_two_versions(tmp_path / "repo", factory)
    new = a.with_name("new.png")
    new.write_bytes(a.read_bytes())
    with pytest.raises(ladder.UsageError, match="new.png: not found at HEAD"):
        cli._baselines([new.resolve()], "HEAD", tmp_path / "out")
    with pytest.raises(ladder.UsageError, match="may not start with"):
        cli._baselines([a.resolve()], "--output=x", tmp_path / "out")


def test_ref_rev_measures_a_file_against_its_content_at_the_revision(factory, tmp_path):
    a, first = _commit_two_versions(tmp_path / "repo", factory)
    out = tmp_path / "out"
    proc = subprocess.run([sys.executable, str(SCRIPT), "candidates", str(a), "--out", str(out), "--profile",
                           "high", "--ref-rev", "HEAD"], capture_output=True, text=True)
    if proc.returncode == 2 and "BLOCKED" in proc.stdout:
        pytest.skip("tools missing on this machine")
    assert "baseline:" in proc.stdout and "Against the baselines:" in proc.stdout, proc.stdout + proc.stderr
    [folder] = [p for p in (out / "_baselines").iterdir()]
    assert (folder / "a.png").read_bytes() == first


def test_ref_and_ref_rev_exclude_each_other(factory, tmp_path):
    src = factory.logo()
    proc = subprocess.run([sys.executable, str(SCRIPT), "candidates", str(src), "--out", str(tmp_path / "o"),
                           "--ref", str(src), "--ref-rev", "HEAD"], capture_output=True, text=True)
    assert proc.returncode == 2 and "not allowed with" in proc.stderr


def test_cli_refuses_a_non_empty_out_folder_it_did_not_make(factory, tmp_path):
    out = tmp_path / "mine"
    out.mkdir()
    (out / "notes.txt").write_text("keep me")
    proc = subprocess.run([sys.executable, str(SCRIPT), "candidates", str(factory.logo()), "--out", str(out)],
                          capture_output=True, text=True)
    assert proc.returncode == 2, proc.stdout + proc.stderr
    assert "imgopt workdir" in proc.stderr and "writes only into an empty folder" in proc.stderr
    assert sorted(p.name for p in out.iterdir()) == ["notes.txt"]


def test_cli_accepts_a_workdir_holding_the_documented_baseline(factory, toolset, tmp_path):
    env = {**os.environ, "IMGOPT_CACHE": str(tmp_path / "cache")}
    out = Path(subprocess.run([sys.executable, str(SCRIPT), "workdir", "baseline"], capture_output=True, text=True,
                              env=env, check=True).stdout.strip())
    src = factory.logo()
    ref = out / "ref.png"  # the skill's recipe: `git show <rev>:<path> > <workdir>/ref.<ext>`, then --ref
    ref.write_bytes(src.read_bytes())
    proc = subprocess.run([sys.executable, str(SCRIPT), "candidates", str(src), "--ref", str(ref), "--out", str(out)],
                          capture_output=True, text=True, env=env)
    if proc.returncode == 2 and "BLOCKED" in proc.stdout:
        pytest.skip("tools missing on this machine")
    assert proc.returncode in (0, 1) and "already has files" not in proc.stderr, proc.stdout + proc.stderr


def test_cli_accepts_an_empty_out_folder_and_one_candidates_made(factory, toolset, tmp_path):
    out = tmp_path / "empty"
    out.mkdir()
    for _ in range(2):  # the second run finds the first run's marker
        proc = subprocess.run([sys.executable, str(SCRIPT), "candidates", str(factory.logo()), "--out", str(out)],
                              capture_output=True, text=True)
        if proc.returncode == 2 and "BLOCKED" in proc.stdout:
            pytest.skip("tools missing on this machine")
        assert proc.returncode in (0, 1) and "already has files" not in proc.stderr
    assert (out / WORKDIR_MARKER).is_file()


def test_in_place_candidates_not_smaller_than_the_source_are_not_measured(factory, toolset, tmp_path):
    tools = toolset("recompress", "high", {"png"})
    src = factory.gradient()  # a tiny file: every palette candidate comes out larger
    [r] = C.run([src.resolve()], opts(tmp_path / "out", "high"), tools, log=quiet)
    big = [c for c in r["candidates"] if c.get("size", 0) >= r["source"]["size"] and c["kind"] == "lossy"
           and not c.get("identical")]
    assert big and all("ssim" not in c and "not measured" in c["reason"] for c in big)


def test_butteraugli_is_measured_for_the_pick_only(factory, toolset, tmp_path):
    tools = toolset("recompress", "high", {"png"})
    if not tools.get("butteraugli_main") or not tools["butteraugli_main"].ok:
        pytest.skip("needs butteraugli_main")
    [r] = C.run([factory.photo(name="photo.png").resolve()], opts(tmp_path / "out", "high"), tools, log=quiet)
    chosen = C.pick_of(r)
    assert chosen and not chosen.get("identical")
    others = [c for c in r["candidates"] if c is not chosen and "ssim" in c and not c.get("identical")]
    assert others and all(c.get("butteraugli") is None for c in others)
    assert chosen["butteraugli"] is not None


def test_jobs_give_the_same_records_as_one_process(factory, toolset, tmp_path):
    tools = toolset("recompress", "lossless", {"png", "jpeg"})
    inputs = [factory.logo().resolve(), factory.photo().resolve()]
    one = C.run(inputs, opts(tmp_path / "a"), tools, log=quiet, jobs=1)
    two = C.run(inputs, opts(tmp_path / "b"), tools, log=quiet, jobs=2)
    strip = lambda rs: [(r["source"]["path"], r["pick"], r["verdict"]) for r in rs]
    assert strip(one) == strip(two)


def test_rungs_measured_at_once_give_the_records_of_one_at_a_time(factory, toolset, tmp_path, monkeypatch):
    tools = toolset("recompress", "high", {"png", "jpeg"})
    inputs = [factory.logo().resolve(), factory.photo().resolve()]
    strip = lambda rs: [(r["pick"], [(c["label"], c.get("size"), c.get("ssim"), c.get("ss2"), c.get("band"),
                                      c.get("pass")) for c in r["candidates"]]) for r in rs]
    monkeypatch.setattr(C, "RUNG_THREADS", 1)
    one = C.run(inputs, opts(tmp_path / "a", "high", use_store=False), tools, log=quiet, jobs=1)
    monkeypatch.setattr(C, "RUNG_THREADS", 4)
    many = C.run(inputs, opts(tmp_path / "b", "high", use_store=False), tools, log=quiet, jobs=1)
    assert strip(one) == strip(many) and len(one[1]["candidates"]) > 4


def _scripted_rungs(script: dict, default: str):
    """A stand-in for candidates._run_rung: each rung label passes (an identical copy), fails on measured scores,
    errors, or is discarded as not smaller, as ``script`` says; every other rung does ``default``."""
    def run(rung, key, folder, *rest):
        rec = {"key": key, "label": rung.label, "tool": rung.tool, "kind": rung.kind, "band_gated": rung.palette}
        how = script.get(rung.label, default)
        if how == "error":
            rec["error"] = "pngquant could not reach this quality range"
            return rec
        out = folder / f"{rung.label}{rung.ext}"
        out.write_bytes(b"x" * (100 + len(rung.label)))
        rec["file"], rec["size"] = out.name, out.stat().st_size
        if how == "discard":
            rec["discarded"] = C.NOT_SMALLER
        elif how == "pass":
            C._perfect(rec)
        else:
            rec.update(ssim=0.5, ssim_white=0.5, ss2=10.0, band=0.0, butteraugli=None)
        return rec
    return run


def test_a_family_stops_after_two_measured_failures_in_a_row(factory, toolset, tmp_path, monkeypatch):
    tools = toolset("recompress", "high", {"jpeg"})
    script = {"jpegoptim-m95": "pass", "jpegoptim-m90": "error", "jpegoptim-m85": "discard",
              "jpegoptim-m80": "fail", "jpegoptim-m75": "fail", "jpegoptim-m70": "pass",
              "lossless-jpegoptim": "pass", "lossless-jpegtran": "pass"}
    monkeypatch.setattr(C, "_run_rung", _scripted_rungs(script, "fail"))
    [r] = C.run([factory.photo().resolve()], opts(tmp_path / "out", "high", use_store=False), tools, log=quiet)
    labels = [c["label"] for c in r["candidates"]]
    # an error and an unmeasured discard neither count nor reset; m70 would pass but is never measured
    assert labels == ["lossless-jpegoptim", "lossless-jpegtran", "jpegoptim-m95", "jpegoptim-m90", "jpegoptim-m85",
                      "jpegoptim-m80", "jpegoptim-m75", "cjpegli-q90", "cjpegli-q85"]
    assert "jpegoptim: stopped after 2 levels in a row failed the gates; 7 lower level(s) not measured" in r["notes"]
    assert "cjpegli: stopped after 2 levels in a row failed the gates; 12 lower level(s) not measured" in r["notes"]


def test_a_variant_chosen_by_hand_is_measured_past_the_stop(factory, toolset, tmp_path, monkeypatch):
    tools = toolset("recompress", "high", {"jpeg"})
    src, out = factory.photo().resolve(), tmp_path / "out"
    monkeypatch.setattr(C, "_run_rung", _scripted_rungs({}, "pass"))
    C.run([src], opts(out, "high", use_store=False), tools, log=quiet)
    [meta] = list(out.glob("*/metrics.json"))
    record = json.loads(meta.read_text())
    record["choice"] = next(c["key"] for c in record["candidates"] if c["label"] == "jpegoptim-m50")
    meta.write_text(json.dumps(record))
    for f in meta.parent.glob("*.jpg"):  # nothing reusable: every rung is measured again
        f.unlink()
    monkeypatch.setattr(C, "_run_rung", _scripted_rungs({"lossless-jpegoptim": "pass"}, "fail"))
    [r] = C.run([src], opts(out, "high", use_store=False), tools, log=quiet)
    labels = [c["label"] for c in r["candidates"] if c["label"].startswith("jpegoptim-")]
    assert labels == ["jpegoptim-m95", "jpegoptim-m90", "jpegoptim-m50"] and C.choice_of(r)["label"] == "jpegoptim-m50"


def test_a_passing_choice_past_the_stop_does_not_restart_the_descent(factory, toolset, tmp_path, monkeypatch):
    tools = toolset("recompress", "high", {"jpeg"})
    src, out = factory.photo().resolve(), tmp_path / "out"
    monkeypatch.setattr(C, "_run_rung", _scripted_rungs({}, "pass"))
    C.run([src], opts(out, "high", use_store=False), tools, log=quiet)
    [meta] = list(out.glob("*/metrics.json"))
    record = json.loads(meta.read_text())
    record["choice"] = next(c["key"] for c in record["candidates"] if c["label"] == "jpegoptim-m50")
    meta.write_text(json.dumps(record))
    for f in meta.parent.glob("*.jpg"):
        f.unlink()
    monkeypatch.setattr(C, "_run_rung", _scripted_rungs({"jpegoptim-m95": "fail", "jpegoptim-m90": "fail"}, "pass"))
    [r] = C.run([src], opts(out, "high", use_store=False), tools, log=quiet)
    labels = [c["label"] for c in r["candidates"] if c["label"].startswith("jpegoptim-")]
    assert labels == ["jpegoptim-m95", "jpegoptim-m90", "jpegoptim-m50"]
    assert "jpegoptim: stopped after 2 levels in a row failed the gates; 9 lower level(s) not measured" in r["notes"]


def test_a_choice_survives_an_interrupted_rerun(factory, toolset, tmp_path, monkeypatch):
    tools = toolset("recompress", "high", {"jpeg"})
    src, out = factory.photo().resolve(), tmp_path / "out"
    monkeypatch.setattr(C, "_run_rung", _scripted_rungs({}, "pass"))
    C.run([src], opts(out, "high", use_store=False), tools, log=quiet)
    [meta] = list(out.glob("*/metrics.json"))
    record = json.loads(meta.read_text())
    record["choice"] = next(c["key"] for c in record["candidates"] if c["label"] == "jpegoptim-m50")
    meta.write_text(json.dumps(record))
    for f in meta.parent.glob("*.jpg"):  # nothing reusable: the re-run measures every rung again
        f.unlink()
    scripted, calls = _scripted_rungs({}, "pass"), []

    def interrupted(rung, *args):
        calls.append(rung.label)
        if len(calls) == 3:
            raise KeyboardInterrupt
        return scripted(rung, *args)

    monkeypatch.setattr(C, "_run_rung", interrupted)
    with pytest.raises(KeyboardInterrupt):
        C.run([src], opts(out, "high", use_store=False), tools, log=quiet)
    assert json.loads(meta.read_text())["complete"] is False  # m50 was not measured again before the stop
    monkeypatch.setattr(C, "_run_rung", _scripted_rungs({"lossless-jpegoptim": "pass"}, "fail"))
    [r] = C.run([src], opts(out, "high", use_store=False), tools, log=quiet)
    assert C.choice_of(r)["label"] == "jpegoptim-m50"


def test_a_source_is_converted_to_srgb_once_per_run(factory, toolset, device_icc, tmp_path, monkeypatch):
    # without --ref the reference is the source; the colour note reuses the converted pixels too
    tools = toolset("recompress", "lossless", {"png"})
    src = factory.photo(name="p3.png", icc=device_icc).resolve()
    converted, real = [], I._convert
    monkeypatch.setattr(I, "_convert", lambda im, icc, label: (converted.append(label), real(im, icc, label))[1])
    [r] = C.run([src], opts(tmp_path / "out", use_store=False), tools, log=quiet)
    assert converted.count("p3.png") == 1 and any("device colour profile" in n for n in r["notes"])


def test_only_a_source_has_its_colours_counted(factory, toolset, tmp_path, monkeypatch):
    # counting colours decodes every pixel; the ladder plan reads the count of a source, nothing reads an output's
    tools = toolset("recompress", "high", {"png"})
    counted, real = [], Image.Image.getcolors
    monkeypatch.setattr(Image.Image, "getcolors", lambda im, *a, **k: (counted.append(im.size), real(im, *a, **k))[1])
    [r] = C.run([factory.logo().resolve()], opts(tmp_path / "out", "high", use_store=False), tools, log=quiet)
    assert len(r["candidates"]) > 3 and len(counted) == 1 and r["source"]["colors"]


def test_the_reviewer_check_reuses_the_prepared_reference(factory, toolset, tmp_path, monkeypatch):
    tools = toolset("recompress", "high", {"jpeg"})
    src = factory.photo().resolve()
    decoded, real = [], C.display_pixels
    monkeypatch.setattr(C, "display_pixels", lambda path, **kw: (decoded.append(Path(path)), real(path, **kw))[1])
    [r] = C.run([src], opts(tmp_path / "out", "high", use_store=False), tools, log=quiet)
    assert C.pick_of(r).get("ssim_evidence") is not None and decoded.count(src) == 1


def test_a_cached_resized_rerun_decodes_the_full_size_reference_not_at_all(factory, toolset, tmp_path, monkeypatch):
    # the reviewer check's full-size reference is needed only when a pick has no evidence yet
    tools = {**toolset("prepare", "high", {"jpeg"}), **toolset("recompress", "high", {"jpeg"})}
    src = factory.photo(size=(400, 300), quality=95).resolve()
    C.run([src], opts(tmp_path / "out", "high", resize=200), tools, log=quiet)
    full_size, real = [], C.display_pixels
    monkeypatch.setattr(C, "display_pixels",
                        lambda path, **kw: (full_size.append(path) if not kw.get("width") else None, real(path, **kw))[1])
    C.run([src], opts(tmp_path / "out", "high", resize=200), tools, log=quiet)
    assert Path(src) not in [Path(p) for p in full_size]


def test_the_run_reports_the_variant_that_will_be_written(capsys):
    # a choice made by hand outlives a re-run; the metadata warning and the evidence must be the choice's
    pick = {"key": "kp", "label": "jpegoptim-m85", "file": "p.jpg", "size": 900, "kind": "lossy", "pass": True,
            "ssim": 0.99, "ss2": 85.0, "band": 1.0, "ssim_evidence": 0.9901}
    chosen = {**pick, "key": "kc", "label": "cjpegli-q70", "file": "c.jpg", "size": 700, "pass": False,
              "reason": "SSIM 0.97 < 0.98", "ssim_evidence": 0.9701, "metadata_removed": ["exif", "xmp"]}
    record = {"source": {"path": "/x/a.jpg", "size": 1000, "format": "jpeg", "width": 4, "height": 4},
              "ref": {"path": "/x/a.jpg", "size": 1000},
              "candidates": [chosen, pick], "pick": "p.jpg", "choice": "kc", "notes": [],
              "verdict": "apply", "verdict_reason": "saves 300 B (30%), chosen by hand"}
    lines = []
    C.print_record(record, log=lines.append)
    text = "\n".join(lines)
    assert "pick: jpegoptim-m85 (0.9 KB)   choice: cjpegli-q70 (0.7 KB)" in text
    assert "choice removes metadata: exif, xmp" in text and "Evidence SSIM (luma): 0.970100" in text


@pytest.mark.parametrize("kind", ["png", "p3-jpeg"])
def test_an_unchanged_rerun_prepares_and_writes_nothing(factory, toolset, request, tmp_path, monkeypatch, kind):
    # every candidate comes from the folder: no decode, colour count, colour conversion or pixel file is needed
    if kind == "png":
        tools = toolset("recompress", "high", {"png"})
        src = factory.gradient().resolve()
    else:
        tools = toolset("recompress", "high", {"jpeg"})
        src = factory.photo(name="p3.jpg", icc=request.getfixturevalue("device_icc")).resolve()
    out = tmp_path / "out"
    [first] = C.run([src], opts(out, "high"), tools, log=quiet)
    work: list[str] = []

    def observe(operation, original):
        def observed(*args, **kwargs):
            work.append(operation)
            return original(*args, **kwargs)

        return observed

    monkeypatch.setattr(C, "display_pixels", observe("decode", C.display_pixels))
    monkeypatch.setattr(Image.Image, "getcolors", observe("count colours", Image.Image.getcolors))
    monkeypatch.setattr(Image.Image, "save", observe("write", Image.Image.save))
    monkeypatch.setattr(C.shutil, "copyfile", observe("copy", C.shutil.copyfile))
    [again] = C.run([src], opts(out, "high"), tools, log=quiet)
    assert work == [] and again["notes"] == first["notes"] and again["source"] == first["source"]


def test_an_interrupted_rerun_with_other_settings_leaves_no_reference_the_next_run_trusts(
        factory, toolset, tmp_path, monkeypatch):
    # reference.png is rewritten before the run's first record; a stop in between must not leave it "unchanged"
    tools = {**toolset("prepare", "high", {"jpeg"}), **toolset("recompress", "high", {"jpeg"})}
    src, out = factory.photo(size=(400, 300), quality=95).resolve(), tmp_path / "out"
    C.run([src], opts(out, "high"), tools, log=quiet)
    real = ladder.generate

    def stop(*a, **k):
        raise KeyboardInterrupt

    monkeypatch.setattr(ladder, "generate", stop)
    with pytest.raises(KeyboardInterrupt):
        C.run([src], opts(out, "high", resize=200), tools, log=quiet)
    monkeypatch.setattr(ladder, "generate", real)
    C.run([src], opts(out, "high"), tools, log=quiet)
    [reference] = list(out.glob("*/reference.png"))
    assert Image.open(reference).size == (400, 300)


def test_a_new_pillow_build_prepares_the_reference_again(factory, toolset, tmp_path, monkeypatch):
    tools = toolset("recompress", "high", {"png"})
    src, out = factory.gradient().resolve(), tmp_path / "out"
    C.run([src], opts(out, "high"), tools, log=quiet)
    [reference] = list(out.glob("*/reference.png"))
    reference.write_bytes(b"made by the old build")  # stands in for pixels another Pillow decoded differently
    C.run([src], opts(out, "high"), with_version(tools, "pillow", "99.0"), log=quiet)
    assert reference.read_bytes() != b"made by the old build"


def test_the_resize_note_names_the_size_the_reference_has(factory, toolset, tmp_path):
    tools = toolset("prepare", "high", {"jpeg"})
    src = factory.photo(size=(160, 80), orientation=6).resolve()  # shown 80 wide, 160 tall
    [r] = C.run([src], opts(tmp_path / "out", "high", resize=40), tools, log=quiet)
    [reference] = list((tmp_path / "out").glob("*/reference.png"))
    width, height = Image.open(reference).size
    assert f"resized 160x80 -> {width}x{height} (Lanczos)" in " ".join(r["notes"]) and (width, height) == (40, 80)


def test_a_pool_that_cannot_start_falls_back_to_one_file_at_a_time(factory, toolset, tmp_path, monkeypatch):
    tools = toolset("recompress", "lossless", {"png", "jpeg"})
    inputs = [factory.logo().resolve(), factory.photo().resolve()]
    one = C.run(inputs, opts(tmp_path / "a"), tools, log=quiet, jobs=1)

    def denied(*args, **kwargs):
        raise PermissionError("semaphores are denied here")

    monkeypatch.setattr(C, "ProcessPoolExecutor", denied)
    lines = []
    two = C.run(inputs, opts(tmp_path / "b"), tools, log=lines.append, jobs=2)
    assert [l for l in lines if "parallel runs unavailable" in l] == [
        "parallel runs unavailable here (semaphores are denied here); measuring one file at a time"]
    strip = lambda rs: [(r["source"]["path"], r["pick"], r["verdict"]) for r in rs]
    assert strip(one) == strip(two)


def test_an_error_inside_a_worker_is_not_mistaken_for_a_pool_that_cannot_start(tmp_path, monkeypatch):
    class Pool:
        def __init__(self, **kwargs):
            pass

        def map(self, *args):
            def results():
                raise PermissionError("the file itself was denied")
                yield
            return results()

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    monkeypatch.setattr(C, "ProcessPoolExecutor", Pool)
    lines = []
    with pytest.raises(PermissionError, match="the file itself"):
        list(C._results([Path("a"), Path("b")], opts(tmp_path), {}, 2, lines.append))
    assert lines == []


def test_nothing_smaller_than_the_original_is_named_as_such_when_no_pick_remains(tmp_path):
    unmeasured = {"label": "pngquant-q80-95", "size": 955, "discarded": C.NOT_SMALLER}
    errored = {"label": "pngquant-c16", "error": "pngquant could not reach this quality range"}
    assert C._no_pick_reason([unmeasured, errored], opts(tmp_path, "high")) == \
        "no candidate is smaller than the original"
    failed = {"label": "x", "size": 100, "ssim": 0.9, "ss2": 50.0, "reason": "SSIM 0.9000 < 0.98"}
    assert "no candidate passed the gates" in C._no_pick_reason([unmeasured, failed], opts(tmp_path, "high"))


def _applied(path, before, after):
    return {"source": {"path": path, "size": before}, "verdict": "apply", "pick": "p",
            "candidates": [{"file": "p", "size": after}]}


def test_savings_lines_rank_files_and_show_the_cumulative_share():
    records = [_applied(f"/r/a/{i}.png", 10_000 + i * 1000, 2_000) for i in range(12)]
    records.append(_applied("/r/b/small.png", 1_500, 600))
    lines = C.savings_lines(records)
    assert lines[0].startswith("Savings, largest first: top 5 ")
    assert any(l.startswith("Picks saving under 1 KB: 1") for l in lines)
    assert any("/r/a" in l and "12 files" in l for l in lines)


def test_a_rerun_keeps_the_choice_while_its_variant_is_still_measured(factory, toolset, tmp_path):
    tools = toolset("recompress", "high", {"png"})
    src = factory.gradient(size=(300, 60)).resolve()
    out = tmp_path / "out"
    C.run([src], opts(out, "high"), tools, log=quiet)
    [(folder, record)] = C.load_records(out)
    other = next(c for c in record["candidates"] if c.get("file") and "size" in c and c["file"] != record["pick"]
                 and not c.get("error") and not c.get("discarded"))
    record["choice"] = other["key"]
    C.write_record(folder, record)
    C.run([src], opts(out, "high"), tools, log=quiet)
    [(_, rerun)] = C.load_records(out)
    assert rerun["choice"] == other["key"] and C.choice_of(rerun)["file"] == other["file"]
    assert rerun["verdict"] == G.verdict(rerun["source"]["size"], C.choice_of(rerun), by_hand=True)[0]


def test_a_kept_pick_under_the_floor_is_still_written_after_a_rerun(factory, toolset, tmp_path):
    from imgopt_lib import review as RV

    tools = toolset("recompress", "lossless", {"jpeg"})
    src = factory.photo(size=(400, 300)).resolve()
    out = tmp_path / "out"
    run_opts = opts(out, min_saving=10**7)
    C.run([src], run_opts, tools, log=quiet)
    [(_, record)] = C.load_records(out)
    assert record["verdict"] == "untouched"  # the pick saves less than --min-saving
    block = RV.BLOCK_HEADER + "\n" + json.dumps({
        "fingerprint": RV.fingerprint(RV.rows_of([out])), "folders": [str(out)],
        "files": {str(src): {"verdict": "keep", "variant": C.choice_of(record)["label"]}}})
    RV.record_verdicts(None, block)  # the human keeps it on the page
    C.run([src], run_opts, tools, log=quiet)
    [(_, rerun)] = C.load_records(out)
    assert rerun["verdict"] == "apply" and "chosen by hand" in rerun["verdict_reason"]
    assert RV.is_accepted(rerun, RV.verdict_of(out, rerun))
    lines = []
    AP.apply([out], tools=tools, log=lines.append, dest=tmp_path / "dest")
    assert not any("nothing to write" in line for line in lines) and (tmp_path / "dest" / src.name).is_file(), lines


def test_min_saving_is_recorded_and_leaves_small_savings_untouched(factory, toolset, tmp_path):
    tools = toolset("recompress", "lossless", {"png"})
    src = factory.logo()
    [r] = C.run([src.resolve()], opts(tmp_path / "out", min_saving=10**9), tools, log=quiet)
    assert r["min_saving"] == 10**9 and r["verdict"] == "untouched"


def test_assume_srgb_is_recorded_and_a_different_setting_is_a_stale_record(factory, toolset, tmp_path):
    tools = toolset("recompress", "high", {"png"})
    src = factory.gamma_png(gamma=0.45455).resolve()
    out = tmp_path / "out"
    [r] = C.run([src], opts(out, "high", assume_srgb=True), tools, log=quiet)
    assert r["assume_srgb"] is True
    assert json.loads((out / C.RUN_FILE).read_text())["assume_srgb"] is True
    assert [rec["source"]["path"] for _, rec in C.load_records(out)] == [str(src)]
    C.write_run(out, [src], opts(out, "high"))  # a later run without the flag
    assert C.load_records(out) == [] and any("other settings" in s for s in C.stale_records(out))
