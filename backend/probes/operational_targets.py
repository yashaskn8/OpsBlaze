"""Server-owned registry of authorized read-only operational observation targets.

Never accepts URLs or endpoints from HTTP incident payloads, models, or untrusted input.
Loaded strictly from `OPSBLAZE_OPERATIONAL_TARGETS_FILE` (<= 64 KiB JSON). The whole file is
rejected (fail closed) on any schema violation; nothing is silently normalized or truncated.
Each target carries a `revision` digest so evidence can be bound to the exact configuration
that produced it.
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import os
import re
import stat
from dataclasses import dataclass, field, replace
from pathlib import Path
from urllib.parse import urlparse

from backend.integer_contracts import replay_integer_contract
from backend.settings import get_settings
from backend.strict_json import strict_json_loads

MAX_REGISTRY_BYTES = 64 * 1024
MAX_TARGETS = 64
MAX_HEALTH_SERVICES = 8
MAX_DEPENDENCY_EDGES = 32
MAX_DECLARED_SERVICES = 16
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
_SERVICE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_DSN_ENV_RE = re.compile(r"^OPSBLAZE_OPS_PG_[A-Z0-9_]{1,40}$")
_ENTRY_KEYS = frozenset({
    "tenant_id", "target_id", "service_archetype", "services", "health_endpoints", "dependencies",
    "postgres_service", "postgres_database", "postgres_dsn_env", "postgres_control_plane",
    "config_endpoint", "resources_endpoint", "logs_endpoint", "runtime_diagnostics", "resource_measurement_profile", "config_measurement_profile",
})

_log = logging.getLogger(__name__)
_CacheRecord = tuple[
    tuple[str, str, str] | None, dict[tuple[str, str], "OperationalTargetConfig"], str | None
]
_CACHE: _CacheRecord = (None, {}, None)


@dataclass(frozen=True)
class RuntimeSourceLocation:
    repository: str
    commit: str
    path: str
    line: int
    function: str


def parse_runtime_source_location(value: object) -> RuntimeSourceLocation | None:
    """Accept one bounded repository-relative location, never a telemetry URL."""
    if not isinstance(value, dict) or set(value) != {"repository", "commit", "path", "line", "function"}:
        return None
    repo, commit, path, line, function = (value[k] for k in ("repository", "commit", "path", "line", "function"))
    if (not isinstance(repo, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9][A-Za-z0-9._-]{0,63}", repo)
            or not isinstance(commit, str) or not re.fullmatch(r"[a-f0-9]{40}", commit)
            or not isinstance(path, str) or not 1 <= len(path) <= 128
            or any(not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9._-]*", part) for part in path.split("/"))
            or type(line) is not int or not 1 <= line <= 1_000_000
            or not isinstance(function, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_.]{0,63}", function)):
        return None
    return RuntimeSourceLocation(repo, commit, path, line, function)


@dataclass(frozen=True)
class RuntimeFunctionalContract:
    """A server-pinned integer operation and its exact fixed input."""
    operation: str
    operator: str
    operands: tuple[int, ...]
    expected: int


def parse_runtime_functional_contract(value: object) -> RuntimeFunctionalContract | None:
    if not isinstance(value, dict) or set(value) != {"operation", "operator", "operands"}:
        return None
    operation, operator, operands = (value[k] for k in ("operation", "operator", "operands"))
    if (not isinstance(operation, str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9._-]{0,31}", operation)
            or not isinstance(operands, list) or not 1 <= len(operands) <= 4
            or any(type(x) is not int or not -(2**31) <= x < 2**31 for x in operands)):
        return None
    expected = replay_integer_contract({"operator": operator, "operands": operands})
    if expected is None or not -(2**53 - 1) <= expected <= 2**53 - 1:
        return None
    return RuntimeFunctionalContract(operation, operator, tuple(operands), expected)


@dataclass(frozen=True)
class RuntimeTrialResult:
    trial_id: str
    actual: int


def parse_compact_runtime_trial(value: object) -> RuntimeTrialResult | None:
    """One canonical compact representation, shared by collector and receipt reader."""
    if not isinstance(value, dict) or set(value) != {"id", "actual"}:
        return None
    trial, actual = value["id"], value["actual"]
    if (not valid_runtime_trial_id(trial)
            or type(actual) is not int or not -(2**53 - 1) <= actual <= 2**53 - 1):
        return None
    return RuntimeTrialResult(trial, actual)


def valid_runtime_trial_id(value: object) -> bool:
    return isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,31}", value) is not None


@dataclass(frozen=True)
class RuntimeSQLiteOperationProfile:
    operation: str


@dataclass(frozen=True)
class RuntimeSQLiteTerminalResult:
    trial_id: str
    outcome: str
    code: int | None
    exception_type: str | None


def parse_compact_sqlite_terminal(value: object) -> RuntimeSQLiteTerminalResult | None:
    """One terminal read-only observation; never a command or database location."""
    if not isinstance(value, dict) or set(value) != {"id", "outcome", "code", "exception_type"}:
        return None
    trial, outcome, code, exception = (value[k] for k in ("id", "outcome", "code", "exception_type"))
    if not valid_runtime_trial_id(trial):
        return None
    if outcome == "RETURNED":
        if code is not None or exception is not None:
            return None
    elif outcome == "EXCEPTION":
        if (type(code) is not int or not 1 <= code <= 2**31 - 1
                or exception not in ("OperationalError", "IntegrityError", "DatabaseError",
                                     "ProgrammingError", "InterfaceError", "DataError",
                                     "InternalError", "NotSupportedError")):
            return None
    else:
        return None
    return RuntimeSQLiteTerminalResult(trial, outcome, code, exception)


def _terminal_profile_operation(value: object, expected_profile: str) -> str | None:
    if (not isinstance(value, dict) or set(value) != {"profile", "operation"}
            or value["profile"] != expected_profile
            or not isinstance(value["operation"], str)
            or not re.fullmatch(r"[A-Za-z][A-Za-z0-9._-]{0,31}", value["operation"])):
        return None
    return value["operation"]


def parse_sqlite_operation_profile(value: object) -> RuntimeSQLiteOperationProfile | None:
    operation = _terminal_profile_operation(value, "sqlite_terminal_v1")
    return RuntimeSQLiteOperationProfile(operation) if operation is not None else None


@dataclass(frozen=True)
class RuntimePostgresOperationProfile:
    operation: str


@dataclass(frozen=True)
class RuntimePostgresTerminalResult:
    trial_id: str
    outcome: str
    sqlstate: str | None
    exception_type: str | None


def parse_postgres_operation_profile(value: object) -> RuntimePostgresOperationProfile | None:
    operation = _terminal_profile_operation(value, "postgres_terminal_v1")
    return RuntimePostgresOperationProfile(operation) if operation is not None else None


def parse_compact_postgres_terminal(value: object) -> RuntimePostgresTerminalResult | None:
    """Exact terminal SQLSTATE observation, not a command, message or DSN."""
    if not isinstance(value, dict) or set(value) != {"id", "outcome", "sqlstate", "exception_type"}:
        return None
    trial, outcome, sqlstate, exception = (value[k] for k in ("id", "outcome", "sqlstate", "exception_type"))
    if not valid_runtime_trial_id(trial):
        return None
    if outcome == "RETURNED":
        if sqlstate is not None or exception is not None:
            return None
    elif outcome == "EXCEPTION":
        if (not isinstance(sqlstate, str) or not re.fullmatch(r"[0-9A-Z]{5}", sqlstate)
                or sqlstate == "00000" or not isinstance(exception, str)
                or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,63}", exception)):
            return None
    else:
        return None
    return RuntimePostgresTerminalResult(trial, outcome, sqlstate, exception)


def runtime_diagnostic_fields_valid(running: object, schema: object, engine: object) -> bool:
    """Missing process/schema is allowed; contradictory supplied types are not."""
    return (
        (running is None or type(running) is bool)
        and (schema is None or type(schema) is bool and engine is not None)
        and engine in (None, "sqlite", "postgres")
    )


@dataclass(frozen=True)
class RuntimeDiagnosticsSource:
    service: str
    endpoint: str
    database_engine: str | None
    source_location: RuntimeSourceLocation | None = None
    functional_contract: RuntimeFunctionalContract | None = None
    sqlite_operation_profile: RuntimeSQLiteOperationProfile | None = None
    postgres_operation_profile: RuntimePostgresOperationProfile | None = None


@dataclass(frozen=True)
class ResourceMeasurementProfile:
    """One explicitly registered existing endpoint/service and bounded queue schema."""
    profile: str
    service: str


_QUEUE_RAW_FIELDS = (
    "queue_capacity", "enqueue_attempt_count", "blocked_enqueue_count", "failed_enqueue_count",
    "queue_depth", "queue_wait_ms",
)
_QUEUE_COMPACT_FIELDS = ("qc", "qa", "qb", "qf", "qd", "qw")


def bounded_queue_measurement(value: dict, *, compact: bool = False) -> dict | None:
    """Exact measured terminal queue counters, not merely a saturation flag."""
    keys = _QUEUE_COMPACT_FIELDS if compact else _QUEUE_RAW_FIELDS
    capacity, attempts, blocked, failed, depth, wait = (value.get(k) for k in keys)
    if (any(type(v) is not int or not 0 <= v <= 2**53 - 1
            for v in (capacity, attempts, blocked, failed, depth))
            or capacity == 0 or attempts == 0 or not 0 <= failed <= blocked <= attempts
            or depth > capacity or type(wait) not in (int, float)):
        return None
    try:
        if not math.isfinite(wait) or wait < 0 or (blocked > 0 and (depth != capacity or wait <= 0)):
            return None
    except OverflowError:
        return None
    return dict(zip(_QUEUE_RAW_FIELDS, (capacity, attempts, blocked, failed, depth, wait), strict=True))


def compact_bounded_queue_measurement(value: dict) -> dict | None:
    normalized = bounded_queue_measurement(value)
    return None if normalized is None else {
        short: normalized[raw] for short, raw in zip(_QUEUE_COMPACT_FIELDS, _QUEUE_RAW_FIELDS, strict=True)
    }


@dataclass(frozen=True)
class ConfigMeasurementProfile:
    """One owner-pinned desired loaded revision at an existing source."""
    profile: str
    service: str
    expected_revision: str


def parse_loaded_revision(value: object) -> str | None:
    """Exact bounded identity, never a file path, free-text report or version ordering."""
    if isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}", value):
        return value
    return None


@dataclass(frozen=True)
class OperationalTargetConfig:
    tenant_id: str
    target_id: str
    service_archetype: str
    health_endpoints: dict[str, str]
    dependencies: tuple[tuple[str, str], ...]
    postgres_service: str | None = None
    postgres_database: str | None = None
    postgres_dsn_env: str | None = None
    postgres_control_plane: bool = False
    config_endpoint: str | None = None
    resources_endpoint: str | None = None
    logs_endpoint: str | None = None
    services: tuple[str, ...] = field(default_factory=tuple)
    revision: str = ""
    runtime_diagnostics: RuntimeDiagnosticsSource | None = None
    resource_measurement_profile: ResourceMeasurementProfile | None = None
    config_measurement_profile: ConfigMeasurementProfile | None = None


def _validate_endpoint_url(url: object, *, environment: str) -> str:
    if not isinstance(url, str) or not 1 <= len(url) <= 512:
        raise ValueError("operational target endpoint URL out of bounds")
    parsed = urlparse(url)
    if parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise ValueError("operational target URL must not contain credentials, query, or fragment")
    host = (parsed.hostname or "").lower()
    if not host:
        raise ValueError("operational target URL missing host")
    if parsed.scheme == "http":
        if environment != "development" or host not in _LOOPBACK_HOSTS:
            raise ValueError("plain HTTP operational target endpoints are restricted to development loopback")
    elif parsed.scheme != "https":
        raise ValueError("operational target endpoint scheme must be https (or loopback http in development)")
    return url


def _service_name(value: object) -> str:
    if not isinstance(value, str) or not _SERVICE_RE.match(value):
        raise ValueError("invalid service name in operational target registry")
    return value


def _optional_endpoint(entry: dict, key: str, environment: str) -> str | None:
    if entry.get(key) is None:
        return None
    return _validate_endpoint_url(entry[key], environment=environment)


def _parse_entry(entry: object, environment: str) -> OperationalTargetConfig:
    if not isinstance(entry, dict):
        raise ValueError("invalid operational target entry")
    unknown = set(entry) - _ENTRY_KEYS
    if unknown:
        raise ValueError(f"unknown operational target field(s): {sorted(unknown)}")
    tenant_id, target_id = entry.get("tenant_id"), entry.get("target_id")
    if (
        not isinstance(tenant_id, str) or not 1 <= len(tenant_id) <= 64 or tenant_id != tenant_id.strip()
        or not isinstance(target_id, str) or not 1 <= len(target_id) <= 256 or target_id != target_id.strip()
    ):
        raise ValueError("invalid tenant_id or target_id in operational target registry")
    archetype = entry.get("service_archetype", "generic")
    if not isinstance(archetype, str) or not 1 <= len(archetype) <= 64:
        raise ValueError("invalid service_archetype")
    raw_health = entry.get("health_endpoints")
    if not isinstance(raw_health, dict) or not 1 <= len(raw_health) <= MAX_HEALTH_SERVICES:
        raise ValueError(f"operational target requires 1..{MAX_HEALTH_SERVICES} health_endpoints")
    health = {
        _service_name(svc): _validate_endpoint_url(url, environment=environment)
        for svc, url in raw_health.items()
    }
    declared = {_service_name(s) for s in entry.get("services", [])} if isinstance(entry.get("services", []), list) else None
    if declared is None or len(declared) > MAX_DECLARED_SERVICES:
        raise ValueError("services must be a bounded list")
    pg_service = entry.get("postgres_service")
    pg_db = entry.get("postgres_database")
    pg_env = entry.get("postgres_dsn_env")
    pg_control = entry.get("postgres_control_plane", False)
    if not isinstance(pg_control, bool):
        raise ValueError("postgres_control_plane must be boolean")
    if pg_service is not None:
        _service_name(pg_service)
        if not isinstance(pg_db, str) or not 1 <= len(pg_db) <= 63:
            raise ValueError("postgres_service requires postgres_database")
        if (pg_env is None) == (not pg_control):
            raise ValueError("postgres target requires exactly one of postgres_dsn_env or postgres_control_plane=true")
        if pg_env is not None and not (isinstance(pg_env, str) and _DSN_ENV_RE.match(pg_env)):
            raise ValueError("postgres_dsn_env must be an OPSBLAZE_OPS_PG_* variable name")
        declared.add(pg_service)
    elif pg_db is not None or pg_env is not None or pg_control:
        raise ValueError("postgres settings require postgres_service")
    declared |= set(health)
    raw_deps = entry.get("dependencies", [])
    if not isinstance(raw_deps, list) or len(raw_deps) > MAX_DEPENDENCY_EDGES:
        raise ValueError("dependencies must be a bounded list")
    deps: set[tuple[str, str]] = set()
    for edge in raw_deps:
        if not isinstance(edge, list) or len(edge) != 2:
            raise ValueError("dependency edge must be [caller, dependency]")
        a, b = _service_name(edge[0]), _service_name(edge[1])
        if a == b or a not in declared or b not in declared:
            raise ValueError("dependency edge must join two distinct declared services")
        deps.add((a, b))
    cfg_ep = _optional_endpoint(entry, "config_endpoint", environment)
    res_ep = _optional_endpoint(entry, "resources_endpoint", environment)
    log_ep = _optional_endpoint(entry, "logs_endpoint", environment)
    config_profile = None
    if "config_measurement_profile" in entry:
        profile = entry["config_measurement_profile"]
        if (not isinstance(profile, dict) or set(profile) != {"profile", "service", "expected_revision"}
                or profile["profile"] != "loaded_revision_v1" or cfg_ep is None):
            raise ValueError("invalid registered loaded revision profile")
        service = _service_name(profile["service"])
        expected_revision = parse_loaded_revision(profile["expected_revision"])
        if service not in declared or expected_revision is None:
            raise ValueError("loaded revision profile service or pin invalid")
        config_profile = ConfigMeasurementProfile(profile["profile"], service, expected_revision)
    resource_profile = None
    if "resource_measurement_profile" in entry:
        profile = entry["resource_measurement_profile"]
        if (not isinstance(profile, dict) or set(profile) != {"profile", "service"}
                or profile["profile"] != "bounded_queue_outcomes_v1" or res_ep is None):
            raise ValueError("invalid registered resource measurement profile")
        service = _service_name(profile["service"])
        if service not in declared:
            raise ValueError("resource measurement profile service not registered")
        resource_profile = ResourceMeasurementProfile(profile["profile"], service)
    runtime = None
    if entry.get("runtime_diagnostics") is not None:
        source = entry["runtime_diagnostics"]
        if not isinstance(source, dict) or set(source) - {"service", "endpoint", "database_engine", "source_location", "functional_contract", "sqlite_operation_profile", "postgres_operation_profile"}:
            raise ValueError("invalid runtime diagnostics source")
        service = _service_name(source.get("service"))
        engine = source.get("database_engine")
        if service not in health or engine not in (None, "sqlite", "postgres"):
            raise ValueError("runtime diagnostics requires a health service and a supported database engine")
        endpoint = _validate_endpoint_url(source.get("endpoint"), environment=environment)
        if endpoint in health.values():
            raise ValueError("runtime diagnostics requires a separate observation endpoint")
        location = parse_runtime_source_location(source.get("source_location"))
        if "source_location" in source and location is None:
            raise ValueError("invalid runtime diagnostics source location")
        contract = parse_runtime_functional_contract(source.get("functional_contract"))
        if "functional_contract" in source and contract is None:
            raise ValueError("invalid pinned functional contract")
        sqlite_profile = parse_sqlite_operation_profile(source.get("sqlite_operation_profile"))
        if "sqlite_operation_profile" in source and (sqlite_profile is None or engine != "sqlite" or contract is not None):
            raise ValueError("invalid SQLite terminal operation profile")
        postgres_profile = parse_postgres_operation_profile(source.get("postgres_operation_profile"))
        if "postgres_operation_profile" in source and (
            postgres_profile is None or engine != "postgres" or contract is not None or sqlite_profile is not None
        ):
            raise ValueError("invalid PostgreSQL terminal operation profile")
        runtime = RuntimeDiagnosticsSource(
            service, endpoint, engine, location, contract, sqlite_profile, postgres_profile,
        )
    canonical = json.dumps(entry, sort_keys=True, separators=(",", ":"))
    return OperationalTargetConfig(
        tenant_id=tenant_id, target_id=target_id, service_archetype=archetype,
        health_endpoints=health, dependencies=tuple(sorted(deps)),
        postgres_service=pg_service, postgres_database=pg_db, postgres_dsn_env=pg_env,
        postgres_control_plane=pg_control, config_endpoint=cfg_ep, resources_endpoint=res_ep,
        logs_endpoint=log_ep, services=tuple(sorted(declared)),
        revision=hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:12],
        runtime_diagnostics=runtime, resource_measurement_profile=resource_profile,
        config_measurement_profile=config_profile,
    )


def _parse_registry(raw: bytes, *, environment: str) -> dict[tuple[str, str], OperationalTargetConfig]:
    if len(raw) > MAX_REGISTRY_BYTES:
        raise ValueError("operational target registry exceeds 64 KiB")
    doc = strict_json_loads(raw.decode("utf-8"))
    if not isinstance(doc, dict) or set(doc) - {"targets"} or not isinstance(doc.get("targets"), list):
        raise ValueError("operational target registry must contain only a targets list")
    if len(doc["targets"]) > MAX_TARGETS:
        raise ValueError(f"operational target registry exceeds {MAX_TARGETS} targets")
    parsed: dict[tuple[str, str], OperationalTargetConfig] = {}
    for entry in doc["targets"]:
        cfg = _parse_entry(entry, environment)
        key = (cfg.tenant_id, cfg.target_id)
        if key in parsed:
            raise ValueError("duplicate operational target identity")
        parsed[key] = cfg
    return parsed


def _registry_fingerprint(st: os.stat_result) -> tuple[int, ...]:
    # The read itself may update atime; it is not an authorization change.
    return st.st_dev, st.st_ino, st.st_mode, st.st_size, st.st_mtime_ns, st.st_ctime_ns


def _read_registry_snapshot(path: Path) -> bytes:
    """Read at most the configured limit from one verified regular-file snapshot."""
    # O_NONBLOCK avoids an indefinite open if the configured file was
    # accidentally replaced by a named pipe on POSIX. Regular files ignore it.
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NONBLOCK", 0)
    fd = os.open(path, flags)
    try:
        before = os.fstat(fd)
        if not stat.S_ISREG(before.st_mode):
            raise ValueError("operational target registry must be a regular file")
        if os.name == "posix" and before.st_mode & 0o022:
            raise ValueError("operational target registry must not be group- or world-writable")
        if before.st_size > MAX_REGISTRY_BYTES:
            raise ValueError("operational target registry exceeds 64 KiB")
        data = bytearray()
        while len(data) <= MAX_REGISTRY_BYTES:
            chunk = os.read(fd, MAX_REGISTRY_BYTES + 1 - len(data))
            if not chunk:
                break
            data.extend(chunk)
        if len(data) > MAX_REGISTRY_BYTES:
            raise ValueError("operational target registry exceeds 64 KiB")
        fingerprint = _registry_fingerprint(before)
        if (len(data) != before.st_size
                or _registry_fingerprint(os.fstat(fd)) != fingerprint
                or _registry_fingerprint(path.stat()) != fingerprint):
            raise ValueError("operational target registry changed during read")
        return bytes(data)
    finally:
        os.close(fd)


def get_operational_target(tenant_id: str, target_id: str) -> OperationalTargetConfig | None:
    """Return the server-configured read-only operational target or fail closed."""
    global _CACHE
    reg_path_str = os.environ.get("OPSBLAZE_OPERATIONAL_TARGETS_FILE", "").strip()
    if not reg_path_str:
        clear_operational_target_cache()
        return None
    path = Path(reg_path_str)
    try:
        raw = _read_registry_snapshot(path)
        # Preserve parse reuse but never reuse authority from file metadata
        # alone: routine atomic deployments can preserve mtimes and file sizes.
        environment = get_settings().environment
        key = (str(path.absolute()), environment, hashlib.sha256(raw).hexdigest())
    except (OSError, ValueError) as exc:
        message = (
            "operational target registry unavailable"
            if isinstance(exc, OSError)
            else f"{type(exc).__name__}: {exc}"[:200]
        )
        if _CACHE[2] != message:
            _log.warning("operational target registry rejected: %s", message)
        _CACHE = (None, {}, message)
        return None

    # A local reference to one complete cache record links its key and data
    # even when simultaneous callers read different successive snapshots.
    cached = _CACHE
    if cached[0] != key:
        try:
            cached = key, _parse_registry(raw, environment=environment), None
        except ValueError as exc:
            message = f"{type(exc).__name__}: {exc}"[:200]
            cached = key, {}, message
            _log.warning("operational target registry rejected: %s", message)
        _CACHE = cached
    cfg = cached[1].get((tenant_id, target_id))
    # Frozen dataclasses do not freeze their nested dictionary. Return an
    # independent snapshot so callers cannot silently mutate cached authority.
    return replace(cfg, health_endpoints=dict(cfg.health_endpoints)) if cfg is not None else None


def operational_registry_error() -> str | None:
    """Last registry rejection reason (never contains endpoint URLs or credentials)."""
    return _CACHE[2]


def clear_operational_target_cache() -> None:
    global _CACHE
    _CACHE = (None, {}, None)
