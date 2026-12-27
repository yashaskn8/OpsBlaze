"""Evidence generation must not return a false-green when tool output is unavailable."""
from scripts.omega_xiii_defensive_scan import failed_checks


def test_incomplete_and_failing_scans_are_explicit_even_when_process_exits_successfully():
    checks = {
        "uninstalled": {"exit_status": None},
        "nonzero": {"exit_status": 2},
        "invalid_json": {"exit_status": 0, "scan_output_unavailable": True},
        "no_advisories_service": {"exit_status": 0, "dependency_advisories_unavailable": True},
        "missed_file": {"exit_status": 0, "files_with_scan_errors": ["example.py"]},
        "finding": {"exit_status": 0, "findings": [{"path": "example.py"}]},
        "dependency": {"exit_status": 0, "vulnerabilities": {"total": 1}},
        "completed": {"exit_status": 0},
    }
    assert failed_checks(checks, ["workflow.yml"]) == [*list(checks)[:-1], "immutable_workflow_actions"]


def test_complete_diagnostics_pass_without_turning_missing_values_into_findings():
    assert failed_checks({"scan": {"exit_status": 0, "findings": [], "files_with_scan_errors": []}}, []) == []
