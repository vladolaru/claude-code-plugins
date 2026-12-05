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
SKIPPED_DIRS = frozenset({"__pycache__", "node_modules", ".venv", ".git"})


def _shadowing_modules(repo_root):
    """Every module or package whose import name is a standard library one."""
    found = []
    for root in ("plugins", "scripts"):
        for path in sorted((repo_root / root).rglob("*")):
            relative = path.relative_to(repo_root)
            if SKIPPED_DIRS.intersection(relative.parts):
                continue
            if path.is_file() and path.suffix == ".py":
                name = path.stem
            elif path.is_dir() and (path / "__init__.py").is_file():
                name = path.name
            else:
                continue
            if name in sys.stdlib_module_names:
                found.append(str(relative))
    return found


def test_no_module_shadows_the_standard_library():
    shadowing = _shadowing_modules(REPO_ROOT)
    assert not shadowing, (
        "These modules share a standard library module's name, so a script "
        "run by path from their directory makes the standard library import "
        f"them instead of its own: {shadowing}. Rename them."
    )


def test_the_scan_reports_shadowing_outside_local_dependencies(tmp_path):
    for relative in (
        "plugins/example/scripts/types.py",
        "plugins/example/scripts/unique_project_module.py",
        "scripts/email/__init__.py",
        "plugins/example/__pycache__/enum.py",
        "plugins/example/node_modules/enum.py",
        "plugins/example/.venv/enum.py",
        "plugins/example/.git/enum.py",
    ):
        path = tmp_path / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()

    assert sorted(_shadowing_modules(tmp_path)) == [
        "plugins/example/scripts/types.py",
        "scripts/email",
    ]
