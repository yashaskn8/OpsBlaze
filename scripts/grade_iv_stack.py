"""Score captured OpenStack chaos runs locally. No raw telemetry leaves this process."""

import gzip
import json
from datetime import UTC, datetime, timedelta
from itertools import combinations
from zipfile import ZipFile

import numpy as np
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import average_precision_score
from threadpoolctl import threadpool_limits

from backend.security_ingest import SecurityEventV2
from backend.timeseries_intelligence import compute_tsbad_range_vus_pr
from scripts import genesis3_anomaly, genesis4_anomaly, genesis4_collective as fusion
from scripts.grade_iv import Timer, data, digest, encoded, memory, save
from scripts.predict_genesis2_fast_reference import evaluate

DETECTORS = ("candidate", "signed_root", "marginal", "dual_huber", "multivariate_quad",
             "fixed_conditional", "fast_reference", "fast_reference_gate")


def record(row, line):
    parts = line.split()
    if len(parts) >= 7 and parts[1].startswith("[") and parts[4].count("/") == 4:
        elapsed, status, sent = parts[4].split("/")[-1], parts[5], parts[6]
        if elapsed.isdigit() and status.isdigit() and sent.isdigit():
            row[2:] += (1, 500 <= int(status) < 600, int(elapsed), int(sent))
            return
    row[0] += 1
    row[1] += bool({"ERROR", "CRITICAL"}.intersection(parts))


def project():
    rows = []
    with ZipFile(data("stack.zip")) as z:
        for key in z.namelist():
            if "/rca-framework/" not in key or not key.endswith("raw_logs.json.gz"):
                continue
            meta = json.loads(z.read(key.replace("raw_logs.json.gz", "metadata.json")))
            anchor = datetime.fromisoformat(meta["injection"]["injection_time"]).replace(tzinfo=UTC)
            panel = np.zeros((180, 6))
            for log in json.loads(gzip.decompress(z.read(key)))["logs"]:
                delta = datetime.fromisoformat(log["timestamp"]) - anchor
                second = int(delta.total_seconds() // 1) + 120
                if 0 <= second < 180:
                    record(panel[second], log["line"])
            rows.append((anchor, panel))
    rows.sort(key=lambda x: x[0])
    if len(rows) != 64 or any(b[0]-a[0] < timedelta(seconds=180) for a, b in zip(rows, rows[1:])):
        raise ValueError("overlapping or incomplete experiment roster")
    return np.stack([x for _, x in rows])


def detection(scores, flags):
    if scores.shape != flags.shape or scores.shape[1] != 180 or flags.dtype != bool or not np.isfinite(scores).all():
        raise ValueError("invalid score or alert roster")
    truth = np.broadcast_to(np.arange(180) >= 120, scores.shape)
    starts = flags & ~np.pad(flags[:, :-1], ((0, 0), (1, 0)))
    during = starts[:, 120:]
    found = during.any(axis=1)
    delays = np.argmax(during[found], axis=1)
    tp = np.sum(flags & truth)
    return dict(average_precision=average_precision_score(truth.ravel(), scores.ravel()),
                mean_case_vus_pr=np.mean([compute_tsbad_range_vus_pr(t, s) for t, s in zip(truth, scores, strict=True)]),
                point_f1=2*tp/(flags.sum()+truth.sum()), fpr=flags[~truth].mean(),
                strict_event_f1=2*found.sum()/(len(scores)+starts.sum()), hits=found.sum(),
                misses=(~found).sum(), recall=found.mean(), outside=starts[:, :120].sum(),
                duplicates=during.sum()-found.sum(), median_delay_s=np.median(delays) if len(delays) else None)


def detect(name, fit, cal, trace):
    if name in ("candidate", "signed_root"):
        module = genesis4_anomaly if name == "candidate" else genesis3_anomaly
        return module.predict(fit, cal, trace)[:2]
    _, scores, _, flags, _, _ = evaluate(name, fit, cal, trace)
    return scores, flags


def anomaly(panel):
    fit, cal = (block[:, :120].reshape(-1, 6) for block in (panel[:16], panel[16:24]))
    output = {}
    timers = {k: Timer() for k in DETECTORS}
    for i, trace in enumerate(panel[24:]):
        n = i % len(DETECTORS)
        for k in DETECTORS[n:] + DETECTORS[:n]:
            scores, flags = timers[k].run(detect, k, fit, cal, trace)
            output.setdefault(k, []).append((scores.tolist(), flags.tolist()))
    pin = digest(encoded(output))
    report = {}
    for k, pairs in output.items():
        scores, flags = map(np.array, zip(*pairs, strict=True))
        report[k] = dict(all=detection(scores, flags), early=detection(scores[:20], flags[:20]),
                         late=detection(scores[20:], flags[20:]),
                         cost=dict(**timers[k].report(), peak_traced_bytes=memory(detect, k, fit, cal, panel[24])))
    save("anomaly", __file__, pin, report)


def bins(panel):
    for other, errors, http, fails, elapsed, sent in panel.reshape(6, 10, 6).sum(axis=1):
        yield other, errors, http, fails, elapsed/http if http else None, sent


def window(reference, trace):
    features = (("journal", "count"), ("errors", "count"), ("traffic", "count"),
                ("failures", "count"), ("latency", "ms"), ("traffic", "bytes"))
    past = list(zip(*bins(reference), strict=True))
    current = list(zip(*bins(trace), strict=True))
    obs = []
    for j, (family, unit) in enumerate(features):
        known = [x for x in past[j] if x is not None]
        center = float(np.median(known)) if known else 0.
        scale = max(1., float(np.std(known))) if known else 1.
        for i, value in enumerate(current[j]):
            obs.append(fusion.Observation(f"{j}-{i}", family, f"stream{j}", "journal" if j < 2 else "proxy",
                                          (i+1)*10., value, center, scale, unit, quality=float(bool(known))))
    return fusion.Window(60., tuple(obs))


def native(trace):
    start = datetime(2025, 1, 1, tzinfo=UTC)
    events = []
    for i, (_, errors, requests, failed, latency, _) in enumerate(bins(trace)):
        base = dict(tenant="genesis4", version=2, source="journal", asset="service",
                    observed=start+timedelta(seconds=(i+1)*10))
        if requests:
            events.append(SecurityEventV2(**base, event_id=f"metric{i}", kind="metric", action="degradation",
                                         error_rate=float(failed/requests), latency_ms=float(latency),
                                         outcome="failure" if failed else "success"))
        if errors:
            events.append(SecurityEventV2(**base, event_id=f"log{i}", kind="log", action="error", outcome="failure"))
    report = fusion.native_comparisons(events, start+timedelta(seconds=60))
    result = {}
    for name in ("core12", "extended19"):
        if report[name]["effect_authorized"]:
            raise ValueError("unexpected authority")
        result[name] = report[name]["operational_referral"] if events else None
    outcomes = {a["outcome"] for a in report["evidence_graph"]["assets"]}
    unknown = {"unknown", "insufficient_evidence", "review_required"}
    result["graph"] = None if outcomes <= unknown else "operational_anomaly" in outcomes
    return result


def decisions(scores, threshold):
    return np.array([s is not None and s >= threshold for s in scores])


def referral(scores, threshold):
    truth = np.tile([False, True], len(scores)//2)
    active = np.array([s is not None for s in scores])
    hits = decisions(scores, threshold)
    tp, fp = (hits & truth).sum(), (hits & ~truth).sum()
    ap = average_precision_score(truth, [s if s is not None else -1 for s in scores]) if active.any() else None
    return dict(hits=tp, false_referrals=fp, precision=tp/(tp+fp) if tp+fp else None, recall=tp/truth.sum(),
                average_precision=ap, f1=2*tp/(truth.sum()+tp+fp), abstention=1-active.mean(),
                selective_error=(hits != truth)[active].mean() if active.any() else None, cutoff=threshold)


def cutoff(scores):
    choices = {s for s in scores if s is not None} | {2.}
    eligible = [s for s in choices if decisions(scores[::2], s).sum() <= 1]
    return max(eligible, key=lambda s: (referral(scores, s)["f1"], s))


def collective(panel):
    windows, traces = [], []
    for run in panel:
        for trace in (run[60:120], run[120:]):
            windows.append(window(run[:60], trace))
            traces.append(trace)
    train, timer, production = Timer(), Timer(), Timer()
    model = train.run(fusion.fit, windows[:64], [0, 1]*32, np.repeat(np.arange(32), 2))
    calibration = [model.score(w) for w in windows[64:88]]
    cuts = {k: cutoff([r[k] for r in calibration]) for k in calibration[0]}
    outputs = [dict(**timer.run(model.score, w), **production.run(native, trace))
               for w, trace in zip(windows[88:], traces[88:], strict=True)]
    pin = digest(encoded(outputs))
    results, predictions = {}, {}
    truth = np.tile([False, True], 20)
    for k in outputs[0]:
        scores = [r[k] for r in outputs]
        threshold = cuts.get(k, .5)
        row = referral(scores, threshold)
        predictions[k] = decisions(scores, threshold)
        if k in cuts and None not in scores and all(r[k] is not None for r in calibration):
            # Separate calibration labels only. Raw scores are never interpreted as probabilities.
            platt = LogisticRegression().fit([[r[k]] for r in calibration], [0, 1]*12)
            prob = platt.predict_proba(np.array(scores)[:, None])[:, 1]
            row["calibrated_brier"] = np.mean((prob-truth)**2)
        results[k] = row
    roles = ["role:"+s for s in fusion.ROLES]
    for k in roles:
        others = np.logical_or.reduce([predictions[r] for r in roles if r != k])
        results[k]["exclusive_hits"] = (predictions[k] & truth & ~others).sum()
    pairs = {}
    for p, q in combinations(roles, 2):
        u, v = predictions[p] != truth, predictions[q] != truth
        pairs[p+"/"+q] = dict(disagreement=(u != v).mean(),
                              error_phi=np.corrcoef(u, v)[0, 1] if u.std() and v.std() else None)
    gap = max(abs(r["collective"] - r["matched_single"]) for r in outputs)
    save("collective", __file__, pin,
         dict(methods=results, best=model.best_individual, role_pairs=pairs, maximum_flat_gap=gap,
              train=train.report(), score_with_ablations=timer.report(), native_combined=production.report(),
              peak_score_bytes=memory(model.score, windows[88]), peak_native_bytes=memory(native, traces[88])))


if __name__ == "__main__":
    with threadpool_limits(limits=1):
        captured = project()
        collective(captured)
        anomaly(captured)
