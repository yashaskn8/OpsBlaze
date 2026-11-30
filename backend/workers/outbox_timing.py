"""Shared timing contract for sequential Temporal outbox dispatch."""

TEMPORAL_ITEM_TIMEOUT_SECONDS = 10
TEMPORAL_LEASE_MARGIN_SECONDS = 30
MAX_BATCH_SIZE = 20


def temporal_claim_delay(attempt: int, batch_limit: int) -> int:
    """Keep every claimed item unavailable throughout its batch's work budget."""
    if type(attempt) is not int or attempt < 1:
        raise ValueError("invalid claim attempt")
    if type(batch_limit) is not int or not 1 <= batch_limit <= MAX_BATCH_SIZE:
        raise ValueError("invalid claim batch size")
    retry_delay = 2 ** min(attempt, 8)
    batch_budget = batch_limit * TEMPORAL_ITEM_TIMEOUT_SECONDS
    return max(retry_delay, batch_budget + TEMPORAL_LEASE_MARGIN_SECONDS)
