"""Passively compare caught and escaping errors in an isolated Python call."""

import gc
import weakref

import pytest

from backend.evaluation.exception_flow import ExceptionFrame, Relation
from backend.evaluation.local_translation import LocalFrame, original_relation


def observed(factory, mode):
    with pytest.raises((RuntimeError, ValueError)), factory.root() as owner:
        try:
            with owner.watch(11):
                raise KeyError
        except KeyError:
            if mode == "implicit":
                raise RuntimeError
            if mode == "secondary":
                int("bad")
        if mode == "delayed":
            raise RuntimeError from None
        if mode == "plain":
            raise RuntimeError
        int("bad")
    return owner.relations[11]


@pytest.mark.parametrize(
    "mode,expected",
    [
        ("implicit", "local_implicit"),
        ("delayed", "local_suppressed"),
        ("plain", "local_plain"),
        ("secondary", "ambient"),
        ("recovered", "recovered"),
    ],
)
def test_lexical_translation_preserves_the_original_observation(mode, expected):
    result = observed(LocalFrame, mode)
    assert result == expected
    assert original_relation(result) == observed(ExceptionFrame, mode)


def test_later_cleanup_is_not_a_preceding_child():
    with pytest.raises(RuntimeError), LocalFrame.root() as owner:
        try:
            with pytest.raises(ValueError), owner.watch(1):
                raise ValueError
            raise RuntimeError from None
        finally:
            with pytest.raises(KeyError), owner.watch(2):
                raise KeyError
    assert owner.relations == {1: "local_suppressed", 2: Relation.RECOVERED}


def test_ambiguous_siblings_and_independent_invocations_cannot_imply_a_unique_link():
    with pytest.raises(RuntimeError), LocalFrame.root() as owner:
        for i in range(2):
            with pytest.raises(LookupError), owner.watch(i):
                raise LookupError
        raise RuntimeError from None
    assert owner.relations == dict.fromkeys([0, 1], Relation.RECOVERED)

    def other_call():
        raise RuntimeError from None

    with pytest.raises(RuntimeError), LocalFrame.root() as owner:
        with pytest.raises(LookupError), owner.watch(0):
            raise LookupError
        other_call()
    assert owner.relations == {0: Relation.RECOVERED}


def test_observations_do_not_retain_frames_or_exception_details():
    class Marker:
        pass

    def invoke():
        marker = Marker()
        with pytest.raises(ValueError), LocalFrame.root() as owner:
            with pytest.raises(RuntimeError), owner.watch(3):
                raise RuntimeError("secret-canary")
            raise ValueError from None
        return owner, weakref.ref(marker)

    frame, ref = invoke()
    gc.collect()
    assert ref() is None
    assert frame.relations == {3: "local_suppressed"}
    assert "secret-canary" not in repr(frame.relations)


def test_denied_or_absent_frame_data_keeps_baseline_and_original_error(monkeypatch):
    from backend.evaluation import local_translation as local

    def denied(_):
        raise PermissionError

    assert local._local_raise(ValueError()) is None
    assert not local._called_from(ValueError(), object())
    monkeypatch.setattr(local, "_local_raise", denied)
    original = RuntimeError()
    with pytest.raises(RuntimeError) as caught, LocalFrame.root() as owner:
        with pytest.raises(ValueError), owner.watch(1):
            raise ValueError
        raise original from None
    assert caught.value is original
    assert owner.relations == {1: Relation.RECOVERED}


def test_deep_or_foreign_helper_cannot_create_a_local_link():
    from backend.evaluation import local_translation as local

    def deeper(n):
        if n:
            deeper(n - 1)
        else:
            raise ValueError

    with pytest.raises(ValueError), LocalFrame.root() as owner:
        with pytest.raises(LookupError), owner.watch(1):
            raise LookupError
        deeper(40)
    assert owner.relations == {1: Relation.RECOVERED}
    with pytest.raises(ValueError), LocalFrame.root() as owner:
        try:
            with owner.watch(1):
                raise LookupError
        except LookupError:
            deeper(0)
    assert owner.relations == {1: Relation.AMBIENT}
    try:
        deeper(40)
    except ValueError as child:
        assert not local._called_from(child, object())


def test_local_classification_never_overrides_declared_cause_or_direct_propagation():
    with pytest.raises(ValueError), LocalFrame.root() as owner:
        try:
            with owner.watch(1):
                raise LookupError
        except LookupError as exc:
            raise ValueError from exc
    assert owner.relations == {1: Relation.EXPLICIT}
    with pytest.raises(ValueError), LocalFrame.root() as owner, owner.watch(1):
        raise ValueError
    assert owner.relations == {1: Relation.SAME}
