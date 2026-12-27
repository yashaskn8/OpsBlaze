"""Input budgets for opt-in local RCA research scoring, not authorization or production approval."""

from __future__ import annotations

import math
from typing import Any

MAX_ENTITIES = 500  # recursive SCC traversal remains below Python's recursion limit
MAX_COLUMNS = 10_000
MAX_WINDOW = 4_096
MAX_POINTS = 1_000_000
MAX_MODAL_NODES = 200_000
MAX_MODAL_DEPTH = 12


def valid_identifier(value: Any, limit: int = 256) -> bool:
    return (
        isinstance(value, str)
        and 0 < len(value) <= limit
        and value.strip() == value
        and value.isprintable()
    )


def finite_number(value: Any) -> bool:
    # Bound squares, differences, window sums and effect ratios as well as the original value.
    return (
        type(value) in (int, float)
        and -1e100 <= value <= 1e100
        and math.isfinite(value)
    )


def resolve_metric_entity(column: str, entities: set[str]) -> str | None:
    """Prefer exact/id-delimited longest entity, never a substring or unverified fallback."""
    if column in entities:
        return column
    i = column.rfind("_")
    while i >= 0:
        name = column[:i]
        if name in entities:
            return name
        i = column.rfind("_", 0, i)
    return None


def validate_metric_input(
    candidates: list[str], columns: dict[str, tuple[list[float], list[float]]]
) -> None:
    if not isinstance(candidates, (list, tuple)) or len(candidates) > MAX_ENTITIES:
        raise ValueError("RCA candidate collection exceeds contract")
    if not all(valid_identifier(x) for x in candidates) or len(set(candidates)) != len(
        candidates
    ):
        raise ValueError("RCA candidate identifiers invalid or duplicated")
    if not isinstance(columns, dict) or len(columns) > MAX_COLUMNS:
        raise ValueError("RCA metric column collection exceeds contract")
    total = 0
    for name, windows in columns.items():
        if (
            not valid_identifier(name, 1024)
            or not isinstance(windows, (list, tuple))
            or len(windows) != 2
        ):
            raise ValueError("RCA metric requires a named pair of windows")
        for samples in windows:
            if not isinstance(samples, (tuple, list)) or len(samples) > MAX_WINDOW:
                raise ValueError("RCA metric window exceeds contract")
            total += len(samples)
            if total > MAX_POINTS:
                raise ValueError("RCA total sample budget exceeded")
            if not all(finite_number(x) for x in samples):
                raise ValueError("RCA metric requires finite bounded numbers")


def validate_modal_input(*sources: dict[str, Any] | None) -> None:
    """Validate bounded aggregate evidence before downstream numeric casts/graph work."""
    seen = 0

    def visit(node: Any, depth: int) -> None:
        nonlocal seen
        seen += 1
        if seen > MAX_MODAL_NODES or depth > MAX_MODAL_DEPTH:
            raise ValueError("RCA aggregate evidence budget exceeded")
        if isinstance(node, dict):
            if len(node) > MAX_MODAL_NODES - seen:
                raise ValueError("RCA evidence mapping too large")
            for key, value in node.items():
                if not valid_identifier(key, 1024):
                    raise ValueError("RCA evidence key is invalid")
                visit(value, depth + 1)
        elif isinstance(node, (tuple, list)):
            if len(node) > MAX_MODAL_NODES - seen:
                raise ValueError("RCA evidence sequence too large")
            for item in node:
                visit(item, depth + 1)
        elif isinstance(node, str):
            if len(node) > 4096:
                raise ValueError("RCA evidence text too long")
        elif node is not None and type(node) is not bool and not finite_number(node):
            raise ValueError("invalid RCA evidence value")

    for source in sources:
        if source is not None:
            if not isinstance(source, dict):
                raise ValueError("RCA modality must be a mapping")
            visit(source, 0)
