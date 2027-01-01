"""Offline checks of the aggregate receipt chain. No access to raw drive data."""

import hashlib
import json
from datetime import datetime
from pathlib import Path

from scripts.genesis18_backblaze_prospective import DOC


def original_hash(path, crlf=False):
    data = path.read_bytes().replace(b"\r\n", b"\n")
    if crlf:
        data = data.replace(b"\n", b"\r\n")
    return hashlib.sha256(data).hexdigest()


def test_forecast_receipts_precede_final_slice_and_bind_code():
    model, cal, final = [
        DOC / f"backblaze_{key}.json" for key in ("models", "thresholds", "final")
    ]
    fit, policy, evaluation = [
        json.loads(p.read_text(encoding="utf-8")) for p in (model, cal, final)
    ]
    assert (
        original_hash(model, True)
        == policy["model_receipt_sha256"]
        == evaluation["model_receipt_sha256"]
    )
    assert original_hash(cal) == evaluation["threshold_receipt_sha256"]
    assert fit["selected_candidate"] == evaluation["selected_candidate"]
    assert (
        datetime.fromisoformat(fit["frozen_utc"])
        < datetime.fromisoformat(policy["frozen_utc"])
        < datetime.fromisoformat(evaluation["opened_utc"])
    )
    for name, digest in (fit["model_code"] | policy["evaluation_code"]).items():
        source = Path("scripts") / name
        if name == "genesis18_backblaze_fit.py":
            # Commit f53a33d hardened extended calendar keys after this trial.
            # Check both the live implementation and the exact 089b70b source.
            assert original_hash(source) == (
                "f3201f67c1beb8840a4de34a77e073e39448335368a7cc475ac3813cc9647fa4"
            )
            source = DOC / "archive" / (name + ".txt")
        assert original_hash(source) == digest
    periods = [
        fit["sources"]["train"],
        fit["sources"]["dev"],
        policy["source"],
        evaluation["source"],
    ]
    for prev, current in zip(periods, periods[1:], strict=False):
        assert max(prev["days"]) < min(current["days"])
    assert not evaluation["promotion_eligible"]


def test_episode_and_alert_denominators_reconcile_for_all_policies():
    d = json.loads((DOC / "backblaze_final.json").read_text(encoding="utf8"))
    assert set(d["horizons"]) == {"1", "3", "7"}
    for panel in d["horizons"].values():
        for group in ("all", "device_disjoint", "model_disjoint"):
            reports = panel[group]["methods"]
            assert (
                len(
                    {
                        (
                            m["all_events"],
                            m["origins"],
                            m["verified_negatives"],
                            m["positive_rows"],
                            m["censored"],
                        )
                        for m in reports.values()
                    }
                )
                == 1
            )
            for m in reports.values():
                if group == "all":
                    assert m["all_events"] == panel["first_failures"]
                assert (
                    m["origins"]
                    == m["positive_rows"] + m["verified_negatives"] + m["censored"]
                )
                assert (
                    m["all_events"] == m["evaluable_events"] + m["no_forecast_origin"]
                )
                for budget, b in m["budgets"].items():
                    assert b["episode_hits"] + b["missed"] == m["all_events"]
                    assert (
                        b["episode_hits"]
                        <= b["row_event_hits"]
                        <= m["evaluable_events"]
                    )
                    assert (
                        b["episode_alerts"]
                        == b["episode_hits"]
                        + b["duplicate_positive_episodes"]
                        + b["known_false_episodes"]
                        + b["unresolved_episodes"]
                    )
                    if m["verified_negatives"]:
                        rate = 1000 * b["known_false_rows"] / m["verified_negatives"]
                        assert rate == b["false_rows_per_1k"]
                        assert b["budget_exceeded"] == (rate > float(budget))
                    else:
                        assert b["false_rows_per_1k"] is b["budget_exceeded"] is None
