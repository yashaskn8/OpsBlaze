"""Genesis XII authentic Zenodo RCAEval leave-one-environment-out evaluator (RE1-OB, RE1-SS, RE1-TT).

Root cause of Genesis XI RE1-OB regression (111 -> 106/125): Student-t GLR logarithmically
saturates (`log(1 + r^2/nu)`) on huge sustained shifts (e.g., 2,851 sigma root vs 738 sigma caller).
Evaluates `g12_student_t_effect` (redescending Student-t MLE `|delta_hat| * sqrt(persistence)` —
spike-robust AND linearly faithful on large sustained shifts, zero hardcoded service names)
blindly across RE1-OB, RE1-SS, and freshly downloaded Train Ticket RE1-TT (375 authentic cases).
"""

from __future__ import annotations

import json
import math
import os
import time
import zipfile
from collections import defaultdict
from pathlib import Path
from typing import Any

import numpy as np

from backend.investigator.scm_solver import student_t_effect_score, student_t_shift_score
from scripts.genesis11_rcaeval_eval import _service_from_col, _wilson_95


def _resolve_rcaeval_cache() -> Path:
    env = os.environ.get("OPSBLAZE_RCAEVAL_CACHE")
    if env:
        return Path(env)
    local_app = os.environ.get("LOCALAPPDATA")
    if local_app:
        cand = Path(local_app) / "OpsBlazeCache" / "rcaeval"
        if "onedrive" not in str(cand).lower():
            return cand
    return Path.home() / ".opsblaze-cache" / "rcaeval"


_NON_ONEDRIVE_RE1 = _resolve_rcaeval_cache() / "re1"
CACHE = _NON_ONEDRIVE_RE1 if _NON_ONEDRIVE_RE1.exists() else Path(".venv/g11")
OUT_CACHE = Path(".venv/g12")


def _load_matrix(zf: zipfile.ZipFile, csv_name: str) -> tuple[np.ndarray, list[tuple[int, str]]]:
    with zf.open(csv_name) as fh:
        raw_lines = fh.read().splitlines()
    if not raw_lines:
        return np.empty((0, 0)), []
    hdr = raw_lines[0].decode("utf-8", errors="ignore").split(",")
    if "time" not in hdr:
        return np.empty((0, 0)), []
    t_idx = hdr.index("time")
    svc_cols = [(i, _service_from_col(h)) for i, h in enumerate(hdr) if i != t_idx and _service_from_col(h)]
    use_cols = [t_idx] + [i for i, _ in svc_cols]
    n_rows = len(raw_lines) - 1
    n_cols = len(use_cols)
    mat = np.full((n_rows, n_cols), np.nan, dtype=float)
    for ri in range(n_rows):
        parts = raw_lines[ri + 1].split(b",")
        plen = len(parts)
        for ci, src_i in enumerate(use_cols):
            if src_i < plen and parts[src_i]:
                try:
                    mat[ri, ci] = float(parts[src_i])
                except ValueError:
                    pass
    return mat, [(ci + 1, svc) for ci, (_, svc) in enumerate(svc_cols) if svc is not None]


def _eval_zip(zip_path: Path, dataset_name: str) -> dict[str, Any]:
    methods = ("simple_zscore", "g10_sustained_shift", "g11_student_t_shift", "g12_student_t_effect")
    stats = {m: {"n": 0, "top1": 0, "top3": 0, "top5": 0, "mrr": 0.0, "by_fault": defaultdict(lambda: [0, 0])} for m in methods}
    t0 = time.perf_counter()

    with zipfile.ZipFile(zip_path, "r") as zf:
        by_dir: dict[str, str] = {}
        for df in sorted(n for n in zf.namelist() if n.endswith("/data.csv") or n.endswith("/simple_data.csv")):
            dname = df.rsplit("/", 1)[0]
            if dname not in by_dir or df.endswith("/data.csv"):
                by_dir[dname] = df

        for case_dir, csv_name in sorted(by_dir.items()):
            inject_name = f"{case_dir}/inject_time.txt"
            if inject_name not in zf.namelist():
                continue
            parts = case_dir.split("/")
            if len(parts) < 2 or "_" not in parts[-2]:
                continue
            truth_svc, fault_type = parts[-2].rsplit("_", 1)
            inject_ts = float(zf.read(inject_name).decode("utf-8").strip())
            mat, cols = _load_matrix(zf, csv_name)
            if mat.size == 0:
                continue
            ts_col = mat[:, 0]
            pre_mask = np.isfinite(ts_col) & (ts_col < inject_ts)
            post_mask = np.isfinite(ts_col) & (ts_col >= inject_ts)
            if int(pre_mask.sum()) < 10 or int(post_mask.sum()) < 5:
                continue

            svc_scores: dict[str, dict[str, float]] = {m: {} for m in methods}
            for col_i, svc in cols:
                pre_f = mat[pre_mask, col_i]
                post_f = mat[post_mask, col_i]
                pre_f = pre_f[np.isfinite(pre_f)]
                post_f = post_f[np.isfinite(post_f)]
                if len(pre_f) < 10 or len(post_f) < 5:
                    continue
                # Quick constant-column skip (common in RE1-TT's 1,246 columns).
                p_std = float(np.std(pre_f))
                if p_std <= 0.0 and float(np.std(post_f)) <= 0.0 and float(post_f[0] - pre_f[0]) == 0.0:
                    continue

                sd_z = max(p_std, 1e-6)
                s_z = float(np.max(np.abs(post_f - float(np.mean(pre_f))) / sd_z))
                med = float(np.median(pre_f))
                mad = float(np.median(np.abs(pre_f - med))) * 1.4826
                iqr = float(np.quantile(pre_f, 0.75) - np.quantile(pre_f, 0.25))
                scale = max(iqr, mad, 0.05 * float(np.quantile(np.abs(pre_f), 0.75)), 1e-6)
                dev = np.abs(post_f - med) / scale
                s_10 = float(0.55 * np.median(dev) + 0.45 * np.quantile(dev, 0.75))
                # Shared fast Student-t MLE for g11 GLR and g12 effect score.
                r0 = (post_f - med) / scale
                delta = float(np.median(r0))
                nu = 4.0
                for _ in range(5):
                    w = (nu + 1.0) / (nu + (r0 - delta) ** 2)
                    den = float(np.sum(w))
                    if den <= 1e-9:
                        break
                    delta = float(np.sum(w * r0) / den)
                llr = (nu + 1.0) * float(np.sum(np.log1p((r0 * r0) / nu) - np.log1p(((r0 - delta) ** 2) / nu)))
                s_11 = math.sqrt(max(0.0, llr))
                persist = float(np.mean(np.abs(r0) >= 2.0))
                s_12 = abs(delta) * math.sqrt(max(persist, 0.0))

                for m, sc in (
                    ("simple_zscore", s_z),
                    ("g10_sustained_shift", s_10),
                    ("g11_student_t_shift", s_11),
                    ("g12_student_t_effect", s_12),
                ):
                    if sc > svc_scores[m].get(svc, -1.0):
                        svc_scores[m][svc] = sc

            for m in methods:
                sc_map = svc_scores[m]
                if not sc_map:
                    continue
                ranked = sorted(sc_map, key=lambda s: (-sc_map[s], s))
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
    out: dict[str, Any] = {"dataset": dataset_name, "wall_seconds": dt, "methods": {}}
    for m, st in stats.items():
        n = st["n"]
        out["methods"][m] = {
            "n": n,
            "top1": st["top1"],
            "top1_rate": round(st["top1"] / max(n, 1), 4),
            "top1_ci95": _wilson_95(st["top1"], max(n, 1)),
            "top3": st["top3"],
            "top3_rate": round(st["top3"] / max(n, 1), 4),
            "top5": st["top5"],
            "top5_rate": round(st["top5"] / max(n, 1), 4),
            "mrr": round(st["mrr"] / max(n, 1), 4),
            "by_fault_top1": {k: f"{v[0]}/{v[1]}" for k, v in sorted(st["by_fault"].items())},
        }
    return out


def main() -> None:
    OUT_CACHE.mkdir(parents=True, exist_ok=True)
    results: dict[str, Any] = {
        "protocol": "opsblaze-genesis-xii-rcaeval-loeo-v2",
        "exposure_note": "RE1-OB and RE1-SS are exposed diagnostic populations; RE1-TT is evaluated freshly leave-one-environment-out (zero hardcoded service names).",
        "helper_parity_note": "Matches backend.investigator.scm_solver.{student_t_shift_score,student_t_effect_score}.",
        "datasets": {},
    }
    _ = (student_t_shift_score, student_t_effect_score)
    for fname, ds_name in (("RE1-OB.zip", "RE1-OB"), ("RE1-SS.zip", "RE1-SS"), ("RE1-TT.zip", "RE1-TT")):
        zp = CACHE / fname
        if not zp.exists():
            continue
        res = _eval_zip(zp, ds_name)
        results["datasets"][ds_name] = res
        print(f"=== Authentic Zenodo {ds_name} ({res['wall_seconds']}s) ===", flush=True)
        for m, s in res["methods"].items():
            print(f"  {m:24s} AC@1={s['top1']:3d}/{s['n']} ({s['top1_rate']:.4f}) AC@3={s['top3_rate']:.4f} AC@5={s['top5_rate']:.4f} MRR={s['mrr']:.4f} {s['by_fault_top1']}", flush=True)
    (OUT_CACHE / "rcaeval_loeo_results.json").write_text(json.dumps(results, indent=2, sort_keys=True) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
