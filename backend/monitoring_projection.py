"""Bounded, anonymous monitoring summary; never a recovery command."""
import hashlib
import json
import re
from datetime import UTC, datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from backend.dashboard_projection import DashboardService, project_dashboard
from backend.evidence_consistency import validate_service_counts
from backend.metric_evidence import validate_signal

IDENTIFIER = re.compile(r"[A-Za-z0-9_.-]{1,64}\Z")
DECISIONS = ("REVIEW_FIRING", "REVIEW_METRICS", "REVIEW_PENDING", "INSUFFICIENT_TELEMETRY", "NO_ACTIVE_ALERTS")

# Require observed responses. A missing or quiet target cannot look recovered.
_HTTP = 'http_server_request_duration_seconds_count{service_name="repolens-backend",http_response_status_class='
_REQUESTS = f'sum(increase({_HTTP}~"2xx|5xx"}}[12s]))'
_SUCCESSES = f'sum(increase({_HTTP}"2xx"}}[12s]))'
REPOLENS_HTTP_SUCCESS_RULE = {
    "query": f"(({_SUCCESSES}) or (0 * ({_REQUESTS}))) / (({_REQUESTS}) > 0)",
    "threshold": 0.5,
    "direction": "below",
}
_REPOLENS_QUERY_DIGEST = hashlib.sha256(REPOLENS_HTTP_SUCCESS_RULE["query"].encode()).hexdigest()


class MonitoringSummary(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    firing: int = Field(ge=0, le=5000)
    pending: int = Field(ge=0, le=5000)
    unmatched: int = Field(ge=0, le=5000)
    breached: int = Field(ge=0, le=48)
    incomplete: int = Field(ge=0, le=48)
    telemetry_complete: bool
    decision: Literal["REVIEW_FIRING", "REVIEW_METRICS", "REVIEW_PENDING", "INSUFFICIENT_TELEMETRY", "NO_ACTIVE_ALERTS", "ABSTAIN"]
    status: Literal["COMPLETED", "FAILED_CLOSED", "TURN_LIMIT"]
    review_kind: Literal["LOCAL_RULE_TRIAGE", "READ_ONLY_OPERATOR_TRIAGE"]
    promotion_eligible: Literal[False] = False
    dashboard: list[DashboardService] | None = Field(default=None, min_length=1, max_length=8)
    repolens_http_success: Literal[0, 1] | None = None

    @model_validator(mode="before")
    @classmethod
    def require_non_authorizing(cls, data):
        if isinstance(data, dict) and data.get("promotion_eligible", False) is not False:
            raise ValueError("monitoring summary cannot authorize promotion")
        return data

    @model_validator(mode="after")
    def validate_consistency(self):
        if self.firing + self.pending > 5000 or self.unmatched > self.firing + self.pending:
            raise ValueError("inconsistent alert totals")
        if self.dashboard is not None:
            if [item.slot for item in self.dashboard] != list(range(1, len(self.dashboard) + 1)):
                raise ValueError("invalid service slot order")
            if sum(item.firing for item in self.dashboard) > self.firing or sum(item.pending for item in self.dashboard) > self.pending:
                raise ValueError("service alert totals exceed observation")
            if sum(item.firing + item.pending for item in self.dashboard) + self.unmatched != self.firing + self.pending:
                raise ValueError("service and unmatched alert totals disagree")
        if self.telemetry_complete != (self.incomplete == 0):
            raise ValueError("inconsistent telemetry completeness")
        expected = (DECISIONS[0] if self.firing else DECISIONS[1] if self.breached else DECISIONS[2] if self.pending
                    else DECISIONS[3] if self.incomplete else DECISIONS[4])
        if self.review_kind == "LOCAL_RULE_TRIAGE":
            if self.status != "COMPLETED" or self.decision != expected:
                raise ValueError("invalid local review")
        elif (self.status == "COMPLETED" and self.decision not in (expected, "ABSTAIN")) or (
                self.status != "COMPLETED" and self.decision != "ABSTAIN"):
            raise ValueError("invalid model review")
        return self


def snapshot_digest(report):
    return hashlib.sha256(json.dumps(report, sort_keys=True, separators=(",", ":"),
                                     allow_nan=False).encode()).hexdigest()


def identifier(value):
    if not isinstance(value, str) or not IDENTIFIER.fullmatch(value):
        raise ValueError("invalid monitoring identifier")
    return value


def project(observation, cycle):
    if (not isinstance(observation, dict) or observation.get("source") != "prometheus_active_alerts"
            or type(observation.get("schema_version")) is not int or observation["schema_version"] != 1):
        raise ValueError("invalid observation schema")
    evidence = observation["service_evidence"]
    if type(evidence.get("version")) is not int or evidence["version"] != 1:
        raise ValueError("invalid service evidence version")
    groups = evidence["services"]
    validate_service_counts(observation, groups)
    firing = sum(a["state"] == "firing" for a in observation["alerts"])
    pending = len(observation["alerts"]) - firing
    breached = incomplete = 0
    for group in groups.values():
        signals = group["signals"]
        if not isinstance(signals, dict) or not 1 <= len(signals) <= 6:
            raise ValueError("invalid signal count")
        for name, item in signals.items():
            state = validate_signal(name, item)
            breached += state == "BREACHED"
            incomplete += state in ("UNAVAILABLE", "NO_DATA") or item.get("complete") is False
    pin = snapshot_digest(observation)
    triage = cycle["triage"]
    if (cycle["scope"] != "READ_ONLY_MONITORING_CYCLE" or cycle["snapshot_sha256"] != pin
            or triage["snapshot_sha256"] != pin or cycle["telemetry_complete"] is not (incomplete == 0)
            or cycle["promotion_eligible"] is not False):
        raise ValueError("cycle identity or completeness mismatch")
    kind, status, decision = triage["scope"], triage["status"], triage["decision"]
    observed_at = datetime.fromisoformat(observation["observed_at"].replace("Z", "+00:00"))
    if observed_at.tzinfo is None:
        raise ValueError("observation timezone required")
    ratio = None
    if set(groups) == {"backend"}:
        signal = groups["backend"]["signals"].get("traffic", {})
        if (signal.get("query_sha256") == _REPOLENS_QUERY_DIGEST
                and signal.get("direction") == "below" and signal.get("threshold") == 0.5
                and signal.get("value") in (0, 1)):
            ratio = int(signal["value"])
    return observed_at.astimezone(UTC), MonitoringSummary(
        firing=firing, pending=pending, unmatched=evidence["unmatched_alerts"], breached=breached,
        incomplete=incomplete, telemetry_complete=incomplete == 0, decision=decision,
        status=status, review_kind=kind, dashboard=project_dashboard(evidence), repolens_http_success=ratio,
    )
