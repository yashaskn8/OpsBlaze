"""Offline acquisition targeting only the partially identified service effect.

No new physical inputs or assumptions. Genesis29 validates and enumerates
the entire matched panel and plans over its admissible readings. A policy
for effects can stop before measurements that could only inform exposure
or origin. Those separate projections can therefore stay less resolved.
"""

from scripts.genesis29_resolution_acquisition import plan as resolution_plan


def _effect_policy(node):
    if node["action"] is None:
        return node
    n = node["profile_count"]
    before = node["projection"]
    # Every feasible leaf has an effect set contained in this node's.
    # Equality of summed sizes implies equality on every observation path,
    # including ambiguous paths. Checking only singleton counts would lose
    # partial identification. Check the entire subtree, not its next layer.
    if node["residual_effect_sum"] == n * before["effect_sets"]:
        stop = {
            **node,
            "action": None,
            "children": {},
            "max_reads": 0,
            "profile_read_sum": 0,
        }
        for field in ("origin", "exposure"):
            count = before[field + "_sets"]
            stop["resolved_" + field + "_profiles"] = n * int(count == 1)
            stop["residual_" + field + "_sum"] = n * count
            stop["worst_" + ("origins" if field == "origin" else field)] = count
        return stop
    children = {k: _effect_policy(v) for k, v in node["children"].items()}
    result = {**node, "children": children}
    for field in (
        "resolved_origin_profiles",
        "resolved_exposure_profiles",
        "residual_origin_sum",
        "residual_exposure_sum",
        "profile_read_sum",
    ):
        result[field] = sum(c[field] for c in children.values())
    result["profile_read_sum"] += n
    for field in ("worst_origins", "worst_exposure", "max_reads"):
        result[field] = max(c[field] for c in children.values())
    result["max_reads"] += 1
    return result


def plan(*args, **kwargs):
    """Keep the effect-optimal tree's exact alternatives at no greater read cost."""
    matched = resolution_plan(*args, **kwargs)
    if matched["status"] != "complete":
        return matched
    return {**matched, "optimal": _effect_policy(matched["optimal"])}
