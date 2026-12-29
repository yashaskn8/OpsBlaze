"""Follow-up on the loss of local information in aggregate span volume."""

import io
import json
import re
import sys
from concurrent.futures import ThreadPoolExecutor

import numpy as np
import pyarrow.parquet as pq
from scipy.stats import mannwhitneyu
from sklearn.metrics import average_precision_score

from scripts import grade_iv_transfer as prior
from scripts.grade_iv import DOCS, Timer, digest, encoded, memory, save, source

PIN = "45f03a387790a3e8a99ef609862e4667a83c256b357347d1ceba3378650a236a"
VIEWS = {"count": [0], "share": [1], "latency": [2], "unconditional": [0, 2],
         "all_views": [0, 1, 2], "conditional": [1, 2]}
OUTPUT = prior.CACHE / "peer_finite.json"


def roster():
    plan = DOCS / "peer_protocol.json"
    if source(plan) != PIN or source(prior.PLAN) != json.loads(plan.read_bytes())["base_protocol"]:
        raise ValueError("peer protocol changed")
    wanted = json.loads(plan.read_bytes())["cases"]
    excluded = set(prior.roster())
    ledger = json.loads((DOCS.parent/"titan_genesis_ii/W2_EXPOSURE_LEDGER.json").read_bytes())
    excluded.update(sum(ledger["excluded_source_case_identity_hashes"].values(), []))
    selected = {}
    for line in (prior.CACHE/"manifest.jsonl").read_bytes().splitlines():
        entry = prior.keys.parse_unique(line)
        name, system = entry["name"], entry["system"]
        token = digest(name.encode())
        if token in wanted.get(system, []):
            if token in excluded or token in selected or not re.fullmatch(prior.keys.CASE_COMPONENT, name):
                raise ValueError("invalid additional case")
            selected[token] = (system, name)
    if len(selected) != 24:
        raise ValueError("incomplete peer transfer")
    return dict(sorted(selected.items()))


def project(item):
    token, (_, name) = item
    file = prior.CACHE / ("peer-"+token+".npz")
    if file.exists():
        return
    hashes = {}

    def read(key):
        b = prior.read_source(prior.BASE+"cases/"+name+"/"+key, agent="OpsBlazeResearch/1.0",
                              timeout=45, limit=10_000_000)
        hashes[key] = digest(b)
        return b

    env = prior.keys.parse_unique(read("env.json"))
    if int(env["NORMAL_END"]) > int(env["ABNORMAL_START"]):
        raise ValueError("overlap")
    channels = {}
    for phase, offset, length in (("normal", 0, 216), ("abnormal", 216, 60)):
        start, end = [int(env[phase.upper()+"_"+s]) for s in ("START", "END")]
        if end-start < length:
            raise ValueError("insufficient observed time")
        anchor = end-length if phase == "normal" else start
        pf = pq.ParquetFile(io.BytesIO(read(phase+"_traces.parquet")))
        if pf.metadata.num_rows > 500_000:
            raise ValueError("capture exceeds bounds")
        spans = pf.read(columns=["time", "service_name", "duration"], use_threads=False)
        t = prior.timestamp_ns(spans["time"]).to_numpy() // 1_000_000_000 - anchor
        for sec, name_value, duration in zip(t, spans["service_name"].to_pylist(),
                                              spans["duration"].to_pylist(), strict=True):
            if name_value and 0 <= sec < length:
                if name_value not in channels:
                    if len(channels) >= 256:
                        raise ValueError("service budget exceeded")
                    channels[name_value] = [[] for _ in range(46)]
                channels[name_value][int(sec+offset)//6].append(np.nan if duration is None else duration)
    ids = sorted((k for k, v in channels.items() if any(v[:16])), key=lambda k: prior.service(token, k))
    block = features([channels[k] for k in ids])
    with file.open("xb") as dest:
        np.savez(dest, sources=digest(encoded(hashes)), panel=block, ids=[prior.service(token, k) for k in ids])


def features(streams):
    panel = np.full((len(streams), 30, 3), np.nan)
    for i, stream in enumerate(streams):
        ref = np.sort([x for bucket in stream[:16] for x in bucket if np.isfinite(x)])
        for j, bucket in enumerate(stream[16:]):
            panel[i, j, 0] = len(bucket)
            sample = [x for x in bucket if np.isfinite(x)]
            if len(ref) and sample:
                mid = np.searchsorted(ref, sample) + np.searchsorted(ref, sample, side="right")
                panel[i, j, 2] = mid.mean()/(2*len(ref))
    totals = panel[:, :, 0].sum(axis=0)
    np.divide(panel[:, :, 0], totals, where=totals > 0, out=panel[:, :, 1])
    return panel


def scores(block):
    if not len(block):
        return {k: dict(selected=[], leader=None, strength=None) for k in VIEWS}
    p = np.ones((len(block), 3))
    available = np.zeros_like(p, dtype=bool)
    for i, row in enumerate(block):
        for j, series in enumerate(row.T):
            x, y = [v[np.isfinite(v)] for v in np.split(series, 2)]
            if min(len(x), len(y)) >= 2:
                available[i, j] = True
                # The tie-corrected variance vanishes when all ranks are equal.
                # The exact null distribution then puts all mass at the observed statistic.
                if np.ptp(np.concatenate((x, y))) > 0:
                    p[i, j] = mannwhitneyu(x, y, alternative="two-sided", method="asymptotic").pvalue
    if not np.isfinite(p).all():
        raise ValueError("undefined rank comparison")
    decisions = {}
    for name, ids in VIEWS.items():
        active = np.flatnonzero(available[:, ids].any(axis=1))
        evidence = p[:, ids].min(axis=1)*len(ids)
        order = active[np.argsort(evidence[active], kind="stable")]
        selected = []
        for j, index in enumerate(order):
            if evidence[index]*(len(order)-j) > .05:
                break
            selected.append(int(index))
        leader = int(order[0]) if len(order) else None
        strength = None if leader is None else -np.log(max(1e-300, evidence[leader]*len(order)))
        decisions[name] = dict(selected=selected, leader=leader, strength=strength)
    return decisions


def predict(cases):
    rows, hashes = {}, {}
    timer = Timer()
    peak = None
    for token in cases:
        with np.load(prior.CACHE/("peer-"+token+".npz"), allow_pickle=False) as f:
            ref, normal, query = np.split(f["panel"], 3, axis=1)
            rows[token] = dict(ids=f["ids"].tolist(), answers=[
                timer.run(scores, np.concatenate((ref, x), axis=1)) for x in (normal, query)])
            if peak is None:
                peak = memory(scores, np.concatenate((ref, normal), axis=1))
            hashes[token] = str(f["sources"])
    with OUTPUT.open("xb") as dst:
        dst.write(encoded(dict(rows=rows, dataset=digest(encoded(hashes)), source=source(__file__),
                               cost=dict(**timer.report(), peak_traced_bytes=peak))))
    print(digest(encoded(rows)))


def grade(cases, pin):
    report = prior.keys.parse_unique(OUTPUT.read_bytes())
    rows = report.pop("rows")
    if digest(encoded(rows)) != pin or set(rows) != set(cases) or report["source"] != source(__file__):
        raise ValueError("prediction mismatch")
    with ThreadPoolExecutor(max_workers=3) as pool:
        labels = dict(pool.map(prior.required, cases.items()))
    report.update(protocol=PIN, labels=digest(encoded({k: x[2] for k, x in labels.items()})))
    for system in ("all", "hs", "ts"):
        group = [k for k, (s, _) in cases.items() if system in ("all", s)]
        stats = dict(n=len(group))
        for view in VIEWS:
            hits = mistakes = top = exact = false = fired = missing = ties = 0
            ratings = []
            for k in group:
                row = rows[k]
                negative, positive = [r[view] for r in row["answers"]]
                allowed, optional, _ = labels[k]
                picked = {row["ids"][i] for i in positive["selected"]} - (optional-allowed)
                hit = bool(picked & allowed)
                hits += hit
                mistakes += len(picked)-int(hit)
                exact += hit and len(picked) == 1
                false += bool(negative["selected"])
                fired += bool(positive["selected"])
                if positive["leader"] is None:
                    missing += 1
                else:
                    top += row["ids"][positive["leader"]] in allowed
                for item in (negative, positive):
                    ratings.append(item["strength"] if item["strength"] is not None else -1e3)
                ties += ratings[-2] == ratings[-1]
            stats[view] = dict(exact=exact, hits=hits, top1=top, missing_rank=missing, extra=mistakes,
                               root_f1=2*hits/(hits+mistakes+len(group)), false_referrals=false,
                               referrals=fired, referral_f1=2*fired/(fired+false+len(group)),
                               tied_pairs=ties, ap=average_precision_score([0, 1]*len(group), ratings))
        report[system] = stats
    save("peer", __file__, pin, report)


if __name__ == "__main__":
    selected = roster()
    if sys.argv[1] == "predict":
        with ThreadPoolExecutor(max_workers=3) as pool:
            list(pool.map(project, selected.items()))
        predict(selected)
    else:
        grade(selected, sys.argv[1])
