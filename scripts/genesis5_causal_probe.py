"""Run transparent algebra/transport probes, not a held accuracy benchmark."""
from hashlib import sha256
from pathlib import Path
import json
import platform
import sys
import time
import tracemalloc

import numpy as np

from scripts import genesis4_causal as iv, genesis5_causal as v


def main(qualification):
    published = "1bc69be644b5208379a9849c58d382093e0a4ac4a791ab8267a27de0c87915d2"
    corrected = "1fdf886b7a450dbdea8a5ac9702de09fa1d399d1bbc8597526794f94077fa515"
    allowed = {"published": published, "corrected": corrected}
    if qualification not in allowed or sha256(Path(iv.__file__).read_bytes()).hexdigest() != allowed[qualification]:
        raise ValueError("incorrect comparator source")
    r = np.random.default_rng(17)
    fit = r.normal(size=(500, 3))
    cal = r.normal(size=(45, 24, 3))
    obs = r.normal(size=(24, 3))
    obs[:, 1:] += 7
    graphs = (((1, 2),), ((2, 0),))
    methods = ({"iv_published": iv.localize, "v_joint_repair": v.localize}
               if qualification == "published" else {"iv_parent_scope_corrected": iv.localize})
    outcomes = {}
    for name, fn in methods.items():
        result = fn(fit, cal, obs, graphs)
        tic = time.process_time_ns()
        times = []
        for _ in range(15):
            t0 = time.perf_counter_ns()
            fn(fit, cal, obs, graphs)
            times.append((time.perf_counter_ns()-t0)/1e6)
        cpu = (time.process_time_ns()-tic)/1e6
        tracemalloc.start()
        fn(fit, cal, obs, graphs)
        peak = tracemalloc.get_traced_memory()[1]
        tracemalloc.stop()
        outcomes[name] = dict(selected=result.selected, ambiguous=result.ambiguous,
                              complete=result.complete, alternatives=result.alternatives,
                              fifteen_calls_cpu_ms=round(cpu,3),
                              wall_median_ms=round(np.median(times),3),
                              wall_p95_ms=round(np.quantile(times,.95),3),
                              traced_peak_bytes=peak)
    if qualification == "published":
        assert outcomes["iv_published"]["complete"]
        assert outcomes["iv_published"]["selected"] == (1, 2)
        assert 2 in outcomes["v_joint_repair"]["ambiguous"]
    else:
        assert outcomes["iv_parent_scope_corrected"]["selected"] == (1,)
        assert not outcomes["iv_parent_scope_corrected"]["complete"]
    return dict(classification="DETERMINISTIC_DEVELOPMENT_CONTROL_ONLY",
                baseline="345862b71dda4c760470af1fec85cd2e8d328e14",
                input="seed17, iid Gaussian n500,d3,cal45x24 and obs24, shift +7 columns1,2",
                alternatives="(1->2) and (2->0), not true causal graphs",
                decision="out-of-reference parent makes node 2 unsupported under one proposed orientation",
                python=platform.python_version(), numpy=np.__version__,
                runtime="single BLAS thread, shared host; no timing precision guarantee",
                outcomes=outcomes)


if __name__ == "__main__":
    print(json.dumps(main(sys.argv[1]), indent=2, sort_keys=True))
