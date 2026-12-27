"""Independently validate, seal and adjudicate two disjoint full-machine triplets."""

import argparse
import functools
import hashlib
import io
import json
import operator
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np

from scripts.adjudicate_smd_transfer_manifest import blob_digest
from scripts.score_smd_subspace_pairs import score_pairs
from scripts.score_smd_temporal_transfer import exact_cluster_interval

PIN = "c32db9a273886314ca92bf592e1888a8b19f472758a6385e45c8214690318c11"
PROTOCOL = "dcad209202e0c2b93cffd59c30d2fdf1e47021f7723085b8f951567808fd7936"
REV = "7fb0e0acf89ea49908896bcc9f9e80fcfff6baf4"
COHORT = {
    "dev": [f"machine-{i}-6" for i in (1, 2, 3)],
    "replication": [f"machine-{i}-7" for i in (1, 2, 3)],
}


def dig(b):
    return hashlib.sha256(b).hexdigest()


def git(repo, *args):
    return subprocess.check_output(["git", "-C", str(repo), *args], timeout=120)


def group_scores(tmp, pins, ids):
    ren = ("marginal", "isolation_forest")
    out = score_pairs(tmp, tmp, pins, machine_ids=ids, methods=ren)
    alias = {
        "machines": {
            k: {"marginal": v[ren[0]], "conditioned": v[ren[1]]}
            for k, v in out["machines"].items()
        }
    }
    out["paired_machine_bootstrap"] = exact_cluster_interval(alias)
    delays = []
    counts = {"neither": 0, "marginal_only": 0, "forest_only": 0, "both": 0}
    for machine in ids:
        labels = np.loadtxt(tmp / (machine + ".txt")).astype(bool)
        fs = np.load(tmp / (machine + ".npy"), allow_pickle=False)[:, 2:].astype(bool)
        st = fs & ~np.r_[np.zeros((1, 2), bool), fs[:-1]]
        for j, m in enumerate(ren):
            allstarts = int(st[:, j].sum())
            ss = int(fs[:, j].sum())
            end = np.flatnonzero(fs[:, j] & ~np.r_[fs[1:, j], False])
            dwell = end - np.flatnonzero(st[:, j]) + 1
            stats = out["machines"][machine][m]
            stats["all_alert_starts"] = allstarts
            stats["alert_samples"] = ss
            stats["p95_dwell_samples"] = (
                float(np.percentile(dwell, 95)) if len(dwell) else None
            )
        on = np.flatnonzero(labels & ~np.r_[False, labels[:-1]])
        off = np.flatnonzero(labels & ~np.r_[labels[1:], False])
        for a, b in zip(on, off, strict=True):
            a0, a1 = [np.flatnonzero(st[a : b + 1, i]) for i in (0, 1)]
            case = (
                "both"
                if len(a0) and len(a1)
                else "marginal_only"
                if len(a0)
                else "forest_only"
                if len(a1)
                else "neither"
            )
            counts[case] += 1
            if case == "both":
                delays.append(int(a1[0]) - int(a0[0]))
    out["new_start_paired_events"] = counts
    out["median_delay_delta_common_hits_samples"] = (
        float(np.median(delays)) if delays else None
    )
    for m in ren:
        r = out["summary"][m]
        r["all_alert_starts"] = sum(
            out["machines"][k][m]["all_alert_starts"] for k in ids
        )
        total = sum(out["machines"][k][m]["alert_samples"] for k in ids)
        r["mean_dwell_samples"] = (
            total / r["all_alert_starts"] if r["all_alert_starts"] else None
        )
        r["false_starts_per_1000_samples"] = (
            1000
            * r["false_starts_outside_truth"]
            / sum(r[k] for k in ("tp", "fp", "tn", "fn"))
        )
    return out


def adjudicate(repository, inputs, pred, manifest, specfile):
    raw = manifest.read_bytes()
    specraw = specfile.read_bytes()
    if dig(raw) != PIN or dig(specraw) != PROTOCOL:
        raise ValueError("unsealed prediction or protocol")
    m = json.loads(raw)
    spec = json.loads(specraw)
    names = functools.reduce(operator.iadd, COHORT.values(), [])
    if (
        m["splits"] != COHORT
        or set(m["machines"]) != set(names)
        or m["spec_sha256"] != PROTOCOL
        or m["revision"] != REV
        or spec["splits"] != COHORT
    ):
        raise ValueError("unmatched experiment")
    if git(repository, "rev-parse", REV + "^{tree}").decode().strip() != spec["tree"]:
        raise ValueError("publisher tree mismatch")
    out = {
        "scope": "Disjoint three-machine DEV and three-machine fixed replication; whole series, no point adjustment. No independent-enterprise or production inference.",
        "publisher_git_revision": REV,
        "model_source": "fdd04e691f2f69633175f6a2576ee108e335810c",
        "sealed_manifest_sha256": PIN,
        "protocol_sha256": PROTOCOL,
        "source_integrity": "Each local train/test snapshot re-read, verified SHA256 and publisher Git blob. Initial loader hashed then rewound mutable file; no recorded differing bytes, but immutable-at-parse guarantees weren't present in original run.",
        "promotion_eligible": False,
        "real_world_effect_authorized": False,
    }
    with TemporaryDirectory(prefix="smd-fixed-scope-") as d:
        tmp = Path(d)
        pins = {}
        for k in names:
            row = m["machines"][k]
            for typ in ("train", "test"):
                path = f"ServerMachineDataset/{typ}/{k}.txt"
                b = (inputs / path).read_bytes()
                oid = git(repository, "rev-parse", REV + ":" + path).decode().strip()
                if (
                    blob_digest(b) != oid
                    or spec["source_blob_oids"][path] != oid
                    or dig(b) != row["source_sha256"][typ]
                ):
                    raise ValueError("source observation mismatch")
            b = (pred / (k + ".npy")).read_bytes()
            if dig(b) != row["prediction_sha256"]:
                raise ValueError("unfrozen predictions")
            data = np.load(io.BytesIO(b), allow_pickle=False)
            if (
                data.shape != (row["test_rows"], 4)
                or not np.isfinite(data).all()
                or not np.array_equal(
                    data[:, 2:], data[:, :2] > np.asarray(row["threshold"])
                )
            ):
                raise ValueError("invalid flags or chronology")
            (tmp / (k + ".npy")).write_bytes(b)
            pins[k] = dig(b)
        # No outcome retrieval before every source, score and flag has been verified.
        for k in names:
            name = f"ServerMachineDataset/test_label/{k}.txt"
            b = git(repository, "show", REV + ":" + name)
            if (
                blob_digest(b)
                != git(repository, "rev-parse", REV + ":" + name).decode().strip()
                or len(b) > 1_000_000
            ):
                raise ValueError("invalid labels")
            (tmp / (k + ".txt")).write_bytes(b)
        for split, ids in COHORT.items():
            out[split] = group_scores(tmp, {k: pins[k] for k in ids}, ids)
    return out


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    for k in (
        "publisher_checkout",
        "public_train_test",
        "predictions",
        "manifest",
        "protocol",
    ):
        p.add_argument(k, type=Path)
    a = p.parse_args()
    print(
        json.dumps(
            adjudicate(
                a.publisher_checkout,
                a.public_train_test,
                a.predictions,
                a.manifest,
                a.protocol,
            ),
            sort_keys=True,
            indent=2,
            allow_nan=False,
        )
    )
