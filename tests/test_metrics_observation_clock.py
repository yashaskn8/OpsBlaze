"""A source timestamp must not acquire a timezone from the collector host."""

from datetime import UTC, datetime, timedelta, timezone, tzinfo

import pytest

from backend.probes.read_only_collectors import collect_metrics_evidence


class _NoOffset(tzinfo):
    def utcoffset(self, dt):
        return None


@pytest.mark.parametrize("timestamp", [
    datetime(2027, 1, 2, 12),
    datetime(2027, 1, 2, 12, tzinfo=_NoOffset()),
    "",
    False,
])
def test_explicit_observation_time_never_inherits_host_zone(timestamp):
    with pytest.raises(ValueError, match="timezone-aware"):
        collect_metrics_evidence("local", {"latency": ([1.0] * 3, [1.0])}, observed_at=timestamp)


def test_equivalent_source_offsets_preserve_freshness_and_metric_payload():
    utc = datetime(2027, 1, 2, 12, tzinfo=UTC)
    data = {"latency": ([1.0] * 3, [1.0])}
    shifted = utc.astimezone(timezone(timedelta(hours=5, minutes=30)))
    native, other = (collect_metrics_evidence("local", data, observed_at=t) for t in (utc, shifted))
    assert native.observed_at == other.observed_at == utc
    assert native.payload == other.payload
    for record in (native, other):
        assert record.freshness(utc + timedelta(seconds=300)) == "FRESH"
        assert record.freshness(utc + timedelta(seconds=300, microseconds=1)) == "STALE"


def test_omitted_time_still_uses_current_aware_utc():
    before = datetime.now(UTC)
    record = collect_metrics_evidence("local", {"latency": ([1.0] * 3, [1.0])})
    assert before <= record.observed_at <= datetime.now(UTC)
    assert record.observed_at.tzinfo == UTC
    assert record.freshness() == "FRESH"
