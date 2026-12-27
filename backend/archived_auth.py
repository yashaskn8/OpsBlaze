"""Extract explicit authentication outcomes from bounded, archived message bodies.

These are protocol observations, not attacks, unique attempts, or verified
incidents. Repetition messages report a summary and must never multiply votes.
This analysis-only parser accepts neither labels nor reference template IDs.
"""

from __future__ import annotations

import re
from typing import Literal

AuthOutcome = Literal["failure", "failure_summary", "success", "unclassified"]
_FAILURE = re.compile(
    r"^(?:(?:pam_\w+\([^()]{1,100}:auth\):\s*)?authentication failure(?:[;:\s]|$)"
    r"|failed (?:password|publickey|keyboard-interactive(?:/pam)?|gssapi-with-mic|none) for\s"
    r"|(?:kerberos\s+)?authentication failed(?:\s|[;:]|$)|couldn['’]t authenticate user\b)",
    re.IGNORECASE,
)
_SUMMARY = re.compile(
    r"^(?:disconnecting:\s*too many authentication failures\b"
    r"|pam\s+\d+\s+more authentication failures?\b)",
    re.IGNORECASE,
)
_REPEAT = re.compile(r"^message repeated \d+ times:\s*\[\s*", re.IGNORECASE)
_SUCCESS = re.compile(
    r"^accepted (?:password|publickey|keyboard-interactive(?:/pam)?|gssapi-with-mic) for\s",
    re.IGNORECASE,
)


# OpenSSH portable auth.c::auth_log emits a transport suffix for final
# Accepted/Failed outcomes; Partial/Postponed do not complete authentication.
# Only accept additional method/submethod spellings with the complete bounded
# transport envelope. This reads a log body, not an arbitrary substring.
_OPENSSH_FINAL = re.compile(
    r"^(accepted|failed) (?:hostbased|none|publickey|keyboard-interactive|gssapi-with-mic)"
    r"(?:/[A-Za-z0-9_.@-]{1,64})? for (?:invalid user )?\S{1,100} "
    r"from \S{1,200} port ([0-9]{1,5}) ssh2(?:[: ]|$)",
    re.IGNORECASE,
)


def _single_body(body: str) -> str:
    if not isinstance(body, str) or len(body) > 16_384:
        return ""
    value = body.strip()
    return "" if any(c in value for c in ("\n", "\r", "\x00")) else value


def auth_outcome(body: str) -> AuthOutcome:
    body = _single_body(body)
    if not body:
        return "unclassified"
    repeat = _REPEAT.match(body)
    if _SUMMARY.match(body) or (repeat and _FAILURE.match(body[repeat.end() :])):
        return "failure_summary"
    if _FAILURE.match(body):
        return "failure"
    if _SUCCESS.match(body):
        return "success"
    final = _OPENSSH_FINAL.match(body)
    if final and 0 < int(final[2]) <= 65535:
        return "success" if final[1].lower() == "accepted" else "failure"
    return "unclassified"


# Access rejection is broader than a reported failed credential check. These
# fact classes must not be collapsed into password-attempt counters or incidents.
_DENIED_IDENTITY = re.compile(
    r"^(?:input_userauth_request:\s*)?invalid user\s+\S+|"
    r"^user\s+\S+\s+from\s+\S+\s+not allowed because\b",
    re.IGNORECASE,
)
_DENIED_POLICY = re.compile(
    r"^(?:authentication refused:|maximum authentication attempts exceeded\b"
    r"|access denied for user\b|password check failed for user\b"
    r"|account (?:temporarily )?(?:locked|expired)\b"
    r"|(?:user|account)\s+\S{1,128}\s+(?:account )?(?:has )?(?:expired|locked)\b)",
    re.IGNORECASE,
)
_DIAGNOSTIC_PREFIX = re.compile(
    r"^(?:(?:error|fatal):\s*)?(?:(?:pam_\w+\([^()]{1,128}\)|pam):\s*)?", re.IGNORECASE
)


def reported_access_outcome(body: str) -> Literal["failure", "success", "unclassified"]:
    """Report an explicit session/identity-policy denial, not malicious intent."""
    body = _single_body(body)
    if not body:
        return "unclassified"
    direct = auth_outcome(body)
    if direct != "unclassified":
        return "failure" if direct in {"failure", "failure_summary"} else "success"
    rest = _DIAGNOSTIC_PREFIX.sub("", body, count=1)
    direct = auth_outcome(rest)
    if direct == "success":
        return "success"
    if (
        direct in {"failure", "failure_summary"}
        or _DENIED_POLICY.match(rest)
        or _DENIED_IDENTITY.match(rest)
    ):
        return "failure"
    return "unclassified"
