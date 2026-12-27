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


# Aggregate structures originate either from our typed extractor or a caller-provided
# summary. Do not allow Python's bool("false"), float("NaN") or int(True) to create
# evidence. Extra metadata is still allowed subject to the structural size budgets.
_LOG_COUNTS = frozenset(
    {
        "pre_total",
        "post_total",
        "pre_errors",
        "post_errors",
        "novel_err_unique_count",
        "novel_behav_unique_count",
        "novel_err_templates_count",
        "novel_post_error_samples",
        "remote_client_err_delta",
        "local_internal_err_delta",
    }
)
_LOG_SCORES = frozenset(
    {
        "novel_err_idf_score",
        "err_template_surge_idf_score",
        "novel_behav_idf_score",
        "err_surge_ratio",
        "log_drop_ratio",
        "pre_template_cardinality_ratio",
        "first_novel_err_onset_s",
        "first_novel_behav_onset_s",
    }
)
_TRACE_COUNTS = frozenset(
    {
        "pre_spans",
        "post_spans",
        "pre_errors",
        "post_errors",
        "local_leaf_pre_errors",
        "local_leaf_post_errors",
        "propagated_post_errors",
        "novel_ops_count",
    }
)
_TRACE_SCORES = frozenset(
    {
        "max_op_err_delta",
        "pre_p90_us",
        "post_p90_us",
        "pre_self_p90_us",
        "post_self_p90_us",
        "max_op_self_lat_ratio",
        "novel_ops_idf_score",
        "first_leaf_err_onset_s",
        "first_novel_op_onset_s",
    }
)
_FLAGS = frozenset({"anomalous_traffic_drop", "anomalous_error_surge"})
_NULLABLE = frozenset(
    {
        "first_novel_err_onset_s",
        "first_novel_behav_onset_s",
        "first_leaf_err_onset_s",
        "first_novel_op_onset_s",
    }
)


_EDGE_COUNTS = ("pre_calls", "post_calls", "pre_err_calls", "post_err_calls")


def _validate_trace_edges(summary: dict[str, Any]) -> None:
    """Allow external peers and signed traffic growth, but don't infer types or reconcile conflicting observations."""
    for key in ("edges", "edges_v2"):
        rows = summary.get(key, [])
        if not isinstance(rows, (list, tuple)):
            raise ValueError("invalid RCA trace edge collection")  # noqa: TRY004 - one public invalid-input contract
        seen: dict[tuple[str, str], dict[str, Any]] = {}
        for row in rows:
            if key == "edges":
                if (
                    not isinstance(row, (list, tuple))
                    or len(row) != 2
                    or not all(valid_identifier(x) for x in row)
                ):
                    raise ValueError("invalid RCA trace edge endpoints")
                continue
            if not isinstance(row, dict) or not all(
                valid_identifier(row.get(k)) for k in ("caller", "callee")
            ):
                raise ValueError("invalid RCA trace edge row or endpoints")
            pair = (row["caller"], row["callee"])
            for k in _EDGE_COUNTS:
                if k in row and (type(row[k]) is not int or not 0 <= row[k] <= 10**12):
                    raise ValueError("invalid RCA trace edge count")
            for prefix in ("pre", "post"):
                total, errors = prefix + "_calls", prefix + "_err_calls"
                if total in row and errors in row and row[errors] > row[total]:
                    raise ValueError("RCA trace edge errors exceed calls")
            for k in ("lat_ratio", "call_drop_ratio"):
                if k in row and (
                    not finite_number(row[k])
                    or (k == "lat_ratio" and row[k] < 0)
                    or (k == "call_drop_ratio" and row[k] > 1)
                ):
                    raise ValueError("invalid RCA trace edge ratio")
            # Every field consumed by ranking must agree. Descriptive extras aren't evidence.
            observation = {
                k: row[k]
                for k in (*_EDGE_COUNTS, "lat_ratio", "call_drop_ratio")
                if k in row
            }
            if pair in seen and observation != seen[pair]:
                raise ValueError("conflicting RCA trace edge observations")
            seen[pair] = observation


def validate_decision_evidence(
    log_summaries: tuple[dict[str, Any] | None, ...],
    trace_summaries: tuple[dict[str, Any] | None, ...],
    change_services: set[str] | None,
    candidates: list[str],
) -> None:
    """Check types of consumed evidence; textual explanations remain text, not scores."""

    def check(
        rows: dict[str, Any], counts: frozenset[str], scores: frozenset[str]
    ) -> None:
        for value in rows.values():
            if not isinstance(value, dict):
                raise ValueError("invalid RCA entity evidence row")  # noqa: TRY004 - one public invalid-input contract
            for k, x in value.items():
                if x is None and k in _NULLABLE:
                    continue
                if k in counts:
                    minimum = -(10**12) if k.endswith("_delta") else 0
                    if type(x) is not int or not minimum <= x <= 10**12:
                        raise ValueError("invalid RCA evidence count")
                if k in scores and (
                    not finite_number(x) or (k.endswith("_p90_us") and x < 0)
                ):
                    raise ValueError("invalid RCA evidence score")
                if k in _FLAGS and type(x) is not bool:
                    raise ValueError("invalid RCA evidence flag")

    for summary in log_summaries:
        if summary is not None:
            check(summary, _LOG_COUNTS, _LOG_SCORES)
    for summary in trace_summaries:
        if summary is None:
            continue
        _validate_trace_edges(summary)
        if "service_stats" in summary:
            stats = summary["service_stats"]
            if not isinstance(stats, dict):
                raise ValueError("invalid RCA trace service evidence")
            check(stats, _TRACE_COUNTS, _TRACE_SCORES)
        if "status_code_coverage" in summary:
            x = summary["status_code_coverage"]
            if not finite_number(x) or not 0 <= x <= 1:
                raise ValueError("invalid RCA trace coverage")
    if change_services is not None and (
        not isinstance(change_services, (set, frozenset))
        or len(change_services) > MAX_ENTITIES
        or not change_services.issubset(set(candidates))
    ):
        raise ValueError("unbound change evidence outside candidate cohort")
