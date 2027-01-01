"""Post-score diagnosis. Never use simulator state for inference."""

import hashlib
import json
from collections import Counter, defaultdict

import numpy as np

from scripts.genesis18_hidden import classify
from scripts.genesis18_hidden_guard import (
    DOC,
    challenge_edges,
    controls,
    fresh,
    visible,
)
from scripts.genesis18_delay import separated


def reconstruct(fixture, *, memory="none", cut=(), shift=False, white=False):
    raw, rho, links, keep = fixture
    data = raw.copy()
    if not white:
        for t in range(1, len(data)):
            data[t] += rho * data[t - 1]
    pos = {int(j): k for k, j in enumerate(keep)}
    truth = set()
    for j in range(data.shape[1]):
        for u, v, k, w in links:
            if v != j or (u, v) in cut:
                continue
            if shift and (u, v) == (1, 2):
                k = k % 6 + 1
            data[k:, v] += w * data[:-k, u]
            if u != 0:
                truth.add((pos[u], pos[v], k))
        if memory == "state" and j == 2:
            for t in range(1, len(data)):
                data[t, j] += 0.6 * data[t - 1, j]
    if memory == "sensor":
        for t in range(1, len(data)):
            data[t, 2] += 0.6 * data[t - 1, 2]
    return data[:, keep], truth


def roles(u, v):
    if (u, v) == (1, 2):
        return "focal"
    if (u, v) == (2, 1):
        return "reverse"
    if (u, v) == (4, 2):
        return "other_input"
    if (u, v) == (2, 5):
        return "output"
    if (u, v) == (3, 2):
        return "upstream_shortcut"
    return "other"


def audit_graph(x, truth, target=None):
    """Oracle negative control only. Every disputed edge is a false rejection."""
    flagged = challenge_edges(x, truth)
    result = dict(n=1, systems_flagged=int(bool(flagged)), true_removed=len(flagged))
    if target is not None:
        # For the target equation only, remove the known simulated persistence.
        # Its children must still see the original target, so never grade them
        # on this transformed matrix.
        y = x.copy()
        y[1:, target] -= 0.6 * x[:-1, target]
        result["target_removed"] = sum(v == target for _, v, _ in flagged)
        result["target_removed_after_inverse"] = sum(
            v == target for _, v, _ in challenge_edges(y, truth)
        )
    return result


def run():
    src = json.loads((DOC / "hidden_guard.json").read_text())
    seed = json.loads((DOC / "hidden_guard_protocol.json").read_text())["seed"]
    raw = hashlib.sha256()
    predictions = hashlib.sha256()
    stats = defaultdict(Counter)
    experiments = defaultdict(lambda: defaultdict(Counter))
    oracle = defaultdict(lambda: defaultdict(Counter))
    rows = defaultdict(list)

    def record(group, tag, x, truth):
        base = visible(x)
        dispute = challenge_edges(x, base)
        guarded = base - dispute
        experiments[group][tag].update(
            n=1,
            base_exact=int(base == truth),
            guard_exact=int(guarded == truth),
            base_extra=len(base - truth),
            guard_extra=len(guarded - truth),
            base_miss=len(truth - base),
            guard_miss=len(truth - guarded),
        )
        return base, dispute

    def grade(group, x, truth, z, fixture=None, historical=None):
        base, dispute = record(group, "original", x, truth)
        guarded = base - dispute
        shown = visible(x, z)
        raw.update(x.tobytes())
        raw.update(z.tobytes())
        for found in (base, separated(x, base), guarded, shown):
            predictions.update(str(sorted(found)).encode())
        s = stats[group]
        s.update(
            n=1,
            true_triples=len(truth),
            base_exact=int(base == truth),
            guard_exact=int(guarded == truth),
            rescued=int(guarded == truth and base != truth),
            lost=int(base == truth and guarded != truth),
            still_wrong=int(base != truth and guarded != truth),
            both_right=int(base == truth and guarded == truth),
            false_removed=len(dispute - truth),
            true_removed=len(dispute & truth),
            extra_left=len(guarded - truth),
            inherited_missed=len(truth - base),
            removed_mixed=int(bool(dispute & truth) and bool(dispute - truth)),
            remaining_extra_only=int(bool(guarded - truth) and not truth - guarded),
            remaining_missing_only=int(bool(truth - guarded) and not guarded - truth),
            remaining_both=int(bool(guarded - truth) and bool(truth - guarded)),
        )
        for tag, options in [
            ("near_only", {"ancestors": False}),
            ("upstream_only", {"neighbors": False}),
        ]:
            disputed = challenge_edges(x, base, **options)
            s.update(
                {
                    tag + "_exact": int(base - disputed == truth),
                    tag + "_true_removed": len(disputed & truth),
                    tag + "_false_removed": len(disputed - truth),
                }
            )
        rows[group].append(
            [
                int(base == truth),
                int(guarded == truth),
                len(dispute - truth),
                len(dispute & truth),
                len(guarded - truth),
                len(truth - base),
            ]
        )
        if historical is not None:
            keep, edges = historical
            for prefix, extra in (
                ("extra_left_", guarded - truth),
                ("false_removed_", dispute - truth),
            ):
                for name, count in classify(extra, keep, edges).items():
                    s[prefix + name] += count
            # Only child 3 has another observed parent. The false direction
            # determines whether that parent can enter the upstream test.
            lag = {v: k for u, v, k, _ in edges if u == 0}
            arm = (
                "equal"
                if lag[2] == lag[3]
                else "with_input"
                if lag[3] < lag[2]
                else "without_input"
            )
            experiments[group][arm].update(
                n=1, base_exact=int(base == truth), guard_exact=int(guarded == truth)
            )
            oracle[group]["original"].update(audit_graph(x, truth))
            return
        _, _, links, keep = fixture
        for name, edges in [
            ("true_removed", dispute & truth),
            ("false_removed", dispute - truth),
            ("extra_left", guarded - truth),
            ("inherited_miss", truth - base),
        ]:
            s.update(name + "_" + roles(keep[u], keep[v]) for u, v, _ in edges)
        sensor = group == "downstream_memory"
        target = int(np.flatnonzero(keep == 2)[0]) if sensor else None
        oracle[group]["original"].update(audit_graph(x, truth, target))
        check, y = reconstruct(fixture, memory="sensor" if sensor else "none")
        assert np.array_equal(x, check) and truth == y
        arms = {}
        if group == "both":
            # A shortcut from the upstream source to the response can absorb
            # the omitted common driver when conditioning on the middle node.
            delays = {(u, v): k for u, v, k, _ in links}
            shortcut = delays[3, 1] + delays[1, 2]
            s["shortcut_aligned_left"] += sum(
                (keep[u], keep[v], k) == (3, 2, shortcut) for u, v, k in guarded - truth
            )
            w = {(u, v): coef for u, v, _, coef in links}
            sign = "reinforced" if w[0, 1] * w[0, 2] * w[1, 2] > 0 else "opposed"
            experiments[group][sign].update(
                n=1,
                base_exact=int(base == truth),
                guard_exact=int(guarded == truth),
                true_focal_disputed=sum(
                    (keep[u], keep[v]) == (1, 2) for u, v, k in dispute & truth
                ),
                true_focal_missed=sum(
                    (keep[u], keep[v]) == (1, 2) for u, v, k in truth - base
                ),
            )
            arms = {
                "no_direct": {"cut": ((1, 2),)},
                "no_shared": {"cut": ((0, 1), (0, 2))},
                "different_delay": {"shift": True},
            }
        elif group in ("common", "matched"):
            arms = {
                "cut_one": {"cut": ((0, 2),)},
                "remove_instrument": {"cut": ((3, 1),)},
                "white": {"white": True},
            }
        elif sensor:
            arms = {
                "no_filter": {},
                "state_before_children": {"memory": "state"},
                "state_white": {"memory": "state", "white": True},
            }
        elif group == "direct":
            arms = {"remove_instrument": {"cut": ((3, 1),)}}
        for arm, config in arms.items():
            alt, goal = reconstruct(fixture, **config)
            record(group, arm, alt, goal)
            oracle[group][arm].update(
                audit_graph(
                    alt, goal, target if config.get("memory") == "state" else None
                )
            )

    cfg = json.loads((DOC / "innovation_protocol.json").read_text())
    for family, x, y, (full, keep, edges) in fresh(cfg["seed"], audit=True):
        if family == "hidden":
            grade("historical", x, y, full[:, 0], historical=(keep, edges))
    for item in controls(seed, audit=True):
        grade(*item)
    if (
        raw.hexdigest() != src["input_sha256"]
        or predictions.hexdigest() != src["prediction_sha256"]
    ):
        raise ValueError("replay differs from frozen experiment")
    for key, s in stats.items():
        base = src["panels"][key]["scores"]["base"]
        guard = src["panels"][key]["scores"]["guard"]
        assert s["rescued"] - s["lost"] == guard[0] - base[0]
        assert (
            s["true_removed"] == guard[2] - base[2]
            and s["false_removed"] == base[1] - guard[1]
        )
    return {
        "classification": "POST_SCORE_DIAGNOSTIC",
        "original_inputs_sha256": raw.hexdigest(),
        "original_predictions_sha256": predictions.hexdigest(),
        "decomposition": stats,
        "counterfactuals": experiments,
        "known_graph_negative_control": oracle,
        "case_columns": [
            "base_exact",
            "guard_exact",
            "false_removed",
            "true_removed",
            "remaining_extra",
            "baseline_missed",
        ],
        "cases": rows,
    }


if __name__ == "__main__":
    (DOC / "redteam.json").write_text(
        json.dumps(run(), indent=2, sort_keys=True) + "\n"
    )
