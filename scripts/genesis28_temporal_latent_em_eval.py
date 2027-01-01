"""Disclosed matched replay of prior 12 mixed-source controlled systems."""

import argparse
from collections import defaultdict
import hashlib
import json
from pathlib import Path
import time
import numpy as np
from scripts.genesis20_temporal import _clock_innovations, _lag_views
from scripts.genesis20_temporal_hierarchy import hierarchical_hypotheses, prepare_paired
from scripts.genesis20_temporal_local import _dense
from scripts.genesis20_temporal_unified_eval import systems
from scripts.genesis24_temporal_corrected import _mean_proxy, corrected_hypotheses
from scripts.genesis28_temporal_latent_em import latent_em_hypotheses


def _case(x, raw, a, b, t, poles):
    kw = dict(
        timestamps=t,
        raw_timestamps=t,
        evidence_verified=True,
        declared_poles=poles,
        recurrence_verified=True,
    )
    pre = prepare_paired(x, raw, (0, 1), **kw)
    h = _lag_views(
        np.column_stack([pre.values, _mean_proxy(a[:, None], b[:, None])]), t, 1.0, 8
    )
    anchor = frozenset(
        e for e in _clock_innovations(h, 6) if max(e[0], e[1]) < x.shape[1]
    )
    dense = set()
    for j in range(x.shape[1]):
        local = _dense(h, 6, j)
        if local is not None:
            dense.update(e for e in local[0] if e[0] < x.shape[1])
        else:
            dense.update(e for e in anchor if e[1] == j)
    scope = dict(
        replicate_scope_verified=True,
        state_scope_verified=True,
        noninformative_missingness=True,
        white_errors_verified=True,
    )
    methods = {
        "E": lambda: hierarchical_hypotheses(x, raw, (0, 1), **kw).edge_lags,
        "mean_proxy_anchor": lambda: anchor,
        "mean_proxy_dense": lambda: frozenset(dense),
        "G": lambda: corrected_hypotheses(
            x,
            a,
            b,
            view_a_timestamps=t,
            view_b_timestamps=t,
            raw=raw,
            channel=(0, 1),
            **scope,
            **kw,
        ).edge_lags,
        "H": lambda: latent_em_hypotheses(
            x,
            a,
            b,
            view_a_timestamps=t,
            view_b_timestamps=t,
            raw=raw,
            channel=(0, 1),
            gaussian_ar_scope_verified=True,
            **scope,
            **kw,
        ),
    }
    output = {}
    latencies = {}
    detail = None
    for name, fn in methods.items():
        pt = time.process_time()
        r = fn()
        latencies[name] = time.process_time() - pt
        if name == "H":
            detail = r
            output[name] = r.edge_lags
        else:
            output[name] = r
    return output, latencies, detail


def evaluate(path):
    rows = defaultdict(lambda: [0, 0, 0, 0, 0.0])
    statuses = defaultdict(int)
    inp = hashlib.sha256()
    dig = {}
    n = 0
    for x, raw, a, b, t, poles, y in systems():
        methods, latencies, r = _case(x, raw, a, b, t, poles)
        n += 1
        statuses[r.status] += 1
        for arr in (x, raw, a, b, t):
            inp.update(arr.tobytes())
        for name, g in methods.items():
            vals = [int(g == y), len(g & y), len(g - y), len(y - g), latencies[name]]
            rows[name] = [p + q for p, q in zip(rows[name], vals, strict=True)]
            dig.setdefault(name, hashlib.sha256()).update(str(sorted(g)).encode())
        out = dict(
            scope="disclosed prior mixed-source controls only",
            n=n,
            columns=["exact", "tp", "fp", "fn", "cpu_s"],
            scores=dict(rows),
            statuses=dict(statuses),
            source_sha256=hashlib.sha256(
                (Path(__file__).parent / "genesis28_temporal_latent_em.py").read_bytes()
            ).hexdigest(),
            input_sha256=inp.hexdigest(),
            prediction_sha256={k: v.hexdigest() for k, v in dig.items()},
        )
        path.write_text(json.dumps(out, indent=2) + "\n")
    return out


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("path", type=Path)
    evaluate(p.parse_args().path)
