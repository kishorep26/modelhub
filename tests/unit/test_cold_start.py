"""A cold serverless instance answers registry reads without importing scikit-learn.

Importing it costs about a second (more on a cold disk), and only predictions need it. This
runs in a subprocess because the rest of the suite has already imported everything.
"""

import subprocess
import sys
from pathlib import Path

HEAVY = ("sklearn", "skops", "scipy", "pandas", "joblib")

SCRIPT = f"""
import sys
import modelhub.serving.app  # the whole module graph behind the API
print(",".join(m for m in {HEAVY!r} if m in sys.modules))
"""


def test_importing_the_api_does_not_import_the_model_libraries() -> None:
    proc = subprocess.run(
        [sys.executable, "-c", SCRIPT],
        capture_output=True, text=True, check=False, cwd=Path(__file__).resolve().parents[2],
    )  # fmt: skip
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == "", f"imported at startup: {proc.stdout.strip()}"
