"""Optional exact historical comparison. Requires original hash-pinned OpenStack archive.

Use only an already authorized copy at .venv/g4/stack.zip. The experiment must
stay explicitly unavailable if absent; never substitute the newly defined max arm.
"""
import json
from pathlib import Path

import numpy as np


def fit_exposed_archive():
    from scripts import grade_iv_stack as iv

    captures = iv.project()  # original source and archive checks, before parsing
    windows = [iv.window(x[:60], trial) for x in captures[:44]
               for trial in (x[60:120], x[120:180])]
    model = iv.fusion.fit(windows[:64], [0, 1]*32, np.repeat(np.arange(32), 2))
    cal = [model.score(w) for w in windows[64:]]
    controls = ("collective", "matched_single", "max_family", "mean", "best_individual",
                "pooled_single", "role:displacement", "role:persistence", "role:change")
    cutoffs = {k: iv.cutoff([r[k] for r in cal]) for k in controls}
    original = json.loads(Path("docs/engineering/titan_genesis_iv/collective.json").read_bytes())
    published = original["results"]["methods"]
    if any(abs(v-published[k]["cutoff"]) > 1e-10 for k,v in cutoffs.items()):
        raise ValueError("cannot reproduce original calibration gates")
    return model, cutoffs


def score(model, ref, observed):
    from scripts.grade_iv_transfer import transfer_window

    # Fresh six-column projection: the first four are the historical channels.
    # Use the final 60 conditioning seconds as required by the unchanged adapter.
    ref, observed = np.asarray(ref), np.asarray(observed)
    if ref.shape != (120, 6) or observed.shape != (60, 6):
        raise ValueError("expected 120s context and 60s decision with six channels")
    return model.score(transfer_window(ref[-60:, :4], observed[:, :4]))
