"""Can the C1 score ever trigger the C2 threshold? Audit calibration only."""
import json
from dataclasses import replace

import numpy as np

from scripts import genesis5_collective as w
from scripts import genesis5_collective_calibration as q
from scripts import genesis5_collective_group_study as e


def study():
    rng = np.random.default_rng(e.SEED)
    design = q.Design(e.PIN, "static simulated site", "120s + 60s", "both families observed")
    maximum = w._at(np.array([-np.log(1/len(w.ALLOCATIONS))]))
    out = {}
    for j, rho in enumerate(e.RHO):
        archive = [e.draw(rng, j*2000+i, rho, design) for i in range(e.N_CAL)]
        probe = replace(archive[-1], capture_id="new", dependence_group="new",
                        start=20000*180, end=20001*180, score=maximum)
        r = q.qualify(probe, [q.ConfirmedNormal(c,c.end) for c in archive],
                      review_id="mechanical-upper-bound")
        out[str(rho)] = {"attainable_score_ceiling": maximum,
                         "calibration_at_ceiling": sum(c.score >= maximum for c in archive),
                         "best_attainable_rank": [r["numerator"],r["denominator"]],
                         "can_ever_refer": r["referral"]}
    return out


if __name__ == "__main__":
    print(json.dumps(study(), indent=2, allow_nan=False))
