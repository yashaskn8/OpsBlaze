"""Shared JSON decoder for observations with unambiguous, finite values."""

import json
import math
import re

_SURROGATE = re.compile(r"[\ud800-\udfff]")


def strict_json_loads(raw):
    """Reject ambiguous JSON and non-standard constants at trust boundaries."""

    def pairs(items):
        result = {}
        for key, value in items:
            if _SURROGATE.search(key):
                raise ValueError("invalid JSON key encoding")
            if key in result:
                raise ValueError("duplicate JSON key")
            result[key] = value
        return result

    def invalid_constant(_value):
        raise ValueError("non-finite JSON constant")

    def finite_float(value):
        number = float(value)
        if not math.isfinite(number):
            raise ValueError("non-finite JSON number")
        return number

    try:
        value = json.loads(
            raw,
            object_pairs_hook=pairs,
            parse_constant=invalid_constant,
            parse_float=finite_float,
        )
    except RecursionError as exc:
        raise ValueError("JSON nesting too deep") from exc
    sentinel = object()
    stack = [iter((value,))]
    while stack:
        item = next(stack[-1], sentinel)
        if item is sentinel:
            stack.pop()
        elif isinstance(item, str) and _SURROGATE.search(item):
            raise ValueError("invalid JSON string encoding")
        elif isinstance(item, (list, dict)):
            if len(stack) > 64:
                raise ValueError("JSON nesting too deep")
            stack.append(iter(item.values() if isinstance(item, dict) else item))
    return value
