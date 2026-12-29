"""Independent healthy trajectory falsification of whole-capture calibration only."""
import hashlib
import json
from pathlib import Path

import numpy as np

from scripts import genesis5_collective_calibration as q
from scripts.genesis5_collective_cost import candidate
from scripts.genesis5_collective_null import N, RHO, capture, interval

SEED = 781462
N_CAL = 99
PIN = "fecb391393bd937a76e27866eb004524d4ad7358b5c49d79cc6b98462b8d4f0c"
C2 = "5f7d5ed142f8897836a1187f77c8694ebd5e654dd19c696b8570b01b085b3af6"


def draw(rng, i, rho, design):
    x = capture(rng, rng.normal(size=(180,3)), rho)
    v = candidate(x[:120], x[120:])
    return q.Capture(f"cap{i}", f"grp{i}", i*180, (i+1)*180, v, design)


def result(k):
    return {"false_referrals": k,"healthy_total": N,"fraction": k/N,
            "wilson95_conditional_on_realized_calibration": interval(k)}


def main():
    for p,pin in (("genesis5_collective.py",PIN),("genesis5_collective_calibration.py",C2)):
        if hashlib.sha256(Path(__file__).with_name(p).read_bytes().replace(b"\r\n",b"\n")).hexdigest() != pin:
            raise ValueError("frozen source mismatch")
    # Source-profile metadata is intentionally identical in all simulations;
    # cross-regime comparison demonstrates why a supplied label alone is no proof.
    design = q.Design(PIN,"static simulated site","120s + 60s","both families observed")
    rng = np.random.default_rng(SEED)
    archives = {}
    for j,r in enumerate(RHO):
        archive = [draw(rng,j*2000+i,r,design) for i in range(N_CAL)]
        archives[r] = [q.ConfirmedNormal(c,c.end) for c in archive]
    out = {}
    for j,r in enumerate(RHO):
        counts = [0,0,0]
        for i in range(N):
            c = draw(rng,20000+j*2000+i,r,design)
            counts[0] += c.score >= .95
            # All units are independently simulated. No protected case or field data.
            counts[1] += q.qualify(c,archives[r],review_id="simulated-iid-groups")["referral"]
            counts[2] += q.qualify(c,archives[0.],review_id="purposeful-hidden-context-shift")["referral"]
        out[str(r)] = {key: result(k) for key,k in zip(("uncalibrated_blocks","matched_groups",
                                             "incorrectly_assumed_iid_groups"), counts, strict=True)}
    print(json.dumps({"seed":SEED,"fresh_simulation_only":True,"calibration_per_regime":N_CAL,
        "frozen_c1_sha256":PIN,"frozen_c2_sha256":C2,"results":out,
        "positive_examples":0,"incident_accuracy":None,"field_support":None,
        "note":"Conditional Wilson intervals reflect evaluation sampling given a fixed 99-group reference; not uncertainty over repeated calibration sets. Cross-regime arm intentionally violates exchangeability."},indent=2))


if __name__ == "__main__":
    main()
