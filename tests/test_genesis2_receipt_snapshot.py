"""Fake-clock causal controls on research-only finalized receipt input."""
from collections import deque
import random

import pytest

from backend.evaluation.genesis2_delayed_feedback import DelayedOnlineRaw
from backend.evaluation.genesis_adaptive_forecast import HORIZONS, WINDOW


def snapshot(model):
    return (
        model.n, tuple(sorted(model.grid.items())), tuple(model.latest), frozenset(model.seen),
        tuple((h, tuple(state.online), tuple(state.residuals.chronological), tuple(state.residuals.ordered),
               tuple((target, tuple(experts), scale, point) for target, experts, scale, point in state.pending))
              for h, state in model.states.items()),
    )


def test_changing_receipt_cannot_bypass_validated_clock_or_be_reiterated():
    class ChangingReceipt(list):
        def __init__(self):
            super().__init__([0, 10.])
            self.reads = 0

        def __iter__(self):
            self.reads += 1
            return iter((0, 10.) if self.reads == 1 else (5, 999.))

    model = DelayedOnlineRaw()
    receipt = ChangingReceipt()
    before = snapshot(model)
    with pytest.raises(ValueError):
        model.step([receipt])
    assert receipt.reads == 0
    assert snapshot(model) == before
    # A legitimate observation at the original clock remains usable.
    output = model.step([(0, 10.)])
    assert model.grid == {0: 10.} and output[1]["online_raw"][0] == 10.


def test_mapping_receipt_and_iterable_are_not_event_value_pairs():
    model = DelayedOnlineRaw()
    model.step([(0, 10.)])
    before = snapshot(model)
    # A mapping with two numeric keys is not a receipt of those keys.
    with pytest.raises(ValueError):
        model.step([{1: 20., 30: 40.}])
    assert snapshot(model) == before

    def unexpected():
        raise AssertionError("nested arbitrary iterable must not be consumed")
        yield None

    with pytest.raises(ValueError):
        model.step([unexpected()])
    assert snapshot(model) == before


def test_valid_list_and_tuple_receipts_in_one_batch_have_canonical_order():
    left, right = DelayedOnlineRaw(), DelayedOnlineRaw()
    assert left.step([]) == right.step([])
    # Equivalent receipt encodings, shuffled and mixed, are valid. Processing
    # must order event slots, not compare unlike container types.
    assert left.step([[1, 20.], (0, 10.)]) == right.step([(0, 10.), (1, 20.)])
    assert snapshot(left) == snapshot(right)


def test_bad_later_receipt_leaves_previously_valid_earlier_receipt_unapplied():
    model = DelayedOnlineRaw(max_delay=3)
    model.step([(0, 10.)])
    model.step([])
    before = snapshot(model)
    for malformed in ([(1, 12.), (3, 20.)], [(1, 12.), [2]], [(1, 12.), [2, float("nan")]],
                      [(1, 12.), [1, 13.]], [(1, 12.), object()]):
        with pytest.raises(ValueError):
            model.step(malformed)
        assert snapshot(model) == before
    model.step([[(1), 12.], (2, 20.)])
    assert model.n == 3 and len(model.states[1].residuals.chronological) == 2


def test_mutating_valid_caller_list_after_return_cannot_change_issued_snapshot():
    model = DelayedOnlineRaw()
    row = [0, 10.]
    output = model.step([row])
    before = snapshot(model)
    row[:] = [5, 999.]
    assert snapshot(model) == before
    assert output[1]["online_raw"][0] == 10.


@pytest.mark.parametrize("learn_late", [False, True])
def test_randomized_receipt_clock_matures_only_previously_issued_targets(learn_late):
    """Independent replay of exact maturity arithmetic, never future features."""
    rng = random.Random(12113)
    delay = 6
    # Schedule finite observed values and true missing slots. The model receives
    # only each clock's receipts; this harness does not pass target labels early.
    batches = [[] for _ in range(220 + delay)]
    for event in range(220):
        if rng.random() < .24:
            continue
        arrival = event + rng.randrange(delay + 1)
        batches[arrival].append((event, float(rng.randrange(-100, 200))))
    model = DelayedOnlineRaw(max_delay=delay, learn_late=learn_late, lower=None)
    matured = {h: 0 for h in HORIZONS}
    for clock, received in enumerate(batches):
        assert model.n == clock
        previous = {}
        for h, state in model.states.items():
            weights = list(state.online)
            residuals = deque(state.residuals.chronological, maxlen=WINDOW)
            issued = {t: (tuple(e), scale, point) for t, e, scale, point in state.pending}
            for target, y in sorted(received):
                if target not in issued or not (learn_late or target == clock):
                    continue
                experts, scale, point = issued[target]
                for j, expert in enumerate(experts):
                    weights[j] = .97 * weights[j] + .03 * min(20., abs(y-expert)/scale)
                residuals.append(abs(y-point))
                matured[h] += 1
            previous[h] = (weights, tuple(residuals), issued)
        rng.shuffle(received)
        model.step(received)
        assert all(t <= clock for t in model.grid)
        for h, state in model.states.items():
            weights, residuals, issued = previous[h]
            assert state.online == weights
            assert tuple(state.residuals.chronological) == residuals
            assert state.residuals.ordered == sorted(residuals)
            pending = {t: (tuple(e), scale, point) for t, e, scale, point in state.pending}
            assert not (set(pending) & {t for t, _ in received})
            assert all(t >= clock-delay for t in pending)
            for t, issuance in issued.items():
                if t in pending:
                    assert pending[t] == issuance
    assert all(count > 10 for count in matured.values())
