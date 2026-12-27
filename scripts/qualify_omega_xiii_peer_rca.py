"""One prespecified, unsupervised role-independent metric candidate; no case labels in rank()."""

import argparse, collections, gzip, hashlib, json, math, statistics
from pathlib import Path
from scripts.run_titan_omega_xii_openrca import baro_repro, _record_ranking
from scripts.run_titan_omega_xi_openrca import _score_recs
from backend.evaluation.causal_rca_engine import rank_causal_case, CausalEngineConfig

M = statistics.median


def rank(candidates, series):
    by_metric = collections.defaultdict(dict)
    order = sorted(candidates, key=len, reverse=True)
    for col, (before, after) in series.items():
        service = next((x for x in order if col.startswith(x + "_")), None)
        if service is None or len(before) < 5 or len(after) < 5:
            continue
        kpi = col[len(service) + 1 :]
        base = M(before)
        z1 = M(after[: max(2, len(after) // 3)])
        z2 = M(after)
        noise = M([abs(x - base) for x in before])
        vol = M([abs(x - z2) for x in after])
        by_metric[kpi][service] = (noise, base, (z1 - base, z2 - base, vol - noise))
    per = collections.defaultdict(list)
    for peer in by_metric.values():
        if len(peer) < 2:
            continue
        typical_noise = M([v[0] for v in peer.values() if v[0] > 0] or [0])
        mag = M([abs(v[1]) for v in peer.values()])
        eps = max(1e-12, typical_noise * 0.2, mag * 0.005)
        vals = {
            s: [math.copysign(math.log1p(abs(x) / max(eps, n * 1.4826)), x) for x in ds]
            for s, (n, b, ds) in peer.items()
        }
        center = [M([v[d] for v in vals.values()]) for d in range(3)]
        for s, v in vals.items():
            # Local changes get more support than time-coincident shared shifts.
            points = [abs(x - center[i]) + 0.15 * abs(x) for i, x in enumerate(v)]
            per[s].append(max(points))

    def score(s):
        high = sorted(per[s], reverse=True)[:2]
        if not high:
            return -1
        return high[0] + (math.sqrt(high[0] * high[1]) if len(high) > 1 else 0)

    return sorted(candidates, key=lambda s: (-score(s), s))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--cache", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    options = parser.parse_args()
    p = options.cache
    with gzip.open(p, "rt") as f:
        zs = json.load(f)
    rows = collections.defaultdict(list)
    for c in zs:
        x, y = c["candidates"], c["series"]
        for method, ranking in [
            ("peer_relative", rank(x, y)),
            ("baro", baro_repro(x, y)),
        ]:
            rows[method].append(_record_ranking(c, ranking))
        for method, cfg in [
            ("v4", CausalEngineConfig.omega_xi_v4()),
            ("v5", CausalEngineConfig.omega_xii_v5()),
        ]:
            z = rank_causal_case(candidates=x, series_by_column=y, config=cfg)
            rows[method].append(
                _record_ranking(
                    c, z["ranking"], confidence=z["confidence"], abstain=z["abstain"]
                )
            )
    scores = {k: _score_recs(v) for k, v in rows.items()}
    print(
        {
            k: {n: v[n] for n in ("cases", "top1_hits", "top3", "mrr")}
            for k, v in scores.items()
        }
    )
    options.out.write_text(
        json.dumps(
            {
                "scores": scores,
                "case_ranks": {
                    name: [
                        {
                            "case_id": r["case_id"],
                            "rank": r["rank"],
                            "candidate_count": r["candidate_count"],
                        }
                        for r in records
                    ]
                    for name, records in rows.items()
                },
                "input_sha256": hashlib.file_digest(p.open("rb"), "sha256").hexdigest(),
                "script_sha256": hashlib.file_digest(
                    open(__file__, "rb"), "sha256"
                ).hexdigest(),
                "scope": "EXPOSED Bank1 16 cases, container metrics only, not qualification; no retraining or tuning",
            },
            sort_keys=True,
            indent=2,
        )
        + "\n"
    )
