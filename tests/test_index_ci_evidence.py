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


def test_class_nodes_and_cross_suite_repetitions_have_distinct_accounting(tmp_path: Path):
    """The published node IDs must be directly selectable by pytest."""
    source = "b" * 40
    module = "tests.test_observation_clock_contract"
    method = "test_ambiguous_values_are_not_measurements"
    for name in SUITES:
        (tmp_path / name).write_text(
            f'<testsuite name="{source}" tests="1" errors="0" failures="0" skipped="0">'
            f'<testcase classname="{module}.TestObservationClock" name="{method}"/></testsuite>'
        )
    path = "tests/test_observation_clock_contract.py"
    report = index_reports({"requirements": [{"id": "A", "test_reference": [path]}],
                            "exclusions": {}}, tmp_path, source)
    refs = report["rows"]["A"]["executed_python_references"][path]
    assert {ref["test"] for ref in refs} == {f"{path}::TestObservationClock::{method}"}
    assert report["unique_passed_tests"] == 1
    assert report["passed_test_executions"] == len(SUITES)


def test_distinct_classes_can_share_a_method_name(tmp_path: Path):
    source = "c" * 40
    for name in SUITES:
        cases = ''.join(f'<testcase classname="tests.test_checks.{cls}" name="test_check"/>'
                        for cls in ["TestA", "TestB"])
        (tmp_path / name).write_text(
            f'<testsuite name="{source}" tests="2" errors="0" failures="0" skipped="0">'
            f'{cases}</testsuite>'
        )
    report = index_reports({"requirements": [], "exclusions": {}}, tmp_path, source)
    assert report["unique_passed_tests"] == 2
    assert report["passed_test_executions"] == 2 * len(SUITES)


@pytest.mark.parametrize("mismatch", ["missing", "wrong_hash", "wrong_count", "duplicate", None])
def test_passing_subtests_need_exact_primary_roster_and_count(tmp_path, mismatch):
    from hashlib import sha256
    from xml.etree.ElementTree import Element, SubElement, tostring

    source = "d" * 40
    roster_sha = sha256(b"tests/test_clock.py::TestClock::test_clock\n").hexdigest()
    for name in SUITES:
        suite = Element("testsuite", name=source, tests="3", errors="0", failures="0", skipped="0")
        if mismatch != "missing":
            props = SubElement(suite, "properties")
            SubElement(props, "property", name="opsblaze_selected_sha256",
                       value=roster_sha if mismatch != "wrong_hash" else "0" * 64)
            SubElement(props, "property", name="opsblaze_passing_subtests",
                       value="1" if mismatch == "wrong_count" else "2")
            if mismatch == "duplicate":
                SubElement(props, "property", name="opsblaze_passing_subtests", value="2")
        SubElement(suite, "testcase", classname="tests.test_clock.TestClock", name="test_clock")
        (tmp_path / name).write_bytes(tostring(suite))
    if mismatch is not None:
        with pytest.raises(ValueError, match="reconcile"):
            index_reports({"requirements": [], "exclusions": {}}, tmp_path, source)
    else:
        result = index_reports({"requirements": [], "exclusions": {}}, tmp_path, source)
        assert (result["unique_passed_tests"], result["passed_test_executions"]) == (1, len(SUITES))


def test_legacy_trajectory_report_must_be_present_for_release(tmp_path):
    source = "f" * 40
    report_name = "genesis34-sklearn18.xml"
    xml = (f'<testsuite name="{source}" tests="1" errors="0" failures="0" skipped="0">'
           '<testcase classname="tests.test_other" name="test_pass"/></testsuite>')
    for name in SUITES:
        if name != report_name:
            (tmp_path / name).write_text(xml, encoding="utf-8")
    with pytest.raises(FileNotFoundError) as exc:
        index_reports({"requirements": [], "exclusions": {}}, tmp_path, source)
    assert Path(exc.value.filename).name == report_name
