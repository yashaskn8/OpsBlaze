"""Label-blind gap-aware MetroPT3 descriptive provider-interval transfer."""
from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import time
import tracemalloc
from pathlib import Path

import numpy as np

from backend.evaluation.adaptive_local_evidence import AdaptiveLocalEvidence
from backend.evaluation.early_confirmation import EarlyConfirmation
from backend.evaluation.fast_conditional_reference import FastConditionalReference
from backend.evaluation.normal_subspace import NormalSubspace
from scripts.predict_genesis2_fast_reference import causal_fill

DEV_SHA = "f7c6df5dbd81bf07e0577f32e59bea6490a12a4fa40cbeb278b8a6136dc3fed0"
HELD_SHA = "481d012528227ad79ba26474066f5b2f0866eb111d756f6e881a2808a41704c3"
METHODS = ("marginal", "dual_huber", "adaptive_sequential", "fast_reference",
           "onset_only", "repeat_only", "early_confirmation")


def sha(path: Path) -> str:
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def runs(mask: np.ndarray) -> list[tuple[int, int]]:
    mask = np.asarray(mask)
    if mask.dtype.kind != "b" or mask.ndim != 1:
        raise ValueError("need Boolean row-observation mask")
    starts = np.flatnonzero(mask & ~np.r_[False, mask[:-1]])
    ends = np.flatnonzero(mask & ~np.r_[mask[1:], False]) + 1
    return list(zip(starts.tolist(), ends.tolist(), strict=True))


def fit_span(mask: np.ndarray) -> tuple[int, int]:
    """Longest fully observed contiguous reference, earliest tie; no label use."""
    intervals = runs(mask.all(axis=1))
    if not intervals:
        raise ValueError("no fully observed nominal reference")
    a, b = max(intervals, key=lambda pair: (pair[1] - pair[0], -pair[0]))
    if b-a < max(128,8*mask.shape[1]):
        raise ValueError("no adequate contiguous nominal reference")
    return a,b


def segmented_scores(score, raw: np.ndarray, mask: np.ndarray, initial: np.ndarray) -> np.ndarray:
    """No temporal bridge across missing bins; absent bins never get an alert."""
    observed = mask.any(axis=1)
    out = np.zeros(len(raw), dtype=float)
    for a,b in runs(observed):
        # Partial missing cells use prior reference medians for leading gaps
        # and prior observed cells only thereafter within the same segment.
        filled = causal_fill(raw[a:b], initial)
        values = score(filled)
        if values.shape != (b-a,) or not np.isfinite(values).all() or (values < 0.).any():
            raise ValueError("expected a finite nonnegative score per observed bin")
        out[a:b] = values
    return out


def _fit_arm(name: str, fit: np.ndarray):
    if name in ("marginal","dual_huber"):
        model = NormalSubspace.fit(fit)
        return (lambda values: model.scores(values)[:,0]) if name=="marginal" else model.huber_drift_scores
    if name=="adaptive_sequential":
        model = AdaptiveLocalEvidence.fit(fit)
        return lambda values: model.scores(values)[1]
    if name=="fast_reference":
        model = FastConditionalReference.fit(fit)
        return lambda values: model.score(values,adaptive=True)
    if name in ("onset_only","repeat_only","early_confirmation"):
        model = EarlyConfirmation.fit(fit)
        i=("onset_only","repeat_only","early_confirmation").index(name)
        return lambda values:model.scores(values)[i]
    raise ValueError("unknown frozen arm")


def evaluate(name, fit, cal, cal_mask, test, test_mask, initial):
    start=time.process_time()
    score=_fit_arm(name,fit)
    fit_cpu=time.process_time()-start
    start=time.process_time()
    cs=segmented_scores(score,cal,cal_mask,initial)
    ts=segmented_scores(score,test,test_mask,initial)
    score_cpu=time.process_time()-start
    co,to=cal_mask.any(axis=1),test_mask.any(axis=1)
    if not co.any():
        raise ValueError("no observed calibration bins")
    threshold=float(np.quantile(cs[co],.99,method="higher"))
    ca=(cs>threshold)&co
    ta=(ts>threshold)&to
    return cs,ts,ca,ta,threshold,fit_cpu,score_cpu


def read_matrix(path: Path, mode: str):
    expected=DEV_SHA if mode=="dev" else HELD_SHA
    if sha(path)!=expected:
        raise ValueError("input SHA mismatch")
    with np.load(path,allow_pickle=False) as data:
        expected_keys={"train","test","train_mask","test_mask","train_row_count","test_row_count","step_seconds"}
        if set(data.files)!=expected_keys or int(data["step_seconds"])!=600:
            raise ValueError("unexpected label-stripped causal bin contract")
        train,test,trmask,temask,trcount,tecount=(data[name] for name in
            ("train","test","train_mask","test_mask","train_row_count","test_row_count"))
    expected_shapes=((2784,15),(1392,15)) if mode=="dev" else ((4176,15),(26520,15))
    if (train.shape,test.shape)!=expected_shapes:
        raise ValueError("fixed all-bin roster mismatch")
    for values,mask,counts in ((train,trmask,trcount),(test,temask,tecount)):
        if (mask.dtype.kind!="b" or mask.shape!=values.shape or not np.array_equal(mask,np.isfinite(values))
                or np.isinf(values).any() or counts.shape!=(len(values),) or counts.dtype.kind not in "iu"
                or np.any(counts<0) or not np.array_equal(counts>0,mask.any(axis=1))):
            raise ValueError("inconsistent actual-observation and row-count masks")
    return train,test,trmask,temask,trcount,tecount,expected


def run(mode: str,path: Path,out: Path) -> str:
    if mode not in ("dev","held"):
        raise ValueError("unknown predeclared mode")
    train,test,trmask,temask,trcount,tecount,expected=read_matrix(path,mode)
    cut=2*len(train)//3
    fit_a,fit_b=fit_span(trmask[:cut])
    fit=train[fit_a:fit_b]
    initial=np.median(fit,axis=0)
    cal,cal_mask=train[cut:],trmask[cut:]
    observed=temask.any(axis=1)
    out.mkdir(parents=True, exist_ok=False)
    scores,flags,arms=[],[],{}
    for name in METHODS:
        wall_started=time.perf_counter()
        cs,ts,ca,ta,hi,fit_cpu,score_cpu=evaluate(name,fit,cal,cal_mask,test,temask,initial)
        wall=time.perf_counter()-wall_started
        peak=None
        if mode=="held":
            tracemalloc.start()
            try:
                repeat=evaluate(name,fit,cal,cal_mask,test,temask,initial)
                peak=tracemalloc.get_traced_memory()[1]
            finally:
                tracemalloc.stop()
            for a,b in zip((cs,ts,ca,ta,hi),repeat[:5],strict=True):
                np.testing.assert_allclose(a,b,atol=1e-11,rtol=1e-11)
        arm={"threshold":hi,"alert_policy":"strict_greater_observed_only",
             "calibration_alert_points":int(ca.sum()),
             "calibration_starts":int((ca&~np.r_[False,ca[:-1]]).sum()),
             "test_flagged_points":int(ta.sum()),
             "test_starts_without_truth":int((ta&~np.r_[False,ta[:-1]]).sum()),
             "fit_cpu_seconds":fit_cpu,"score_cal_test_cpu_seconds":score_cpu,
             "wall_seconds_fit_cal_test":wall,"peak_traced_bytes_repeat":peak,
             "candidate_cost_note":"joint three heads evaluated, not standalone individual-head serving" if name in METHODS[-3:] else None}
        print(name,json.dumps(arm,sort_keys=True),flush=True)
        arms[name]=arm
        scores.append(ts)
        flags.append(ta)
    dest=out/"metro01.npz"
    with dest.open("xb") as f:
        np.savez_compressed(f,scores=np.column_stack(scores),flags=np.column_stack(flags),observed=observed)
    manifest={"source_commit":subprocess.check_output(["git","rev-parse","HEAD"],text=True).strip(),
              "source_tree":subprocess.check_output(["git","rev-parse","HEAD^{tree}"],text=True).strip(),
              "script_sha256":sha(Path(__file__)),"methods":list(METHODS),"column_order":list(METHODS),
              "mode":mode,"step_seconds":600,"provider_scope":"One metro compressor timeline; four company-reported failure intervals, not exhaustive labels. Outside-window referrals not verified false positives. DEV nominal first-month unlabeled.",
              "causal_grid":"Fixed 10min completion bins selected by complete held grid duration bound before labels; no absolute times/labels provided",
              "missingness":"observed-mask coverage, no interpolation or state across all-absent bins; sentinel score 0 and flag false at missing bins, not normal truth",
              "fit_scope":"Chronological 2/3 initial grid then longest contiguous fully observed fit span, earliest tie; no labels. Remaining 1/3 nominal calibration, score observed segments independently; partial forward fill within segment initial prior median.",
              "calibration_quantile":.99,"label_access":False,"promotion_eligible":False,
              "real_world_effect_authorized":False,
              "cases":{"metro01":{"input_sha256":expected,"prediction_sha256":sha(dest),
                        "fit_candidate_grid_rows":cut,"fit_rows":len(fit),"fit_span_zero_based":[fit_a,fit_b],
                        "unused_fit_candidate_grid_rows":cut-len(fit),
                        "unused_fit_candidate_observed_rows":int(trmask[:cut].any(1).sum())-len(fit),
                        "fit_candidate_grid_observed_rows":int(trmask[:cut].any(1).sum()),
                        "calibration_rows":len(cal),"calibration_observed_rows":int(cal_mask.any(1).sum()),
                        "calibration_segments":len(runs(cal_mask.any(1))),
                        "test_rows":len(test),"test_observed_rows":int(observed.sum()),
                        "test_segments":len(runs(observed)),"test_missing_rows":int((~observed).sum()),
                        "test_partial_rows":int((observed&~temask.all(1)).sum()),
                        "test_delivered_raw_rows":int(tecount.sum()),"channels":test.shape[1],"arms":arms}}}
    target=out/"manifest.json"
    target.write_text(json.dumps(manifest,sort_keys=True,indent=2,allow_nan=False)+"\n",encoding="utf-8")
    return sha(target)


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("mode",choices=("dev","held"))
    p.add_argument("source",type=Path)
    p.add_argument("out",type=Path)
    a=p.parse_args()
    print(run(a.mode,a.source,a.out))
