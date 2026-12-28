"""Read-only, bounded model triage of an operator's recorded alert snapshot."""
import argparse
import asyncio
import hashlib
import json
import os
import sqlite3
import sys
import tempfile
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path

import httpx

from backend.evidence_consistency import validate_service_counts
from backend.metric_evidence import validate_signal
from backend.prometheus_alerts import MAX_ALERTS, latest_snapshot, strict_json_loads
from backend.settings import require_external_inference

MAX_TURNS = 4
METRIC_STATES = ("BREACHED", "WITHIN_THRESHOLD", "NO_DATA", "UNAVAILABLE")
SIGNAL_NAMES = ("latency", "errors", "traffic", "saturation", "loki_errors", "slo_burn")
MAX_OUTPUT_TOKENS = 512
MAX_RESPONSE_BYTES = 256 * 1024
STATES = ("firing", "pending")
SEVERITIES = ("critical", "warning", "info", "other")


def aggregate(report):
    if (not isinstance(report, dict) or report.get("schema_version") != 1
            or report.get("source") != "prometheus_active_alerts"):
        raise ValueError("unsupported observation schema")
    alerts = report.get("alerts")
    if not isinstance(alerts, list) or len(alerts) > MAX_ALERTS:
        raise ValueError("invalid alert list")
    counts = {state: Counter() for state in STATES}
    for row in alerts:
        if not isinstance(row, dict) or row.get("state") not in STATES or not isinstance(row.get("labels"), dict):
            raise ValueError("invalid alert record")
        severity = row["labels"].get("severity")
        if severity not in SEVERITIES:
            severity = "other"
        counts[row["state"]][severity] += 1
    return {state: {"total": sum(c.values()), "severity_counts": {s: c[s] for s in SEVERITIES}}
            for state, c in counts.items()}


def metric_context(report):
    """Project anonymous counts and signal states, never service names or queries."""
    if "service_evidence" not in report:
        return None
    evidence = report["service_evidence"]
    if not isinstance(evidence, dict) or evidence.get("version") != 1:
        raise ValueError("invalid service evidence")
    services = evidence.get("services")
    validate_service_counts(report, services)
    result = []
    for name in sorted(services):
        group = services[name]
        if not isinstance(group, dict):
            raise ValueError("invalid service group")
        counts = {state: group.get(state) for state in STATES}
        if any(type(v) is not int or not 0 <= v <= MAX_ALERTS for v in counts.values()):
            raise ValueError("invalid group counts")
        signals = group.get("signals")
        if not isinstance(signals, dict) or not signals or not set(signals) <= set(SIGNAL_NAMES):
            raise ValueError("invalid signal names")
        states = {}
        for signal, item in signals.items():
            states[signal] = validate_signal(signal, item)
        result.append({"group": len(result) + 1, **counts, "signals": states})
    return result


def reference_decision(counts, signals=None):
    """Transparent priority rule for comparison; never authorize an action."""
    if counts["firing"]["total"]:
        return "REVIEW_FIRING"
    states = {state for group in (signals or []) for state in group["signals"].values()}
    if "BREACHED" in states:
        return "REVIEW_METRICS"
    if counts["pending"]["total"]:
        return "REVIEW_PENDING"
    if states.intersection({"NO_DATA", "UNAVAILABLE"}):
        return "INSUFFICIENT_TELEMETRY"
    return "NO_ACTIVE_ALERTS"


def tool(name, description, properties):
    return {"type": "function", "name": name, "description": description, "strict": True,
            "parameters": {"type": "object", "properties": properties,
                           "required": list(properties), "additionalProperties": False}}


TOOLS = [
    tool("overview", "Read counts of recorded pending and firing alerts.", {}),
    tool("inspect_state", "Read severity counts for one alert state.",
         {"state": {"type": "string", "enum": list(STATES)}}),
    tool("finish", "Submit evidence-backed recommendation for human review, not recovery.",
         {"decision": {"type": "string", "enum": ["REVIEW_FIRING", "REVIEW_PENDING", "NO_ACTIVE_ALERTS", "ABSTAIN"]},
          "evidence": {"type": "array", "items": {"type": "string", "enum": ["overview", *STATES]}}}),
]

INSTRUCTIONS = ("Triage one recorded Prometheus snapshot. Call overview first, then inspect the relevant state "
                "before recommending review. Finish with cited tool evidence. No alerts is not proof of service health. "
                "Do not infer root cause, claim recovery, or recommend executing infrastructure changes. "
                "Abstain when the evidence is insufficient. Only structured tool calls are accepted.")


def validate_finish(args, seen, counts, signals=None):
    if set(args) != {"decision", "evidence"}:
        raise ValueError("invalid final arguments")
    decision, refs = args["decision"], args["evidence"]
    if not isinstance(refs, list) or not refs or any(not isinstance(r, str) for r in refs):
        raise ValueError("invalid citations")
    if len(set(refs)) != len(refs) or not set(refs) <= seen or "overview" not in refs:
        raise ValueError("unobserved or duplicate citations")
    if decision == "ABSTAIN":
        return
    if signals is not None and "signals" not in refs:
        raise ValueError("metric evidence required")
    if decision == reference_decision(counts, signals):
        required = {"REVIEW_FIRING": "firing", "REVIEW_PENDING": "pending",
                    "REVIEW_METRICS": "signals", "INSUFFICIENT_TELEMETRY": "signals"}.get(decision)
        if required is None or required in refs:
            return
    raise ValueError("recommendation not supported by snapshot")


async def investigate(report, model, ask):
    counts = aggregate(report)
    signals = metric_context(report)
    tools = TOOLS
    instructions = INSTRUCTIONS
    turns = MAX_TURNS
    if signals is not None:
        tools = [*TOOLS[:-1], tool("inspect_signals", "Read anonymous service metric threshold states.", {}),
                 tool("finish", "Submit evidence-backed recommendation for human review, not recovery.",
                      {"decision": {"type": "string", "enum": ["REVIEW_FIRING", "REVIEW_METRICS", "REVIEW_PENDING", "INSUFFICIENT_TELEMETRY", "NO_ACTIVE_ALERTS", "ABSTAIN"]},
                       "evidence": {"type": "array", "items": {"type": "string", "enum": ["overview", *STATES, "signals"]}}})]
        instructions += (" Inspect signals after overview before finishing. Cite signals. Metric states show "
                         "configured threshold comparisons, not root cause or service health. Prioritize firing alerts, then "
                         "metric breaches, then pending alerts, then missing telemetry. No alerts must not hide breaches.")
        turns += 1
    digest = hashlib.sha256(json.dumps(report, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()
    history = [{"role": "user", "content": "Triage the recorded monitoring observation using the available tools."}]
    seen, calls, trace = set(), set(), []
    usage = {"input_tokens": 0, "output_tokens": 0}
    result = {"schema_version": 1, "scope": "READ_ONLY_OPERATOR_TRIAGE", "snapshot_sha256": digest,
              "observed_at": report.get("observed_at"), "model": model,
              "decision": "ABSTAIN", "evidence": [], "status": "INCOMPLETE",
              "reference_decision": reference_decision(counts, signals), "reference_agreement": None,
              "trace": trace, "usage": usage, "usage_complete": True}
    try:
        async with asyncio.timeout(45):
            for _ in range(turns):
                result["usage_complete"] = False
                response = await ask({"model": model, "instructions": instructions, "input": history,
                                      "tools": tools, "tool_choice": "required", "parallel_tool_calls": False,
                                      "max_output_tokens": MAX_OUTPUT_TOKENS, "store": False,
                                      "include": ["reasoning.encrypted_content"]})
                stats = response.get("usage")
                if not isinstance(stats, dict) or any(type(stats.get(k)) is not int or stats[k] < 0 for k in usage):
                    raise ValueError("missing provider usage")
                for key in usage:
                    usage[key] += stats[key]
                result["usage_complete"] = True
                if response.get("status") != "completed":
                    raise ValueError("provider did not complete")
                output = response.get("output")
                if not isinstance(output, list) or any(not isinstance(i, dict) for i in output):
                    raise ValueError("invalid provider output")
                functions = [i for i in output if i.get("type") == "function_call"]
                if len(functions) != 1 or any(i.get("type") not in ("function_call", "reasoning") for i in output):
                    raise ValueError("expected one structured tool call")
                call = functions[0]
                name, call_id = call.get("name"), call.get("call_id")
                if not isinstance(call_id, str) or not call_id or call_id in calls:
                    raise ValueError("invalid or repeated call ID")
                calls.add(call_id)
                args = strict_json_loads(call.get("arguments", ""))
                if not isinstance(args, dict):
                    raise ValueError("invalid arguments")
                if name == "overview" and not args and "overview" not in seen:
                    ref = "overview"
                    data = {s: counts[s]["total"] for s in STATES}
                elif (name == "inspect_state" and set(args) == {"state"} and args["state"] in STATES
                      and "overview" in seen and args["state"] not in seen):
                    ref = args["state"]
                    data = counts[ref]
                elif name == "inspect_signals" and signals is not None and not args and "overview" in seen and "signals" not in seen:
                    ref, data = "signals", signals
                elif name == "finish":
                    validate_finish(args, seen, counts, signals)
                    trace.append({"tool": name, "evidence": args["evidence"]})
                    result.update(decision=args["decision"], evidence=args["evidence"], status="COMPLETED",
                                  reference_agreement=args["decision"] == result["reference_decision"])
                    return result
                else:
                    raise ValueError("disallowed or repeated tool")
                seen.add(ref)
                trace.append({"tool": name, "ref": ref, "data": data})
                history = [*history, *output, {"type": "function_call_output", "call_id": call_id,
                                               "output": json.dumps(data, separators=(",", ":"))}]
    except (ValueError, TypeError, AttributeError, KeyError, OverflowError, httpx.HTTPError, TimeoutError):
        result["status"] = "FAILED_CLOSED"
        return result
    result["status"] = "TURN_LIMIT"
    return result


async def provider_request(client, payload):
    require_external_inference()
    async with client.stream("POST", "https://api.openai.com/v1/responses", json=payload) as response:
        response.raise_for_status()
        body = bytearray()
        if response.headers.get("content-encoding", "identity").lower() != "identity":
            raise ValueError("compressed provider response unsupported")
        async for chunk in response.aiter_raw():
            if len(body) + len(chunk) > MAX_RESPONSE_BYTES:
                raise ValueError("provider response too large")
            body.extend(chunk)
    return strict_json_loads(body)


async def run(report, model, key):
    require_external_inference()
    async with httpx.AsyncClient(headers={"Authorization": f"Bearer {key}", "Accept-Encoding": "identity"},
                                 timeout=10, trust_env=False, follow_redirects=False) as client:
        return await investigate(report, model, lambda payload: provider_request(client, payload))


def write_report(path, result):
    """Publish a complete private report without overwriting an existing file."""
    path = Path(path)
    temp = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as stream:
            temp = Path(stream.name)
            json.dump(result, stream, ensure_ascii=True, allow_nan=False)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        if os.name == "nt":
            # Windows rename fails when the destination exists. Unlike
            # hard links, it also works on filesystems without link support.
            os.rename(temp, path)
        else:
            os.link(temp, path)
    finally:
        if temp is not None:
            temp.unlink(missing_ok=True)


def require_recent_observation(report, max_age_seconds, *, now=None):
    """Reject stale, future-dated, or timezone-ambiguous observations before provider use."""
    if type(max_age_seconds) is not int or not 1 <= max_age_seconds <= 3600:
        raise ValueError("invalid observation age limit")
    stamp = report.get("observed_at")
    if not isinstance(stamp, str):
        raise ValueError("missing observation time")
    observed = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
    if observed.tzinfo is None:
        raise ValueError("observation time must include timezone")
    current = now if now is not None else datetime.now(UTC)
    age = (current - observed).total_seconds()
    if not -30 <= age <= max_age_seconds:
        raise ValueError("observation outside freshness window")


def correlate_alerts(
    report,
    *,
    min_pending_seconds: int = 60,
    slo_burn_services=None,
) -> dict:
    """Group duplicate instance alerts, suppress transient/low-severity noise, and preserve critical/SLO-burn alerts."""
    if (not isinstance(report, dict) or report.get("schema_version") != 1
            or report.get("source") != "prometheus_active_alerts"):
        raise ValueError("unsupported observation schema")
    if type(min_pending_seconds) is not int or min_pending_seconds < 0:
        raise ValueError("min_pending_seconds must be a non-negative integer")
    alerts = report.get("alerts")
    if not isinstance(alerts, list) or len(alerts) > MAX_ALERTS:
        raise ValueError("invalid alert list")

    observed_at = None
    if isinstance(report.get("observed_at"), str):
        observed_at = datetime.fromisoformat(report["observed_at"].replace("Z", "+00:00"))
        if observed_at.tzinfo is None:
            raise ValueError("observation time must include timezone")
        observed_at = observed_at.astimezone(UTC)

    burn_services = set(slo_burn_services or ())
    evidence = report.get("service_evidence")
    if isinstance(evidence, dict) and isinstance(evidence.get("services"), dict):
        for svc_name, group in evidence["services"].items():
            if isinstance(svc_name, str) and isinstance(group, dict):
                signals = group.get("signals")
                if (
                    (isinstance(signals, dict) and isinstance(signals.get("slo_burn"), dict))
                    and (signals["slo_burn"].get("breached") is True)
                ):
                    burn_services.add(svc_name)

    grouped: dict[tuple[str, str, str, str], dict] = {}
    critical_total = 0
    for row in alerts:
        if not isinstance(row, dict) or row.get("state") not in STATES or not isinstance(row.get("labels"), dict):
            raise ValueError("invalid alert record")
        labels = row["labels"]
        alertname = labels.get("alertname")
        if not isinstance(alertname, str) or not alertname:
            raise ValueError("alert missing alertname")
        service = labels.get("service") if isinstance(labels.get("service"), str) else ""
        raw_sev = labels.get("severity")
        severity = raw_sev if raw_sev in SEVERITIES else "other"
        state = row["state"]
        if severity == "critical":
            critical_total += 1

        age_s = None
        active_at_iso = row.get("active_at")
        if isinstance(active_at_iso, str):
            ts = datetime.fromisoformat(active_at_iso.replace("Z", "+00:00"))
            if ts.tzinfo is None:
                raise ValueError("alert timestamp must include timezone")
            ts_utc = ts.astimezone(UTC)
            active_at_iso = ts_utc.isoformat()
            if observed_at is not None:
                age_s = max(0.0, (observed_at - ts_utc).total_seconds())

        key = (service, alertname, severity, state)
        entry = grouped.get(key)
        if entry is None:
            grouped[key] = {
                "service": service or None,
                "alertname": alertname,
                "severity": severity,
                "state": state,
                "count": 1,
                "earliest_active_at": active_at_iso,
                "latest_active_at": active_at_iso,
                "max_age_seconds": age_s,
                "slo_burn_breached": bool(service and service in burn_services),
            }
        else:
            entry["count"] += 1
            if active_at_iso is not None:
                if entry["earliest_active_at"] is None or active_at_iso < entry["earliest_active_at"]:
                    entry["earliest_active_at"] = active_at_iso
                if entry["latest_active_at"] is None or active_at_iso > entry["latest_active_at"]:
                    entry["latest_active_at"] = active_at_iso
            if age_s is not None:
                entry["max_age_seconds"] = age_s if entry["max_age_seconds"] is None else max(entry["max_age_seconds"], age_s)

    sev_rank = {"critical": 0, "warning": 1, "info": 2, "other": 3}
    state_rank = {"firing": 0, "pending": 1}
    actionable = []
    suppressed = []
    critical_retained = 0
    slo_burn_escalations = 0
    suppressed_raw_alerts = 0
    grouped_duplicate_alerts = 0
    true_noise_suppressed_alerts = 0

    for entry in grouped.values():
        is_critical = entry["severity"] == "critical"
        slo_burn = entry["slo_burn_breached"]
        if slo_burn:
            slo_burn_escalations += 1
        max_age = entry["max_age_seconds"]
        reason = None
        if not is_critical and not slo_burn:
            if entry["state"] == "pending" and max_age is not None and max_age < min_pending_seconds:
                reason = "TRANSIENT_PENDING"
            elif entry["severity"] in ("info", "other"):
                reason = "LOW_SEVERITY_NOISE"

        record = {**entry, "suppressed": reason is not None, "suppression_reason": reason}
        if reason is not None:
            suppressed.append(record)
            suppressed_raw_alerts += entry["count"]
            true_noise_suppressed_alerts += entry["count"]
        else:
            actionable.append(record)
            if entry["count"] > 1:
                grouped_duplicate_alerts += entry["count"] - 1
            if is_critical:
                critical_retained += entry["count"]
            elif entry["count"] > 1:
                suppressed_raw_alerts += entry["count"] - 1

    actionable.sort(key=lambda g: (
        not g["slo_burn_breached"],
        sev_rank[g["severity"]],
        state_rank[g["state"]],
        -g["count"],
        g["service"] or "",
        g["alertname"],
    ))
    total_alerts = len(alerts)
    return {
        "schema_version": 1,
        "scope": "READ_ONLY_ALERT_CORRELATION",
        "total_alerts": total_alerts,
        "actionable_groups": len(actionable),
        "suppressed_groups": len(suppressed),
        "suppressed_raw_alerts": suppressed_raw_alerts,
        "grouped_duplicate_alerts": grouped_duplicate_alerts,
        "true_noise_suppressed_alerts": true_noise_suppressed_alerts,
        "grouping_compression_ratio": grouped_duplicate_alerts / total_alerts if total_alerts else 0.0,
        "true_noise_suppression_ratio": true_noise_suppressed_alerts / total_alerts if total_alerts else 0.0,
        "noise_reduction_ratio": (total_alerts - len(actionable)) / total_alerts if total_alerts else 0.0,
        "noise_suppression_ratio": suppressed_raw_alerts / total_alerts if total_alerts else 0.0,
        "critical_total": critical_total,
        "critical_retained": critical_retained,
        "critical_recall": critical_retained / critical_total if critical_total else 1.0,
        "slo_burn_escalations": slo_burn_escalations,
        "groups": actionable,
        "suppressed": suppressed,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--journal", required=True)
    parser.add_argument("--source-id", required=True)
    parser.add_argument("--model", required=True)
    parser.add_argument("--output", type=Path, required=True, help="new private report file")
    parser.add_argument("--max-age-seconds", type=int, default=300)
    parser.add_argument("--allow-provider", action="store_true", help="explicit consent to send aggregate counts")
    args = parser.parse_args()
    key = os.getenv("OPENAI_API_KEY")
    if not args.allow_provider or not key:
        parser.error("provider opt-in and API credential required")
    if not 1 <= len(args.model) <= 128 or any(c.isspace() or ord(c) < 32 for c in args.model):
        parser.error("invalid model identifier")
    if args.output.exists():
        parser.error("report already exists")
    try:
        report = latest_snapshot(args.journal, args.source_id)
        require_recent_observation(report, args.max_age_seconds)
        result = asyncio.run(run(report, args.model, key))
        write_report(args.output, result)
    except (ValueError, TypeError, OSError, OverflowError, sqlite3.Error, httpx.HTTPError):
        print("Unable to read or triage observation", file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=True, allow_nan=False))
    return 0 if result["status"] == "COMPLETED" else 1


if __name__ == "__main__":
    raise SystemExit(main())
