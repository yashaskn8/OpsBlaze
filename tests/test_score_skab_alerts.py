from datetime import datetime, timedelta

import pytest

from scripts.score_skab_alerts import combine, run, segment_stats


def test_carried_page_is_not_a_new_start_and_reopening_can_count_both():
    base = datetime(2026, 1, 1)
    r = combine(
        [
            segment_stats(
                [
                    (base + timedelta(seconds=i), t, p)
                    for i, (t, p) in enumerate(
                        [(0, 1), (1, 1), (1, 0), (1, 1), (0, 0), (1, 0)]
                    )
                ]
            )
        ]
    )
    assert (r["tp"], r["fp"], r["tn"], r["fn"]) == (2, 1, 1, 2)
    assert (
        r["events"],
        r["overlap_events"],
        r["new_start_events"],
        r["carried_in"],
        r["false_starts"],
    ) == (2, 1, 1, 1, 1)
    assert r["median_seconds_to_overlap"] == 0


def test_gap_resets_truth_and_page_but_duplicate_time_rows_remain_separate(tmp_path):
    truth, pred = tmp_path / "t.csv", tmp_path / "p.csv"
    dates = ["2020-01-01T00:00:00", "2020-01-01T00:00:00", "2020-01-01T00:01:00"]
    truth.write_text(
        "datetime;anomaly\n"
        + "".join(f"{d};{v}\n" for d, v in zip(dates, [0, 1, 1], strict=True))
    )
    pred.write_text(
        "datetime,incumbent,candidate\n" + "".join(f"{d},1,0\n" for d in dates)
    )
    r = run(truth, pred)
    assert (
        r["incumbent"]["events"],
        r["incumbent"]["carried_in"],
        r["incumbent"]["new_start_events"],
    ) == (2, 1, 1)
    assert r["candidate"]["median_seconds_to_overlap"] is None
    pred.write_text(pred.read_text().splitlines()[0] + "\n")
    with pytest.raises(ValueError, match="alignment mismatch"):
        run(truth, pred)
