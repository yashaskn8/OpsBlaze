"""English Windows Security-Auditing rendered logon observations, never authority.

The input is the *Message* field of an archival Security-Auditing record, not a
full event envelope. The caller establishes provider and channel independently.
IDs, success keywords, labels and untrusted account/detail fields are not used.
"""

from __future__ import annotations

from typing import Literal

Outcome = Literal["failure", "success", "unclassified"]
_HEADERS: dict[str, Outcome] = {
    "an account was successfully logged on.": "success",
    "an account failed to log on.": "failure",
}


def windows_logon_outcome(message: str, *, provider: str, channel: str) -> Outcome:
    """Identify documented rendered 4624/4625 messages; abstain otherwise."""
    if (
        not isinstance(provider, str)
        or len(provider) > 96
        or provider.casefold()
        not in {
            "microsoft-windows-security-auditing",
            "microsoft windows security auditing.",
        }
        or not isinstance(channel, str)
        or len(channel) > 24
        or channel.casefold() != "security"
        or not isinstance(message, str)
        or not 0 < len(message) <= 32_768
    ):
        return "unclassified"
    # Never recognize an account name, quoted audit, outcome embedded within
    # arbitrary fields, a suffix, or a blank-leading synthetic header.
    first = message.partition("\n")[0].removesuffix("\r")
    if not first or len(first) > 255:
        return "unclassified"
    return _HEADERS.get(first.strip(" \t").casefold(), "unclassified")
