"""Repo-wide pytest layout guards — keep multi-plugin test runs collectable.

Every plugin ships a top-level `tests/` directory. If two of them are
importable as the same package name, running their suites in ONE pytest
session fails at collection:

- `plugins/*/tests/__init__.py` makes each suite the top-level package
  `tests` (the plugin directories above are not packages — most have
  hyphenated, non-importable names), so the second suite's modules raise
  ``ModuleNotFoundError: No module named 'tests.test_...'`` and conftests
  collide as `tests.conftest` ("Plugin already registered under a
  different name") even under importlib mode, because the dotted name IS
  importable and the first import wins in sys.modules.

Subdirectory `__init__.py` files are just as harmful: test trees mirror
the scripts layout (`tests/hosts/` alongside `scripts/hosts/`), so a
`tests/hosts/__init__.py` makes the TEST tree importable as `hosts`,
shadowing the production package the tests themselves import
(``ModuleNotFoundError: No module named 'hosts.cache.manager'``).
Without `__init__.py`, a bare test directory is at most a namespace
portion, and Python always prefers the scripts' regular package.

The fix this file pins: NO `__init__.py` anywhere under `plugins/*/tests`,
plus `--import-mode=importlib` in the root pytest.ini so pytest derives
unique module names from paths instead of requiring unique basenames
across (or within) plugins. Intra-suite imports such as `helpers.graders`
resolve via the plugin's root conftest adding its test directory to sys.path.

These guards live in pirategoat-tools (the largest suite, run most often)
because the repo has no root-level test home; the invariant is repo-wide.
"""

import os
import subprocess
import sys
from pathlib import Path

PLUGIN_ROOT = Path(__file__).resolve().parent.parent  # tests/ -> pirategoat-tools/
REPO_ROOT = PLUGIN_ROOT.parent.parent  # plugins/ -> repo root
PLUGINS_DIR = REPO_ROOT / "plugins"


class TestMultiPluginCollection:
    def test_no_init_py_anywhere_under_plugin_test_trees(self):
        """No `__init__.py` under any `plugins/*/tests/` — suite roots
        collide across plugins as the package name `tests`; subdirectories
        shadow same-named production packages (`tests/hosts/` vs
        `scripts/hosts/`)."""
        offenders = sorted(
            str(p.relative_to(REPO_ROOT))
            for p in PLUGINS_DIR.glob("*/tests/**/__init__.py")
        )
        assert offenders == [], (
            "__init__.py files under plugin test trees break multi-suite "
            f"collection or shadow production packages: {offenders}. Delete "
            "them — importlib import mode (root pytest.ini) plus namespace "
            "packages cover every import these trees do."
        )

    def test_root_pytest_ini_pins_importlib_import_mode(self, pytestconfig):
        """The root pytest.ini must keep --import-mode=importlib so test
        modules with duplicate basenames across plugins get unique,
        path-derived module names."""
        pytest_ini = REPO_ROOT / "pytest.ini"
        assert pytestconfig.inipath == pytest_ini
        assert "--import-mode=importlib" in pytestconfig.getini("addopts")
        assert pytestconfig.getoption("--import-mode") == "importlib"


class TestFocusedCollection:
    def test_a_module_importing_helpers_collects_on_its_own(self):
        """`tests/` goes on `sys.path` in the root conftest, so a module
        that imports from `helpers/` collects when it is the only file
        named — the focused commands AGENTS.md prescribes — without a
        per-file path insert that a fuller run would mask the absence of."""
        target = PLUGIN_ROOT / "tests" / "hosts" / "test_identity.py"
        relative = target.relative_to(REPO_ROOT).as_posix()
        env = {
            key: value for key, value in os.environ.items()
            if key not in {"PYTHONPATH", "PYTEST_ADDOPTS", "PYTEST_PLUGINS"}
        }
        result = subprocess.run(
            [sys.executable, "-m", "pytest", "--collect-only", "-q",
             "-c", str(REPO_ROOT / "pytest.ini"), "-p", "no:cacheprovider", relative],
            cwd=REPO_ROOT, env=env, capture_output=True, text=True, timeout=120,
        )
        assert result.returncode == 0, (
            f"focused collection of {relative} failed:\n{result.stdout}\n{result.stderr}"
        )
        assert any(line.startswith(f"{relative}::") for line in result.stdout.splitlines()), (
            f"no tests collected from {relative}:\n{result.stdout}\n{result.stderr}"
        )
