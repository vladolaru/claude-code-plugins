"""No module in this repository may share a standard library module's name.

Running a script by its path puts that script's directory first on
``sys.path``. A sibling module named like a standard library module is then
what the standard library itself imports: `scripts/hosts/types.py` was
picked up by ``enum`` (reached through ``argparse`` and ``re``) on the first
line of `host_context.py`, before the script's own code ran, and both
host CLIs died with an import error about a partially initialized module.

It stayed hidden for as long as the interpreter loaded the real ``types``
during startup, because a module already in ``sys.modules`` is never looked
up again. Python 3.11 does that; 3.14 does not. So the defect depends on
which modules an interpreter happens to preload, and no reading of the
script shows it.

The guard is on the name, not on the directory's use: a directory with no
script in it today is one new file away from having one, and test
directories are put on ``sys.path`` by pytest and by `conftest.py`.
"""

import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
SCANNED_ROOTS = (REPO_ROOT / "plugins", REPO_ROOT / "scripts")
SKIPPED_DIRS = frozenset({"__pycache__", "node_modules", ".venv", ".git"})


def _shadowing_modules():
    """Every module or package whose import name is a standard library one."""
    found = []
    for root in SCANNED_ROOTS:
        for path in sorted(root.rglob("*")):
            if SKIPPED_DIRS.intersection(path.relative_to(REPO_ROOT).parts):
                continue
            if path.is_file() and path.suffix == ".py":
                name = path.stem
            elif path.is_dir() and (path / "__init__.py").is_file():
                name = path.name
            else:
                continue
            if name in sys.stdlib_module_names:
                found.append(str(path.relative_to(REPO_ROOT)))
    return found


def test_no_module_shadows_the_standard_library():
    shadowing = _shadowing_modules()
    assert not shadowing, (
        "These modules share a standard library module's name, so a script "
        "run by path from their directory makes the standard library import "
        f"them instead of its own: {shadowing}. Rename them."
    )


def test_the_scan_sees_this_repositorys_python_files():
    """A guard that scanned nothing would pass forever."""
    scanned = [
        path
        for root in SCANNED_ROOTS
        for path in root.rglob("*.py")
        if not SKIPPED_DIRS.intersection(path.relative_to(REPO_ROOT).parts)
    ]
    assert Path(__file__).resolve() in scanned
    assert REPO_ROOT / "scripts" / "generate_codex_compat.py" in scanned
