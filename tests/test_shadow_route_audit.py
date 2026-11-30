import asyncio

import pytest

from backend.evaluation.shadow_ml import digest, fit_artifact
from backend.evaluation.shadow_route_audit import audit_records, read_routes
from test_shadow_ml import rows


def test_route_audit_projects_features_and_returns_only_aggregates():
    model, _ = fit_artifact(rows())
    records = [{'route': 'HANDOFF' if i % 2 == 0 else 'RUNBOOK',
                'context_features': {**row['features'], 'private': 'PRIVATE RECORD'}}
               for i, row in enumerate(rows()[:40])]
    result = audit_records(model, digest(model), records)
    assert result['samples'] == 40 and result['shadow_proposals'] == 20
    assert result['shadow_proposals_on_incumbent_handoffs'] == 20
    assert result['promotion_eligible'] is False
    assert 'PRIVATE RECORD' not in str(result) and 'predictions' not in result


def test_empty_or_unsupported_route_data():
    model, _ = fit_artifact(rows())
    assert audit_records(model, digest(model), [])['state'] == 'NO_DATA'
    with pytest.raises(ValueError):
        audit_records(model, digest(model), [{'route': 'UNKNOWN', 'context_features': {}}])


@pytest.mark.parametrize('tenant,limit', [('', 1), ('tenant', 0), ('tenant', 10001), ('tenant', True)])
def test_invalid_scope_rejected_before_database_access(tenant, limit):
    with pytest.raises(ValueError):
        asyncio.run(read_routes(tenant, limit))
