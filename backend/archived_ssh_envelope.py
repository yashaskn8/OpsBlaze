"""Bounded archived SSH envelope extraction, not source authentication.

Recognizes classic RFC3164, ISO timestamp + syslog tag, a restricted RFC5424
NIL structured-data header, and documented macOS unified log columns. Only an
exact recognized SSH process tag can expose a message body. Other formats
abstain, and this parser never claims an event's identity or authenticity.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from typing import Literal

Envelope = Literal["rfc3164", "timestamped_syslog", "rfc5424_nil", "macos_unified"]

_DAEMON = r"sshd(?:-session)?|com\.openssh\.sshd"
_TAG = rf"(?P<daemon>{_DAEMON})(?:\[\d{{1,12}}\])?:[ \t]+(?P<body>.+)"
_DATE = r"\d{4}-\d{2}-\d{2}"
_TIME = r"\d{2}:\d{2}:\d{2}(?:\.\d{1,9})?"
_ZONE = r"Z|[+-]\d{2}:?\d{2}"
_RFC3164 = re.compile(
    r"^(?P<month>Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec) {1,2}"
    r"(?P<day>\d{1,2}) (?P<clock>\d{2}:\d{2}:\d{2}) [!-~]{1,255} " + _TAG + "$"
)
# Human-readable archival syslog exports may pad columns; bound that
# padding without changing strict RFC5424 syntax or searching payload text.
_ISO = re.compile(
    rf"^(?P<stamp>{_DATE}[ T]{_TIME}(?:{_ZONE}))[ \t]{{1,8}}"
    rf"[!-~]{{1,255}}[ \t]{{1,8}}{_TAG}$"
)
_RFC5424 = re.compile(
    rf"^<(?P<pri>\d{{1,3}})>1 (?P<stamp>{_DATE}T{_TIME}(?:{_ZONE})|-) "
    rf"[!-~]{{1,255}} (?P<daemon>{_DAEMON}) [!-~]{{1,128}} [!-~]{{1,32}} - (?P<body>.+)$"
)
_MACOS = re.compile(
    rf"^(?P<stamp>{_DATE}[ T]{_TIME}(?:{_ZONE}))[ \t]+"
    r"0x[0-9a-fA-F]{1,16}[ \t]+(?:Default|Info|Debug|Error|Fault)[ \t]+"
    r"0x[0-9a-fA-F]{1,16}[ \t]+\d{1,12}[ \t]+\d{1,12}[ \t]+" + _TAG + "$"
)
_MAC_LIBRARY = re.compile(r"^\(lib[A-Za-z0-9_.-]{1,100}\.dylib\)[ \t]+")
_MAC_SUBSYSTEM = re.compile(
    r"^\[com\.apple\.[A-Za-z0-9_.-]{1,100}:[A-Za-z0-9_.-]{1,100}\][ \t]+"
)


@dataclass(frozen=True, slots=True)
class ArchivedSSHMessage:
    envelope: Envelope
    process: str
    body: str


def _timestamp(value):
    if value == "-":
        return True  # RFC5424 NIL timestamp; no inferred event time.
    if (
        (zone := re.search(r"([+-])(\d{2}):?(\d{2})$", value))
        and (int(zone[2]) > 23 or int(zone[3]) > 59)
    ):
        return False
    try:
        t = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return False
    return t.tzinfo is not None and t.utcoffset() is not None


def extract_archived_ssh_message(line: str) -> ArchivedSSHMessage | None:
    if not isinstance(line, str) or not 0 < len(line) <= 16384:
        return None
    line = line.strip()
    if any(c in line for c in ("\n", "\r", "\x00")):
        return None
    if match := _RFC3164.fullmatch(line):
        try:
            month = (
                "Jan",
                "Feb",
                "Mar",
                "Apr",
                "May",
                "Jun",
                "Jul",
                "Aug",
                "Sep",
                "Oct",
                "Nov",
                "Dec",
            ).index(match["month"]) + 1
            datetime(
                2000,
                month,
                int(match["day"]),
                *(int(v) for v in match["clock"].split(":")),
            )
        except ValueError:
            return None
        return ArchivedSSHMessage("rfc3164", match["daemon"], match["body"])
    for envelope, regex in (
        ("timestamped_syslog", _ISO),
        ("rfc5424_nil", _RFC5424),
        ("macos_unified", _MACOS),
    ):
        match = regex.fullmatch(line)
        if match is None:
            continue
        if not _timestamp(match["stamp"]) or (
            envelope == "rfc5424_nil"
            and (int(match["pri"]) > 191 or match["pri"] != str(int(match["pri"])))
        ):
            return None
        body = match["body"]
        if envelope == "macos_unified":
            # Only recognized rendering metadata at the beginning of the
            # message, never strip arbitrary bracketed prose or quotations.
            body = _MAC_LIBRARY.sub("", body, count=1)
            body = _MAC_SUBSYSTEM.sub("", body, count=1)
        return ArchivedSSHMessage(envelope, match["daemon"], body)
    return None
