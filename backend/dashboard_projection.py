"""Opt-in, bounded dashboard projection. Never a recovery authority."""
from itertools import pairwise
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from backend.metric_evidence import finite

REGIONS = ("US-East", "US-West", "EU-Central", "AP-South", "Other", "Unknown")
METRICS = ("p50_ms", "p95_ms", "p99_ms", "error_ratio_1h", "availability_7d",
           "requests_per_second", "saturation_ratio")
PERCENTILES = METRICS[:3]


def dashboard_query_count(config):
    """Only approved local configuration may specify dashboard queries."""
    if "dashboard" not in config:
        return 0
    dashboard = config["dashboard"]
    if not isinstance(dashboard, dict) or not dashboard or not set(dashboard) <= set(config["services"]):
        raise ValueError("dashboard must reference configured services")
    count = 0
    for rule in dashboard.values():
        if not isinstance(rule, dict) or set(rule) != {"region", "queries"} or rule["region"] not in REGIONS:
            raise ValueError("invalid dashboard service configuration")
        queries = rule["queries"]
        if not isinstance(queries, dict) or not queries or not set(queries) <= set(METRICS):
            raise ValueError("invalid dashboard query keys")
        percentiles = set(queries).intersection(PERCENTILES)
        if percentiles and percentiles != set(PERCENTILES):
            raise ValueError("all three latency percentile queries required")
        for query in queries.values():
            if not isinstance(query, str) or not 1 <= len(query.strip()) <= 2048 or len(query) > 2048:
                raise ValueError("invalid dashboard query")
        count += len(queries)
    return count


def bounded_measurement(name, value):
    if value is None:
        return None
    maximum = 1e9 if name in (*PERCENTILES, "requests_per_second") else 1
    return value if finite(value) and 0 <= value <= maximum else None


def ordered_latency(values):
    measured = (value for value in values if value is not None)
    return all(low <= high for low, high in pairwise(measured))


class DashboardService(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)
    slot: int = Field(ge=1, le=8)
    region: Literal["US-East", "US-West", "EU-Central", "AP-South", "Other", "Unknown"]
    state: Literal["ATTENTION", "UNKNOWN", "WITHIN_CONFIGURED_THRESHOLDS"]
    firing: int = Field(ge=0, le=5000)
    pending: int = Field(ge=0, le=5000)
    p50_ms: float | None = Field(ge=0, le=1e9)
    p95_ms: float | None = Field(ge=0, le=1e9)
    p99_ms: float | None = Field(ge=0, le=1e9)
    error_ratio_1h: float | None = Field(ge=0, le=1)
    availability_7d: float | None = Field(ge=0, le=1)
    requests_per_second: float | None = Field(default=None, ge=0, le=1e9)
    saturation_ratio: float | None = Field(default=None, ge=0, le=1)
    slo_objective: float | None = Field(gt=0, lt=1)
    slo_state: Literal["BREACHED", "WITHIN_THRESHOLD", "UNAVAILABLE"] | None
    slo_burn_1h: float | None = Field(ge=0)
    slo_burn_6h: float | None = Field(ge=0)

    @model_validator(mode="after")
    def consistency(self):
        values = (self.p50_ms, self.p95_ms, self.p99_ms)
        if not ordered_latency(values):
            raise ValueError("inconsistent latency percentiles")
        if self.firing + self.pending > 5000 or ((self.firing or self.pending) and self.state != "ATTENTION"):
            raise ValueError("inconsistent service alert state")
        if (self.slo_objective is None) != (self.slo_state is None):
            raise ValueError("incomplete SLO definition")
        if self.slo_objective is None and (self.slo_burn_1h is not None or self.slo_burn_6h is not None):
            raise ValueError("burn rate without SLO")
        return self


def project_dashboard(evidence):
    """Project only enumerated regions, anonymous service slots and measured numbers."""
    if "dashboard" not in evidence:
        return None
    raw, groups = evidence["dashboard"], evidence["services"]
    if not isinstance(raw, dict) or not raw or not set(raw) <= set(groups):
        raise ValueError("invalid dashboard observation groups")
    services = []
    for slot, name in enumerate(sorted(groups), 1):
        group = groups[name]
        item = raw.get(name, {"region": "Unknown", "measurements": {}})
        if not isinstance(item, dict) or set(item) != {"region", "measurements"} or item["region"] not in REGIONS:
            raise ValueError("invalid dashboard observation")
        measured = item["measurements"]
        if not isinstance(measured, dict) or not set(measured) <= set(METRICS):
            raise ValueError("invalid dashboard measurement keys")
        values = {key: bounded_measurement(key, measured.get(key)) for key in METRICS}
        if not ordered_latency(values[key] for key in PERCENTILES):
            for key in PERCENTILES:
                values[key] = None
        signals = group["signals"]
        incomplete = any(signal["state"] in ("NO_DATA", "UNAVAILABLE") or signal.get("complete") is False
                         for signal in signals.values())
        attention = group["firing"] or group["pending"] or any(signal["state"] == "BREACHED" for signal in signals.values())
        slo = signals.get("slo_burn")
        services.append(DashboardService(
            slot=slot, region=item["region"], firing=group["firing"], pending=group["pending"],
            state="ATTENTION" if attention else "UNKNOWN" if incomplete else "WITHIN_CONFIGURED_THRESHOLDS",
            **values, slo_objective=slo["objective"] if slo else None,
            slo_state=slo["state"] if slo else None,
            slo_burn_1h=slo["windows"]["1h"]["burn_rate"] if slo else None,
            slo_burn_6h=slo["windows"]["6h"]["burn_rate"] if slo else None,
        ))
    return services
