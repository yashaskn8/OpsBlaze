"""Fresh scoped challenge of existing OpsBlaze interval-union research on real parallel HTTP spans."""

import hashlib
import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import benchmark as b

from backend.investigator.multimodal_fusion import (
    TraceSpanInterval,
    interval_union_self_durations,
)

# Frozen independent experiment design; all observed calls share monotonic clock.
N = 12
LIMIT = 100.0
PHASES = [
    {"id": "parallel-clean", "roots": {}},
    {
        "id": "parallel-child-delays",
        "roots": {"pandas-groupby": "delay", "scipy-solver": "delay"},
    },
    {
        "id": "parallel-all-delays",
        "roots": {
            "gateway": "delay",
            "pandas-groupby": "delay",
            "scipy-solver": "delay",
        },
    },
    {"id": "parallel-recovered", "roots": {}},
]
from bench_env import SOURCE, output_dir

out = output_dir()
(out / "parallel-manifest.json").write_text(
    json.dumps(
        {
            "phases": PHASES,
            "N": N,
            "threshold_ms": LIMIT,
            "gateway_delay_ms": 130,
            "child_delay_ms": 180,
            "script_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
            "source_identity": SOURCE,
        },
        indent=2,
    )
)
original = b.real_call


def timed(service, i):
    start = time.perf_counter_ns()
    r = original(service, i)
    end = time.perf_counter_ns()
    r["span_start_ns"] = start
    r["span_end_ns"] = end
    return r


b.real_call = timed


class Parallel(b.Handler):
    def do_GET(self):
        u = urlsplit(self.path)
        if u.path != "/work/gateway":
            return super().do_GET()
        i = int(parse_qs(u.query)["i"][0])
        if b.state["phase"]["roots"].get("gateway") == "delay":
            time.sleep(0.13)
        with ThreadPoolExecutor(max_workers=2) as pool:
            children = list(pool.map(lambda service: timed(service, i), b.SERVICES[1:]))
        self.send_json(
            {"children": children},
            502 if any(c["status"] >= 500 for c in children) else 200,
        )


def span(r, trace_id, parent=None):
    return TraceSpanInterval(
        trace_id,
        r["service"],
        parent,
        r["service"],
        r["span_start_ns"] / 1e3,
        (r["span_end_ns"] - r["span_start_ns"]) / 1e3,
        r["status"] >= 500,
    )


results = []
with ThreadingHTTPServer(("127.0.0.1", 0), Parallel) as server:
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    b.BASE = f"http://127.0.0.1:{server.server_port}"
    try:
        for phase in PHASES:
            b.state["phase"] = phase
            spans = []
            records = []
            naive = {s: [] for s in b.SERVICES}
            for i in range(N):
                rec = timed("gateway", i)
                children = b.independent_verify(phase, i, rec)
                parent = span(rec, str(i))
                children_spans = [span(c, str(i), "gateway") for c in children]
                spans += [parent, *children_spans]
                records.append(rec)
                naive["gateway"].append(
                    max(
                        0,
                        parent.duration_us - sum(c.duration_us for c in children_spans),
                    )
                    / 1000
                )
                for child in children_spans:
                    naive[child.service].append(child.duration_us / 1000)
            actual, complete = interval_union_self_durations(spans)
            assert (
                complete["linked_parent_ratio"] == 1.0
                and complete["invalid_spans_ignored"] == 0
                and complete["duplicate_spans_ignored"] == 0
                and complete["clock_skew_clipped_links"] == 0
            )
            union = {
                s: [actual[(str(i), s)] / 1000 for i in range(N)] for s in b.SERVICES
            }
            u = {s: b.pctl(vals, 0.95) for s, vals in union.items()}
            n = {s: b.pctl(vals, 0.95) for s, vals in naive.items()}
            roots = set(phase["roots"])
            row = {
                "phase": phase,
                "n": N,
                "naive_p95_ms": n,
                "interval_union_p95_ms": u,
                "naive_exact": {s for s, x in n.items() if x > LIMIT} == roots,
                "existing_interval_union_exact": {s for s, x in u.items() if x > LIMIT}
                == roots,
                "actual_p95_ms": {
                    s: b.pctl(
                        [
                            (r["span_end_ns"] - r["span_start_ns"]) / 1e6
                            for r in records
                        ],
                        0.95,
                    )
                    for s in ("gateway",)
                },
                "trace_completeness": complete,
                "records": records,
            }
            results.append(row)
            (out / "parallel-results.json").write_text(json.dumps(results, indent=2))
            print(
                json.dumps({k: v for k, v in row.items() if k != "records"}), flush=True
            )
    finally:
        server.shutdown()
print(
    json.dumps(
        {
            "naive_exact": sum(r["naive_exact"] for r in results),
            "existing_interval_union_exact": sum(
                r["existing_interval_union_exact"] for r in results
            ),
            "phases": len(results),
            "real_requests": N * len(results),
            "independent_library_results": 2 * N * len(results),
        }
    ),
    flush=True,
)
