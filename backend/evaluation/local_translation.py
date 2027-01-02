"""Opt-in synchronous CPython lab observer. Never export traceback or frame data."""

import dis
import sys
from contextlib import suppress

from backend.evaluation.exception_flow import ExceptionFrame, Relation

_MAX_DEPTH = 32


def original_relation(value: Relation) -> Relation:
    """Losslessly recover the previous observer's labels for the matched control."""
    if value == Relation.LOCAL_IMPLICIT:
        return Relation.AMBIENT
    if value in (Relation.LOCAL_SUPPRESSED, Relation.LOCAL_PLAIN):
        return Relation.RECOVERED
    return value


def _local_raise(error):
    # Only use frame identity and the operation at the point of failure.
    # No frame names, source locations, variables or exception text.
    tb = BaseException.__traceback__.__get__(error)
    for _ in range(_MAX_DEPTH):
        if tb is None:
            return None
        if tb.tb_next is None:
            code = tb.tb_frame.f_code.co_code
            offset = tb.tb_lasti
            if 0 <= offset < len(code) and code[offset] == dis.opmap.get(
                "RAISE_VARARGS"
            ):
                return tb.tb_frame
            return None
        tb = tb.tb_next
    return None


def _called_from(child, owner):
    tb = BaseException.__traceback__.__get__(child)
    for _ in range(_MAX_DEPTH):
        if tb is None:
            return False
        if tb.tb_frame is owner:
            return True
        tb = tb.tb_next
    return False


def _translation(error, children, links):
    if (
        sys.implementation.name != "cpython"
        or BaseException.__cause__.__get__(error) is not None
    ):
        return
    if any(v not in (Relation.AMBIENT, Relation.RECOVERED) for v in links.values()):
        return
    owner = _local_raise(error)
    if owner is None:
        return
    context = BaseException.__context__.__get__(error)
    if context is not None:
        # An ordinary handler failure reached through a different operation
        # is weaker evidence than a replacement raised by the caller itself.
        for k, child in children.items():
            if (
                links[k] == Relation.AMBIENT
                and child is context
                and _called_from(child, owner)
            ):
                return k, Relation.LOCAL_IMPLICIT
        return
    candidates = [
        k
        for k, child in children.items()
        if BaseException.__context__.__get__(child) is not error
        and _called_from(child, owner)
    ]
    if len(candidates) == 1:
        suppressed = BaseException.__suppress_context__.__get__(error)
        return candidates[
            0
        ], Relation.LOCAL_SUPPRESSED if suppressed else Relation.LOCAL_PLAIN


class LocalFrame(ExceptionFrame):
    """Record a possible translation, never a verified causal link."""

    @staticmethod
    def _classify(
        error: Exception, children: dict[int, Exception]
    ) -> dict[int, Relation]:
        links = ExceptionFrame._classify(error, children)
        # A restricted interpreter can deny frame access. Preserve both
        # the original passive evidence and the application failure.
        extra = None
        with suppress(Exception):
            extra = _translation(error, children, links)
        if extra is not None:
            key, value = extra
            links[key] = value
        return links
