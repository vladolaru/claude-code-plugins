"""Tests for review/reconciliation_notes.py."""

import json
import subprocess
import sys
from pathlib import Path

import pytest

TESTS_DIR = Path(__file__).resolve().parent.parent
PLUGIN_ROOT = TESTS_DIR.parent
SCRIPTS_DIR = PLUGIN_ROOT / "scripts"
SCRIPT = SCRIPTS_DIR / "review" / "reconciliation_notes.py"

from review import run_paths
from review.reconciliation_context import RECONCILIATION_CONTEXT_SCHEMA
from review.reconciliation_notes import add_note
from helpers.review_fixtures import write_reconciliation_context  # noqa: E402


def _write_context(output_dir, *, schema=RECONCILIATION_CONTEXT_SCHEMA, notes=()):
    return write_reconciliation_context(output_dir, {}, schema=schema, notes=notes)


def _context(output_dir):
    return json.loads(
        run_paths.artifact_path(output_dir, "reconciliation_context").read_text()
    )


def test_add_note_appends_with_the_next_id(tmp_path):
    path = _write_context(tmp_path)
    original = json.loads(path.read_text())
    original["reviews_by_agent"] = {"security-review": {"findings": []}}
    path.write_text(json.dumps(original))
    first = {"id": "n1", "note": "security f1 and code f1 look like one concern"}
    second = {"id": "n2", "note": "the @since claim is disputed"}

    assert add_note(tmp_path, first["note"]) == first
    assert add_note(tmp_path, "  the @since claim is disputed  ") == second
    assert _context(tmp_path) == {**original, "orchestrator_notes": [first, second]}


@pytest.mark.parametrize("notes", [
    pytest.param(..., id="missing"),
    pytest.param([None], id="non-object-entry"),
    pytest.param([{"id": "n2", "note": "claim"}], id="wrong-first-id"),
    pytest.param([{"id": "n1", "note": None}], id="non-text"),
    pytest.param([{"id": "n1", "note": " padded "}], id="unclean-text"),
])
def test_add_note_rejects_malformed_existing_collection_without_writing(tmp_path, notes):
    path = _write_context(tmp_path)
    context = json.loads(path.read_text())
    if notes is ...:
        context.pop("orchestrator_notes")
    else:
        context["orchestrator_notes"] = notes
    path.write_text(json.dumps(context))
    before = path.read_bytes()

    with pytest.raises(ValueError, match="orchestrator_notes"):
        add_note(tmp_path, "A new claim.")

    assert path.read_bytes() == before


@pytest.mark.parametrize("text", ["", "a\x00b", "x" * 4097])
def test_add_note_refuses_unusable_text(tmp_path, text):
    _write_context(tmp_path)
    with pytest.raises(ValueError):
        add_note(tmp_path, text)
    assert _context(tmp_path)["orchestrator_notes"] == []


def test_add_note_refuses_a_foreign_schema(tmp_path):
    _write_context(tmp_path, schema=RECONCILIATION_CONTEXT_SCHEMA - 1)
    with pytest.raises(ValueError, match="schema"):
        add_note(tmp_path, "x")


def test_add_note_refuses_a_missing_context(tmp_path):
    with pytest.raises(ValueError, match="reconciliation-context.json"):
        add_note(tmp_path, "x")


def test_cli_records_every_repeated_note_flag_in_order(tmp_path):
    """Run A (2026-09-14) passed three --note flags in one call and the CLI
    kept only the last one, printing a success line for it; two claims
    vanished without an error."""
    _write_context(tmp_path)
    result = subprocess.run(
        [sys.executable, str(SCRIPT), "--output-dir", str(tmp_path),
         "--note", "V3: the preset's babel-jest entry is unreachable",
         "--note", "the history-insights high is false: the suite passes 30/30",
         "--note", "V2: the barrel import adds no checkout bundle weight"],
        capture_output=True, text=True, timeout=10,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout.splitlines() == [
        "RECORDED NOTE: n1", "RECORDED NOTE: n2", "RECORDED NOTE: n3",
    ]
    assert _context(tmp_path)["orchestrator_notes"] == [
        {"id": "n1", "note": "V3: the preset's babel-jest entry is unreachable"},
        {"id": "n2", "note": "the history-insights high is false: the suite passes 30/30"},
        {"id": "n3", "note": "V2: the barrel import adds no checkout bundle weight"},
    ]


def test_cli_with_one_unusable_note_among_several_writes_nothing(tmp_path):
    """All-or-nothing: a partial registration would leave the orchestrator
    guessing which claims reached the context."""
    _write_context(tmp_path)
    result = subprocess.run(
        [sys.executable, str(SCRIPT), "--output-dir", str(tmp_path),
         "--note", "a real claim", "--note", " "],
        capture_output=True, text=True, timeout=10,
    )
    assert result.returncode == 1
    assert result.stdout.startswith("REJECTED: ")
    assert _context(tmp_path)["orchestrator_notes"] == []


def test_add_notes_registers_in_order_under_one_lock(tmp_path):
    _write_context(tmp_path, notes=[{"id": "n1", "note": "already here"}])
    from review.reconciliation_notes import add_notes
    recorded = add_notes(tmp_path, ["second", "third"])
    assert [n["id"] for n in recorded] == ["n2", "n3"]
    assert [n["id"] for n in _context(tmp_path)["orchestrator_notes"]] == ["n1", "n2", "n3"]
