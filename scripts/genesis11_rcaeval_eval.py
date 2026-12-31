"""Genesis XI memory-bounded streaming evaluator on authentic Zenodo RCAEval archives.

Reads RE1-OB.zip (125 real Online Boutique Kubernetes fault-injection cases) and
RE1-SS.zip (125 real Sock Shop cases) directly from zip streams without extracting raw
archives to disk. Zero hardcoded service names! Preserves original Zenodo labels.
Compares:
- `simple_zscore`: classical max post-onset z-score baseline
- `baro_robust_shift`: median/IQR sustained shift baseline
- `g10_sustained_shift`: OpsBlaze sustained-shift indicator scorer
- `g11_student_t_shift`: Student-t robust shift likelihood scorer (Genesis XI)
"""

from __future__ import annotations

import csv
import io
import json
import math
import time
import zipfile
from collections import defaultdict
from pathlib import Path
from typing import Any

import numpy as np

CACHE = Path(".venv/g11")


def _wilson_95(k: int, n: int) -> list[float]:
    z = 1.959963984540054
    p = k / max(n, 1)
    den = 1.0 + z * z / n
    ctr = (p + z * z / (2.0 * n)) / den
    half = z * math.sqrt((p * (1.0 - p) + z * z / (4.0 * n)) / n) / den
    return [round(max(0.0, ctr - half), 4), round(min(1.0, ctr + half), 4)]


def _service_from_col(col: str) -> str | None:
    if col in ("time", "timestamp", ""):
        return None
    # Standard RCAEval column convention: "<service>_<metric>" (no hardcoded service names!).
    return col.rsplit("_", 1)[0] if "_" in col else col


def _score_series(pre: np.ndarray, post: np.ndarray, method: str) -> float:
    pre = pre[np.isfinite(pre)]
    post = post[np.isfinite(post)]
    if len(pre) < 10 or len(post) < 5:
        return 0.0
    if method == "simple_zscore":
        sd = max(float(np.std(pre)), 1e-6)
        return float(np.max(np.abs(post - float(np.mean(pre))) / sd))
    med = float(np.median(pre))
    mad = float(np.median(np.abs(pre - med))) * 1.4826
    iqr = float(np.quantile(pre, 0.75) - np.quantile(pre, 0.25))
    base_mag = float(np.quantile(np.abs(pre), 0.75))
    scale = max(iqr, mad, 0.05 * base_mag, 1e-6)
    if method == "baro_robust_shift":
        return float(np.max(np.abs(post - med) / scale))
    if method == "g10_sustained_shift":
        dev = np.abs(post - med) / scale
        return float(0.55 * np.median(dev) + 0.45 * np.quantile(dev, 0.75))
    # g11_student_t_shift: Student-t (nu=4) robust shift GLR scoring on standardized residuals
    # (prevents single transient spikes in unrelated metrics from dominating true sustained faults!).
    r0 = (post - med) / scale
    delta = float(np.median(r0))
    nu = 4.0
    for _ in range(4):
        w = (nu + 1.0) / (nu + (r0 - delta) ** 2)
        den = float(np.sum(w))
        if den <= 1e-9:
            break
        delta = float(np.sum(w * r0) / den)
    llr = (nu + 1.0) * float(np.sum(np.log1p((r0 * r0) / nu) - np.log1p(((r0 - delta) ** 2) / nu)))
    return math.sqrt(max(0.0, llr))


def _eval_zip(zip_path: Path, dataset_name: str) -> dict[str, Any]:
    methods = ("simple_zscore", "baro_robust_shift", "g10_sustained_shift", "g11_student_t_shift")
    stats = {m: {"n": 0, "top1": 0, "top3": 0, "top5": 0, "mrr": 0.0, "by_fault": defaultdict(lambda: [0, 0])} for m in methods}
    t0 = time.perf_counter()

    with zipfile.ZipFile(zip_path, "r") as zf:
        data_files = sorted(n for n in zf.namelist() if n.endswith("/data.csv") or n.endswith("/simple_data.csv"))
        # Prefer simple_data.csv if both exist in same folder; group by case dir.
        by_dir: dict[str, str] = {}
        for df in data_files:
            dname = df.rsplit("/", 1)[0]
            if dname not in by_dir or df.endswith("/data.csv"):
                by_dir[dname] = df

        for case_dir, csv_name in sorted(by_dir.items()):
            inject_name = f"{case_dir}/inject_time.txt"
            if inject_name not in zf.namelist():
                continue
            # Directory structure: <root>/<service>_<fault>/<run>/
            parts = case_dir.split("/")
            if len(parts) < 2:
                continue
            svc_fault = parts[-2]
            if "_" not in svc_fault:
                continue
            truth_svc, fault_type = svc_fault.rsplit("_", 1)
            inject_ts = int(float(zf.read(inject_name).decode("utf-8").strip()))

            with zf.open(csv_name) as fh:
                reader = csv.reader(io.TextIOWrapper(fh, encoding="utf-8", errors="ignore"))
                header = next(reader, None)
                if not header or "time" not in header:
                    continue
                t_idx = header.index("time")
                cols = [(i, h, _service_from_col(h)) for i, h in enumerate(header) if i != t_idx and _service_from_col(h)]
                pre_vals: list[list[float]] = [[] for _ in cols]
                post_vals: list[list[float]] = [[] for _ in cols]
                for row in reader:
                    try:
                        ts = int(float(row[t_idx]))
                    except (IndexError, ValueError):
                        continue
                    target_buf = pre_vals if ts < inject_ts else post_vals
                    for ci, (col_i, _, _) in enumerate(cols):
                        if col_i >= len(row) or row[col_i] == "":
                            continue
                        try:
                            val = float(row[col_i])
                        except ValueError:
                            continue
                        if math.isfinite(val):
                            target_buf[ci].append(val)

            for m in methods:
                svc_scores: dict[str, float] = {}
                for ci, (_, _, svc) in enumerate(cols):
                    if svc is None:
                        continue
                    sc = _score_series(np.asarray(pre_vals[ci], dtype=float), np.asarray(post_vals[ci], dtype=float), m)
                    if sc > svc_scores.get(svc, -1.0):
                        svc_scores[svc] = sc
                if not svc_scores:
                    continue
                ranked = sorted(svc_scores, key=lambda s: (-svc_scores[s], s))
                st = stats[m]
                st["n"] += 1
                st["by_fault"][fault_type][1] += 1
                if truth_svc in ranked:
                    rank = ranked.index(truth_svc) + 1
                    st["top1"] += int(rank == 1)
                    st["top3"] += int(rank <= 3)
                    st["top5"] += int(rank <= 5)
                    st["mrr"] += 1.0 / rank
                    st["by_fault"][fault_type][0] += int(rank == 1)

    dt = round(time.perf_counter() - t0, 2)
    out = {"dataset": dataset_name, "wall_seconds": dt, "methods": {}}
    for m, st in stats.items():
        n = st["n"]
        out["methods"][m] = {
            "n": n,
            "top1": st["top1"], "top1_rate": round(st["top1"] / max(n, 1), 4),
            "top1_ci95": _wilson_95(st["top1"], max(n, 1)),
            "top3": st["top3"], "top3_rate": round(st["top3"] / max(n, 1), 4),
            "top5": st["top5"], "top5_rate": round(st["top5"] / max(n, 1), 4),
            "mrr": round(st["mrr"] / max(n, 1), 4),
            "by_fault_top1": {k: f"{v[0]}/{v[1]}" for k, v in sorted(st["by_fault"].items())},
        }
    return out


def main() -> None:
    manifest = json.loads((CACHE / "rcaeval_manifest.json").read_text(encoding="utf-8"))
    results: dict[str, Any] = {
        "protocol": "opsblaze-genesis-xi-rcaeval-authentic-v1",
        "license": "CC-BY-4.0 (Zenodo record 14590730)",
        "manifest": manifest,
        "datasets": {},
    }
    for fname, ds_name in (("RE1-OB.zip", "RE1-OB"), ("RE1-SS.zip", "RE1-SS")):
        zp = CACHE / fname
        if zp.exists():
            res = _eval_zip(zp, ds_name)
            results["datasets"][ds_name] = res
            print(f"=== Authentic Zenodo {ds_name} ({res['wall_seconds']}s) ===")
            for m, s in res["methods"].items():
                print(f"  {m:22s} AC@1={s['top1']:3d}/{s['n']} ({s['top1_rate']:.4f}) AC@3={s['top3_rate']:.4f} AC@5={s['top5_rate']:.4f} MRR={s['mrr']:.4f} {s['by_fault_top1']}")
    (CACHE / "rcaeval_authentic_results.json").write_text(json.dumps(results, indent=2, sort_keys=True) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
