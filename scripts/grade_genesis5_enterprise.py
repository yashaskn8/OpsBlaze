"""Withdrawn Genesis V enterprise study. Deliberately provides no label reader."""

import argparse
import json
import time
from pathlib import Path


from scripts.grade_genesis5_causal import load
from scripts.grade_genesis5_custody import FILES, V, roster, sha
from scripts.grade_iv import encoded

W3 = "fecb391393bd937a76e27866eb004524d4ad7358b5c49d79cc6b98462b8d4f0c"
FREEZE = "d85971cc3395d97736aaa8eae22fefd803b4d191e92293a1be745820ce2cc2f9"
GROUPS = ("hs", "ts")


def predict(a):
    if sha((V / "w6_custody_freeze.json").read_bytes()) != FREEZE:
        raise ValueError("freeze mismatch")
    r = roster(a.custody)
    w1 = load(a.w1, a.w1pin, "enterprise_frozen")
    w3 = load(a.w3, W3, "collective_frozen")
    inventory = json.loads((V / "w6_enterprise_input.json").read_bytes())
    out = {}
    rows = sum(r.values(), [])
    if set(inventory) != {t for t, n in rows} or len(rows) != 16:
        raise ValueError("telemetry not complete")
    cpu_total = {}

    def timed(name, fn, *args, **kwargs):
        c = time.process_time()
        value = fn(*args, **kwargs)
        cpu_total[name] = cpu_total.get(name, 0) + time.process_time() - c
        return value

    for token, _ in rows:

        def read(file):
            if file not in FILES:
                raise ValueError("file outside feature allowlist")
            pin = inventory[token][file]
            if pin is None:
                return None
            b = (a.custody / token / file).read_bytes()
            if sha(b) != pin["sha256"]:
                raise ValueError("input pin")
            return b

        full = json.loads(read("env.json"))
        env = {
            k: full[k]
            for k in ("NORMAL_START", "NORMAL_END", "ABNORMAL_START", "ABNORMAL_END")
        }
        p, stack = timed("project", w1.project, token, env, read)
        if stack.shape != (240, 6):
            raise ValueError("incorrect collective shape")
        causal = timed("rca_all", w1.score_panels, p)
        windows = []
        for q in (stack[120:180], stack[180:240]):
            sci = timed("collective_all", w3.score, stack[:120], q)
            nat = timed("native", w3.native, q)
            if any(v is not None and type(v) is not bool for v in nat.values()):
                raise ValueError("typed native contracts")
            windows.append(
                {
                    **sci["scores"],
                    **{
                        k: (float(v) if v is not None else None) for k, v in nat.items()
                    },
                }
            )
        out[token] = dict(rca=causal, collective=windows)
    raw = encoded(
        dict(
            predictions=out,
            input_sha256=sha((V / "w6_enterprise_input.json").read_bytes()),
            w1=a.w1pin,
            w3=W3,
            compute_cpu_s=cpu_total,
        )
    )
    with (a.custody / "joint.json").open("xb") as f:
        f.write(raw)
    print(sha(raw))


def verify_roster_admission(custody):
    # Pre-key audit: the later recovery receipt explicitly supersedes IV's 117-case ledger.
    # The additional 44 identities were lost in a VM reset. Never let default "grade"
    # silently open labels for this study, even if all source captures later become available.
    raw = (custody / "manifest.jsonl").read_bytes()
    if sha(raw) != "b73137ea8daf0e86b7728250d32a48c3334a70f07a0e0028917d31c62d988a0e":
        raise ValueError("source change")
    preview = {
        sha(json.loads(line)["name"].encode()) for line in raw.splitlines()[:100]
    }
    selected = {t for rows in roster(custody).values() for t, _ in rows}
    if selected & preview:
        raise ValueError("withdrawn roster: overlap with public preview")
    raise ValueError(
        "44-case recovery roster not reconstructible; require a new protocol"
    )


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("mode", choices=("predict", "grade"))
    p.add_argument("custody", type=Path)
    p.add_argument("--w1", type=Path)
    p.add_argument("--w3", type=Path)
    p.add_argument("--w1pin")
    a = p.parse_args()
    verify_roster_admission(a.custody)  # Do not score the withdrawn cohort.
    if a.mode == "predict":
        predict(a)
