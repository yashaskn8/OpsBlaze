"""Run from OpsBlaze root with ./scripts/genesis18_hotel.py available (PYTHONPATH).
The integrity pass hashes all members; no withheld labels are decoded or used to fit.
"""

import hashlib
import itertools
import json
import sys
import warnings
from pathlib import Path

import numpy as np
from scripts import genesis18_hotel as incumbent
from scripts import genesis20_hotel_pressure as candidate


def private_layouts(path):
    """Read the evaluator's pre-frozen development groups; never print their names."""
    if path.stat().st_size > 32768:
        raise ValueError("layout manifest too large")
    groups = json.loads(path.read_text())
    if (
        not isinstance(groups, list)
        or len(groups) != 10
        or not all(isinstance(g, str) and 0 < len(g) < 300 for g in groups)
        or len(set(groups)) != len(groups)
    ):
        raise ValueError("expected 10 distinct privately assigned development groups")
    key = {}
    for g in groups:
        members = g.split("+")
        if (
            not 1 <= len(members) <= 2
            or any(
                not s or not all(c.isalnum() or c == "-" for c in s) for s in members
            )
            or len(set(members)) != len(members)
        ):
            raise ValueError("invalid development layout")
        for perm in itertools.permutations(members):
            alias = "-".join(perm)
            if alias in key and key[alias] != g:
                raise ValueError("ambiguous layout assignment")
            key[alias] = g
    return tuple(groups), key


def data(cache, e, k):
    b = (cache / f"{e['alias']}.{k}").read_bytes()
    if hashlib.sha256(b).hexdigest() != e[k]:
        raise ValueError("member changed")
    return b.decode()


def source(cache):
    from scripts.genesis20_hotel_verify_source import validate

    validate(cache)  # Supports existing XVIII cache or bounded-stream projection.
    roster = json.loads((cache / "roster.json").read_text())
    if len(roster) != 222:
        raise ValueError("incomplete population")
    start = next(e for n, e in roster.items() if n.endswith("_healthy-baseline"))
    raw = incumbent.counters(data(cache, start, "cgroup"))
    names = sorted({s for s, _ in raw})
    if len(names) != 22 or tuple(incumbent.FEATURES) != candidate.FEATURES:
        raise ValueError("wrong source schema")
    return roster, names, incumbent.array(raw, names)


def train_group(folder, keys):
    tail = folder.partition("_")[2]
    if tail.startswith("healthy-pin-"):
        return keys.get(tail[len("healthy-pin-") :])
    target = tail.partition("-")[2]
    return keys.get(target)


def run(cache, manifest, model):
    groups, keys = private_layouts(manifest)
    roster, names, ref = source(cache)
    rows = []
    for folder, e in roster.items():
        group = train_group(folder, keys)
        if group is None:
            continue
        lab = json.loads(data(cache, e, "labels"))
        if lab["kind"] not in ("healthy", "stress"):
            raise ValueError("invalid trial")
        truth = (
            set(lab.get("target_services", [])) if lab["kind"] == "stress" else set()
        )
        if truth and truth != set(group.split("+")):
            raise ValueError("ambiguous group")
        y = np.array([s in truth for s in names])
        x = incumbent.array(incumbent.counters(data(cache, e, "cgroup")), names)
        m, v, _hand = candidate.features(ref, x)
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", RuntimeWarning)
            base = incumbent.diagnose(ref, x)["joint"]
            selected = incumbent.select(base)
        rows.append((m, v, y, group, base, selected))
    if sum(r[2].any() for r in rows) != 100 or len(rows) != 110:
        raise ValueError(f"incomplete development assignment: {len(rows)}")
    # Group cross-fit using the grouping key for isolation only; never a feature.
    held = []
    for g in groups:
        w = candidate.fit([r[:4] for r in rows if r[3] != g])
        held.extend(
            (candidate.score(m, v, w), y, idxs)
            for m, v, y, group, _, idxs in rows
            if group == g
        )
    null_budget = sum(bool(idxs) for _, y, idxs in held if not y.any())

    def objective(t):
        exact = f1 = false = 0
        for s, y, _ in held:
            got = candidate.select(s, t)
            if y.any():
                exact += int(np.array_equal(got, y))
                f1 += 2 * np.count_nonzero(y & got) / (got.sum() + y.sum())
            else:
                false += int(got.any())
        return (false <= null_budget, exact, round(float(f1), 8), -false, t)

    pooled = np.concatenate([s[np.isfinite(s)] for s, y, _ in held])
    grid = np.unique(
        np.r_[
            np.quantile(pooled, np.arange(51) / 50), np.nextafter(pooled.max(), np.inf)
        ]
    )
    _rank, ex, _f1, negfa, t = max(objective(float(c)) for c in grid)
    w = candidate.fit([r[:4] for r in rows])
    payload = {
        "features": list(candidate.FEATURES),
        "weights": w.tolist(),
        "threshold": t,
        "protocol_sha256": "e36392cbd235980ddec16cfe66d786b27e7975c09e100cb81207737713968fab",
        "training_layout_count": len(groups),
        "training_windows": len(rows),
        "oof_selection_only": {
            "exact": ex,
            "stressed": 100,
            "false_alarms": -negfa,
            "healthy": 10,
            "incumbent_healthy_false_alarms": null_budget,
        },
        "candidate_sha256": hashlib.sha256(
            Path(candidate.__file__).read_bytes()
        ).hexdigest(),
    }
    model.write_text(json.dumps(payload, sort_keys=True, indent=2) + "\n")
    print(json.dumps(payload["oof_selection_only"], sort_keys=True), flush=True)


if __name__ == "__main__":
    run(Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3]))
