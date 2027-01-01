import hashlib
import json
import sys
from pathlib import Path

from scripts.genesis20_hotel_calibrated import calibration, raw_window, reference, sham
from scripts.genesis20_hotel_joint import fit, hypotheses
from scripts.genesis20_hotel_pressure_fit import (
    data,
    private_layouts,
    source,
    train_group,
)


def run(cache, manifest, base, output):
    _groups, keys = private_layouts(manifest)
    roster, names, _ = source(cache)
    events = calibration(cache, roster, names)
    payload = json.loads(base.read_text())
    w = payload["weights"]
    rows = []
    audit = {"healthy": 0, "stress": 0, "incomplete_healthy": 0, "incomplete_stress": 0}
    for name, e in roster.items():
        g = train_group(name, keys)
        if g is None:
            continue
        healthy = "_healthy-" in name
        t, x = raw_window(cache, e, names)
        ref, x = sham(x) if healthy else (reference(events, t[0]), x)
        label = json.loads(data(cache, e, "labels"))
        y = (
            ()
            if healthy
            else tuple(sorted(names.index(t) for t in label["target_services"]))
        )
        audit["healthy" if healthy else "stress"] += 1
        if (a := hypotheses(ref, x, w)) is None:
            audit["incomplete_healthy" if healthy else "incomplete_stress"] += 1
            continue
        hs, table = a
        rows.append((table, hs.index(y), g))
    if audit["healthy"] != 10 or audit["stress"] != 100:
        raise ValueError("missing development assignment")
    v = fit(rows)
    result = {
        "weights": v.tolist(),
        "base_model_hash": hashlib.sha256(base.read_bytes()).hexdigest(),
        "protocol_sha256": "3c64a33a3143f2b5e3bbb6716d95d05c89cd5a16eb0d53163b1a4a13e3ffa332",
        "scope": "Frozen B unary ranking + finite null/single/pair hypotheses, independently replayed only on prior exposed holdback",
        "development_population": audit,
    }
    output.write_text(json.dumps(result, sort_keys=True, indent=2) + "\n")
    print(json.dumps(audit), flush=True)


if __name__ == "__main__":
    run(*[Path(x) for x in sys.argv[1:]])
