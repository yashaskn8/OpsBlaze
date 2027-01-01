"""Verify OpsBlaze Genesis XVIII's immutable projected input identities."""

import hashlib
import json
import sys
from pathlib import Path

PIN = "b2f6d3a5b6625aa8232ffcaaa67409a1bd2b4d0dfffe533948cc4124fcd6c434"


def validate(path):
    r = json.loads((path / "roster.json").read_text())
    canon = {}
    for n, e in r.items():
        if set(e) not in (
            {"alias", "labels", "cgroup", "pod"},
            {"alias", "labels", "cgroup", "metrics"},
        ):
            raise ValueError("unexpected member keys")
        canon[n] = {("metrics" if k == "pod" else k): v for k, v in e.items()}
        for k in ("labels", "cgroup", "pod" if "pod" in e else "metrics"):
            dest = path / f"{int(e['alias'])}.{k}"
            if hashlib.sha256(dest.read_bytes()).hexdigest() != e[k]:
                raise ValueError("member digest mismatch")
    digest = hashlib.sha256(json.dumps(canon, sort_keys=True).encode()).hexdigest()
    if digest != PIN:
        raise ValueError("published complete roster identity did not replay: " + digest)
    return digest


if __name__ == "__main__":
    print(validate(Path(sys.argv[1])))
