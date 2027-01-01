"""Offline independent replay of frozen synthetic systems and published incident shortlists."""

import json, math, os, subprocess, sys
from paths import OUTPUT, HERE, BASE


def compare_metric(expected, observed, path=()):
    # Deliberately retain every score/denominator, ignoring only variable timings/RSS.
    if path and (
        path[-1]
        in {
            "cpu",
            "cpu_s",
            "median_ms",
            "p95_ms",
            "p99_ms",
            "rss_end_kib",
            "maxrss_kib",
            "maxrss_kib_process",
            "all_work_cpu_s",
            "runtime_process_s_all_comparators",
            "runtime_process_s_with_oracle",
        }
        or "latency_ms" in path[-1]
    ):
        return
    if isinstance(expected, dict):
        if not isinstance(observed, dict) or set(expected) != set(observed):
            raise ValueError("receipt keys differ: " + ".".join(path))
        for key in expected:
            compare_metric(expected[key], observed[key], path + (key,))
    elif isinstance(expected, list):
        if not isinstance(observed, list) or len(expected) != len(observed):
            raise ValueError("receipt length differs: " + ".".join(path))
        for i, (x, y) in enumerate(zip(expected, observed)):
            compare_metric(x, y, path + (str(i),))
    elif (
        isinstance(expected, float)
        and not isinstance(observed, bool)
        and isinstance(observed, (float, int))
    ):
        if not math.isclose(expected, observed, rel_tol=1e-8, abs_tol=1e-10):
            raise ValueError("receipt numeric discrepancy: " + ".".join(path))
    elif expected != observed:
        raise ValueError("receipt discrepancy: " + ".".join(path))


def main():
    if not (BASE / "OPSBLAZE_BASELINE.json").exists():
        raise SystemExit("Set OPSBLAZE_REPO to the checkout to evaluate.")
    OUTPUT.mkdir(parents=True, exist_ok=True)
    jobs = {
        "temporal_base": ("audit_core.py", "baseline"),
        "w2": ("temporal.py",),
        "w1": ("edge_policy.py", "w1"),
        "w4": ("edge_policy.py", "w4"),
        "w3": ("audit_core.py", "w3"),
        "route": ("route.py",),
        "w4out": ("outages.py",),
        "w4bridge": ("route_bridge.py",),
        "w2chain": ("chain.py",),
        "witness": ("witness.py",),
        "equivalence": ("equivalence.py",),
    }
    chosen = list(jobs) if len(sys.argv) == 1 else list(sys.argv[1:])
    for k in chosen:
        if k not in jobs:
            raise SystemExit("Unknown evaluation name: " + k)
        if k == "w2" and not (OUTPUT / "base_rows.json").exists():
            raise SystemExit("Run temporal_base before w2.")
        env = dict(
            os.environ,
            PYTHONDONTWRITEBYTECODE="1",
            OMP_NUM_THREADS="1",
            OPENBLAS_NUM_THREADS="1",
            MKL_NUM_THREADS="1",
            OPSBLAZE_REPO=str(BASE),
            OPSBLAZE_AUDIT_OUTPUT=str(OUTPUT),
        )
        cmd = jobs[k]
        result = subprocess.run(
            [sys.executable, "-B", str(HERE / cmd[0]), *cmd[1:]],
            check=True,
            capture_output=True,
            text=True,
            env=env,
        )
        parsed = json.loads(result.stdout)
        (OUTPUT / (k + ".json")).write_text(
            json.dumps(parsed, indent=2) + "\n", encoding="utf-8"
        )
        reference = json.loads(
            (HERE / "data" / (k + ".json")).read_text(encoding="utf-8")
        )
        compare_metric(reference, parsed)
        print(k, "matched frozen metrics")


if __name__ == "__main__":
    main()
