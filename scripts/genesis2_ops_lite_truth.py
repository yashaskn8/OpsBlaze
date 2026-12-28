"""Custody-only post-freeze grading key projection; never call from inference."""

import argparse
import hashlib
import json
import re
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from scripts.genesis2_ops_lite_projection import pseudonym
from scripts.historical_evidence_io import read_source

REV = "581eba39d0bfd2d397eded6cd7cbe3303255521a"
URL = "https://huggingface.co/"


TREE_MAX = 500_000
LABEL_MAX = 64 * 1024
CASE_COMPONENT = r"[A-Za-z0-9][A-Za-z0-9._-]{0,199}"
TREE_ENDPOINT = re.compile(
    r"https://huggingface\.co/api/datasets/anon-ops/ops-lite/tree/"
    + REV
    + r"/cases/"
    + CASE_COMPONENT
)
LABEL_ENDPOINT = re.compile(
    r"https://huggingface\.co/datasets/anon-ops/ops-lite/resolve/"
    + REV
    + r"/cases/"
    + CASE_COMPONENT
    + r"/label\.json"
)


def read(url, limit):
    """Exact public dataset/revision endpoints, with bounded validated HTTPS redirects."""
    if not isinstance(url, str):
        raise TypeError("unsupported publisher endpoint")
    tree = TREE_ENDPOINT.fullmatch(url)
    label = LABEL_ENDPOINT.fullmatch(url)
    if not tree and not label:
        raise ValueError("unsupported publisher endpoint")
    if type(limit) is not int or not 1 <= limit <= (TREE_MAX if tree else LABEL_MAX):
        raise ValueError("publisher size bound")
    # Shared source client validates exact HTTPS origin and every redirect before
    # dispatch, response status, Content-Length and actual byte count.
    return read_source(url, agent="OpsBlazeResearch/1.0", timeout=30, limit=limit)


def parse_unique(raw):
    def no_duplicates(items):
        obj = {}
        for k, v in items:
            if k in obj:
                raise ValueError("duplicate JSON field")
            obj[k] = v
        return obj

    return json.loads(raw, object_pairs_hook=no_duplicates)


def label_entry(meta, path):
    if (
        not isinstance(meta, list)
        or len(meta) > 1000
        or any(not isinstance(e, dict) for e in meta)
    ):
        raise ValueError("invalid publisher tree schema")
    matches = [e for e in meta if e.get("path") == path + "label.json"]
    if len(matches) != 1:
        raise ValueError("missing or repeated publisher label")
    entry = matches[0]
    if (
        entry.get("type") != "file"
        or type(entry.get("size")) is not int
        or not 1 <= entry["size"] <= LABEL_MAX
        or not isinstance(entry.get("oid"), str)
        or not re.fullmatch(r"[0-9a-f]{40}", entry["oid"])
    ):
        raise ValueError("invalid publisher label metadata")
    return entry


def decode_label(raw):
    d = parse_unique(raw)

    def identifier(x):
        return (
            isinstance(x, str)
            and 0 < len(x) <= 512
            and all(ord(c) >= 32 and ord(c) != 127 for c in x)
        )

    if (
        not isinstance(d, dict)
        or type(d.get("process_applicable")) is not bool
        or not isinstance(d.get("faults"), list)
        or not 1 <= len(d["faults"]) <= 256
        or not isinstance(d.get("service_edges"), list)
        or len(d["service_edges"]) > 4096
    ):
        raise ValueError("invalid publisher label schema")
    for f in d["faults"]:
        if (
            not isinstance(f, dict)
            or not identifier(f.get("service"))
            or not identifier(f.get("chaos_type"))
            or f.get("role") not in {"required", "optional", "not_effective"}
            or not isinstance(f.get("also_accept", []), list)
            or len(f.get("also_accept", [])) > 256
            or not all(identifier(x) for x in f.get("also_accept", []))
        ):
            raise ValueError("invalid publisher fault schema")
    if any(
        not isinstance(e, list) or len(e) != 2 or not all(identifier(x) for x in e)
        for e in d["service_edges"]
    ):
        raise ValueError("invalid publisher edge schema")
    return d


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
        meta = parse_unique(
            read(
                URL
                + "api/datasets/anon-ops/ops-lite/tree/"
                + REV
                + "/"
                + path.rstrip("/"),
                500000,
            )
        )
        entry = label_entry(meta, path)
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
        d = decode_label(label)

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
