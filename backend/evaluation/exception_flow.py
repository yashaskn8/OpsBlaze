"""Offline observations of exception continuity in synchronous nested calls.

Use a new root for each request. Never forward exceptions to an exporter.
A suppressed link is evidence for ranking, not proof of causal responsibility.
"""

from collections.abc import Iterator
from contextlib import contextmanager
from enum import StrEnum

_LIMIT = 32


class Relation(StrEnum):
    SAME = "same"
    EXPLICIT = "explicit"
    SUPPRESSED = "suppressed"
    AMBIENT = "ambient"
    # Optional in-process observations. The default observer never emits them.
    LOCAL_IMPLICIT = "local_implicit"
    LOCAL_SUPPRESSED = "local_suppressed"
    LOCAL_PLAIN = "local_plain"
    # No observed continuation. Detached translations can look identical.
    RECOVERED = "recovered"
    UNKNOWN = "unknown"


def _resolve(error: Exception, children: dict[int, Exception]) -> dict[int, Relation]:
    # Follow from the escaping error towards its antecedents, never backwards
    # from a caught cleanup failure. Prefer declared cause to ambient context.
    seen = []
    relation = Relation.SAME
    for _ in range(_LIMIT):
        if isinstance(error, BaseExceptionGroup) or any(
            error is previous for previous in seen
        ):
            break
        seen.append(error)
        matches = [key for key, child in children.items() if error is child]
        if len(matches) > 1:
            break
        if matches:
            result = dict.fromkeys(children, Relation.RECOVERED)
            result[matches[0]] = relation
            return result
        # Bypass subclass getters. Never inspect args, traceback or string values.
        cause = BaseException.__cause__.__get__(error)
        if cause is not None:
            if relation == Relation.SAME:
                relation = Relation.EXPLICIT
            error = cause
            continue
        context = BaseException.__context__.__get__(error)
        if context is None:
            return dict.fromkeys(children, Relation.RECOVERED)
        if not BaseException.__suppress_context__.__get__(error):
            relation = Relation.AMBIENT
        elif relation != Relation.AMBIENT:
            relation = Relation.SUPPRESSED
        error = context
    return dict.fromkeys(children, Relation.UNKNOWN)


class ExceptionFrame:
    """Hold direct child exceptions only until their enclosing scope exits."""

    _classify = staticmethod(_resolve)

    def __init__(self):
        self.relations: dict[int, Relation] = {}
        self._children: dict[int, Exception] = {}
        self._closed = True
        self._incomplete = False

    @classmethod
    @contextmanager
    def root(cls) -> Iterator["ExceptionFrame"]:
        frame = cls()
        frame._closed = False
        try:
            yield frame
        except Exception as error:
            if frame._children and not frame._incomplete:
                frame.relations = frame._classify(error, frame._children)
            raise
        finally:
            frame._children.clear()
            frame._closed = True

    @contextmanager
    def watch(self, child_id: int) -> Iterator["ExceptionFrame"]:
        if self._closed:
            raise ValueError("observation scope has ended")
        try:
            with self.root() as child:
                yield child
        except Exception as error:
            if (
                self._closed
                or type(child_id) is not int
                or child_id in self._children
                or len(self._children) >= _LIMIT
            ):
                self._incomplete = True
                self._children.clear()
            elif not self._incomplete:
                self._children[child_id] = error
            raise
