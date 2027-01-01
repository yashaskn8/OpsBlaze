"""Matched exposed replay of the earlier 12 mixed-source controls, not unseen."""

from pathlib import Path
from collections import defaultdict
import argparse
import hashlib
import json
import time
import numpy as np
from scripts.genesis20_temporal import _lag_views, matched_hypotheses
from scripts.genesis20_temporal_hierarchy import prepare_paired, hierarchical_hypotheses
from scripts.genesis20_temporal_local import _dense
from scripts.genesis20_temporal_unified_eval import systems
from scripts.genesis24_temporal_corrected import corrected_hypotheses, _mean_proxy


def evaluate(path):
    rows = defaultdict(lambda: [0, 0, 0, 0, 0.0])
    changes = 0
    accepted = 0
    n = 0
    inp = hashlib.sha256()
    dig = {}

    def one(x, raw, a, b, t, poles):
        args = dict(
            timestamps=t,
            raw_timestamps=t,
            evidence_verified=True,
            declared_poles=poles,
            recurrence_verified=True,
        )
        pre = prepare_paired(x, raw, (0, 1), **args)
        h = _lag_views(
            np.column_stack([pre.values, _mean_proxy(a[:, None], b[:, None])]),
            t,
            1.0,
            8,
        )
        dense = set()
        for j in range(x.shape[1]):
            fit = _dense(h, 6, j)
            if fit is not None:
                dense.update(e for e in fit[0] if e[0] < x.shape[1])
        t0 = time.process_time()
        g = corrected_hypotheses(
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
            **args,
        )
        cpu = time.process_time() - t0
        return (
            {
                "A": matched_hypotheses(x, timestamps=t).edge_lags,
                "E": hierarchical_hypotheses(x, raw, (0, 1), **args).edge_lags,
                "mean_proxy_anchor": g.anchor,
                "mean_proxy_dense": frozenset(dense),
                "G": g.edge_lags,
            },
            g,
            cpu,
        )

    for x, raw, a, b, t, poles, y in systems():
        methods, r, cpu = one(x, raw, a, b, t, poles)
        n += 1
        accepted += int(r.status == "conditional_eiv_hypotheses_only")
        changes += len(r.changes)
        for arr in (x, raw, a, b, t):
            inp.update(arr.tobytes())
        for name, g in methods.items():
            vals = [
                int(g == y),
                len(g & y),
                len(g - y),
                len(y - g),
                cpu if name == "G" else 0.0,
            ]
            rows[name] = [a + b for a, b in zip(rows[name], vals, strict=True)]
            dig.setdefault(name, hashlib.sha256()).update(str(sorted(g)).encode())
        out = dict(
            scope="exposed prior 12 mixed-source controlled systems; timing only candidate G",
            n=n,
            columns=["exact", "tp", "fp", "fn", "G_cpu_s_only"],
            scores=dict(rows),
            admissible_variance_profiles=accepted,
            changed_targets=changes,
            source_sha256=hashlib.sha256(
                (Path(__file__).parent / "genesis24_temporal_corrected.py").read_bytes()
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
