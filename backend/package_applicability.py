"""Bounded, ecosystem-specific advisory package identity and PyPI version ordering.

A match establishes only package applicability, never installation provenance or
runtime compromise. Non-PyPI packages retain their literal identifiers.
"""
from __future__ import annotations

import re
from typing import Literal

from packaging.version import InvalidVersion, Version

Applicability = Literal["affected", "not_affected", "unknown"]
_PYPI_NAME = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?")


def valid_pypi_name(name: str) -> bool:
    return isinstance(name, str) and 0 < len(name) <= 128 and _PYPI_NAME.fullmatch(name) is not None


def package_identity(ecosystem: str, name: str) -> tuple[str, str]:
    if ecosystem.lower() == "pypi" and valid_pypi_name(name):
        return ecosystem, re.sub(r"[-_.]+", "-", name.lower())
    return ecosystem, name


def parse_pypi_version(value: str) -> Version | None:
    if not isinstance(value, str) or not 0 < len(value) <= 64:
        return None
    try:
        return Version(value)
    except (InvalidVersion, ValueError, OverflowError):
        return None


def pypi_interval_match(installed: str, introduced: str, fixed: str | None,
                        last_affected: str | None) -> Applicability:
    """OSV's inclusive introduction, exclusive fix and inclusive last boundary."""
    if fixed is not None and last_affected is not None:
        return "unknown"
    version = parse_pypi_version(installed)
    lower = parse_pypi_version(introduced) if introduced != "0" else None
    end = fixed if fixed is not None else last_affected
    upper = parse_pypi_version(end) if end is not None else None
    if (version is None or (introduced != "0" and lower is None)
            or (end is not None and upper is None)):
        return "unknown"
    # A locally modified distribution may contain a backport or an
    # independent change. Do not infer its applicability from a public range.
    if version.local is not None or (lower is not None and lower.local is not None) or (
            upper is not None and upper.local is not None):
        return "unknown"
    if lower is not None and upper is not None and (
            lower > upper or (fixed is not None and lower == upper)):
        return "unknown"
    if lower is not None and version < lower:
        return "not_affected"
    if upper is not None and (version > upper or (fixed is not None and version == upper)):
        return "not_affected"
    return "affected"
