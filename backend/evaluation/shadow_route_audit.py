"""Operator-invoked read-only scoring of persisted simulator route decisions."""

import argparse
import asyncio
import json
import math
import re
import sys

from opentelemetry import trace
from opentelemetry.context import Context

from backend.evaluation.ml_triage import FEATURES
from backend.evaluation.shadow_ml import (
    MAX_BATCH,
    read_json,
    shadow_batch,
    validate_artifact,
)
from backend.telemetry import record_drift_check

ROUTES = {'HANDOFF', 'RUNBOOK', 'CHEAPEST_FIRST', 'ADAPTIVE', 'AGENT_NO_MEMORY'}
ROUTER_VERSION = 'simulator-routing-v2'
TRACER = trace.get_tracer('opsblaze', schema_url='https://opentelemetry.io/schemas/1.27.0')
DRIFT_STATES = ('INSUFFICIENT_SAMPLE', 'DRIFT', 'NO_DRIFT_DETECTED')
AUDIT_COUNTS = ('shadow_proposals', 'incumbent_handoffs', 'shadow_proposals_on_incumbent_handoffs')
WINDOW_SECONDS = 3600
MAX_TIMESTAMP = 253402300799


def audit_records(model, pin, records):
    """Compare guarded shadow proposals to incumbent routing, not actual outcomes."""
    validate_artifact(model, pin)
    if not isinstance(records, list) or len(records) > MAX_BATCH:
        raise ValueError('invalid route batch')
    if not records:
        return {'scope': 'READ_ONLY_ROUTE_AUDIT', 'state': 'NO_DATA', 'promotion_eligible': False,
                'artifact_sha256': pin, 'samples': 0}
    features, handoffs = [], []
    for row in records:
        if (not isinstance(row, dict) or set(row) != {'route', 'context_features'}
                or row['route'] not in ROUTES or not isinstance(row['context_features'], dict)
                or not set(FEATURES) <= set(row['context_features'])):
            raise ValueError('unsupported persisted route record')
        features.append({key: row['context_features'][key] for key in FEATURES})
        handoffs.append(row['route'] == 'HANDOFF')
    shadow = shadow_batch(model, pin, features)
    proposals = [row['decision'] == 'PROPOSE' for row in shadow['predictions']]
    return {'scope': 'READ_ONLY_ROUTE_AUDIT', 'state': 'OBSERVED', 'promotion_eligible': False,
            'artifact_sha256': pin, 'samples': len(records), 'drift_state': shadow['drift_state'],
            'total_variation': shadow['total_variation'], 'shadow_proposals': sum(proposals),
            'incumbent_handoffs': sum(handoffs),
            'shadow_proposals_on_incumbent_handoffs': sum(p and h for p, h in zip(proposals, handoffs, strict=True))}


def validate_window_bounds(start, end):
    if (type(start) is not int or type(end) is not int or start < 0 or end > MAX_TIMESTAMP
            or start % WINDOW_SECONDS or end - start != WINDOW_SECONDS):
        raise ValueError('invalid audit window')


def signed_report_window(report):
    """Validate reported window metadata, not the authenticity of a saved report."""
    start, end = report.get('window_start'), report.get('window_end')
    validate_window_bounds(start, end)
    generation = report.get('model_generation')
    if report.get('manifest_verified') is not True or type(generation) is not int or generation < 1:
        raise ValueError('invalid signed window metadata')
    return start, end


def trace_audit(report, *, tracer=TRACER):
    """Emit only validated aggregate diagnostics; never emit identities or raw errors."""
    if (not isinstance(report, dict) or report.get('scope') != 'READ_ONLY_ROUTE_AUDIT'
            or report.get('promotion_eligible') is not False or 'replay_requested' in report):
        raise ValueError('invalid shadow audit scope')
    samples = report.get('samples')
    if type(samples) is not int or not 0 <= samples <= MAX_BATCH:
        raise ValueError('invalid audit sample count')
    state = report.get('state')
    attrs = {'opsblaze.component': 'ml', 'opsblaze.shadow.samples': samples}
    if 'window_start' in report or 'window_end' in report:
        start, end = signed_report_window(report)
        attrs.update({'opsblaze.shadow.window_start': start, 'opsblaze.shadow.window_end': end})
    if state == 'NO_DATA' and samples == 0:
        attrs['opsblaze.shadow.state'] = 'NO_DATA'
        record_drift_check('NO_DATA')
    elif state == 'OBSERVED' and samples > 0:
        drift = report.get('drift_state')
        if drift not in DRIFT_STATES:
            raise ValueError('invalid drift state')
        attrs['opsblaze.shadow.state'] = drift
        record_drift_check(drift)
        counts = [report.get(key) for key in AUDIT_COUNTS]
        if (any(type(count) is not int or not 0 <= count <= samples for count in counts)
                or counts[2] > min(counts[:2]) or counts[0] + counts[1] - counts[2] > samples
                or (drift != 'NO_DRIFT_DETECTED' and counts[0] != 0)):
            raise ValueError('inconsistent shadow audit counts')
        distances = report.get('total_variation')
        if not isinstance(distances, dict) or set(distances) != set(FEATURES):
            raise ValueError('invalid drift features')
        for name in FEATURES:
            value = distances[name]
            if type(value) not in (int, float) or not 0 <= value <= 1 or not math.isfinite(value):
                raise ValueError('invalid drift distance')
            attrs['opsblaze.shadow.tv.' + name] = float(value)
        for name, count in zip(AUDIT_COUNTS, counts, strict=True):
            attrs['opsblaze.shadow.' + name] = count
    else:
        raise ValueError('invalid shadow audit state')
    # A fresh context prevents linking a standalone audit to unrelated traces.
    with tracer.start_as_current_span('opsblaze.ml.shadow_audit', context=Context(),
                                      record_exception=False, set_status_on_exception=False) as span:
        span.set_attributes(attrs)


def publish_trace(report):
    """Use the existing explicitly configured OTLP traces exporter, not a new sink."""
    from backend.settings import get_settings
    from backend.telemetry import initialize_tracing

    if not initialize_tracing(get_settings()):
        raise ValueError('configure an approved OTLP traces endpoint')
    trace_audit(report)
    # Flush the one-shot CLI batch; this does not prove collector receipt.
    if not trace.get_tracer_provider().force_flush(timeout_millis=5000):
        raise RuntimeError('shadow audit trace flush incomplete')


async def read_routes(tenant, limit):
    if not isinstance(tenant, str) or not re.fullmatch(r'[A-Za-z0-9_.-]{1,64}', tenant):
        raise ValueError('invalid tenant identifier')
    if type(limit) is not int or not 1 <= limit <= MAX_BATCH:
        raise ValueError('invalid route audit limit')
    from sqlalchemy import select, text

    from backend.database import get_engine, get_session_maker
    from backend.models import RouteDecision

    engine = get_engine()
    if engine.dialect.name != 'postgresql':
        raise ValueError('native PostgreSQL required for read-only audit')
    try:
        async with asyncio.timeout(20):
            async with get_session_maker().begin() as session:
                await session.execute(text('SET TRANSACTION READ ONLY'))
                await session.execute(text("SET LOCAL statement_timeout = '10s'"))
                result = await session.execute(select(RouteDecision.route, RouteDecision.context_features).where(
                    RouteDecision.tenant_id == tenant, RouteDecision.router_version == ROUTER_VERSION,
                    RouteDecision.decision_no == 1).order_by(RouteDecision.created_at.desc(), RouteDecision.id.desc()).limit(limit))
                return [{'route': route, 'context_features': context} for route, context in result.all()]
    finally:
        await engine.dispose()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--tenant', required=True)
    parser.add_argument('--limit', type=int, default=500)
    parser.add_argument('--artifact', required=True)
    parser.add_argument('--pin', required=True)
    parser.add_argument('--trace', action='store_true', help='emit aggregate diagnostics to configured OTLP traces')
    parser.add_argument('--manifest', help='signed shadow approval envelope')
    parser.add_argument('--public-key', help='trusted raw Ed25519 public-key file')
    parser.add_argument('--key-pin', help='independently approved public-key SHA-256')
    parser.add_argument('--generation', type=int, help='independently approved model generation')
    args = parser.parse_args()
    signed_options = (args.manifest, args.public_key, args.key_pin, args.generation)
    signed = all(option is not None for option in signed_options)
    if any(option is not None for option in signed_options) and not signed:
        parser.error('signed audit requires manifest, public key, key pin and generation together')
    model = read_json(args.artifact)
    validate_artifact(model, args.pin)
    if signed:
        from backend.evaluation.model_manifest import verify_files

        try:
            verify_files(args.manifest, args.public_key, key_pin=args.key_pin,
                         generation=args.generation, artifact_pin=args.pin, dataset_pin=model['dataset_sha256'])
        except (ValueError, OSError, TypeError, RecursionError):
            print('Signed shadow model approval unavailable or invalid.', file=sys.stderr)
            return 2
    report = audit_records(model, args.pin, asyncio.run(read_routes(args.tenant, args.limit)))
    if signed:
        report['manifest_verified'] = True
        report['model_generation'] = args.generation
    print(json.dumps(report, indent=2, allow_nan=False))
    if args.trace:
        try:
            publish_trace(report)
        except (ValueError, RuntimeError, AttributeError, OSError):
            print('Shadow audit trace unavailable; local report remains valid.', file=sys.stderr)
            return 2
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
