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


def auth_outcome(body: str) -> AuthOutcome:
    if not isinstance(body, str) or len(body) > 16_384:
        return "unclassified"
    body = body.strip()
    repeat = _REPEAT.match(body)
    if _SUMMARY.match(body) or (repeat and _FAILURE.match(body[repeat.end() :])):
        return "failure_summary"
    if _FAILURE.match(body):
        return "failure"
    if _SUCCESS.match(body):
        return "success"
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
    direct = auth_outcome(body)
    if direct != "unclassified":
        return "failure" if direct in {"failure", "failure_summary"} else "success"
    if not isinstance(body, str) or len(body) > 16_384:
        return "unclassified"
    rest = _DIAGNOSTIC_PREFIX.sub("", body.strip(), count=1)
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
