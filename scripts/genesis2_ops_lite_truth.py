"""Custody-only post-freeze grading key projection; never call from inference."""

import argparse
import hashlib
import json
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from scripts.genesis2_ops_lite_projection import pseudonym

REV = "581eba39d0bfd2d397eded6cd7cbe3303255521a"
URL = "https://huggingface.co/"


def read(url, limit):
    with urllib.request.urlopen(url, timeout=30) as response:
        data = response.read(limit + 1)
    if len(data) > limit:
        raise ValueError("publisher size bound")
    return data


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cache", type=Path)
    parser.add_argument("split", choices=["dev", "exposed_dev", "cal", "held"])
    parser.add_argument("predictions", type=Path)
    parser.add_argument("sha256")
    args = parser.parse_args()
    cache = args.cache
    raw = args.predictions.read_bytes()
    if hashlib.sha256(raw).hexdigest() != args.sha256:
        raise ValueError("prediction pin mismatch")
    pred = [json.loads(line) for line in raw.splitlines()]
    rows = [
        r
        for r in json.loads((cache / "ops2_roster.json").read_text())
        if r["split"] == args.split
    ]
    if len(pred) != len(rows) or {p["case_id"] for p in pred} != {
        r["id"] for r in rows
    }:
        raise ValueError("incomplete or foreign prediction roster")
    secret = (cache / "ops2_projection.secret").read_bytes()

    def one(r):
        path = "cases/" + r["case"] + "/"
        meta = json.loads(
            read(
                URL
                + "api/datasets/anon-ops/ops-lite/tree/"
                + REV
                + "/"
                + path.rstrip("/"),
                500000,
            )
        )
        entry = next(v for v in meta if v["path"] == path + "label.json")
        label = read(
            URL
            + "datasets/anon-ops/ops-lite/resolve/"
            + REV
            + "/"
            + path
            + "label.json",
            entry["size"],
        )
        blob_o = hashlib.sha1(
            b"blob " + str(len(label)).encode() + b"\0" + label, usedforsecurity=False
        ).hexdigest()
        if len(label) != entry["size"] or blob_o != entry["oid"]:
            raise ValueError("publisher key mismatch")
        d = json.loads(label)

        def service(s):
            return pseudonym(secret, "w1:" + r["id"] + ":service_name", s)

        return {
            "case_id": r["id"],
            "split": r["split"],
            "group": r["system"],
            "source_sha256": hashlib.sha256(label).hexdigest(),
            "faults": [
                {
                    "service": service(f["service"]),
                    "kind": f["chaos_type"],
                    "role": f["role"],
                    "also_accept": [service(x) for x in f.get("also_accept", [])],
                }
                for f in d["faults"]
            ],
            "edges": [[service(x), service(y)] for x, y in d["service_edges"]],
            "process_applicable": d["process_applicable"],
        }

    with ThreadPoolExecutor(max_workers=3) as executor:
        key = list(executor.map(one, rows))
    path = cache / ("ops2_key_" + args.split + ".json")
    path.write_text(json.dumps(key, separators=(",", ":"), sort_keys=True))
    path.chmod(0o600)
    print(args.split, len(key), hashlib.sha256(path.read_bytes()).hexdigest())


if __name__ == "__main__":
    main()
