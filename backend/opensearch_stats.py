"""Reduce OpenSearch node statistics without exposing node identities."""

from typing import Any


def _field(row: Any, *keys: str) -> Any:
    for key in keys:
        if not isinstance(row, dict):
            return None
        row = row.get(key)
    return row


def summarize(body: Any, health: dict[str, Any]) -> dict[str, Any]:
    """Return worst observed pressure and completeness for each resource.

    One high reading proves saturation. A low maximum needs a complete roster
    and valid readings on every node. Node document totals can include replicas.
    """
    nodes = _field(body, "nodes")
    if not isinstance(nodes, dict) or (
        "cluster_name" in health
        and body.get("cluster_name", health["cluster_name"]) != health["cluster_name"]
    ):
        nodes = {}
    size = len(nodes)
    expected = health.get("number_of_nodes", size)
    complete = size > 0 and type(expected) is int and expected == size
    if isinstance(body, dict) and "_nodes" in body:
        counts = body["_nodes"]
        complete = complete and all(
            type(_field(counts, key)) is int and counts[key] == value
            for key, value in (("total", size), ("successful", size), ("failed", 0))
        )
    elif "number_of_nodes" not in health:
        # Older single-node responses can omit both sets of counters.
        complete = complete and size == 1

    heap_count = disk_count = doc_count = documents = 0
    heap = disk = 0.0
    saturated = False
    for name, node in nodes.items():
        if not isinstance(name, str) or not name.strip():
            continue
        pct = _field(node, "jvm", "mem", "heap_used_percent")
        if type(pct) in (int, float) and 0 <= pct <= 100:
            heap = max(heap, float(pct))
            heap_count += 1
        fs = _field(node, "fs", "total")
        total = _field(fs, "total_in_bytes")
        available = _field(fs, "available_in_bytes")
        if (
            type(total) is int
            and type(available) is int
            and 0 <= available <= total < 2**63
            and total > 0
        ):
            used = total - available
            disk = max(disk, used / total)
            saturated |= 100 * used >= 92 * total
            disk_count += 1
        count = _field(node, "indices", "docs", "count")
        if type(count) is int and 0 <= count < 2**63:
            documents += count
            doc_count += 1

    heap_complete = complete and heap_count == size
    fs_complete = complete and disk_count == size
    return {
        "jvm_heap_pct": heap if heap_complete or heap >= 92 else None,
        "fs_used_ratio": round(disk, 4) if fs_complete or saturated else None,
        "doc_count": documents if complete and doc_count == size else None,
        "heap_complete": heap_complete,
        "fs_complete": fs_complete,
        "fs_saturated": saturated if fs_complete or saturated else None,
    }
