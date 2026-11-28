"""`/pr-test` records no telemetry, held by a test and not by intent.

The runtime work was built with no telemetry on purpose. Importing the
module in a fresh interpreter and looking at what it pulled in catches a
direct import and a transitive one alike.
"""

import subprocess
import sys
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parents[2] / "scripts"
FORBIDDEN = ("telemetry", "telemetry_share", "manifest_sections", "evidence_manifest")

PROBE = """
import sys
sys.path.insert(0, {scripts!r})
import pr_test.result
loaded = sorted(
    name for name in sys.modules
    if name.startswith("review.") and name.rsplit(".", 1)[-1] in {forbidden!r}
)
print("\\n".join(loaded))
raise SystemExit(1 if loaded else 0)
"""


def test_importing_the_result_module_loads_no_telemetry_code():
    proc = subprocess.run(
        [sys.executable, "-c",
         PROBE.format(scripts=str(SCRIPTS_DIR), forbidden=FORBIDDEN)],
        capture_output=True, text=True,
    )
    assert proc.returncode == 0, f"pr_test.result loaded: {proc.stdout.strip()}"


def test_the_probe_would_catch_a_telemetry_import():
    """The probe is only worth having if it fails when telemetry is loaded."""
    probe = PROBE.replace("import pr_test.result", "import review.telemetry")
    proc = subprocess.run(
        [sys.executable, "-c",
         probe.format(scripts=str(SCRIPTS_DIR), forbidden=FORBIDDEN)],
        capture_output=True, text=True,
    )
    assert proc.returncode == 1
    assert "review.telemetry" in proc.stdout
