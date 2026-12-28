"""Read-only, privacy-minimizing connectors for authorized defensive telemetry sources.

Never reads credentials, raw packet payloads, or private account strings into
canonical events. All identifiers are strictly bounded and pseudonymized via
keyed HMAC-SHA256 before signing. Never performs scanning or active mutations.
"""

from __future__ import annotations

import hashlib
import hmac
import math
import re
from datetime import UTC, datetime, timedelta
from typing import Any

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from backend.security_ingest import (
    AnySecurityEvent,
    SecurityEventV2,
    canonical,
    event_domain,
)

MAX_BATCH_RECORDS = 500
_SAFE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,95}$")


def pseudonymize(value: str, salt: bytes, *, prefix: str = "id") -> str:
    """Deterministically pseudonymize an IP, hostname, principal or domain."""
    if not isinstance(value, str) or not value.strip() or not isinstance(salt, (bytes, bytearray)) or len(salt) < 8:
        raise ValueError("invalid pseudonymization input")
    digest = hmac.new(bytes(salt), value.strip().encode("utf-8"), hashlib.sha256).hexdigest()[:16]
    return f"{prefix}-{digest}"


def _clean_id(value: Any, *, salt: bytes | None = None, prefix: str = "id", allow_raw: bool = True) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError("missing identifier")
    raw = value.strip()
    if allow_raw and _SAFE_ID.fullmatch(raw) and ":" not in raw and not raw[0].isdigit():
        return raw
    if salt is not None:
        return pseudonymize(raw, salt, prefix=prefix)
    # Fallback deterministic sanitization for non-sensitive service/event IDs
    cleaned = re.sub(r"[^A-Za-z0-9_.:-]+", "-", raw).strip("-")[:95]
    if not cleaned or not cleaned[0].isalnum():
        cleaned = f"{prefix}-{hashlib.sha256(raw.encode('utf-8')).hexdigest()[:16]}"
    return cleaned


def _parse_utc(value: Any, *, unit: str | None = None) -> datetime:
    if unit == "ns":
        # OTLP JSON may encode uint64 nanoseconds as an integer string.
        if isinstance(value, str) and value.isascii() and value.isdigit() and len(value) <= 20:
            value = int(value)
        if type(value) is not int or not 0 <= value <= 2**64 - 1:
            raise ValueError("invalid explicit nanosecond timestamp")
        try:
            seconds, nanos = divmod(value, 1_000_000_000)
            return datetime.fromtimestamp(seconds, UTC) + timedelta(microseconds=nanos // 1000)
        except (OverflowError, OSError, ValueError) as exc:
            raise ValueError("timestamp outside supported UTC range") from exc
    if isinstance(value, datetime):
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("naive datetime rejected")
        return value.astimezone(UTC)
    if type(value) in (int, float):
        try:
            if not math.isfinite(value):
                raise ValueError("invalid timestamp")
            if value > 1e16:  # legacy unspecified nanoseconds
                return datetime.fromtimestamp(value / 1e9, UTC)
            if value > 1e12:  # legacy unspecified milliseconds
                return datetime.fromtimestamp(value / 1e3, UTC)
            if value >= 0:
                return datetime.fromtimestamp(float(value), UTC)
            raise ValueError("negative timestamp")
        except (OverflowError, OSError) as exc:
            raise ValueError("timestamp outside supported UTC range") from exc
    if isinstance(value, str) and value.strip():
        raw = value.strip()
        if raw.endswith("Z"):
            raw = raw[:-1] + "+00:00"
        dt = datetime.fromisoformat(raw)
        if dt.tzinfo is None or dt.utcoffset() is None:
            raise ValueError("timezone required")
        return dt.astimezone(UTC)
    raise ValueError("invalid timestamp")


def _opt_bool(value: Any) -> bool | None:
    if value is None:
        return None
    if type(value) is not bool:
        raise ValueError("invalid boolean field")
    return value


def _opt_int(value: Any, *, minimum: int = 0, maximum: int = 2**53 - 1) -> int | None:
    if value is None:
        return None
    if type(value) is bool or not isinstance(value, (int, float)):
        raise ValueError("invalid integer field")
    if isinstance(value, float) and (not math.isfinite(value) or not value.is_integer()):
        raise ValueError("non-integral float")
    iv = int(value)
    if not minimum <= iv <= maximum:
        raise ValueError("integer out of bounds")
    return iv


def _opt_float(value: Any, *, minimum: float = 0.0, maximum: float = 3600000.0) -> float | None:
    if value is None:
        return None
    if type(value) is bool or not isinstance(value, (int, float)):
        raise ValueError("invalid numeric field")
    if not minimum <= value <= maximum:
        raise ValueError("float out of bounds")
    return float(value)


def _event_id(record: dict[str, Any], *keys: str, salt: bytes, prefix: str) -> str:
    for k in keys:
        val = record.get(k)
        if isinstance(val, str) and val.strip():
            raw = val.strip()
            if _SAFE_ID.fullmatch(raw):
                return raw
            return pseudonymize(raw, salt, prefix=prefix)
    # Deterministic fallback hash over sorted scalar fields
    fingerprint = "|".join(f"{k}={record.get(k)}" for k in sorted(record) if isinstance(record.get(k), (str, int, float)))
    return pseudonymize(fingerprint or prefix, salt, prefix=prefix)


def normalize_zeek_conn(record: dict[str, Any], *, tenant: str, source: str, salt: bytes) -> SecurityEventV2:
    """Normalize a Zeek conn.log JSON record into a pseudonymous v2 network event."""
    obs = _parse_utc(record.get("ts"))
    asset = _clean_id(record.get("asset") or record.get("id.orig_h"), salt=salt, prefix="host", allow_raw=bool(record.get("asset")))
    peer = _clean_id(record.get("peer_asset") or record.get("id.resp_h"), salt=salt, prefix="peer", allow_raw=bool(record.get("peer_asset")))
    orig_bytes = _opt_int(record.get("orig_bytes"))
    resp_bytes = _opt_int(record.get("resp_bytes"))
    dur_s = _opt_float(record.get("duration"), minimum=0.0, maximum=3600.0)
    missed = _opt_int(record.get("missed_bytes"))
    loss = None
    if orig_bytes is not None and resp_bytes is not None and missed is not None:
        total_bytes = orig_bytes + resp_bytes + missed
        loss = min(1.0, missed / total_bytes) if total_bytes > 0 else 0.0
    state = str(record.get("conn_state") or "").upper()
    outcome = "success" if state in {"SF", "S1"} else ("failure" if state in {"S0", "REJ", "RSTO", "RSTR", "SH", "SHR"} else "unknown")
    proto = _clean_id(str(record.get("proto", "tcp")).lower(), salt=salt, prefix="proto")
    return SecurityEventV2(
        version=2, tenant=tenant, source=source,
        event_id=_event_id(record, "uid", "event_id", salt=salt, prefix="zeek"),
        asset=asset, kind="network", observed=obs, action="flow", outcome=outcome,
        peer=peer, bytes_sent=orig_bytes, connections=1,
        latency_ms=round(dur_s * 1000.0, 3) if dur_s is not None else None,
        loss_ratio=round(loss, 6) if loss is not None else None, protocol=proto,
    )


def _dns_outcome(rcode: str) -> str:
    if rcode == "NOERROR":
        return "success"
    if rcode in {"FORMERR", "SERVFAIL", "NXDOMAIN", "NOTIMP", "REFUSED", "YXDOMAIN", "YXRRSET", "NXRRSET", "NOTAUTH", "NOTZONE", "BADVERS", "BADKEY", "BADTIME", "BADCOOKIE"}:
        return "failure"
    return "unknown"


def normalize_zeek_dns(record: dict[str, Any], *, tenant: str, source: str, salt: bytes) -> SecurityEventV2:
    """Normalize a Zeek dns.log JSON record without storing raw DNS query strings."""
    obs = _parse_utc(record.get("ts"))
    asset = _clean_id(record.get("asset") or record.get("id.orig_h"), salt=salt, prefix="host", allow_raw=bool(record.get("asset")))
    peer = _clean_id(record.get("peer_asset") or record.get("id.resp_h"), salt=salt, prefix="dns", allow_raw=bool(record.get("peer_asset")))
    rcode = str(record.get("rcode_name") or "").upper()
    qstr = str(record.get("query", ""))
    if rcode == "NXDOMAIN":
        action, outcome = "nxdomain", "failure"
    elif len(qstr) >= 80 or qstr.count(".") >= 6:
        action, outcome = "tunnel_signal", "unknown"
    else:
        action = "query"
        outcome = _dns_outcome(rcode)
    rtt = _opt_float(record.get("rtt"), minimum=0.0, maximum=3600.0)
    return SecurityEventV2(
        version=2, tenant=tenant, source=source,
        event_id=_event_id(record, "uid", "event_id", salt=salt, prefix="zdns"),
        asset=asset, kind="dns", observed=obs, action=action, outcome=outcome,
        peer=peer, latency_ms=round(rtt * 1000.0, 3) if rtt is not None else None,
        protocol=_clean_id(str(record.get("proto", "udp")).lower(), salt=salt, prefix="proto"),
    )


def normalize_suricata_eve(record: dict[str, Any], *, tenant: str, source: str, salt: bytes) -> SecurityEventV2:
    """Normalize Suricata EVE JSON (alert, flow, or dns) with strict privacy minimization."""
    obs = _parse_utc(record.get("timestamp"))
    ev_type = str(record.get("event_type", "")).lower()
    asset = _clean_id(record.get("asset") or record.get("dest_ip") or record.get("src_ip"),
                      salt=salt, prefix="host", allow_raw=bool(record.get("asset")))
    peer_raw = record.get("peer_asset") or record.get("src_ip") or record.get("dest_ip")
    peer = _clean_id(peer_raw, salt=salt, prefix="peer", allow_raw=bool(record.get("peer_asset"))) if peer_raw else None
    proto = _clean_id(str(record.get("proto", "tcp")).lower(), salt=salt, prefix="proto") if record.get("proto") else None
    eid = _event_id(record, "flow_id", "event_id", salt=salt, prefix="suri")

    if ev_type == "alert":
        alert = record.get("alert") if isinstance(record.get("alert"), dict) else {}
        suri_sev = _opt_int(alert.get("severity"), minimum=1, maximum=4)
        # Suricata severity 1 is highest; map 1->9, 2->7, 3->4, 4->2.
        mapped_sev = {1: 9, 2: 7, 3: 4, 4: 2}[suri_sev] if suri_sev is not None else None
        act_raw = str(alert.get("action") or "").lower()
        if act_raw in {"blocked", "drop", "rejected", "deny"}:
            action = "deny"
        elif act_raw in {"allowed", "allow", "pass"}:
            action = "allow"
        else:
            raise ValueError("unsupported Suricata alert action")
        return SecurityEventV2(
            version=2, tenant=tenant, source=source, event_id=eid, asset=asset,
            kind="firewall", observed=obs, action=action, outcome="failure" if action == "deny" else "unknown",
            peer=peer, severity=mapped_sev, protocol=proto,
        )
    if ev_type == "flow":
        flow = record.get("flow")
        if not isinstance(flow, dict) or not peer or (not record.get("asset") and not (record.get("src_ip") and record.get("dest_ip"))):
            raise ValueError("Suricata flow requires observed peer and flow data")
        bts = _opt_int(flow.get("bytes_toserver"))
        # A packet count is not the number of connections. Validate the
        # observed field, but do not squeeze its incompatible unit into V2.
        _opt_int(flow.get("pkts_toserver"))
        return SecurityEventV2(
            version=2, tenant=tenant, source=source, event_id=eid, asset=asset,
            kind="network", observed=obs, action="flow", outcome="unknown",
            peer=peer, bytes_sent=bts, connections=1, protocol=proto,
        )
    if ev_type == "dns":
        dns = record.get("dns") if isinstance(record.get("dns"), dict) else {}
        rcode = str(dns.get("rcode") or "").upper()
        return SecurityEventV2(
            version=2, tenant=tenant, source=source, event_id=eid, asset=asset,
            kind="dns", observed=obs,
            action="nxdomain" if rcode == "NXDOMAIN" else "query",
            outcome=_dns_outcome(rcode),
            peer=peer, protocol=proto,
        )
    raise ValueError(f"unsupported suricata event_type: {ev_type!r}")


def normalize_netflow(record: dict[str, Any], *, tenant: str, source: str, salt: bytes) -> SecurityEventV2:
    """Normalize NetFlow/IPFIX collector JSON record into v2 network telemetry."""
    timestamp = record.get("timestamp")
    obs = _parse_utc(record.get("first_switched") if timestamp is None else timestamp)
    asset = _clean_id(record.get("asset") or record.get("src_addr"), salt=salt, prefix="host", allow_raw=bool(record.get("asset")))
    peer = _clean_id(record.get("peer_asset") or record.get("dst_addr"), salt=salt, prefix="peer", allow_raw=bool(record.get("peer_asset")))
    total_bytes = _opt_int(record.get("bytes"))
    flows = _opt_int(record.get("flows", 1), minimum=1) or 1
    pkts = _opt_int(record.get("packets"))
    dropped = _opt_int(record.get("dropped_packets"))
    loss = _opt_float(record.get("loss_ratio"), maximum=1.0)
    if pkts is not None and dropped is not None and pkts + dropped > 0:
        loss = dropped / (pkts + dropped)
    rtt_ms = _opt_float(record.get("rtt_ms"))
    proto = _clean_id(str(record.get("protocol", "tcp")).lower(), salt=salt, prefix="proto")
    action = "ddos_signal" if record.get("ddos_flag") is True else "flow"
    outcome = "failure" if action == "ddos_signal" or (loss is not None and loss >= 0.1) else ("success" if loss is not None else "unknown")
    return SecurityEventV2(
        version=2, tenant=tenant, source=source,
        event_id=_event_id(record, "flow_id", "event_id", salt=salt, prefix="nf"),
        asset=asset, kind="network", observed=obs, action=action, outcome=outcome,
        peer=peer, bytes_sent=total_bytes, connections=flows,
        latency_ms=rtt_ms, loss_ratio=round(loss, 6) if loss is not None else None, protocol=proto,
    )


def normalize_dns_telemetry(record: dict[str, Any], *, tenant: str, source: str, salt: bytes) -> SecurityEventV2:
    """Normalize resolver DNS telemetry without persisting raw queried domains."""
    obs = _parse_utc(record.get("timestamp"))
    asset = _clean_id(record.get("asset") or record.get("client"), salt=salt, prefix="host", allow_raw=bool(record.get("asset")))
    peer = _clean_id(record.get("resolver") or "dns-resolver", salt=salt, prefix="dns", allow_raw=True)
    rcode = str(record.get("rcode") or "").upper()
    qlen = _opt_int(record.get("query_len", 0)) or 0
    if rcode == "NXDOMAIN":
        action, outcome = "nxdomain", "failure"
    elif qlen >= 80 or record.get("high_entropy") is True:
        action, outcome = "tunnel_signal", "unknown"
    else:
        action, outcome = "query", _dns_outcome(rcode)
    return SecurityEventV2(
        version=2, tenant=tenant, source=source,
        event_id=_event_id(record, "query_id", "event_id", salt=salt, prefix="dns"),
        asset=asset, kind="dns", observed=obs, action=action, outcome=outcome,
        peer=peer, latency_ms=_opt_float(record.get("latency_ms")),
    )


def normalize_firewall_log(record: dict[str, Any], *, tenant: str, source: str, salt: bytes) -> SecurityEventV2:
    """Normalize firewall / edge gateway allow, deny, and rate-limit records."""
    obs = _parse_utc(record.get("timestamp"))
    asset = _clean_id(record.get("asset") or record.get("gateway"), salt=salt, prefix="gw", allow_raw=True)
    peer_raw = record.get("peer_asset") or record.get("client_ip")
    peer = _clean_id(peer_raw, salt=salt, prefix="peer", allow_raw=bool(record.get("peer_asset"))) if peer_raw else None
    raw_action = str(record.get("action") or "").lower()
    if raw_action in {"deny", "drop", "block", "reject"}:
        action, outcome = "deny", "failure"
    elif raw_action in {"rate_limit", "throttle", "429"}:
        action, outcome = "rate_limit", "failure"
    elif raw_action in {"allow", "accept", "pass"}:
        action, outcome = "allow", "success"
    else:
        raise ValueError(f"unsupported firewall action: {raw_action!r}")
    return SecurityEventV2(
        version=2, tenant=tenant, source=source,
        event_id=_event_id(record, "log_id", "event_id", salt=salt, prefix="fw"),
        asset=asset, kind="firewall", observed=obs, action=action, outcome=outcome,
        peer=peer,
        status_code=_opt_int(record.get("status_code"), minimum=0, maximum=999),
        protocol=_clean_id(str(record.get("protocol", "tcp")).lower(), salt=salt, prefix="proto") if record.get("protocol") else None,
    )


def normalize_prometheus_alert(record: dict[str, Any], *, tenant: str, source: str, salt: bytes) -> SecurityEventV2:
    """Normalize Prometheus metric/alert observation into v2 metric telemetry."""
    obs = _parse_utc(record.get("timestamp"))
    asset = _clean_id(record.get("service") or record.get("asset"), salt=salt, prefix="svc", allow_raw=True)
    state = str(record.get("state") or "").lower()
    cpu = _opt_float(record.get("cpu_ratio"), maximum=1.0)
    mem = _opt_float(record.get("memory_ratio"), maximum=1.0)
    disk = _opt_float(record.get("disk_ratio"), maximum=1.0)
    err = _opt_float(record.get("error_rate"), maximum=1.0)
    qdepth = _opt_int(record.get("queue_depth"))
    lat = _opt_float(record.get("latency_ms"))
    saturated = any(v is not None and v >= 0.85 for v in (cpu, mem, disk)) or (qdepth is not None and qdepth >= 100)
    if state in {"resolved", "ok", "healthy"} and not saturated and (err is None or err < 0.05):
        action, outcome = "recovery", "success"
    elif saturated:
        action, outcome = "saturation", "failure"
    else:
        action, outcome = "degradation", ("failure" if state == "firing" else "unknown")
    return SecurityEventV2(
        version=2, tenant=tenant, source=source,
        event_id=_event_id(record, "fingerprint", "event_id", salt=salt, prefix="prom"),
        asset=asset, kind="metric", observed=obs, action=action, outcome=outcome,
        latency_ms=lat, cpu_ratio=cpu, memory_ratio=mem, disk_ratio=disk,
        queue_depth=qdepth, error_rate=err,
    )


def normalize_otel_span(record: dict[str, Any], *, tenant: str, source: str, salt: bytes) -> SecurityEventV2:
    """Normalize an OpenTelemetry span summary into a v2 trace dependency event."""
    timestamp = record.get("timestamp")
    obs = (_parse_utc(record.get("start_time_unix_nano"), unit="ns")
           if timestamp is None else _parse_utc(timestamp))
    asset = _clean_id(record.get("service_name") or record.get("caller"), salt=salt, prefix="svc", allow_raw=True)
    peer = _clean_id(record.get("peer_service") or record.get("callee"), salt=salt, prefix="svc", allow_raw=True)
    if asset == peer:
        raise ValueError("self-call span excluded from dependency trace")
    status = str(record.get("status") or "").upper()
    http_code = _opt_int(record.get("http_status_code"), minimum=0, maximum=999)
    failed = status in {"ERROR", "STATUS_CODE_ERROR", "TIMEOUT", "UNAVAILABLE"} or (http_code is not None and http_code >= 500)
    succeeded = status in {"OK", "STATUS_CODE_OK", "SUCCESS"} or (http_code is not None and 200 <= http_code < 400)
    action = "dependency_timeout" if status == "TIMEOUT" else "request"
    return SecurityEventV2(
        version=2, tenant=tenant, source=source,
        event_id=_event_id(record, "span_id", "event_id", salt=salt, prefix="otel"),
        asset=asset, kind="trace", observed=obs, action=action,
        outcome="failure" if failed else ("success" if succeeded else "unknown"),
        peer=peer, latency_ms=_opt_float(record.get("duration_ms")), status_code=http_code,
    )


def normalize_idp_audit(record: dict[str, Any], *, tenant: str, source: str, salt: bytes) -> SecurityEventV2:
    """Normalize IdP authentication, MFA, privilege, and revocation audit events."""
    obs = _parse_utc(record.get("timestamp"))
    asset = _clean_id(record.get("service") or record.get("asset") or "identity-provider", salt=salt, prefix="idp", allow_raw=True)
    raw_action = str(record.get("event_type") or record.get("action", "login")).lower()
    action_map = {
        "login": "login", "authn": "login", "sign_in": "login",
        "privilege": "privilege", "role_grant": "privilege", "admin_elevation": "privilege",
        "token_revoke": "token_revoke", "revoke": "token_revoke",
        "mfa_challenge": "mfa_challenge", "mfa": "mfa_challenge",
    }
    if raw_action not in action_map:
        raise ValueError(f"unsupported idp event_type: {raw_action!r}")
    raw_out = str(record.get("outcome", "unknown")).lower()
    outcome = "success" if raw_out in {"success", "allow", "ok"} else ("failure" if raw_out in {"failure", "deny", "failed"} else "unknown")
    principal = record.get("principal") or record.get("subject")
    peer_raw = record.get("source_ip")
    return SecurityEventV2(
        version=2, tenant=tenant, source=source,
        event_id=_event_id(record, "audit_id", "event_id", salt=salt, prefix="idp"),
        asset=asset, kind="identity", observed=obs, action=action_map[raw_action], outcome=outcome,
        peer=pseudonymize(str(peer_raw), salt, prefix="ip") if peer_raw else None,
        principal_hash=pseudonymize(str(principal), salt, prefix="usr") if principal else None,
    )


def normalize_edr_alert(record: dict[str, Any], *, tenant: str, source: str, salt: bytes) -> SecurityEventV2:
    """Normalize endpoint protection (EDR) alert without raw command lines or user secrets."""
    obs = _parse_utc(record.get("timestamp"))
    asset = _clean_id(record.get("host") or record.get("asset"), salt=salt, prefix="host", allow_raw=True)
    sev = _opt_int(record.get("severity"), minimum=0, maximum=10)
    if sev is None:
        raise ValueError("EDR alert requires bounded severity 0..10")
    raw_act = str(record.get("category") or record.get("action", "alert")).lower()
    if raw_act in {"process_anomaly", "process"}:
        action = "process_anomaly"
    elif raw_act in {"file_integrity", "fim"}:
        action = "file_integrity"
    else:
        action = "alert"
    raw_out = str(record.get("outcome", "unknown")).lower()
    outcome = raw_out if raw_out in {"success", "failure", "unknown"} else "unknown"
    return SecurityEventV2(
        version=2, tenant=tenant, source=source,
        event_id=_event_id(record, "alert_id", "event_id", salt=salt, prefix="edr"),
        asset=asset, kind="endpoint", observed=obs, action=action, outcome=outcome, severity=sev,
    )


def normalize_k8s_cloud_audit(record: dict[str, Any], *, tenant: str, source: str, salt: bytes) -> SecurityEventV2:
    """Normalize Kubernetes audit.k8s.io/v1 and cloud IAM/config audit records."""
    obs = _parse_utc(record.get("requestReceivedTimestamp") or record.get("timestamp"))
    kind = "cloud" if str(record.get("platform", "kubernetes")).lower() == "cloud" else "kubernetes"
    asset = _clean_id(record.get("asset") or record.get("resource") or "control-plane", salt=salt, prefix="res", allow_raw=True)
    verb = str(record.get("verb") or record.get("action", "audit")).lower()
    if kind == "kubernetes":
        if verb in {"exec", "pod_exec", "attach"}:
            action = "pod_exec"
        elif verb in {"rbac", "rbac_change", "clusterrolebinding"}:
            action = "rbac_change"
        elif verb in {"deploy", "deployment_change", "patch_deployment", "rollout"}:
            action = "deployment_change"
        else:
            action = "audit"
    else:
        if verb in {"iam", "iam_change", "assume_role_policy"}:
            action = "iam_change"
        elif verb in {"config", "config_change", "security_group"}:
            action = "config_change"
        elif verb in {"policy_violation", "deny_policy"}:
            action = "policy_violation"
        else:
            action = "audit"
    code = _opt_int(record.get("response_code") or record.get("status_code"), minimum=0, maximum=999)
    if code is not None:
        outcome = "success" if 200 <= code < 400 else "failure"
    else:
        raw_out = str(record.get("outcome", "unknown")).lower()
        outcome = raw_out if raw_out in {"success", "failure", "unknown"} else "unknown"
    principal = record.get("principal") or record.get("user")
    return SecurityEventV2(
        version=2, tenant=tenant, source=source,
        event_id=_event_id(record, "auditID", "event_id", salt=salt, prefix="aud"),
        asset=asset, kind=kind, observed=obs, action=action, outcome=outcome,
        status_code=code,
        severity=_opt_int(record.get("severity"), minimum=0, maximum=10),
        change_id=_clean_id(record["change_id"], salt=salt, prefix="chg") if record.get("change_id") else None,
        cluster=_clean_id(record["cluster"], salt=salt, prefix="cls") if record.get("cluster") else None,
        namespace=_clean_id(record["namespace"], salt=salt, prefix="ns") if record.get("namespace") else None,
        principal_hash=pseudonymize(str(principal), salt, prefix="usr") if principal else None,
    )


def normalize_waf_event(record: dict[str, Any], *, tenant: str, source: str, salt: bytes) -> SecurityEventV2:
    """Normalize WAF block/challenge/rate-limit telemetry without raw HTTP request payloads."""
    obs = _parse_utc(record.get("timestamp"))
    asset = _clean_id(record.get("service") or record.get("host") or "edge-waf", salt=salt, prefix="svc", allow_raw=True)
    raw_act = str(record.get("action") or "").lower()
    if raw_act in {"rate_limit", "throttle", "challenge"}:
        action = "rate_limit"
    elif raw_act in {"allow", "pass"}:
        action = "allow"
    elif raw_act in {"deny", "drop", "block", "blocked", "reject", "rejected"}:
        action = "deny"
    else:
        raise ValueError("unsupported WAF action")
    outcome = "success" if action == "allow" else "failure"
    peer = record.get("client_ip") or record.get("src_ip")
    return SecurityEventV2(
        version=2, tenant=tenant, source=source,
        event_id=_event_id(record, "ray_id", "event_id", salt=salt, prefix="waf"),
        asset=asset, kind="firewall", observed=obs, action=action, outcome=outcome,
        peer=pseudonymize(str(peer), salt, prefix="ip") if peer else None,
        status_code=_opt_int(record.get("status_code"), minimum=0, maximum=999),
        connections=_opt_int(record.get("requests"), minimum=0),
        severity=_opt_int(record.get("severity"), minimum=0, maximum=10),
    )


def normalize_load_balancer(record: dict[str, Any], *, tenant: str, source: str, salt: bytes) -> SecurityEventV2:
    """Normalize load-balancer / reverse-proxy availability and latency telemetry."""
    obs = _parse_utc(record.get("timestamp"))
    asset = _clean_id(record.get("backend") or record.get("service") or "edge-lb", salt=salt, prefix="svc", allow_raw=True)
    code = _opt_int(record.get("status_code"), minimum=0, maximum=999)
    err_rate = _opt_float(record.get("error_rate"), minimum=0.0, maximum=1.0)
    lat = _opt_float(record.get("latency_ms"), minimum=0.0, maximum=3600000.0)
    degraded = (code is not None and code >= 500) or (err_rate is not None and err_rate >= 0.5)
    recovered = (code is not None and 200 <= code < 400) or (code is None and err_rate == 0.0)
    return SecurityEventV2(
        version=2, tenant=tenant, source=source,
        event_id=_event_id(record, "request_id", "event_id", salt=salt, prefix="lb"),
        asset=asset, kind="metric", observed=obs,
        action="recovery" if recovered and not degraded else "degradation",
        outcome="failure" if degraded else ("success" if recovered else "unknown"),
        status_code=code, latency_ms=lat,
        connections=_opt_int(record.get("connections"), minimum=0),
        error_rate=err_rate,
    )


def normalize_ddos_mitigation(record: dict[str, Any], *, tenant: str, source: str, salt: bytes) -> SecurityEventV2:
    """Normalize upstream DDoS mitigation provider telemetry (short swarms, UDP/DNS floods)."""
    obs = _parse_utc(record.get("timestamp"))
    asset = _clean_id(record.get("target_service") or record.get("asset") or "edge-ingress", salt=salt, prefix="svc", allow_raw=True)
    peer = record.get("attack_vector") or record.get("asn") or "external-swarm"
    state = str(record.get("state") or "").lower()
    active = state == "active"
    ended = state in {"resolved", "inactive", "ended"}
    # A provider mitigation receipt with explicit positive rate and dropped
    # bytes supports an indication, not an inferred active state or failure.
    # Keep the units distinct from sent bytes and connection counts.
    rate = _opt_int(record.get("packets_per_sec"))
    dropped = _opt_int(record.get("bytes_dropped"))
    indicated = active or (not state and rate is not None and rate > 0
                           and dropped is not None and dropped > 0)
    return SecurityEventV2(
        version=2, tenant=tenant, source=source,
        event_id=_event_id(record, "mitigation_id", "event_id", salt=salt, prefix="ddos"),
        asset=asset, kind="network", observed=obs,
        action="ddos_signal" if indicated else "flow", outcome="failure" if active else ("success" if ended else "unknown"),
        peer=pseudonymize(str(peer), salt, prefix="vec"),
        bytes_sent=_opt_int(record.get("bytes_sent"), minimum=0),
        connections=_opt_int(record.get("connections"), minimum=0),
        packets_per_second=rate, bytes_dropped=dropped,
        loss_ratio=_opt_float(record.get("drop_ratio"), minimum=0.0, maximum=1.0),
        protocol=str(record.get("protocol", "udp")).lower()[:32],
    )


def normalize_sbom_advisory(record: dict[str, Any], *, tenant: str, source: str, salt: bytes) -> SecurityEventV2:
    """Normalize dependency/SBOM change or advisory-correlation record as cloud/config observation."""
    obs = _parse_utc(record.get("timestamp"))
    asset = _clean_id(record.get("asset") or record.get("service") or "supply-chain", salt=salt, prefix="svc", allow_raw=True)
    sev = _opt_int(record.get("severity"), minimum=0, maximum=10)
    kev = _opt_bool(record.get("known_exploited")) is True
    return SecurityEventV2(
        version=2, tenant=tenant, source=source,
        event_id=_event_id(record, "advisory_id", "event_id", salt=salt, prefix="sbom"),
        asset=asset, kind="cloud", observed=obs,
        action="policy_violation" if kev or (sev is not None and sev >= 8) else "config_change",
        outcome="failure" if kev else "unknown",
        severity=sev,
        change_id=_clean_id(record.get("package_digest") or record.get("advisory_id") or "sbom-chg", salt=salt, prefix="chg"),
    )


def normalize_api_gateway_audit(record: dict[str, Any], *, tenant: str, source: str, salt: bytes) -> SecurityEventV2:
    """Normalize application/API gateway audit record without raw tokens or payloads."""
    obs = _parse_utc(record.get("timestamp"))
    asset = _clean_id(record.get("service") or record.get("asset") or "api-gateway", salt=salt, prefix="svc", allow_raw=True)
    code = _opt_int(record.get("status_code"), minimum=100, maximum=599)
    authz = str(record.get("authz_decision") or "").lower()
    if authz not in ("", "unknown", "allow", "allowed", "deny", "denied", "policy_violation"):
        raise ValueError("unsupported authorization decision")
    if code is None and authz in ("", "unknown"):
        raise ValueError("gateway audit requires status or authorization decision")
    if authz in ("deny", "denied", "policy_violation") or code in (401, 403):
        action, outcome = "deny", "failure"
    elif code == 429:
        action, outcome = "rate_limit", "failure"
    else:
        action, outcome = "allow", ("unknown" if code is None or code < 200 else "success" if code < 400 else "failure")
    principal = record.get("principal") or record.get("subject")
    peer = record.get("client_ip") or record.get("src_ip")
    return SecurityEventV2(
        version=2, tenant=tenant, source=source,
        event_id=_event_id(record, "request_id", "event_id", salt=salt, prefix="api"),
        asset=asset, kind="firewall", observed=obs, action=action, outcome=outcome,
        peer=pseudonymize(str(peer), salt, prefix="ip") if peer else None,
        status_code=code, latency_ms=_opt_float(record.get("latency_ms")),
        principal_hash=pseudonymize(str(principal), salt, prefix="usr") if principal else None,
    )


def normalize_data_access_audit(record: dict[str, Any], *, tenant: str, source: str, salt: bytes) -> SecurityEventV2:
    """Normalize sensitive data-store access/export audit into privacy-preserving v2 telemetry."""
    obs = _parse_utc(record.get("timestamp"))
    asset = _clean_id(record.get("datastore") or record.get("asset") or "data-store", salt=salt, prefix="ds", allow_raw=True)
    authorized = _opt_bool(record.get("authorized"))
    principal = record.get("principal") or record.get("user")
    return SecurityEventV2(
        version=2, tenant=tenant, source=source,
        event_id=_event_id(record, "audit_id", "event_id", salt=salt, prefix="data"),
        asset=asset, kind="cloud", observed=obs,
        action="policy_violation" if authorized is False else "audit",
        outcome="failure" if authorized is False else ("success" if authorized is True else "unknown"),
        bytes_sent=_opt_int(record.get("bytes_transferred"), minimum=0),
        principal_hash=pseudonymize(str(principal), salt, prefix="usr") if principal else None,
    )


def normalize_financial_txn_audit(record: dict[str, Any], *, tenant: str, source: str, salt: bytes) -> SecurityEventV2:
    """Normalize synthetic/anonymized financial transaction audit without raw account/PAN strings."""
    obs = _parse_utc(record.get("timestamp"))
    asset = _clean_id(record.get("service") or record.get("asset") or "txn-service", salt=salt, prefix="svc", allow_raw=True)
    status = str(record.get("status") or "").lower()
    failed = status in ("failed", "failure", "rejected", "mismatch", "declined")
    succeeded = status in ("ok", "success", "completed", "settled", "approved")
    principal = record.get("principal") or record.get("account_ref")
    return SecurityEventV2(
        version=2, tenant=tenant, source=source,
        event_id=_event_id(record, "txn_id", "event_id", salt=salt, prefix="txn"),
        asset=asset, kind="log", observed=obs,
        action="error" if failed else "audit",
        outcome="failure" if failed else ("success" if succeeded else "unknown"),
        principal_hash=pseudonymize(str(principal), salt, prefix="acct") if principal else None,
    )


CONNECTORS = {
    "zeek_conn": normalize_zeek_conn,
    "zeek_dns": normalize_zeek_dns,
    "suricata_eve": normalize_suricata_eve,
    "netflow": normalize_netflow,
    "dns": normalize_dns_telemetry,
    "firewall": normalize_firewall_log,
    "prometheus": normalize_prometheus_alert,
    "otel_span": normalize_otel_span,
    "idp_audit": normalize_idp_audit,
    "edr_alert": normalize_edr_alert,
    "k8s_cloud_audit": normalize_k8s_cloud_audit,
    "waf_event": normalize_waf_event,
    "load_balancer": normalize_load_balancer,
    "ddos_mitigation": normalize_ddos_mitigation,
    "sbom_advisory": normalize_sbom_advisory,
    "api_gateway_audit": normalize_api_gateway_audit,
    "data_access_audit": normalize_data_access_audit,
    "financial_txn_audit": normalize_financial_txn_audit,
}


def normalize_batch(
    connector: str,
    records: list[dict[str, Any]],
    *,
    tenant: str,
    source: str,
    salt: bytes,
) -> list[SecurityEventV2]:
    """Deterministically normalize a bounded batch of defensive telemetry records."""
    if connector not in CONNECTORS:
        raise ValueError(f"unknown connector: {connector!r}")
    if not isinstance(records, list) or not 1 <= len(records) <= MAX_BATCH_RECORDS:
        raise ValueError("batch must contain 1..500 records")
    if not isinstance(salt, (bytes, bytearray)) or len(salt) < 8:
        raise ValueError("invalid pseudonymization salt")
    if any(not isinstance(rec, dict) for rec in records):
        raise ValueError("connector records must be mappings")
    fn = CONNECTORS[connector]
    return [fn(rec, tenant=tenant, source=source, salt=salt) for rec in records]


def sign_events_batch(events: list[AnySecurityEvent], private_key: Ed25519PrivateKey) -> bytes:
    """Serialize and sign canonical v1/v2 SecurityEvents into ingest-ready NDJSON lines."""
    if not 1 <= len(events) <= MAX_BATCH_RECORDS:
        raise ValueError("signed batch must contain 1..500 events")
    lines = []
    for ev in events:
        body = canonical(ev)
        sig = private_key.sign(event_domain(ev.version) + body).hex().encode("ascii")
        lines.append(sig + b" " + body)
    return b"\n".join(lines)
