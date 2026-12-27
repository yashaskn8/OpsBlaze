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
    r"|(?:kerberos\s+)?authentication failed(?:\s|[;:]|$)|couldn.t authenticate user\b)",
    re.IGNORECASE,
)
_SUMMARY = re.compile(r"^(?:disconnecting:\s*too many authentication failures\b"
                      r"|pam\s+\d+\s+more authentication failures?\b)", re.IGNORECASE)
_REPEAT = re.compile(r"^message repeated \d+ times:\s*\[\s*", re.IGNORECASE)
_SUCCESS = re.compile(r"^accepted (?:password|publickey|keyboard-interactive(?:/pam)?|gssapi-with-mic) for\s", re.IGNORECASE)


def auth_outcome(body: str) -> AuthOutcome:
    if not isinstance(body, str) or len(body) > 16_384:
        return "unclassified"
    body = body.strip()
    repeat = _REPEAT.match(body)
    if _SUMMARY.match(body) or (repeat and _FAILURE.match(body[repeat.end():])):
        return "failure_summary"
    if _FAILURE.match(body):
        return "failure"
    if _SUCCESS.match(body):
        return "success"
    return "unclassified"
