import pytest

from backend.archived_windows_auth import windows_logon_outcome

P = "Microsoft-Windows-Security-Auditing"


@pytest.mark.parametrize(
    "message,provider,channel,expected",
    [
        (
            "An account was successfully logged on.\r\n\r\nSubject:",
            "Microsoft Windows security auditing.",
            "Security",
            "success",
        ),
        ("An account failed to log on.\nSubject:", P, "Security", "failure"),
        ("A successful login was prevented.", P, "Security", "unclassified"),
        (
            "An account failed to log on. Not our own event",
            P,
            "Security",
            "unclassified",
        ),
        ("Details:\nAn account failed to log on.", P, "Security", "unclassified"),
        ("An account failed to log on.", "unknown", "Security", "unclassified"),
        ("An account failed to log on.", P, "Application", "unclassified"),
        ("An account failed to log on." + "a" * 32768, P, "Security", "unclassified"),
        (None, P, "Security", "unclassified"),
        ("4625", P, "Security", "unclassified"),
        ("\r\nAn account failed to log on.", P, "Security", "unclassified"),
    ],
)
def test_codes_and_nonlogon_text_never_authorize_or_decide(
    message, provider, channel, expected
):
    assert (
        windows_logon_outcome(message, provider=provider, channel=channel) == expected
    )


def test_oversized_header_does_not_accept_truncated_prefix():
    value = "An account failed to log on." + " " * 256 + "a false quoted conclusion"
    assert (
        windows_logon_outcome(value, provider=P, channel="Security") == "unclassified"
    )


def test_export_time_rejects_implicit_or_unknown_zone_and_sources():
    from scripts.qualify_omega_xiii_windows_auth import parse_export_time

    assert parse_export_time("2016-08-28 17:59:00.000 MDT") == parse_export_time(
        "2016-08-28T23:59:00Z"
    )
    for bad in ("2016-08-28", "2016-08-28 17:59 SGT", True, None):
        with pytest.raises(ValueError):
            parse_export_time(bad)
