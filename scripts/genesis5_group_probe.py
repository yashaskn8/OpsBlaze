"""Transparent identifiability and high-dimensional resource diagnostics only."""
from hashlib import sha256
import json
from pathlib import Path
import platform
import time
import tracemalloc

import numpy as np

from scripts.genesis5_group_attribution import localize


def observational_equivalence():
    """Two distinct SCM interventions induce the same observable Gaussian law."""
    rho = .6
    cov = np.array([[1., rho], [rho, 1.]])
    move = np.array([2., 2.*rho])
    # Direction X->Y and the reverse both generate the same healthy and new
    # observed covariance. Their disturbance means differ under the shift.
    a = np.array([[1., 0.],[-rho, 1.]])
    b = np.array([[1., -rho],[0., 1.]])
    left, right = a@move, b@move
    left_cov, right_cov = a@cov@a.T, b@cov@b.T
    assert np.allclose(left_cov,np.diag(np.diag(left_cov)))
    assert np.allclose(right_cov,np.diag(np.diag(right_cov)))
    assert np.allclose(np.linalg.solve(a,left),np.linalg.solve(b,right))
    assert np.allclose(np.linalg.solve(a,left_cov)@np.linalg.inv(a.T),
                       np.linalg.solve(b,right_cov)@np.linalg.inv(b.T))
    assert len(np.flatnonzero(np.abs(left)>1e-12)) == 1
    assert len(np.flatnonzero(np.abs(right)>1e-12)) == 2
    return {"observational_covariance":cov.tolist(),"observational_mean_shift":move.tolist(),
            "compatible_disturbance_means_first":left.tolist(),
            "compatible_disturbance_means_second":right.tolist(),
            "different_root_cardinalities":True,
            "interpretation":"both models have identical observed distributions; graph-free exact sets not identifiable"}


def resource_probe():
    rng = np.random.default_rng(611)
    fit = rng.normal(size=(32,2,16,171))
    cal = rng.normal(size=(24,2,16,171))
    q = rng.normal(size=(2,16,171))
    groups = [i//6 for i in range(168)]+[-1,-1,-1]
    out = {}
    for name, enabled in (("marginal",False),("context",True)):
        localize(fit,cal,q,groups,use_context=enabled)
        wall, cpu = [], []
        for _ in range(5):
            t,u = time.perf_counter_ns(),time.process_time_ns()
            localize(fit,cal,q,groups,use_context=enabled)
            wall.append((time.perf_counter_ns()-t)/1e6)
            cpu.append((time.process_time_ns()-u)/1e6)
        tracemalloc.start()
        localize(fit,cal,q,groups,use_context=enabled)
        peak = tracemalloc.get_traced_memory()[1]
        tracemalloc.stop()
        out[name] = {"median_ms":float(np.median(wall)),"cpu_ms_5_calls":float(sum(cpu)),
                     "python_numpy_traced_peak_bytes":peak}
    return {"scope":"resource probe, not an accuracy population or production SLA",
            "fit_pairs":32,"calibration_pairs":24,"rows_per_phase":16,"channels":171,
            "context_channels":3,"observable_scope_count":28,"costs":out}


if __name__ == "__main__":
    import scripts.genesis5_group_attribution as implementation
    print(json.dumps({
        "classification":"development controls, not accuracy",
        "source_sha256":sha256(Path(implementation.__file__).read_bytes()).hexdigest(),
        "python":platform.python_version(),"numpy":np.__version__,
        "equivalence":observational_equivalence(),"resource":resource_probe(),
    },indent=2,sort_keys=True))
