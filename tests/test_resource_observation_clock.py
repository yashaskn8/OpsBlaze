"""Exact UTC five-minute evidence windows (benign local data only)."""

from datetime import UTC, datetime, timedelta, timezone, tzinfo
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import pytest

from backend.resource_observation_diagnostic import resource_observation_diagnostic
from backend.security_ingest import SecurityEventV2

MEANING = {"cpu_ratio": "processor_utilization_fraction"}


class OffsetChangesBeforeEnd(tzinfo):
    """Deterministic fallback: previous local history +1h, current UTC offset."""

    def utcoffset(self, dt):
        return (
            timedelta(hours=1)
            if dt and dt.replace(tzinfo=None) < datetime(2026, 10, 25, 2)
            else timedelta(0)
        )

    def dst(self, dt):
        return timedelta(0)

    def tzname(self, dt):
        return "variable-zero-offset-at-end"


def rows(end):
    start = end.astimezone(UTC) - timedelta(hours=4)
    return [
        SecurityEventV2(
            version=2,
            tenant="tenant",
            source="source",
            asset="asset",
            event_id=f"clock-{i}",
            kind="metric",
            observed=start + timedelta(minutes=5 * i),
            action="recovery",
            outcome="success",
            cpu_ratio=0.8 if i == 47 else 0.2,
        )
        for i in range(48)
    ]


def diagnostic(end, events=(), receipts=None):
    return resource_observation_diagnostic(
        events,
        tenant="tenant",
        source="source",
        asset="asset",
        until=end,
        measurement_semantics=MEANING,
        receipt_times=receipts,
    )


def test_zero_offset_variable_timezone_and_ordinary_utc_are_identical():
    end = datetime(2026, 10, 25, 2, tzinfo=OffsetChangesBeforeEnd())
    events = rows(end)
    assert diagnostic(end, events) == diagnostic(end.astimezone(UTC), events)
    assert diagnostic(end, events)["fields"]["cpu_ratio"]["known_windows"] == 48


def test_real_iana_autumn_dst_fold_preserves_48_windows():
    try:
        zone = ZoneInfo("Europe/London")
    except ZoneInfoNotFoundError:
        pytest.skip("IANA timezone database not available")
    # The second occurrence of 01:30 is UTC, yet the preceding four local
    # hours traverse the BST +1h transition (different instant arithmetic).
    end = datetime(2026, 10, 25, 1, 30, tzinfo=zone, fold=1)
    assert end.utcoffset() == timedelta(0)
    events = rows(end)
    fixed = end.astimezone(UTC)
    assert diagnostic(end, events) == diagnostic(fixed, events)


def test_exact_calendar_alignment_no_float_rounding_or_underflow():
    aligned = datetime(9999, 12, 31, 23, 55, tzinfo=UTC)
    assert diagnostic(aligned)["until"] == aligned.isoformat()
    for altered in (
        aligned.replace(microsecond=1),
        aligned.replace(second=1),
        aligned.replace(minute=56),
        datetime(1, 1, 1, 1, tzinfo=UTC),
    ):
        with pytest.raises(ValueError):
            diagnostic(altered)
    assert (
        diagnostic(datetime(1, 1, 1, 4, tzinfo=UTC))["fields"]["cpu_ratio"][
            "known_windows"
        ]
        == 0
    )


def test_nonzero_and_naive_offsets_remain_inadmissible():
    for t in (
        datetime(2026, 1, 1, 12),
        datetime(2026, 1, 1, 12, tzinfo=timezone(timedelta(hours=1))),
    ):
        with pytest.raises(ValueError):
            diagnostic(t)


def test_zero_offset_event_and_receipt_normalized_same_instant():
    zone = OffsetChangesBeforeEnd()
    end = datetime(2026, 10, 25, 3, tzinfo=zone)
    events = rows(end)
    normal = end.astimezone(UTC)
    receipt = {e.event_id: e.observed for e in events}
    altered = list(events)
    # In the zone's zero-offset period replace unchecked aware representation;
    # its instant is unchanged. Existing identity & receipt checks still apply.
    altered[-1] = events[-1].model_copy(
        update={"observed": events[-1].observed.replace(tzinfo=zone)}
    )
    receipt[events[-1].event_id] = events[-1].observed.replace(tzinfo=zone)
    assert diagnostic(end, altered, receipt) == diagnostic(
        normal, events, {e.event_id: e.observed for e in events}
    )
    receipt[events[-1].event_id] = end
    out = diagnostic(end, altered, receipt)
    assert out["windows_with_missing_or_invalid_receipt"] == 1
    assert out["fields"]["cpu_ratio"]["known_windows"] == 47


def test_out_of_half_open_window_event_is_rejected():
    end = datetime(2026, 10, 25, 2, tzinfo=OffsetChangesBeforeEnd())
    events = rows(end)
    for bad in (end, end.astimezone(UTC) - timedelta(hours=4, microseconds=1)):
        with pytest.raises(ValueError):
            diagnostic(end, [events[0].model_copy(update={"observed": bad})])
