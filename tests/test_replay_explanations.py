"""Only complete tables of local observations can distinguish repairs from alternatives."""

from itertools import combinations

import pytest

from backend.evaluation.replay_explanations import minimal_repairs


def table(works):
    return {
        frozenset(keys): works(set(keys))
        for n in range(3)
        for keys in combinations("abc", n)
    }


def test_joint_requirement_and_two_distinct_alternatives_are_not_interchangeable():
    assert minimal_repairs(("a", "b", "c"), table(lambda s: {"a", "b"} <= s)) == {
        frozenset("ab")
    }
    assert minimal_repairs(("a", "b", "c"), table(lambda s: bool({"a", "b"} & s))) == {
        frozenset("a"),
        frozenset("b"),
    }
    assert minimal_repairs(
        ("a", "b", "c"), table(lambda s: "a" in s or {"b", "c"} <= s)
    ) == {
        frozenset("a"),
        frozenset("bc"),
    }
    assert not minimal_repairs(("a", "b", "c"), table(lambda _: False))


def test_unsupported_incomplete_or_inconsistent_comparisons_fail_closed():
    for edit in ("partial", "nonbool", "wrong_start", "triple", "bad_key", "bound"):
        data = table(lambda s: "a" in s)
        if edit == "partial":
            del data[frozenset("bc")]
        elif edit == "nonbool":
            data[frozenset("a")] = 1
        elif edit == "wrong_start":
            data[frozenset()] = True
        elif edit == "triple":
            data[frozenset("abc")] = True
        elif edit == "bad_key":
            data["abc"] = True
        else:
            data.update({frozenset([str(i)]): False for i in range(100)})
        with pytest.raises(ValueError):
            minimal_repairs(("a", "b", "c"), data)


def test_suppression_of_a_working_fix_by_another_change_does_not_invent_a_pair():
    assert minimal_repairs(("a", "b", "c"), table(lambda s: s == {"a"})) == {
        frozenset("a")
    }


def test_whole_missing_input_cannot_make_a_smaller_table_look_complete():
    data = table(lambda s: "b" in s)
    for roster in (("a", "a"), ("a", "b", "c", "d"), ("",), ("a", "b")):
        with pytest.raises(ValueError):
            minimal_repairs(roster, data)
    with pytest.raises(ValueError):
        minimal_repairs(("a",), {frozenset([str(i)]): False for i in range(140)})
