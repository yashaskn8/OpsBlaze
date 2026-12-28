import pytest

from backend.archived_auth import (
    access_evidence_kind,
    auth_outcome,
    reported_access_outcome,
)


@pytest.mark.parametrize(
    "message",
    [
        "User sample not allowed because account is locked",
        "User sample not allowed because shell /fixture/shell does not exist",
        "User sample not allowed because shell /fixture/shell is not executable",
    ],
)
def test_explicit_local_account_denial_is_not_a_failed_credential(message):
    assert access_evidence_kind(message) == "access_policy_denial"
    assert auth_outcome(message) == "unclassified"
    assert reported_access_outcome(message) == "failure"


@pytest.mark.parametrize(
    "message",
    [
        "PAM: password authentication failed for sample: Authentication failure",
        "PAM: password authentication failed for an illegal user: Authentication failure",
        "debug1: PAM: password authentication failed for sample: Authentication failure",
    ],
)
def test_explicit_pam_vendor_result_not_arbitrary_substring(message):
    assert access_evidence_kind(message) == "credential_failure"
    assert auth_outcome(message) == "failure"
    assert reported_access_outcome(message) == "failure"


@pytest.mark.parametrize(
    ("message", "kind"),
    [
        (
            "error: maximum authentication attempts exceeded for fixture from test.invalid port 1 ssh2",
            "failure_summary",
        ),
        (
            "message repeated 30 times: [ Failed password for fixture from test.invalid ]",
            "failure_summary",
        ),
        ("Invalid user fixture from sample", "access_policy_denial"),
        (
            "Accepted password for fixture from test.invalid port 1 ssh2",
            "credential_success",
        ),
        (
            "Audit note quotes PAM: password authentication failed for fixture: text",
            "unclassified",
        ),
        ("User fixture not allowed because a test happened", "unclassified"),
        ("PAM: password authentication failed for fixture", "unclassified"),
    ],
)
def test_distinct_evidence_classes_and_nonfacts(message, kind):
    assert access_evidence_kind(message) == kind
