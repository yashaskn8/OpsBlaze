"""Operator-invoked read-only scoring of persisted simulator route decisions."""

import argparse
import asyncio
import json
import re

from backend.evaluation.ml_triage import FEATURES
from backend.evaluation.shadow_ml import MAX_BATCH, read_json, shadow_batch, validate_artifact

ROUTES = {'HANDOFF', 'RUNBOOK', 'CHEAPEST_FIRST', 'ADAPTIVE', 'AGENT_NO_MEMORY'}
ROUTER_VERSION = 'simulator-routing-v2'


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
    args = parser.parse_args()
    model = read_json(args.artifact)
    validate_artifact(model, args.pin)
    print(json.dumps(audit_records(model, args.pin, asyncio.run(read_routes(args.tenant, args.limit))),
                     indent=2, allow_nan=False))


if __name__ == '__main__':
    main()
