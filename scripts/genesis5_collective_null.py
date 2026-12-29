"""Predeclared stationary scientific falsifier, not an incident benchmark."""
import json
import math

import numpy as np

from scripts.genesis5_collective import score

RHO = (0., .5, .9, .98)
N = 300
SEED = 6142972
METHODS = ("candidate", "matched_single", "max_family", "mean_family", "simple_max")


def interval(k):
    z, n = 1.959963984540054, N
    p = k/n
    center = (p + z*z/(2*n)) / (1+z*z/n)
    width = z*math.sqrt(p*(1-p)/n + z*z/(4*n*n)) / (1+z*z/n)
    return [center-width, center+width]


def capture(rng, innovations, rho):
    # Common load plus source-specific load; exactly stationary at sample 0.
    state = innovations.copy()
    for i in range(1,len(state)):
        state[i] = rho*state[i-1] + math.sqrt(1-rho*rho)*innovations[i]
    x = np.zeros((180,6))
    for i,(n,e,k) in enumerate(((0,1,4),(2,3,5))):
        z = math.sqrt(.75)*state[:,0] + .5*state[:,1+i]
        x[:,n] = rng.poisson((20+10*i)*np.exp(.6*z-.18))
        x[:,k] = rng.binomial(x[:,n].astype(int),.8)
        x[:,e] = rng.binomial(x[:,k].astype(int),.04)
    return x


def study():
    rng = np.random.default_rng(SEED)
    out = {str(r): {m: 0 for m in METHODS} for r in RHO}
    for _ in range(N):
        innovations = rng.normal(size=(180,3))
        for r in RHO:
            x = capture(rng, innovations, r)
            s = score(x[:120], x[120:])["scores"]
            for m in METHODS:
                out[str(r)][m] += int(s[m] is not None and s[m] >= .95)
    return {"design": "all-normal simulation: 300 independent stationary runs per arm, matched inputs across methods; synchronized randomizations need not be exchangeable under serial dependence",
            "roles": "read-only scoring; entirely separate from protected real data",
            "seed": SEED, "runs_per_rho": N,
            "results": {r: {m: {"false_referrals": k, "fraction": k/N,
                                "wilson95_over_independent_runs": interval(k)}
                            for m,k in arms.items()} for r,arms in out.items()}}


if __name__ == "__main__":
    print(json.dumps(study(),indent=2,allow_nan=False))
