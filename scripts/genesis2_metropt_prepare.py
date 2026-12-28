"""Chronological MetroPT3 feature-only binning, no failure report access."""

import argparse
import hashlib
import json
import zipfile
from collections import Counter
from pathlib import Path

import numpy as np
import pandas as pd


def file_sha(path):
    h = hashlib.sha256()
    with path.open("rb") as f:
        while b := f.read(1024 * 1024):
            h.update(b)
    return h.hexdigest()


def prepare(archive, output):
    # Time-based budget frozen before data inspection, never choose a bin on failure labels.
    source_names = (
        "TP2",
        "TP3",
        "H1",
        "DV_pressure",
        "Reservoirs",
        "Oil_temperature",
        "Motor_current",
        "COMP",
        "DV_eletric",
        "Towers",
        "MPG",
        "LPS",
        "Pressure_switch",
        "Oil_level",
        "Caudal_impulses",
    )
    first = last = previous_id = None
    source_id_steps = Counter()
    cadence = Counter()
    rows = 0
    duplicates = 0
    # Fixed epoch for nominal local wall-clock strings only. No timezone assigned.
    step0 = 300_000_000_000
    sums = {}
    counts = {}
    row_counts = {}
    with zipfile.ZipFile(archive) as z:
        members = [
            i for i in z.infolist() if i.filename == "MetroPT3(AirCompressor).csv"
        ]
        if len(members) != 1 or members[0].file_size > 230 * 1024**2:
            raise ValueError("unexpected source member")
        with z.open(members[0]) as csv:
            for frame in pd.read_csv(csv, chunksize=70_000):
                if list(frame.columns) != ["Unnamed: 0", "timestamp", *source_names]:
                    raise ValueError("unexpected publisher schema")
                ids = frame.iloc[:, 0].to_numpy(dtype=np.int64)
                id_delta = np.diff(
                    ids, prepend=previous_id if previous_id is not None else ids[0] - 10
                )
                if (id_delta <= 0).any():
                    raise ValueError("duplicate or backwards source row IDs")
                for val, num in zip(
                    *np.unique(id_delta, return_counts=True), strict=True
                ):
                    source_id_steps[int(val)] += int(num)
                previous_id = int(ids[-1])
                dt = pd.to_datetime(
                    frame["timestamp"], format="%Y-%m-%d %H:%M:%S", errors="raise"
                )
                t = dt.to_numpy(dtype="datetime64[ns]").astype(np.int64)
                if first is None:
                    first = int(t[0])
                delta = np.diff(t, prepend=last if last is not None else t[0])
                if (delta < 0).any():
                    raise ValueError("backwards source time")
                duplicates += int((delta == 0).sum()) - int(rows == 0)
                u, c = np.unique(delta // 1_000_000_000, return_counts=True)
                for a, b in zip(u, c, strict=True):
                    cadence[int(a)] += int(b)
                last = int(t[-1])
                rows += len(t)
                features = frame[list(source_names)].to_numpy(dtype=float)
                if np.isinf(features).any():
                    raise ValueError("infinite source value")
                bins = t // step0
                unique, group = np.unique(bins, return_inverse=True)
                finite = np.isfinite(features)
                cnt = np.zeros((len(unique), len(source_names)), np.int64)
                sm = np.zeros((len(unique), len(source_names)), float)
                np.add.at(cnt, group, finite.astype(np.int64))
                np.add.at(sm, group, np.where(finite, features, 0.0))
                rct = np.bincount(group, minlength=len(unique))
                for k, v, n, r in zip(unique, sm, cnt, rct, strict=True):
                    if k not in sums:
                        sums[k] = np.zeros(len(source_names), float)
                        counts[k] = np.zeros(len(source_names), np.int64)
                        row_counts[k] = 0
                    sums[k] += v
                    counts[k] += n
                    row_counts[k] += int(r)
    if rows != 1516948:
        raise ValueError("publisher row denominator mismatch")
    dev_end = int(
        (
            pd.Timestamp(first).normalize().replace(day=1) + pd.offsets.MonthBegin(1)
        ).value
    )
    if dev_end <= first or dev_end >= last:
        raise ValueError("no chronological training/test split")
    # 5-min grid if all post-first-month bins fit, otherwise fixed 10-min. No labels or measured anomaly scores used.
    step = step0 if (last // step0 - dev_end // step0 + 1) <= 50_000 else 2 * step0
    lo = first // step
    hi = last // step
    boundary = dev_end // step - lo
    if hi - lo - boundary + 1 > 50_000:
        raise ValueError("predeclared time budget exceeded")
    x = np.zeros((hi - lo + 1, len(source_names)), float)
    cnt = np.zeros_like(x, dtype=np.int64)
    raw = np.zeros(len(x), dtype=np.int64)
    for k, v in sums.items():
        i = (k * step0) // step - lo
        x[i] += v
        cnt[i] += counts[k]
        raw[i] += row_counts[k]
    observed = cnt > 0
    x = np.divide(x, cnt, out=np.full_like(x, np.nan), where=observed)
    assert int(raw.sum()) == rows
    output.mkdir(parents=True, exist_ok=True)
    train, test = x[:boundary], x[boundary:]
    fit = (2 * len(train)) // 3

    def save(path, a, b, am, bm, ar, br):
        np.savez_compressed(
            path,
            train=a,
            test=b,
            train_mask=am,
            test_mask=bm,
            train_row_count=ar,
            test_row_count=br,
            step_seconds=np.array(step // 1_000_000_000),
        )

    save(
        output / "metropt-dev.npz",
        train[:fit],
        train[fit:],
        observed[:fit],
        observed[fit:boundary],
        raw[:fit],
        raw[fit:boundary],
    )
    save(
        output / "metropt-held.npz",
        train,
        test,
        observed[:boundary],
        observed[boundary:],
        raw[:boundary],
        raw[boundary:],
    )
    # Custody-only timestamp mapping enables report-window grading after full prediction lock.
    grid = {
        "grid_start_source_local": str(pd.Timestamp(lo * step)),
        "training_boundary_source_local": str(pd.Timestamp(dev_end)),
        "grid_last_bin_end_source_local": str(pd.Timestamp((hi + 1) * step)),
        "source_first": str(pd.Timestamp(first)),
        "source_last": str(pd.Timestamp(last)),
        "step_seconds": step // 1_000_000_000,
        "training_bins": len(train),
        "held_bins": len(test),
        "timestamp_timezone": "Publisher naive local wall-clock, no conversion inferred",
    }
    summary = {
        "source": "https://archive.ics.uci.edu/dataset/791/metropt%2B3%2Bdataset",
        "license": "CC BY 4.0",
        "doi": "10.24432/C5VW3R",
        "source_archive_sha256": file_sha(archive),
        "source_archive_bytes": archive.stat().st_size,
        "source_rows": rows,
        "source_features": 15,
        "source_duplicates_timestamp_rows": duplicates,
        "source_row_id_steps": source_id_steps.most_common(10),
        "source_id_semantics": "Original published row ID advances by 10; retain every delivered row, do not infer ten missing observed samples. Checked unique strictly increasing IDs and timestamps.",
        "observed_delta_seconds_top10": cadence.most_common(10),
        "nominal_cadence_card_conflict": "Publisher card mentions both 1 Hz and 0.1 Hz; actual sampled deltas retained.",
        "grid": grid,
        "train_missing_bins": int((raw[:boundary] == 0).sum()),
        "held_missing_bins": int((raw[boundary:] == 0).sum()),
        "train_missing_cells": int((~observed[:boundary]).sum()),
        "held_missing_cells": int((~observed[boundary:]).sum()),
        "aggregation": "Mean of actually observed features per fixed bin assigned at right-edge completion. Digital channel mean is observed duty fraction, not a new instantaneous binary status. No future interpolation, no threshold based on labels. Actual row counts per bin, missing cells remain NaN.",
        "dev_sha256": file_sha(output / "metropt-dev.npz"),
        "held_sha256": file_sha(output / "metropt-held.npz"),
        "labels": "Company failure reports, not exhaustive point anomaly truth; no label metadata read by this parser. Operational report-window overlap, outside alerts may include unreported anomalies. Not confirmed external field qualification.",
    }
    (output / "metropt_admission.json").write_text(
        json.dumps(summary, indent=2, sort_keys=True) + "\n"
    )
    print(json.dumps({k: v for k, v in summary.items() if k != "grid"}), flush=True)
    print("grid", grid, flush=True)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("archive", type=Path)
    p.add_argument("out", type=Path)
    a = p.parse_args()
    prepare(a.archive, a.out)
