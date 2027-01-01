"""Separate changed-energy calibration arm; compare equal measurement count."""
from collections import Counter
from dataclasses import replace
import json
import random

from .genesis33_transfer_matrix_lab import evaluate,plan,rows


def run(seed=33991,n=12):
    counts={}
    for error in (2,3):
        for amplitude in (4,8):
            p=plan(False)
            p=replace(p,stimuli=tuple(tuple(amplitude if i==j else 0 for i in range(len(p.nodes)))
                                      for j in range(len(p.nodes))))
            rng=random.Random(seed+error);c=Counter()
            c["n"]=n;c["output_interval_width"]=2*error;c["stimulus_amplitude"]=amplitude
            c["per_panel_scalar_input_monitors"]=len(p.nodes)**2
            c["per_panel_paired_output_contrasts"]=len(p.nodes)**2
            c["squared_stimulus_energy"]=sum(x*x for col in p.stimuli for x in col)
            for _ in range(n):
                i=rng.randrange(len(p.graphs));w=tuple(rng.choice(p.gains) for _ in p.graphs[i])
                jitter=tuple(tuple(rng.randint(-error,error) for _ in p.nodes) for _ in p.stimuli)
                r=rows(p,p.graphs[i],w,error,jitter)
                q=evaluate(p,r);ref=evaluate(p,r,"exhaustive")
                c["same_information_exact_agreement"]+=q.assignments==ref.assignments
                c["unique_graph"]+=q.graph_ids==(i,)
                c["unique_assignment"]+=q.assignments==((i,w),)
                c["truth_excluded"]+=(i,w) not in q.assignments
                c["causal_certified"]+=q.causal_certified
                c["exact_replays"]+=q.assignments_examined
                c["exhaustive_replays"]+=ref.assignments_examined
            counts[f"error_{error}_amplitude_{amplitude}"]=dict(c)
    return counts


if __name__=="__main__":
    print(json.dumps(run(),indent=2,sort_keys=True))
