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


# OpenSSH portable auth-pam.c logs this explicit result for the PAM
# password attempt; require the producer prefix and terminated user field.
_PAM_PASSWORD_FAILURE = re.compile(
    r"^(?:debug1:\s*)?PAM:\s*password authentication failed for "
    r"(?:an illegal user|[^:\s]{1,100}):(?:\s|$)",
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
    if _FAILURE.match(body) or _PAM_PASSWORD_FAILURE.match(body):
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
    r"^user\s+\S+\s+from\s+\S+\s+not allowed because\b|"
    # OpenSSH auth.c::allowed_user omits the remote host for local account
    # lock and shell-policy denials. These are not failed credential checks.
    r"^user\s+\S{1,100}\s+not allowed because "
    r"(?:account is locked|shell .{1,100} (?:does not exist|is not executable))$",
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


AccessEvidenceKind = Literal[
    "credential_failure",
    "failure_summary",
    "access_policy_denial",
    "credential_success",
    "unclassified",
]
_MAX_ATTEMPTS = re.compile(
    r"^maximum authentication attempts exceeded\b", re.IGNORECASE
)


def access_evidence_kind(body: str) -> AccessEvidenceKind:
    """Retain observation semantics; never infer unique attempts or compromise.

    A denied account, diagnostic summary, and failed credential check are three
    different evidence types. No downstream caller should count them as
    independent attempts merely because each projects to an access failure.
    """
    body = _single_body(body)
    if not body:
        return "unclassified"
    for value in (body, _DIAGNOSTIC_PREFIX.sub("", body, count=1)):
        result = auth_outcome(value)
        if result == "success":
            return "credential_success"
        if result == "failure":
            return "credential_failure"
        if result == "failure_summary" or _MAX_ATTEMPTS.match(value):
            return "failure_summary"
        if _DENIED_POLICY.match(value) or _DENIED_IDENTITY.match(value):
            return "access_policy_denial"
    return "unclassified"


def reported_access_outcome(body: str) -> Literal["failure", "success", "unclassified"]:
    """Backward-compatible broad access outcome, explicitly not attempt counts."""
    evidence = access_evidence_kind(body)
    if evidence == "credential_success":
        return "success"
    if evidence == "unclassified":
        return "unclassified"
    return "failure"
