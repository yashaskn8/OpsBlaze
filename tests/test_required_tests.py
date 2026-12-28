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


def test_junit_selection_from_real_class_and_subtests_is_indexable(tmp_path):
    from xml.etree import ElementTree as ET
    from scripts.index_ci_evidence import SUITES, index_reports

    root = Path(__file__).resolve().parents[1]
    tests = tmp_path / "tests"
    tests.mkdir()
    (tests / "__init__.py").touch()
    (tests / "test_clock.py").write_text(
        "import unittest\nclass TestClock(unittest.TestCase):\n"
        "    def test_clock(self):\n"
        "        for value in (2, 3):\n"
        "            with self.subTest(value=value): self.assertGreater(value, 0)\n",
        encoding="utf-8",
    )
    source = "e" * 40
    xml = tmp_path / "backend-tests.xml"
    subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "scripts.required_tests",
         "-o", f"junit_suite_name={source}", f"--junitxml={xml}"], cwd=tmp_path,
        env={**os.environ, "PYTHONPATH": str(root), "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1"},
        capture_output=True, check=True, timeout=30,
    )
    # Feed one real producer document through each suite slot to exercise the parser.
    raw = xml.read_bytes()
    for name in SUITES:
        (tmp_path / name).write_bytes(raw)
    assert len(ET.fromstring(raw).findall("./testsuite/testcase")) == 1
    index = index_reports({"requirements": [], "exclusions": {}}, tmp_path, source)
    assert index["unique_passed_tests"] == 1
    assert index["passed_test_executions"] == len(SUITES)
