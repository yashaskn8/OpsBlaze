"""Synchronous causal evidence is scoped to one call and may be ambiguous."""

import gc
import weakref

import pytest

from backend.evaluation.exception_flow import ExceptionFrame, Relation


def test_coupled_cleanup_does_not_explain_a_parent_failure():
    with pytest.raises(ValueError, match="source"), ExceptionFrame.root() as parent:
        try:
            raise ValueError("source")
        finally:
            with pytest.raises(KeyError), parent.watch(2):
                raise KeyError("private")
    assert parent.relations == {2: Relation.RECOVERED}
    assert "private" not in repr(parent)


def test_opaque_wrapper_survives_explicit_rewrapping_without_reading_exception_text():
    class Private(Exception):
        def __str__(self):
            raise AssertionError("must not stringify")

        def __eq__(self, other):
            raise AssertionError("identity only")

    with pytest.raises(RuntimeError), ExceptionFrame.root() as parent:
        try:
            try:
                with parent.watch(2):
                    raise Private
            except Private:
                raise ValueError from None
        except ValueError as wrapped:
            raise RuntimeError from wrapped
    assert parent.relations == {2: Relation.SUPPRESSED}


def test_different_error_while_handling_child_is_ambient_context_only():
    with pytest.raises(ArithmeticError), ExceptionFrame.root() as parent:
        try:
            with parent.watch(2):
                raise LookupError
        except LookupError:
            raise ArithmeticError
    assert parent.relations == {2: Relation.AMBIENT}


def test_sibling_order_cannot_replace_an_explicit_cause():
    with pytest.raises(RuntimeError), ExceptionFrame.root() as parent:
        try:
            with parent.watch(2):
                raise ArithmeticError
        except ArithmeticError as main:
            with pytest.raises(KeyError), parent.watch(3):
                raise KeyError
            raise RuntimeError from main
    assert parent.relations == {2: Relation.EXPLICIT, 3: Relation.RECOVERED}


def test_completed_frames_release_recovered_exceptions_and_do_not_mix_requests():
    class Private(Exception):
        pass

    with ExceptionFrame.root() as first:
        try:
            with first.watch(2):
                raise Private
        except Private as exc:
            ref = weakref.ref(exc)
    gc.collect()
    assert ref() is None
    with ExceptionFrame.root() as second:
        pass
    assert not second.relations


def test_cycle_and_reused_exception_do_not_certify_multiple_children():
    e = ValueError()
    e.__cause__ = e
    with pytest.raises(ValueError), ExceptionFrame.root() as parent:
        with pytest.raises(KeyError), parent.watch(2):
            raise KeyError
        raise e
    assert parent.relations == {2: Relation.UNKNOWN}
    with pytest.raises(ValueError), ExceptionFrame.root() as other:
        for i in (2, 3):
            with pytest.raises(ValueError), other.watch(i):
                raise e
        raise e
    assert other.relations == {2: Relation.UNKNOWN, 3: Relation.UNKNOWN}


def test_overflow_and_duplicate_span_keys_invalidate_the_observation():
    for keys in ([1, 1], range(35)):
        with pytest.raises(ValueError), ExceptionFrame.root() as parent:
            for k in keys:
                with pytest.raises(KeyError), parent.watch(k):
                    raise KeyError
            raise ValueError
        assert not parent.relations
        with pytest.raises(ValueError, match="scope has ended"), parent.watch(1):
            pytest.fail("closed scope")


def test_interleaved_frames_are_independent_and_cancellation_closes_them():
    import asyncio

    with pytest.raises(asyncio.CancelledError), ExceptionFrame.root() as first:
        with pytest.raises(KeyError), first.watch(1):
            raise KeyError
        with (
            pytest.raises(LookupError),
            ExceptionFrame.root() as second,
            second.watch(1),
        ):
            raise LookupError
        raise asyncio.CancelledError
    assert not first.relations
    assert second.relations == {1: Relation.SAME}


def test_grouped_failures_are_not_a_separate_parent_error():
    with pytest.raises(ExceptionGroup), ExceptionFrame.root() as parent:
        errors = []
        for key in range(2):
            try:
                with parent.watch(key):
                    raise LookupError
            except LookupError as exc:
                errors.append(exc)
        raise ExceptionGroup("both", errors)
    assert parent.relations == dict.fromkeys([0, 1], Relation.UNKNOWN)


def test_unusable_span_key_cannot_replace_original_error():
    with pytest.raises(LookupError), ExceptionFrame.root() as parent, parent.watch([]):
        raise LookupError
    assert not parent.relations


def test_incomplete_link_cannot_hide_an_error_or_change_raw_input():
    from scripts.omega6_eval import FLOW, project

    rows = [
        ("t", "0", None, "api", "read", 1, 20, "ERROR"),
        ("t", "1", "0", "cleanup", "end", 1, 10, "ERROR"),
    ]
    for links in ({}, {"1": Relation.UNKNOWN}):
        with pytest.raises(ValueError, match="missing or ambiguous"):
            project(rows, links, FLOW)
    assert project(rows, {"1": Relation.RECOVERED}, FLOW)[1][-1] == "UNSET"
    assert rows[1][-1] == "ERROR"


def test_an_ambient_context_is_not_promoted_by_an_inner_explicit_link():
    with pytest.raises(ValueError), ExceptionFrame.root() as parent:
        try:
            try:
                with parent.watch(2):
                    raise ArithmeticError
            except ArithmeticError as exc:
                raise RuntimeError from exc
        except RuntimeError:
            raise ValueError
    assert parent.relations == {2: Relation.AMBIENT}


def test_suppressed_inner_translation_does_not_explain_an_independent_outer_error():
    with pytest.raises(ValueError), ExceptionFrame.root() as parent:
        try:
            try:
                with parent.watch(2):
                    raise ArithmeticError
            except ArithmeticError:
                raise RuntimeError from None
        except RuntimeError:
            raise ValueError
    assert parent.relations == {2: Relation.AMBIENT}


def test_bounded_chain_does_not_silently_classify_a_distant_child_as_recovered():
    with pytest.raises(RuntimeError), ExceptionFrame.root() as parent:
        try:
            with parent.watch(2):
                raise ArithmeticError
        except ArithmeticError as exc:
            last = exc
            for _ in range(40):
                wrapped = RuntimeError()
                wrapped.__cause__ = last
                last = wrapped
            raise last
    assert parent.relations == {2: Relation.UNKNOWN}
