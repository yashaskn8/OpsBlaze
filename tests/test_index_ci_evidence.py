from pathlib import Path

import pytest

from scripts.index_ci_evidence import SUITES, index_reports


@pytest.mark.parametrize("failure", ["wrong_commit", "skipped", "duplicate", None])
def test_evidence_index_requires_exact_success_and_keeps_unmatched_references(tmp_path: Path, failure):
    source = "a" * 40
    case = '<testcase classname="tests.test_example" name="test_example"/>'
    for position, name in enumerate(SUITES):
        invalid = failure if position == 0 else None
        commit = "b" * 40 if invalid == "wrong_commit" else source
        cases = case * (2 if invalid == "duplicate" else 1)
        skipped = 1 if invalid == "skipped" else 0
        if skipped:
            cases = case[:-2] + "><skipped/></testcase>"
        (tmp_path / name).write_text(
            f'<testsuites><testsuite name="{commit}" tests="{cases.count("<testcase ")}" '
            f'errors="0" failures="0" skipped="{skipped}">{cases}</testsuite></testsuites>',
            encoding="utf-8",
        )
    omega = {"exclusions": {"excluded": "license"}, "requirements": [
        {"id": "A1", "test_reference": ["tests/test_example.py", "frontend/tests/orphan.test.mjs"]},
        {"id": "excluded", "test_reference": ["tests/test_example.py"]},
    ]}
    if failure:
        with pytest.raises(ValueError):
            index_reports(omega, tmp_path, source)
        return
    report = index_reports(omega, tmp_path, source)
    assert report["rows_with_executed_references"] == 1
    assert set(report["rows"]) == {"A1"}
    row = report["rows"]["A1"]
    assert len(row["executed_python_references"]["tests/test_example.py"]) == len(SUITES)
    assert row["other_or_unconfirmed_references"] == ["frontend/tests/orphan.test.mjs"]
