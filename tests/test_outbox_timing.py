import pytest

from backend.workers.outbox_timing import (
    MAX_BATCH_SIZE,
    TEMPORAL_ITEM_TIMEOUT_SECONDS,
    TEMPORAL_LEASE_MARGIN_SECONDS,
    temporal_claim_delay,
)


@pytest.mark.parametrize('size', [1, 2, 10, MAX_BATCH_SIZE])
@pytest.mark.parametrize('attempt', [1, 2, 8, 1000000])
def test_lease_covers_entire_sequential_batch(size, attempt):
    delay = temporal_claim_delay(attempt, size)
    assert delay >= size * TEMPORAL_ITEM_TIMEOUT_SECONDS + TEMPORAL_LEASE_MARGIN_SECONDS
    assert delay >= 2 ** min(attempt, 8)
    assert delay <= 256


@pytest.mark.parametrize('attempt,size', [(0, 1), (-1, 1), (True, 1), (1, 0), (1, 21), (1, True)])
def test_invalid_claim_inputs(attempt, size):
    with pytest.raises(ValueError):
        temporal_claim_delay(attempt, size)
