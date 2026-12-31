"""Paired, read-only replay of runtime evidence under matched observation budgets."""

import hashlib
import json
import random
import sys
import time
from collections import defaultdict
from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from pathlib import Path

import numpy as np

from backend.agentic_defense import AgenticDefenseControlPlane
from backend.investigator.causal_engine import analyze_operational_evidence
from backend.investigator.evidence_model import build_evidence_record
from backend.security_analytics import analyze
from backend.security_ingest import SecurityEventV2

ROOT = Path("docs/engineering/genesis_vi")
CACHE = Path(".venv/g6")
TRIALS = CACHE / "results"
STUDIES = ("collective", "fleet", "investigator", "disputed", "atlas")
DESIGN = json.loads((ROOT / "design.json").read_bytes())
NOW = datetime(2026, 3, 12, tzinfo=UTC)


def encode(value):
    return json.dumps(value, separators=(",", ":"), sort_keys=True, allow_nan=False).encode()


def digest(blob):
    return hashlib.sha256(blob).hexdigest()


def event(asset, source, i, kind, action, outcome, age=1, **values):
    return SecurityEventV2(
        version=2,
        tenant="evaluation",
        source=source,
        asset=asset,
        event_id=f"e{i}",
        kind=kind,
        action=action,
        outcome=outcome,
        observed=NOW - timedelta(seconds=age),
        **values,
    )


def collective(inputs, *, fleet=False):
    rng = random.Random(9020147 if fleet else DESIGN["seed"])
    sizes = (
        (263, 383, 565, 751, 942, 1221, 1568, 1985)
        if fleet
        else (0, 6, 17, 20, 21, 37, 55, 95, 143, 184, 236)
    )
    for count in sizes:
        for _ in range(4):
            ids = rng.sample(range(100000), count + 15)
            faults = {f"a{i}" for i in ids[:count]}
            rows = []
            for j, identifier in enumerate(ids):
                asset = f"a{identifier}"
                bad = j < count or j >= count + 10
                kind, action = rng.choice([("metric", "degradation"), ("log", "error")])
                rows.append(
                    event(
                        asset,
                        f"s{j % 7}",
                        j,
                        kind,
                        action,
                        "failure" if bad else "success",
                        age=rng.randrange(1, 270) if j < count + 10 else -10,
                    )
                )
            rng.shuffle(rows)
            inputs.update(encode([r.model_dump(mode="json", exclude_none=True) for r in rows]))
            for extended in (False, True):
                result = AgenticDefenseControlPlane().investigate(
                    tenant="evaluation",
                    events=rows,
                    until=NOW,
                    freshness_report={"checked": True},
                    include_extended_agents=extended,
                )
                if result["effect_authorized"] or result["promotion_eligible"]:
                    raise ValueError("unexpected privilege")
                review = result["collective_review"]
                found = {a["asset"] for a in review["assets"] if a["outcome"] == "operational_anomaly"}
                if found == faults:
                    verification = result["independent_verification"]
                    if (
                        review["status"] != "completed"
                        or len(review["assets"]) != count
                        or verification["verified_citation_count"] != count
                        or verification["invalid_citations"]
                        or verification["investigation_rejected"]
                    ):
                        raise ValueError("unverified fleet decision")
                yield ("extended" if extended else "core"), faults, found, review["status"]


def direct_observations(records, *, generic_fallback):
    """A simple observation rule, independent of the evidence engine and case labels."""
    found, generic = set(), set()
    for r in records:
        if r.freshness(NOW) != "FRESH":
            continue
        p, service = r.payload, r.target_service
        if r.source_kind == "resource_queue_metrics" and p.get("saturated") is True:
            found.add((service, "resource_pressure"))
        elif r.source_kind == "postgresql_observation" and p.get("ungranted_locks", 0) > 0:
            found.add((service, "database_contention"))
        elif r.source_kind == "deployment_config_change" and p.get("config_mismatch") is True:
            found.add((service, "configuration_mismatch"))
        elif r.source_kind == "service_health":
            if p.get("transport_error"):
                found.add((service, "dependency_unavailable"))
            elif p.get("healthy") is False:
                generic.add(service)
    if generic_fallback:
        found.update((s, "application_failure") for s in generic - {s for s, _ in found})
    return found


def investigator(inputs, *, disputed=False, rule=None):
    rng = random.Random(DESIGN["seed"] + 1)
    for i in range(144):
        caller, downstream = [f"service-{n}" for n in rng.sample(range(10000), 2)]
        kind, payload, cause = [
            (
                "resource_queue_metrics",
                {"saturated": True, "memory_utilization": rng.uniform(0.87, 0.99)},
                "resource_pressure",
            ),
            (
                "postgresql_observation",
                {"reachable": True, "ungranted_locks": rng.randint(1, 10)},
                "database_contention",
            ),
            ("deployment_config_change", {"config_mismatch": True}, "configuration_mismatch"),
        ][i % 3]

        def observation(source, fields, service=caller, age=3):
            return build_evidence_record(
                evidence_id="ev-" + digest(encode((service, source, age, fields)))[:12],
                source_kind=source,
                source_id=source,
                target_service=service,
                payload=fields,
                observed_at=NOW - timedelta(seconds=age),
                ingested_at=NOW,
            )

        errors = rng.randint(6, 50)
        generic = [
            observation("service_health", {"status_code": rng.choice([500, 502, 503]), "healthy": False}),
            observation(
                "application_logs",
                {
                    "error_count": errors,
                    "total_lines": 100,
                    "error_ratio": errors / 100,
                    "error_categories": {"handler": errors},
                },
            ),
        ]
        direct = observation(kind, payload, age=rng.randint(4, 35))
        extra = [
            observation("service_dependencies", {"edges": [[caller, downstream]]}),
            observation("service_health", {"transport_error": "Timeout"}, service=downstream),
        ]
        first = {(caller, cause)}
        second = {(downstream, "dependency_unavailable")}
        generic_only = {(caller, "application_failure")}
        cases = (
            ("healthy", [observation("service_health", {"status_code": 200, "healthy": True})], set()),
            ("generic", generic[:], generic_only),
            ("stale", [*generic, observation(kind, payload, age=1200)], generic_only),
            ("single", [*generic, direct], first),
            ("two", [*generic, direct, *extra], first | second),
            ("typed_only", [direct], first),
        )
        if disputed:
            clear = [
                {"saturated": False},
                {"reachable": True, "contended": False},
                {"config_mismatch": False, "change_detected": False},
            ][i % 3]
            cases = (("disputed", [*generic, direct, observation(kind, clear)], generic_only),)
        for group, records, truth in cases:
            rng.shuffle(records)
            # Payload hashes alone cannot distinguish stale or foreign observations.
            inputs.update(encode([
                {**asdict(r), "observed_at": r.observed_at.isoformat(), "ingested_at": r.ingested_at.isoformat()}
                for r in records
            ]))
            if rule:
                yield group, truth, direct_observations(records, generic_fallback=rule == "fallback"), rule
                continue
            report = analyze_operational_evidence(records, now=NOW)
            if any(r.auto_execute for r in report.recommendations):
                raise ValueError("unexpected execution")
            actual = {(r["service"], r["fault_class"]) for r in report.root_causes}
            yield group, truth, actual, report.decision


def atlas(inputs):
    for month in (2, 5, 8):
        blob = (CACHE / f"atlas{month}.json").read_bytes()
        inputs.update(blob)
        data = json.loads(blob)
        for layout in ("packed", "split"):
            for start in range(0, len(data["panel"]), 250):
                rows = []
                truth = {}
                for i, readings in enumerate(data["panel"][start : start + 250]):
                    expected = set()
                    asset = f"a{i}"
                    for sent, received, high in readings:
                        if 10 * (sent - received) >= sent:
                            expected.add("packet_loss")
                        if high is not None and high >= 1000:
                            expected.add("network_degradation")
                        fields = {"loss_ratio": (sent - received) / sent}
                        if high is not None:
                            if layout == "split":
                                rows.append(
                                    event(
                                        asset,
                                        "net",
                                        len(rows),
                                        "network",
                                        "flow",
                                        "unknown",
                                        peer="remote",
                                        latency_ms=high,
                                    )
                                )
                            else:
                                fields["latency_ms"] = high
                        rows.append(
                            event(
                                asset, "net", len(rows), "network", "flow", "unknown", peer="remote", **fields
                            )
                        )
                    truth[asset] = expected
                result = analyze(rows, "evaluation", NOW)
                seen = {r["asset"]: set(r["signals"]) for r in result["reports"]}
                if result["promotion_eligible"] or truth.keys() != seen.keys():
                    raise ValueError("incomplete roster")
                for asset, expected in truth.items():
                    yield f"{layout}_{month}", expected, seen[asset], "observed"


def trial(generator, **kwargs):
    rows, hash_predictions, hash_truth = defaultdict(list), hashlib.sha256(), hashlib.sha256()
    inputs = hashlib.sha256()
    times = time.process_time(), time.perf_counter()
    for group, expected, actual, status in generator(inputs, **kwargs):
        hash_truth.update(encode((group, sorted(expected))))
        hash_predictions.update(encode((group, sorted(actual), status)))
        rows[group].append(
            [
                int(expected == actual),
                len(expected & actual),
                len(actual - expected),
                len(expected - actual),
                int(bool(actual - expected)),
            ]
        )
    return {
        "inputs": inputs.hexdigest(),
        "truth": hash_truth.hexdigest(),
        "predictions": hash_predictions.hexdigest(),
        "cpu_s": time.process_time() - times[0],
        "wall_s": time.perf_counter() - times[1],
        "groups": rows,
    }


def summarize(rows):
    exact, tp, fp, fn, wrong = rows.sum(axis=0).tolist()
    return {
        "n": len(rows),
        "exact": exact,
        "tp": tp,
        "fp": fp,
        "fn": fn,
        "any_extra": wrong,
        "precision": tp / (tp + fp) if tp + fp else None,
        "recall": tp / (tp + fn) if tp + fn else None,
        "f1": 2 * tp / (2 * tp + fp + fn) if tp + fp + fn else None,
    }


def compare(study):
    reports = [json.loads((TRIALS / f"{study}-{revision}.json").read_bytes()) for revision in (0, 1)]
    before, after = reports
    if (
        before["inputs"] != after["inputs"]
        or before["truth"] != after["truth"]
        or before["groups"].keys() != after["groups"].keys()
    ):
        raise ValueError("different truth rosters")
    output = {}
    rng = np.random.default_rng(DESIGN["seed"] + 2)
    for key, old in before["groups"].items():
        a, b = np.array(old), np.array(after["groups"][key])
        if a.shape != b.shape:
            raise ValueError("mismatched decisions")
        # Sample matched cases, including all the assets in each fleet decision.
        delta = b[:, 0] - a[:, 0]
        values, counts = np.unique(delta, return_counts=True)
        pulls = rng.multinomial(len(delta), counts / len(delta), size=4000)
        output[key] = {
            "before": summarize(a),
            "after": summarize(b),
            "paired_exact_delta_95": np.quantile(pulls @ values / len(delta), [0.025, 0.975]).tolist(),
            "gained": int(sum(delta > 0)),
            "lost": int(sum(delta < 0)),
        }
    for r in reports:
        r.pop("groups")
    record = {"receipts": reports, "results": output}
    if study in {"investigator", "disputed"}:
        for rule in ("direct", "fallback"):
            ref = trial(investigator, disputed=study == "disputed", rule=rule)
            if ref["inputs"] != before["inputs"] or ref["truth"] != before["truth"]:
                raise ValueError("unmatched rule inputs")
            ref["groups"] = {k: summarize(np.array(v)) for k, v in ref["groups"].items()}
            record[rule] = ref
    return record


def run(study, revision):
    for name, pins in DESIGN["source_pairs"].items():
        mod = sys.modules[name[:-3].replace("/", ".")]
        blob = Path(mod.__file__).read_bytes().replace(b"\r\n", b"\n")
        if digest(blob) != pins[revision]:
            raise ValueError(f"unexpected runtime source for {name}")
    if study in ("collective", "fleet"):
        result = trial(collective, fleet=study == "fleet")
    elif study in ("investigator", "disputed"):
        result = trial(investigator, disputed=study == "disputed")
    elif study == "atlas":
        result = trial(atlas)
    else:
        raise ValueError("unknown study")
    TRIALS.mkdir(parents=True, exist_ok=True)
    with (TRIALS / f"{study}-{revision}.json").open("xb") as dst:
        dst.write(encode(result))


if __name__ == "__main__":
    if sys.argv[1] == "compare":
        for name in STUDIES:
            record = compare(name)
            record["judge"] = digest(Path(__file__).read_bytes().replace(b"\r\n", b"\n"))
            record["design"] = digest((ROOT / "design.json").read_bytes().replace(b"\r\n", b"\n"))
            if name == "atlas":
                record["projection"] = digest(Path("scripts/genesis6_atlas.py").read_bytes().replace(b"\r\n", b"\n"))
                record["inputs"] = {}
                for m in (2, 5, 8):
                    raw = (CACHE / f"atlas{m}.json").read_bytes()
                    d = json.loads(raw)
                    record["inputs"][m] = {
                        "source": d["sha256"],
                        "projected": digest(raw),
                        "rows": d["records"],
                        "admitted": sum(map(len, d["panel"])),
                    }
            with (TRIALS / f"{name}.json").open("x", encoding="utf8") as dst:
                json.dump(record, dst, indent=2, allow_nan=False)
                dst.write("\n")
    else:
        for name in STUDIES if sys.argv[1] == "all" else (sys.argv[1],):
            run(name, int(sys.argv[2]))
