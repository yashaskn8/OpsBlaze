"""Dependency-free replay of declared, bounded exact integer operations.

The caller provides measured realized operands and pins the expected operation.
These rules establish arithmetic facts, not the fidelity of the measurements,
arbitrary SQL equivalence, or an exhaustive software/incident diagnosis.
"""
from __future__ import annotations

from math import prod


def is_int64(value: object) -> bool:
    return type(value) is int and -(2**63) <= value < 2**63


def _truncated_quotient(a: int, b: int) -> int | None:
    """Signed quotient toward zero, not Python floor division or float conversion."""
    if b == 0:
        return None
    magnitude = abs(a) // abs(b)
    value = -magnitude if (a < 0) != (b < 0) else magnitude
    # SQLite promotes MININT / -1 to REAL. That is outside the exact int64
    # contract, as is the paired remainder with an unrepresentable quotient.
    return value if is_int64(value) else None


def replay_integer_contract(contract: object) -> int | None:
    """Return exact signed-int64 result, or None for an unsupported domain.

    Aggregate operators act only on 1..16 actual measured, non-null integer
    operands. Distinct count compares integer identities without coercion.
    dot_product uses the ordered flattened measured record pairs
    [q1,p1,q2,p2,...]; each product and running total must fit signed int64.
    quotient_trunc/remainder_trunc follow the explicitly declared signed
    integer truncation contract, not an ambiguous '%' implementation.
    SQLite reference semantics: https://www.sqlite.org/lang_aggfunc.html
    and https://www.sqlite.org/lang_expr.html.
    """
    if not isinstance(contract, dict) or set(contract) != {"operator", "operands"}:
        return None
    op, values = contract["operator"], contract["operands"]
    if not isinstance(values, list) or not 1 <= len(values) <= 16 or not all(is_int64(x) for x in values):
        return None
    if op == "identity" and len(values) == 1:
        result = values[0]
    elif op == "sum":
        result = sum(values)
    elif op == "product":
        result = prod(values)
    elif op == "difference" and len(values) == 2:
        result = values[0] - values[1]
    elif op == "minimum":
        result = min(values)
    elif op == "maximum":
        result = max(values)
    elif op == "distinct_count":
        result = len(set(values))
    elif op == "dot_product" and len(values) % 2 == 0:
        result = 0
        for left, right in zip(values[::2],values[1::2],strict=True):
            term = left * right
            if not is_int64(term):
                return None
            result += term
            if not is_int64(result):
                return None
    elif op in ("quotient_trunc", "remainder_trunc") and len(values) == 2:
        a, b = values
        quotient = _truncated_quotient(a, b)
        if quotient is None:
            return None
        result = quotient if op == "quotient_trunc" else a - quotient * b
    else:
        return None
    return result if is_int64(result) else None
