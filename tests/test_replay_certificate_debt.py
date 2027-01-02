"""Replay scheduler must settle independently observed recovery witnesses."""
from itertools import combinations

from backend.evaluation.replay_frontier import assess_repair_frontier

EMPTY = frozenset()
NAMES = ("a", "b", "c", "d", "e")
GOALS = ("availability", "integrity")
FAIL = (False, True)
PASS = (True, True)


def key(*names):
    return frozenset(names)


def test_observed_joint_success_prioritizes_unattempted_proof_obligation():
    data = {EMPTY: FAIL, key("e", "d"): PASS, key("d"): FAIL}
    first = assess_repair_frontier(NAMES, GOALS, data)
    assert first.next_replay == key("e")
    assert not first.verified_minimal and key("e", "d") in first.possible_minimal
    data[first.next_replay] = FAIL
    final = assess_repair_frontier(NAMES, GOALS, data)
    assert final.verified_minimal == (key("d", "e"),)
    assert not final.effects_authorized


def test_successful_subset_replaces_the_larger_possible_repair():
    data = {EMPTY: FAIL, key("e", "d"): PASS, key("d"): FAIL}
    first = assess_repair_frontier(NAMES, GOALS, data)
    assert first.next_replay == key("e")
    data[first.next_replay] = PASS
    final = assess_repair_frontier(NAMES, GOALS, data)
    assert final.verified_minimal == (key("e"),)
    assert key("e", "d") not in final.possible_minimal


def test_shared_unobserved_subset_advances_two_successful_repair_proofs():
    triples = (key("a", "d", "e"), key("c", "d", "e"))
    independent = key("a", "b")
    shared = key("d", "e")
    data = {EMPTY: FAIL}
    for triple in triples:
        for n in range(1, 3):
            for names in combinations(sorted(triple), n):
                candidate = key(*names)
                if candidate != shared:
                    data[candidate] = FAIL
        data[triple] = PASS
    data[independent] = PASS
    # The independent successful pair needs only b. Resolving d+e also
    # settles one missing subset for each of the two observed triples.
    first = assess_repair_frontier(NAMES, GOALS, data, max_width=3)
    assert first.next_replay == shared
    data[shared] = FAIL
    result = assess_repair_frontier(NAMES, GOALS, data, max_width=3)
    assert set(result.verified_minimal) == set(triples)
    assert result.next_replay == key("b")


def test_attempted_unknown_blocks_proof_priority_and_is_never_retried():
    data = {EMPTY: FAIL, key("d", "e"): PASS, key("d"): (True, None)}
    result = assess_repair_frontier(NAMES, GOALS, data)
    assert result.next_replay == key("a")
    assert not result.verified_minimal
    assert key("d", "e") in result.possible_minimal
    assert result.next_replay not in data
