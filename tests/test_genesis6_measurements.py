"""A missing peer measurement must not erase an observed operational failure."""
from datetime import UTC, datetime, timedelta

import pytest

from backend.security_analytics import analyze, features
from backend.security_ingest import SecurityEventV2

END = datetime(2026, 5, 1, tzinfo=UTC)


def row(i, kind="network", **values):
    return SecurityEventV2(
        version=2, tenant="lab", source="src", asset="app", event_id=f"evt-{i}",
        kind=kind, action="flow" if kind == "network" else "query",
        peer="peer", outcome="success", observed=END - timedelta(seconds=i+1), **values,
    )


def test_loss_and_latency_survive_a_partial_poll_without_becoming_exact_features():
    measured = row(0, latency_ms=1000., loss_ratio=.1)
    partial = row(1, bytes_sent=32768)
    for rows in ([measured, partial], [partial, measured]):
        report, = analyze(rows, "lab", END)["reports"]
        assert set(report["signals"]) == {"packet_loss", "network_degradation"}
        assert report["category"] == "operational_failure"
        assert report["current"] == features(rows)
        assert not {"loss_ratio", "latency_ms", "bytes_sent"} & report["current"].keys()
        assert report["measurement_lower_bounds"] == {"loss_ratio": .1, "latency_ms": 1000., "bytes_sent": 32768}
        assert "deviation" not in report and "forecast" not in report


@pytest.mark.parametrize("field,limit", [("connections", 5000), ("bytes_sent", 10_000_000)])
def test_only_proven_nonnegative_sums_count(field, limit):
    for offset in (-1, 0, 1):
        events = [row(0, "dns", **{field: limit//2}), row(1, "dns"),
                  row(2, "dns", **{field: limit//2 + offset})]
        result, = analyze(events, "lab", END)["reports"]
        assert ("dns_amplification_signal" in result["signals"]) == (offset >= 0)
        assert field not in result["current"]
        assert result["measurement_lower_bounds"] == {field: limit + offset}


def test_partial_coverage_never_repairs_the_forecast_or_mixes_buckets():
    events = [row(0, loss_ratio=.2), row(1, connections=0)]
    events.extend(row(i+1, loss_ratio=.01).model_copy(update={
        "observed": END - timedelta(minutes=5*i, seconds=2)
    }) for i in range(1, 48))
    result, = analyze(events, "lab", END)["reports"]
    assert "packet_loss" in result["signals"]
    for name in ("deviation", "forecast", "validated_forecast"):
        assert "loss_ratio" not in result[name]
    assert result["measurement_lower_bounds"]["connections"] == 0
    for field, value in (("asset", "other"), ("source", "other"), ("observed", END-timedelta(minutes=6))):
        rows = [events[0].model_copy(update={field: value}), events[1]]
        result = analyze(rows, "lab", END)
        report = next(x for x in result["reports"] if (x["asset"], x["source"]) == ("app", "src"))
        assert not report["signals"] and "measurement_lower_bounds" not in report
