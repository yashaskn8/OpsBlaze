"""Aggregate older-panel measured precursor availability; no new fit."""

from pathlib import Path
import argparse
import gc
import json
import numpy as np
from scripts.genesis34_compact_panel import load
from scripts.genesis23_survival import periods
from scripts.genesis18_backblaze_fit import _index


def summarize(compact, work):
    stats = np.load(work / "stats.npy", mmap_mode="r")
    cues = np.load(work / "cues.npy", mmap_mode="r")
    prep = json.loads((work / "prep.json").read_text())["slices"]
    result = {}
    for i, name in enumerate(("january", "november", "december", "february")):
        d = load(compact / name)
        (rows, k, y), _ = periods(d, seed=2301 + i)
        lo, hi = prep[name]
        positive = np.flatnonzero(y == 1)
        if hi - lo != len(rows):
            raise ValueError("row census mismatch")
        ids = _index(d)[0][rows[positive]]
        ev, inv = np.unique(ids, return_inverse=True)
        v = stats[lo + positive]
        cov = cues[lo + positive]

        event_count = len(ev)

        def count(flag, inv=inv, n=event_count):
            return int(
                np.count_nonzero(
                    np.bincount(inv, weights=flag.astype(float), minlength=n)
                )
            )

        def nonzero(z):
            return (np.isfinite(z) & (z != 0)).any(1)

        result[name] = dict(
            positive_periods=len(positive),
            distinct_observed_failure_events=len(ev),
            events_with_direction_observed=count(np.isfinite(v[:, :8]).any(1)),
            events_with_nonzero_directional_run=count(nonzero(v[:, :8])),
            events_with_raw_run_nonzero=count(nonzero(v[:, :4])),
            events_with_normalized_run_nonzero=count(nonzero(v[:, 4:8])),
            events_with_contrast_observed=count(np.isfinite(v[:, 8:16]).any(1)),
            events_with_contrast_nonzero=count(nonzero(v[:, 8:16])),
            events_with_model_calibrated_cue=count(np.isfinite(cov).any(1)),
            events_with_positive_tail_novelty=count(
                (np.isfinite(cov) & (cov > 0)).any(1)
            ),
        )
        del d, rows, k, y, ids, ev, inv, v, cov
        gc.collect()
    return result


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("compact", type=Path)
    p.add_argument("work", type=Path)
    a = p.parse_args()
    print(json.dumps(summarize(a.compact, a.work), indent=2))
