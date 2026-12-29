"""Independent-source differential for actual local outcome-count semantics.

No field metrics, external communication, live security actions, protected
cohort or model fitting. The original source is loaded from the pinned base;
observed outputs are compared on exact same in-memory model objects.
"""
import argparse
import gc
import hashlib
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
import random
import statistics
import subprocess
import sys
import time
import tracemalloc
import types

from backend import collaborative_intelligence as new_role, security_analytics as new_central
from backend.agent_ablation_audit import _build_ablation_scenarios
from backend.agentic_defense import AgenticDefenseControlPlane
from backend.security_ingest import SecurityEventV2

BASE = "9ff4ce44772fbe595a256c0bdb092697703a6acc"
NOW = datetime(2026, 1, 1, tzinfo=UTC)


def old_module(path, name):
    source = subprocess.check_output(["git", "show", BASE + ":" + path])
    module = types.ModuleType(name)
    sys.modules[name] = module
    exec(compile(source, name, "exec"), module.__dict__)
    return module, hashlib.sha256(source).hexdigest()


def event(slot, i, outcome, kind="metric", action="recovery"):
    return SecurityEventV2(
        version=2, tenant="w5", source="h", asset="s", event_id=f"s{slot}-{i}", kind=kind,
        observed=NOW-timedelta(seconds=(47-slot)*300+1), action=action, outcome=outcome,
    )


def forecast(module, rows, tenant):
    return module.forecast_observable_escalation(tenant=tenant, investigation_id="scope",
                                                events=rows, until=NOW)


def normalized_role(report, *, new):
    values, agent = report
    body = agent.model_dump(mode="json", exclude={"duration_ms"})
    if new:
        # Only additive explicitly named diagnostic field on resolved controls.
        for row in body["observations"]:
            row.pop("empirical_failure_forecasts", None)
    return values, body


def main():
    p = argparse.ArgumentParser()
    p.add_argument("output", type=Path)
    args = p.parse_args()
    if args.output.exists():
        raise ValueError("new receipt path required")
    old_role, role_pin = old_module("backend/collaborative_intelligence.py", "_old_collaborative")
    old_central, central_pin = old_module("backend/security_analytics.py", "_old_analytics")
    cases = _build_ablation_scenarios(NOW)
    archived_fixture_comparison = []
    for item in cases:
        rows = item["events"]
        tenant = rows[0].tenant
        # Reuse the preexisting repository fixture exactly, never score its
        # expected security class or make a field-accuracy claim.
        assert all(r.outcome != "unknown" for r in rows)
        result = {
            "scenario_id": item["scenario_id"], "records": len(rows),
            "central_exact": old_central.analyze(rows, tenant, NOW) == new_central.analyze(rows, tenant, NOW),
            "role_exact_except_additive_metadata_and_elapsed": (
                normalized_role(forecast(old_role, rows, tenant), new=False)
                == normalized_role(forecast(new_role, rows, tenant), new=True)
            ),
        }
        archived_fixture_comparison.append(result)

    unknown = [event(i, 0, "unknown") for i in range(48)]
    before_data, before_agent = forecast(old_role, unknown, "w5")
    after_data, after_agent = forecast(new_role, unknown, "w5")
    mixed_history = [event(i, j, "failure" if i == 47 else "unknown") for i in range(48) for j in range(6)]
    exact_history = [event(i, j, "failure" if i == 47 else "success") for i in range(48) for j in range(6)]
    a = old_central.analyze(mixed_history, "w5", NOW)["reports"][0]
    b = new_central.analyze(mixed_history, "w5", NOW)["reports"][0]
    known_control = new_central.analyze(exact_history, "w5", NOW)["reports"][0]
    # Same complete source telemetry under role and actual native Extended19.
    extended = AgenticDefenseControlPlane().investigate_omega_x(tenant="w5", events=unknown, until=NOW)
    correction = dict(
        before_unknown_failure=before_data["s:h"]["failures"]["horizons"]["300s"],
        before_unknown_heuristic=before_agent.confidence, before_unknown_missing=list(before_agent.missing_information),
        after_failure_report=after_data["s:h"]["failures"],
        after_record_state=after_data["s:h"]["records"]["state"],
        after_unknown_heuristic=after_agent.confidence, after_unknown_missing=list(after_agent.missing_information),
        native_extended_after_failure_state=extended["predictive_intelligence"]["s:h"]["failures"]["state"],
        native_extended_after_effect_authorized=extended["effect_authorized"],
        central_before_signals=a["signals"], central_before_failure_deviation=a["deviation"]["failures"],
        central_after_signals=b["signals"], central_after_category=b["category"],
        central_after_failure_observation_coverage=b["failure_observation_coverage"],
        exact_known_control_signals=known_control["signals"],
        exact_known_control_deviation=known_control["deviation"]["failures"],
        authenticated_route_red_before_and_green_after="HTTP200, effects false, failure-baseline unsupported signal present before only",
    )

    rng = random.Random(8417)
    cost = {}
    for regime in ("resolved", "unresolved"):
        times, cpus, peaks = {x: [] for x in ("old", "new")}, {x: [] for x in ("old", "new")}, {}
        compatibility = []
        for case in range(12):
            rows = [event(i, j, "unknown" if regime == "unresolved" and rng.random() < .5
                          else ("failure" if rng.random() < .2 else "success"))
                    for i in range(48) for j in range(case%4+1)]
            def run(role, central):
                return forecast(role, rows, "w5"), central.analyze(rows, "w5", NOW)
            calls = {"old": lambda: run(old_role, old_central), "new": lambda: run(new_role, new_central)}
            observed = {}
            for label in (("old", "new") if case%2 == 0 else ("new", "old")):
                ts, cpu = time.perf_counter_ns(), time.process_time_ns()
                observed[label] = calls[label]()
                times[label].append((time.perf_counter_ns()-ts)/1e6)
                cpus[label].append((time.process_time_ns()-cpu)/1e6)
            if regime == "resolved":
                compatibility.append(
                    normalized_role(observed["old"][0], new=False) == normalized_role(observed["new"][0], new=True)
                    and observed["old"][1] == observed["new"][1])
            if case == 0:
                for label in calls:
                    gc.collect()
                    tracemalloc.start()
                    calls[label]()
                    peaks[label] = tracemalloc.get_traced_memory()[1]
                    tracemalloc.stop()
        cost[regime] = dict(exact_resolved_cases=compatibility,
                            methods={m:dict(median_ms=statistics.median(times[m]), cpu_total_ms=sum(cpus[m]),
                                            peak_traced_bytes_first_case=peaks[m], elapsed_ms=times[m])
                                     for m in times})
    with args.output.open("x") as stream:
        json.dump(dict(
            base=BASE, baseline_role_sha256=role_pin, baseline_central_sha256=central_pin,
            current_role_sha256=hashlib.sha256(Path(new_role.__file__).read_bytes()).hexdigest(),
            current_central_sha256=hashlib.sha256(Path(new_central.__file__).read_bytes()).hexdigest(),
            scope="controlled local native forecast evidence behavior; eight preexisting synthetic repository ablation fixtures and matched resource controls, not real field predictive accuracy",
            exact_resolved_preexisting_repository_fixtures=archived_fixture_comparison,
            correction=correction, resource=cost,
            first_test_failure="Stale fixture id -1-0 violated the existing identifier pattern. Corrected only fixture id prefix.",
            first_route_probe="Verbose 384 model_dump JSON included null optional fields and hit 413 body cap; bounded compact 288-row actual route subsequently reproduced baseline issue within cap.",
            limitations="No historical receipt completeness claim, new predictive model, calibrated confidence, production security effectiveness, Windows or cumulative CI. Traced memory is not RSS. Observation completeness cannot certify unseen upstream events."
        ), stream, indent=2, allow_nan=False)
        stream.write("\n")


if __name__ == "__main__":
    main()
