"""Signed, bounded, hourly simulator shadow audit for a native timer."""

import argparse
import asyncio
from datetime import datetime, timezone
import json
import os
import re
import sys
import time

from sqlalchemy import JSON, String, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine

from backend.evaluation.model_manifest import verify_files
from backend.evaluation.shadow_ml import MAX_BATCH, read_json, validate_artifact
from backend.evaluation.shadow_route_audit import ROUTER_VERSION, audit_records, publish_trace

WINDOW_SECONDS = 3600
SETTLE_SECONDS = 120


def completed_window(now):
    if type(now) is not int or not WINDOW_SECONDS + SETTLE_SECONDS <= now <= 253402300799:
        raise ValueError('invalid audit clock')
    end = (now - SETTLE_SECONDS) // WINDOW_SECONDS * WINDOW_SECONDS
    return end - WINDOW_SECONDS, end


def query_parameters(tenant, limit, start, end):
    if not isinstance(tenant, str) or not re.fullmatch(r'[A-Za-z0-9_.-]{1,64}', tenant):
        raise ValueError('invalid tenant')
    if type(limit) is not int or not 1 <= limit <= MAX_BATCH:
        raise ValueError('invalid audit limit')
    if (type(start) is not int or type(end) is not int or start < 0 or end > 253402300799
            or start % WINDOW_SECONDS or end - start != WINDOW_SECONDS):
        raise ValueError('invalid audit window')
    return {'tenant': tenant, 'version': ROUTER_VERSION, 'start': datetime.fromtimestamp(start, timezone.utc),
            'end': datetime.fromtimestamp(end, timezone.utc), 'limit': limit + 1}


QUERY = text('''SELECT route, context_features FROM public.route_decision
WHERE tenant_id = :tenant AND router_version = :version AND decision_no = 1
AND created_at >= :start AND created_at < :end
ORDER BY created_at, id LIMIT :limit''').columns(route=String(), context_features=JSON())


def dedicated_url():
    raw = os.environ.get('OPSBLAZE_SHADOW_DATABASE_URL')
    if not raw:
        raise ValueError('dedicated shadow database URL required')
    url = make_url(raw)
    if url.drivername != 'postgresql+asyncpg' or not url.username:
        raise ValueError('dedicated PostgreSQL login required')
    return url


async def read_window(tenant, limit, start, end):
    params = query_parameters(tenant, limit, start, end)
    engine = create_async_engine(dedicated_url(), hide_parameters=True, pool_timeout=5,
                                 connect_args={'timeout': 5})
    try:
        async with asyncio.timeout(20):
            async with engine.begin() as conn:
                await conn.execute(text('SET TRANSACTION READ ONLY'))
                await conn.execute(text("SET LOCAL statement_timeout = '10s'"))
                # This rejects obvious privileged logins, not all possible inherited grants.
                allowed = await conn.scalar(text('''SELECT EXISTS (
                    SELECT 1 FROM pg_catalog.pg_roles r
                    WHERE r.rolname = session_user AND current_user = session_user
                    AND r.rolcanlogin AND NOT (r.rolsuper OR r.rolbypassrls OR r.rolcreaterole
                    OR r.rolcreatedb OR r.rolreplication)
                    AND NOT EXISTS (SELECT 1 FROM pg_catalog.pg_auth_members m WHERE m.member = r.oid)
                    AND NOT EXISTS (SELECT 1 FROM pg_catalog.pg_class c
                      JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
                      WHERE n.nspname = 'public' AND c.relname = 'route_decision' AND c.relowner = r.oid)
                )'''))
                if allowed is not True:
                    raise ValueError('shadow database login is privileged')
                result = await conn.execute(QUERY, params)
                rows = result.all()
                if len(rows) > limit:
                    raise ValueError('audit window exceeds configured limit')
                return [{'route': route, 'context_features': features} for route, features in rows]
    finally:
        await engine.dispose()


async def run_window(args, *, reader=read_window, clock=time.time):
    start, end = completed_window(int(clock()))
    query_parameters(args.tenant, args.limit, start, end)
    model = read_json(args.artifact)
    validate_artifact(model, args.pin)

    def verify():
        verify_files(args.manifest, args.public_key, key_pin=args.key_pin, generation=args.generation,
                     artifact_pin=args.pin, dataset_pin=model['dataset_sha256'])

    verify()
    records = await reader(args.tenant, args.limit, start, end)
    if not isinstance(records, list) or len(records) > args.limit:
        raise ValueError('audit window exceeds configured limit')
    report = audit_records(model, args.pin, records)
    verify()
    report.update(window_start=start, window_end=end, manifest_verified=True, model_generation=args.generation)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('tenant', 'artifact', 'pin', 'manifest', 'public-key', 'key-pin'):
        parser.add_argument('--' + name, required=True)
    parser.add_argument('--generation', required=True, type=int)
    parser.add_argument('--limit', type=int, default=MAX_BATCH)
    parser.add_argument('--trace', action='store_true')
    args = parser.parse_args()
    try:
        report = asyncio.run(run_window(args))
        print(json.dumps(report, allow_nan=False))
        if args.trace:
            publish_trace(report)
    except Exception:
        # Do not expose database credentials, query parameters, or private feature data.
        print('Signed hourly shadow audit unavailable.', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
