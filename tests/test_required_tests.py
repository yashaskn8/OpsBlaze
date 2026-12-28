import os
import subprocess
import sys
from pathlib import Path

import pytest


@pytest.mark.parametrize(("select", "expected", "counts"), [
    ("good", 0, "selected 1, passed 1, skipped/expected failures 0, deselected 1"),
    ("omitted", 1, "selected 1, passed 0, skipped/expected failures 1, deselected 1"),
])
def test_release_test_gate_detects_required_skip(tmp_path, select, expected, counts):
    root = Path(__file__).resolve().parents[1]
    (tmp_path / "test_fixture.py").write_text(
        "import pytest\ndef test_good(): assert True\ndef test_omitted(): pytest.skip('synthetic control')\n",
        encoding="utf-8",
    )
    summary = tmp_path / "summary.md"
    result = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "scripts.required_tests", "-k", select],
        cwd=tmp_path, env={**os.environ, "PYTHONPATH": str(root), "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1",
                           "GITHUB_STEP_SUMMARY": str(summary)}, capture_output=True, text=True,
        check=False,
    )
    assert result.returncode == expected, result.stdout + result.stderr
    assert counts in summary.read_text(encoding="utf-8")
