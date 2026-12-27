import pytest

from backend.archived_auth import access_evidence_kind
from backend.archived_ssh_envelope import extract_archived_ssh_message

BODY = "Accepted publickey for fixture from source.invalid port 1 ssh2"


@pytest.mark.parametrize(
    ("header", "kind"),
    [
        ("Jun  5 09:02:03 local sshd[23]: ", "rfc3164"),
        ("2025-01-03 09:02:03.133-0800 local sshd[23]: ", "timestamped_syslog"),
        ("2025-01-03 09:02:03.133-0800  local\tsshd[23]: ", "timestamped_syslog"),
        (
            "2025-01-03T09:02:03.421+05:30 local sshd-session[23]: ",
            "timestamped_syslog",
        ),
        ("<86>1 2025-01-03T09:02:03Z local sshd 23 MSG - ", "rfc5424_nil"),
        ("<86>1 - local sshd - - - ", "rfc5424_nil"),
        (
            "2025-01-03 09:02:03.133456-0800 0x123 Default 0x0 23 0 sshd: ",
            "macos_unified",
        ),
        (
            "2025-01-03 09:02:03.133456-0800 0x123 Info 0x11 23 0 sshd: (libfixture.dylib) [com.apple.foo:bar] ",
            "macos_unified",
        ),
    ],
)
def test_exact_ssh_envelopes_extract_the_same_observable_body(header, kind):
    got = extract_archived_ssh_message(header + BODY)
    assert got is not None and got.envelope == kind and got.body == BODY
    assert access_evidence_kind(got.body) == "credential_success"


@pytest.mark.parametrize(
    "header",
    [
        "Feb 30 09:02:03 local sshd[23]: ",
        "Jun 5 29:02:03 local sshd[23]: ",
        "Jun 5 09:02:03 local cron[23]: sshd: ",
        "2025-01-03T09:02:03 local sshd[23]: ",
        "2025-02-30T09:02:03Z local sshd[23]: ",
        "2025-01-03T09:02:03+05:99 local sshd[23]: ",
        "<086>1 2025-01-03T09:02:03Z local sshd 23 MSG - ",
        "<192>1 2025-01-03T09:02:03Z local sshd 23 MSG - ",
        "<86>1 2025-01-03T09:02:03Z local sshd 23 MSG [unsupported] ",
        "2025-01-03 09:02:03.1-0800 0x1 Default 0x0 23 0 logger: sshd: ",
        "Debug cites sshd[23]: ",
        "Jun 5 09:02:03 local sshd[23]: text\n",
        " " * 16385,
    ],
)
def test_ambiguous_or_invalid_header_cannot_be_a_typed_ssh_message(header):
    assert extract_archived_ssh_message(header + BODY) is None


def test_macos_arbitrary_bracketed_text_is_not_stripped_and_does_not_assert_success():
    event = extract_archived_ssh_message(
        "2025-01-03 09:02:03.133456-0800 0x123 Default 0x0 23 0 sshd: [quoted text] "
        + BODY
    )
    assert access_evidence_kind(event.body) == "unclassified"
