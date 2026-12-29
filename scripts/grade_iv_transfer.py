"""Pinned OPS-Lite follow-up. Fetch projects in memory. Grade only a closed prediction file."""

import io
import json
import re
import sys
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha1
from pathlib import Path

import numpy as np
import pyarrow.parquet as pq
from threadpoolctl import threadpool_limits

from scripts import genesis2_ops_lite_truth as keys, grade_iv_causal as causal, grade_iv_stack as stack
from scripts.genesis2_ops_lite_projection import timestamp_ns
from scripts.grade_iv import DOCS, Timer, check, digest, encoded, save, source
from scripts.historical_evidence_io import read_source

PLAN = DOCS / "transfer_protocol.json"
PIN = "c8eb48ed7ad11d6d22433ae26ad4b573f89f87328334ff69dfecba8812267d7b"
CACHE = Path(".venv/g4")
OUTPUT = CACHE / "transfer_finite.json"
BASE = "https://huggingface.co/datasets/anon-ops/ops-lite/resolve/" + keys.REV + "/"


def roster():
    check()
    plan = json.loads(PLAN.read_bytes())
    ledger = DOCS.parent / "titan_genesis_ii/W2_EXPOSURE_LEDGER.json"
    if source(PLAN) != PIN or keys.REV != plan["rev"] or source(ledger) != plan["ledger"]:
        raise ValueError("transfer protocol or exposure ledger mismatch")
    manifest = (CACHE / "manifest.jsonl").read_bytes()
    if digest(manifest) != plan["manifest"]:
        raise ValueError("manifest pin")
    excluded = set(sum(json.loads(ledger.read_bytes())["excluded_source_case_identity_hashes"].values(), []))
    selected = {}
    for line in manifest.splitlines():
        entry = keys.parse_unique(line)
        name, system = entry["name"], entry["system"]
        token = digest(name.encode())
        if token in plan["cases"].get(system, []):
            if token in excluded or token in selected or not re.fullmatch(keys.CASE_COMPONENT, name):
                raise ValueError("inadmissible transfer identity")
            selected[token] = (system, name)
    if len(selected) != 21:
        raise ValueError("incomplete roster")
    return dict(sorted(selected.items()))


def service(case, name):
    return digest((case + "/" + name).encode())


def fetch(item):
    token, (_, name) = item
    target = CACHE / (token+".npz")
    if target.exists():
        return
    hashes = {}

    def read(file):
        raw = read_source(BASE+"cases/"+name+"/"+file, agent="OpsBlazeResearch/1.0",
                          timeout=45, limit=8_000_000)
        hashes[file] = digest(raw)
        return raw

    env = keys.parse_unique(read("env.json"))
    counts = defaultdict(lambda: np.zeros(276, dtype=int))
    panel = np.zeros((276, 6))
    if int(env["NORMAL_END"]) > int(env["ABNORMAL_START"]):
        raise ValueError("overlapping windows")
    for phase, offset, length in (("normal", 0, 216), ("abnormal", 216, 60)):
        start, end = [int(env[phase.upper()+"_"+s]) for s in ("START", "END")]
        if end-start < length:
            raise ValueError("inadequate history")
        anchor = end-length if phase == "normal" else start
        for kind in ("logs", "traces"):
            file = pq.ParquetFile(io.BytesIO(read(phase+"_"+kind+".parquet")))
            if file.metadata.num_rows > 500_000:
                raise ValueError("oversized capture")
            fields = ("time", "level") if kind == "logs" else ("time", "service_name", "attr.http.response.status_code")
            table = file.read(columns=[f for f in fields if f in file.schema_arrow.names], use_threads=False)
            seconds = timestamp_ns(table["time"]).to_numpy() // 1_000_000_000 - anchor
            payload = table[fields[1]].to_pylist() if fields[1] in table.column_names else [None]*len(table)
            status = (table[fields[2]].to_pylist() if kind == "traces" and fields[2] in table.column_names
                      else [None]*len(table))
            available = set()
            for sec, value, code in zip(seconds, payload, status, strict=True):
                if not 0 <= sec < length:
                    continue
                index = int(sec) + offset
                if kind == "logs":
                    panel[index, 0] += 1
                    if value is not None:
                        available.add((index-offset)//10)
                        panel[index, 1] += str(value).upper() in {"ERROR", "CRITICAL"}
                else:
                    panel[index, 2] += 1
                    if code is not None and str(code).isdigit():
                        available.add((index-offset)//10)
                        panel[index, 3] += 500 <= int(code) < 600
                    if value:
                        counts[value][index] += 1
            col = 1 if kind == "logs" else 3
            for index in range(offset, offset+length):
                if (index-offset)//10 not in available:
                    panel[index, col] = np.nan
    with target.open("xb") as dest:
        np.savez(dest, panel=panel, sources=digest(encoded(hashes)),
                 **{service(token, s): arr for s, arr in counts.items()})



def transfer_window(reference, observed):
    # No verified common latency unit or trace bytes. Keep these absent.
    rows = []
    for j, family in enumerate(("journal", "errors", "traffic", "failures")):
        past = reference[:, j].reshape(6, 10).sum(axis=1)
        known = past[np.isfinite(past)]
        center = float(np.median(known)) if known.size else 0.
        scale = max(1., float(np.std(known))) if known.size else 1.
        for i, value in enumerate(observed[:, j].reshape(6, 10).sum(axis=1)):
            rows.append(stack.fusion.Observation(
                f"{j}-{i}", family, f"stream{j}", "journal" if j < 2 else "proxy",
                (i+1)*10., float(value) if np.isfinite(value) else None, center, scale, "count",
                quality=float(bool(known.size)),
            ))
    return stack.fusion.Window(60., tuple(rows))


def decision(method, matrix, ids):
    if len(ids) < 2:
        return dict(selected=[], leader=None, unavailable=True)
    fit, cal = matrix[:96], matrix[96:216].reshape(20, 6, -1)
    votes, ranks = Counter(), Counter()
    for block in matrix[216:].reshape(10, 6, -1):
        out = causal.control(method, fit, cal, block, ((),))
        votes[tuple(sorted(ids[i] for i in out.selected))] += 1
        for i, node in enumerate(out.ranking):
            ranks[ids[node]] += 1/(i+1)
    chosen = min(votes, key=lambda x: (-votes[x], len(x), x))
    return dict(selected=chosen, leader=min(ranks, key=lambda x: (-ranks[x], x)) if ranks else None,
                unavailable=False)


def predict(cases):
    # Refit the unchanged stack and require agreement with the original cutoffs.
    windows = [stack.window(x[:60], block) for x in stack.project()[:44]
               for block in (x[60:120], x[120:])]
    model = stack.fusion.fit(windows[:64], [0, 1]*32, np.repeat(np.arange(32), 2))
    calibration = [model.score(w) for w in windows[64:]]
    thresholds = {k: stack.cutoff([r[k] for r in calibration]) for k in calibration[0]}
    previous = json.loads((DOCS/"collective.json").read_bytes())["results"]["methods"]
    if any(abs(v-previous[k]["cutoff"]) > 1e-10 for k, v in thresholds.items()):
        raise ValueError("changed calibration")
    results, sources = {}, {}
    timers = {k: Timer() for k in causal.METHODS}
    for case in cases:
        with np.load(CACHE/(case+".npz"), allow_pickle=False) as f:
            panel = f["panel"]
            sources[case] = str(f["sources"])
            channels = {k: f[k] for k in f.files if k not in ("panel", "sources")}
        ids = sorted((k for k in channels if np.ptp(channels[k][:96])),
                     key=lambda k: (-channels[k][:216].sum(), k))[:64]
        matrix = np.log1p(np.array([channels[k] for k in ids]).T)
        results[case] = dict(
            causal={k: timers[k].run(decision, k, matrix, ids) for k in causal.METHODS},
            channels=ids,
            collective=[model.score(transfer_window(panel[96:156], trace))
                        for trace in (panel[156:216], panel[216:])],
        )
    with OUTPUT.open("xb") as dest:
        dest.write(encoded(dict(predictions=results, inputs=sources, cuts=thresholds, source=source(__file__),
                                control=source(causal.__file__), cost={k: t.report() for k, t in timers.items()})))
    print(digest(encoded(results)))


def required(item):
    token, (_, name) = item
    path = "cases/"+name+"/"
    tree = keys.read(keys.URL+"api/datasets/anon-ops/ops-lite/tree/"+keys.REV+"/"+path.rstrip("/"), keys.TREE_MAX)
    entry = keys.label_entry(keys.parse_unique(tree), path)
    raw = keys.read(BASE+path+"label.json", entry["size"])
    blob = b"blob "+str(len(raw)).encode()+b"\0"+raw
    if len(raw) != entry["size"] or sha1(blob, usedforsecurity=False).hexdigest() != entry["oid"]:
        raise ValueError("unverified publisher label")
    groups = defaultdict(set)
    tolerated = set()
    for fault in keys.decode_label(raw)["faults"]:
        aliases = {service(token, s) for s in (fault["service"], *fault.get("also_accept", []))}
        if fault["role"] == "required":
            groups[fault["service"]].update(aliases)
        elif fault["role"] == "optional":
            tolerated.update(aliases)
    if len(groups) != 1:
        raise ValueError("required-service count differs from exposure ledger")
    return token, (next(iter(groups.values())), tolerated, digest(raw))


def grade(cases, pin):
    payload = keys.parse_unique(OUTPUT.read_bytes())
    rows = payload["predictions"]
    if (source(__file__) != payload["source"] or source(causal.__file__) != payload["control"]
            or set(rows) != set(cases) or digest(encoded(rows)) != pin):
        raise ValueError("prediction or source mismatch")
    with ThreadPoolExecutor(max_workers=3) as pool:
        labels = dict(pool.map(required, cases.items()))
    report = dict(protocol=PIN, control=payload["control"], cost=payload["cost"], input_hash=digest(encoded(payload["inputs"])),
                  label_hash=digest(encoded({k: v[2] for k, v in labels.items()})))
    for system in ("all", "ts", "hs", "otel-demo"):
        group = [k for k, (s, _) in cases.items() if system in ("all", s)]
        scores = {}
        for method in causal.METHODS:
            exact = hits = extras = leaders = ranked = named = unavailable = 0
            for k in group:
                allowed, optional, _ = labels[k]
                out = rows[k]["causal"][method]
                picked = set(out["selected"]) - (optional-allowed)
                matched = bool(allowed & picked)
                hits += matched
                extras += len(picked) - int(matched)
                exact += matched and len(picked) == 1
                ranked += out["leader"] is not None
                leaders += out["leader"] in allowed
                named += bool(out["selected"])
                unavailable += out["unavailable"]
            scores[method] = dict(exact=exact, hit=hits, named=named, unavailable=unavailable,
                                  extras=extras, micro_f1=2*hits/(len(group)+hits+extras),
                                  top1=leaders/len(group) if ranked else None)
        collective = {}
        for name in ("collective", "matched_single", "pooled_single", "mean", "best_individual",
                     "max_family", "role:displacement", "role:change", "role:persistence"):
            values = [r[name] for k in group for r in rows[k]["collective"]]
            collective[name] = stack.referral(values, payload["cuts"][name])
        report[system] = dict(n=len(group), causal=scores, collective=collective,
                              represented=sum(bool(labels[k][0] & set(rows[k]["channels"])) for k in group))
    save("transfer", __file__, pin, report)


if __name__ == "__main__":
    with threadpool_limits(limits=1):
        cases = roster()
        if sys.argv[1] == "fetch":
            with ThreadPoolExecutor(max_workers=3) as pool:
                list(pool.map(fetch, cases.items()))
        elif sys.argv[1] == "predict":
            predict(cases)
        else:
            grade(cases, sys.argv[1])
