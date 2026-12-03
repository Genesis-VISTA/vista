"""
Runs `scripts/tests/dev_gateway_test.py` in PR CI, with the backend's Python, which is the
one `launch.sh --hosted` runs the dev gateway with (it has PyJWT and cryptography).
"""

import subprocess
import sys
from pathlib import Path

SCRIPT = (
    Path(__file__).resolve().parents[2] / "scripts" / "tests" / "dev_gateway_test.py"
)


def test_dev_gateway_script():
    done = subprocess.run(
        [sys.executable, str(SCRIPT)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=120,
    )
    assert done.returncode == 0, done.stdout + done.stderr
    assert "dev gateway: ok" in done.stdout
