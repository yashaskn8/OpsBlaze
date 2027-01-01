"""Disclosed matched mixed-source replay on the prior 12 control systems."""

from collections import defaultdict
from pathlib import Path
import argparse
import hashlib
import json
import time
import numpy as np
from scripts.genesis20_temporal import _clock_innovations, _lag_views
from scripts.genesis20_temporal_hierarchy import prepare_paired, hierarchical_hypotheses
from scripts.genesis20_temporal_local import _dense
from scripts.genesis20_temporal_unified_eval import systems
from scripts.genesis24_temporal_corrected import _mean_proxy
from scripts.genesis29_temporal_joint_sparse import joint_sparse_hypotheses


def evaluate(path):
    totals = defaultdict(lambda: [0, 0, 0, 0, 0.0])
    dig = {}
    statuses = defaultdict(int)
    inp = hashlib.sha256()
    n = 0
    missing = 0
    for x, raw, a, b, t, poles, truth in systems():
        kw = dict(
            timestamps=t,
            raw_timestamps=t,
            evidence_verified=True,
            declared_poles=poles,
            recurrence_verified=True,
        )
        p = prepare_paired(x, raw, (0, 1), **kw)
        h = _lag_views(
            np.column_stack([p.values, _mean_proxy(a[:, None], b[:, None])]), t, 1.0, 8
        )
        anchor = frozenset(
            g for g in _clock_innovations(h, 6) if max(g[0], g[1]) < x.shape[1]
        )
        dense = set()
        for j in range(x.shape[1]):
            fit = _dense(h, 6, j)
            if fit is not None:
                dense.update(e for e in fit[0] if e[0] < x.shape[1])
            else:
                dense.update(e for e in anchor if e[1] == j)
        pt = time.process_time()
        r = joint_sparse_hypotheses(
            x,
            a,
            b,
            view_a_timestamps=t,
            view_b_timestamps=t,
            raw=raw,
            channel=(0, 1),
            replicate_scope_verified=True,
            state_scope_verified=True,
            noninformative_missingness=True,
            white_errors_verified=True,
            gaussian_ar_scope_verified=True,
            **kw,
        )
        sec = time.process_time() - pt
        methods = {
            "E": hierarchical_hypotheses(x, raw, (0, 1), **kw).edge_lags,
            "mean_proxy": anchor,
            "dense_mean_proxy": frozenset(dense),
            "J": r.edge_lags,
        }
        n += 1
        missing += sum(r.latent_missing_counts)
        statuses[r.status] += 1
        for v in (x, raw, a, b, t):
            inp.update(v.tobytes())
        for name, g in methods.items():
            row = [
                int(g == truth),
                len(g & truth),
                len(g - truth),
                len(truth - g),
                sec if name == "J" else 0.0,
            ]
            totals[name] = [a + b for a, b in zip(totals[name], row, strict=True)]
            dig.setdefault(name, hashlib.sha256()).update(str(sorted(g)).encode())
        d = dict(
            scope="disclosed authored prior mixed-source controls; timing only J",
            n=n,
            columns=["exact", "tp", "fp", "fn", "J_cpu_s_only"],
            scores=dict(totals),
            statuses=dict(statuses),
            unknown_physical_entries=missing,
            source_sha256=hashlib.sha256(
                (
                    Path(__file__).parent / "genesis29_temporal_joint_sparse.py"
                ).read_bytes()
            ).hexdigest(),
            input_sha256=inp.hexdigest(),
            prediction_sha256={k: v.hexdigest() for k, v in dig.items()},
        )
        path.write_text(json.dumps(d, indent=2) + "\n")
    return d


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("path", type=Path)
    evaluate(p.parse_args().path)
