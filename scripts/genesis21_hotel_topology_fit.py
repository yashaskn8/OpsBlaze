"""Calibrate a fixed conservative node-pressure cut on development healthy shams."""

import hashlib
import json
import sys
from pathlib import Path

import numpy as np
from scripts.genesis20_hotel_pressure_fit import private_layouts, train_group
from scripts.genesis21_hotel_topology import intervals, load_roster, raw_nodes, read


def fit(cache, manifest, output):
    _, keys = private_layouts(manifest)
    r = load_roster(cache)
    cuts = []
    for name, e in r.items():
        if "_healthy-pin-" not in name or train_group(name, keys) is None:
            continue
        _t, _n, a = raw_nodes(read(cache, e, "node"))
        k = a.shape[-1] // 2
        if k < 4:
            raise ValueError("missing sham segment")
        _, hi, _ = intervals(a[:, :, : k - 1], a[:, :, k + 1 :])
        cuts.append(float(hi.max()))
    if len(cuts) != 10 or not np.isfinite(cuts).all():
        raise ValueError("unavailable complete healthy calibration")
    payload = {
        "cut": max(3.0, max(cuts)),
        "calibration_count": len(cuts),
        "minimum_cut": 3.0,
        "method": "max healthy-sham upper robust envelope (not statistical coverage)",
        "source_sha256": hashlib.sha256(
            Path(__file__).with_name("genesis21_hotel_topology.py").read_bytes()
        ).hexdigest(),
    }
    output.write_text(json.dumps(payload, sort_keys=True, indent=2) + "\n")
    print(payload)


if __name__ == "__main__":
    fit(*[Path(x) for x in sys.argv[1:]])
