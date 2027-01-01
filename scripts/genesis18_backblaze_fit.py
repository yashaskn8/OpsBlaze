"""Read verified daily slices and compute calendar-aligned Backblaze hazards."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from time import perf_counter

import numpy as np
import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq
from sklearn.ensemble import HistGradientBoostingClassifier
from sklearn.linear_model import LogisticRegression

from scripts.genesis17_backblaze_eval import ERR_IDX, SMART_COLS
from scripts.genesis17_backblaze_ingest import TEST_DAYS, TRAIN_DAYS, URL
from scripts.genesis18_backblaze_ingest_q2_q3 import SLICES

CACHE = Path(os.environ.get("LOCALAPPDATA", ".venv/cache")) / "OpsBlazeCache/backblaze"
SPLITS = {
    "train": ("q1_2025", URL, TRAIN_DAYS),
    "dev": ("q1_2025", URL, TEST_DAYS),
    "cal": SLICES[0],
    "final": SLICES[1],
}


def sha(path: Path) -> str:
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def load(split: str) -> dict:
    pa.set_cpu_count(1)
    pa.set_io_thread_count(1)
    tag, url, dates = SPLITS[split]
    path = CACHE / f"{tag}_smart.parquet"
    manifest = CACHE / ("manifest.json" if tag == "q1_2025" else f"{tag}_manifest.json")
    source = json.loads(manifest.read_text(encoding="utf-8"))
    if source["source_url"] != url or sha(path) != source["parquet_sha256"]:
        raise ValueError("Backblaze source fingerprint mismatch")
    tbl = pq.read_table(path, filters=[("date", "in", dates)], use_threads=False)
    if any(c.null_count for c in tbl.columns):
        raise ValueError("null field in daily cache")
    sn, model, date = [
        pc.dictionary_encode(tbl[c]).combine_chunks()
        for c in ("serial_number", "model", "date")
    ]
    lut = date.dictionary.to_pylist()
    if set(lut) != set(dates):
        raise ValueError("missing calendar day")
    day = np.array([dates.index(d) for d in lut], dtype=np.int16)[
        date.indices.to_numpy()
    ]
    serial = sn.indices.to_numpy()
    order = np.lexsort((day, serial))
    raw = np.empty((len(day), 11), dtype=np.float32)
    for j, c in enumerate(SMART_COLS):
        raw[:, j] = tbl[c].to_numpy()[order]
    failure = tbl["failure"].to_numpy()[order]
    members = [
        row
        for row in source.get("members", source["days"])
        if Path(row["member"]).stem in dates
    ]
    if (
        len(members) != len(dates)
        or sum(row["rows"] for row in members) != len(day)
        or sum(row["failures"] for row in members) != int(failure.sum())
    ):
        raise ValueError("manifest counts mismatch")
    block = {
        "sn": serial[order],
        "day": day[order],
        "model": model.indices.to_numpy()[order],
        "failure": failure,
        "raw": raw,
        "cap": tbl["capacity_gb"].to_numpy()[order],
        "serials": sn.dictionary.to_pylist(),
        "models": model.dictionary.to_pylist(),
        "days": len(dates),
    }
    block["receipt"] = {
        "url": url,
        "days": dates,
        "rows": len(day),
        "devices": len(sn.dictionary),
        "models": len(model.dictionary),
        "failures": int(failure.sum()),
        "parquet_sha256": source["parquet_sha256"],
        "manifest_sha256": sha(manifest),
        "members": members,
        "missing_fraction": dict(
            zip(SMART_COLS, (raw < 0).mean(axis=0).tolist(), strict=True)
        ),
    }
    return block


def _calendar_keys(ids: np.ndarray, day: np.ndarray) -> np.ndarray:
    """Order-preserving epoch/day lookup for short and extended histories.

    Keep existing 32-day, int32 keys when representable, but choose a stride
    wider than the largest calendar day. Promote before multiplication if
    the result could overflow int32. Adjacent epochs can then never alias.
    """
    ids, day = np.asarray(ids), np.asarray(day)
    if (ids.ndim != 1 or day.ndim != 1 or ids.shape != day.shape
            or ids.dtype.kind not in "iu" or day.dtype.kind not in "iu"):
        raise ValueError("invalid epoch/day keys")
    if not ids.size:
        return np.empty(0, dtype=np.int32)
    if int(ids.min()) < 0 or int(day.min()) < 0:
        raise ValueError("negative epoch/day key")
    stride = max(32, int(day.max()) + 1)
    max_key = int(ids.max()) * stride + int(day.max())
    if max(stride, max_key) > np.iinfo(np.int64).max:
        raise ValueError("epoch/day key exceeds int64")
    dtype = np.int32 if max(stride, max_key) <= np.iinfo(np.int32).max else np.int64
    return ids.astype(dtype, copy=False) * stride + day.astype(dtype, copy=False)


def _index(d: dict) -> tuple:
    if "index" not in d:
        sn, day, model = d["sn"], d["day"], d["model"]
        if np.any((sn[1:] == sn[:-1]) & (day[1:] <= day[:-1])):
            raise ValueError("ambiguous duplicate device-day")
        changed = (sn[1:] != sn[:-1]) | (model[1:] != model[:-1])
        ids = np.cumsum(np.r_[True, changed], dtype=np.int32) - 1
        first = np.flatnonzero(np.r_[True, changed]).astype(np.int32)
        d["index"] = ids, first, _calendar_keys(ids, day)
    return d["index"]


def cohort(d: dict, h: int) -> dict:
    """-1 means incomplete follow-up, 0 needs H consecutive days, 1 needs a dated failure."""
    ids, first, _ = _index(d)
    day = d["day"]
    failed = np.flatnonzero(d["failure"] == 1)
    when = np.full(len(first), 32767, dtype=np.int16)
    np.minimum.at(when, ids[failed], day[failed])
    at_risk = day < when[ids]
    rows = np.flatnonzero(at_risk & (day < d["days"] - h)).astype(np.int32)
    end = np.minimum(rows + h, len(day) - 1)
    full = (ids[rows] == ids[end]) & (day[end] == day[rows] + h)
    delta = when[ids[rows]] - day[rows]
    target = np.where(delta <= h, 1, np.where(full, 0, -1)).astype(np.int8)
    return {
        "rows": rows,
        "target": target,
        "lead": np.where(target == 1, delta, 0),
        "events": failed[day[failed] == when[ids[failed]]],
        "right": int(at_risk.sum()) - len(rows),
    }


def features(d: dict, rows: np.ndarray) -> np.ndarray:
    """XVII's 51 covariates with exact day offsets and model-change resets."""
    ids, first, keys = _index(d)
    start = first[ids[rows]]
    raw = d["raw"][rows]
    x = np.zeros((len(rows), 51), dtype=np.float32)
    val = x[:, :11]
    np.log1p(np.maximum(raw, 0), out=val)
    x[:, 11:22] = raw < 0
    for lag, col in ((1, 22), (3, 33)):
        sought = keys[rows] - lag
        other = np.searchsorted(keys, sought)
        ok = (keys[other] == sought) & (other >= start)
        before = d["raw"][other]
        valid = ok[:, None] & (before >= 0) & (raw >= 0)
        x[:, col : col + 11] = np.where(valid, val - np.log1p(np.maximum(before, 0)), 0)
    err = val[:, ERR_IDX]
    x[:, 44] = (err > 0).any(axis=1)
    x[:, 45] = err.sum(axis=1)
    for i, col in enumerate((22, 33)):
        x[:, 46 + i] = np.maximum(x[:, col + ERR_IDX], 0).sum(axis=1)
    x[:, 48] = np.log1p(np.maximum(d["cap"][rows], 0))
    x[:, 49] = rows - start
    first_raw = d["raw"][start[:, None], ERR_IDX]
    growth = np.where(
        first_raw >= 0, np.maximum(err - np.log1p(np.maximum(first_raw, 0)), 0), 0
    )
    x[:, 50] = growth.sum(axis=1) / np.maximum(1, d["day"][rows] - d["day"][start])
    return x


def train() -> dict:
    """XVII estimators on the same 20% device draw after common date and censor fixes."""
    start = perf_counter()
    d = load("train")
    fitted = {}
    for h in (3, 1, 7):
        pop = cohort(d, h)
        target = pop["target"]
        mask = np.random.default_rng(17 + h).random(len(d["serials"])) < 0.2
        mask[d["sn"][pop["events"]]] = True
        selected = (target >= 0) & mask[d["sn"][pop["rows"]]]
        rows = pop["rows"][selected]
        y = target[selected]
        x = features(d, rows)
        print(
            f"Q1 {h}d train {len(x)} positives={y.sum()} t={perf_counter() - start:.1f}",
            flush=True,
        )
        mu, sd = x.mean(0), np.maximum(x.std(0), 1e-6)
        lr = LogisticRegression(C=0.2, max_iter=300).fit((x - mu) / sd, y)
        print(f"Q1 {h}d LR complete t={perf_counter() - start:.1f}", flush=True)
        gb = HistGradientBoostingClassifier(
            max_depth=5,
            max_iter=180,
            learning_rate=0.06,
            l2_regularization=5,
            random_state=17,
        ).fit(x, y)
        fitted[h] = {
            "lr": lr,
            "gb": gb,
            "mu": mu,
            "sd": sd,
            "prevalence": float(target[target >= 0].mean()),
            "sampled_rows": len(y),
            "positives": int(y.sum()),
        }
        print(f"Q1 {h}d HGB complete t={perf_counter() - start:.1f}", flush=True)
        del x, rows, pop, target
    return {"models": fitted, "data": d, "elapsed": perf_counter() - start}
