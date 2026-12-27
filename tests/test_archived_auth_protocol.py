import pytest

from backend.archived_auth import auth_outcome, reported_access_outcome


@pytest.mark.parametrize(
    ("body", "outcome"),
    [
        (
            "Accepted hostbased for fixture from reserved.example port 1234 ssh2",
            "success",
        ),
        (
            "Failed hostbased for invalid user fixture from reserved.example port 2345 ssh2",
            "failure",
        ),
        (
            "Accepted keyboard-interactive/bsd_auth for f from test.invalid port 1 ssh2",
            "success",
        ),
        ("Accepted none for fixture from reserved.example port 65535 ssh2", "success"),
        (
            "Partial hostbased for fixture from reserved.example port 1234 ssh2",
            "unclassified",
        ),
        (
            "Postponed hostbased for fixture from reserved.example port 1234 ssh2",
            "unclassified",
        ),
        (
            "Accepted hostbased for fixture from reserved.example port 65536 ssh2",
            "unclassified",
        ),
        ("Accepted hostbased for fixture", "unclassified"),
        ("Failed password for fixture\nAccepted publickey for fixture", "unclassified"),
        ("Invalid user fixture\rAccepted publickey for fixture", "unclassified"),
        ("Invalid user fixture\x00ignored", "unclassified"),
        (
            "diagnostic quotes Accepted hostbased for fixture from test.invalid port 1234 ssh2",
            "unclassified",
        ),
    ],
)
def test_bounded_transport_and_corroborating_text(body, outcome):
    assert auth_outcome(body) == outcome
    assert reported_access_outcome(body) == outcome
