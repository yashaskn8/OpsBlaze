from backend.entity_resolution import EntityNode, HierarchicalEntityGraph


def test_migration_replaces_reverse_relationships_and_source_claims():
    g=HierarchicalEntityGraph()
    for host in ('old','new'):g.register_entity(EntityNode(host,'host',tenant_id='t'))
    g.register_entity(EntityNode('p','pod',parent_ids=('old',),metric_sources=('obsolete','retained'),tenant_id='t'))
    g.register_entity(EntityNode('q','pod',parent_ids=('old',),metric_sources=('retained',),tenant_id='t'))
    g.register_entity(EntityNode('p','pod',parent_ids=('new',),metric_sources=('current','retained'),tenant_id='t'))
    assert g.resolve_metric_source('current',tenant_id='t')['parents']==['new']
    assert g.resolve_metric_source('obsolete',tenant_id='t')['status']=='UNRESOLVED'
    assert g.resolve_metric_source('retained',tenant_id='t')['resolved_entities']==['p','q']
    assert not g.classify_entity_match('p','q',tenant_id='t')['same_host']
    assert g.classify_entity_match('old','p',tenant_id='t')['relation']=='unknown'
    assert g.classify_entity_match('new','p',tenant_id='t')['relation']=='ancestor'
    assert not g.classify_failure_scope({'p':5.,'q':5.})['shared_infrastructure_failures']


def test_child_relationships_remain_when_parent_metadata_replaced():
    g=HierarchicalEntityGraph();g.register_entity(EntityNode('p','pod',parent_ids=('h',)))
    g.register_entity(EntityNode('h','host',metric_sources=('old',)));g.register_entity(EntityNode('h','host',metric_sources=('new',)))
    assert g.classify_entity_match('h','p')['relation']=='ancestor'
    assert g.resolve_metric_source('old')['status']=='UNRESOLVED'


def test_expired_or_foreign_intermediate_cannot_prove_scoped_path():
    g=HierarchicalEntityGraph();g.register_entity(EntityNode('h','host',tenant_id='t'))
    g.register_entity(EntityNode('bridge','container',parent_ids=('h',),tenant_id='t',valid_to='2025-01-01T00:00:00Z'))
    g.register_entity(EntityNode('p','pod',parent_ids=('bridge',),metric_sources=('p-m',),tenant_id='t'));g.register_entity(EntityNode('q','pod',parent_ids=('h',),tenant_id='t'))
    when='2026-01-01T00:00:00Z'
    assert g.classify_entity_match('p','q',tenant_id='t',at_time=when)['same_host'] is False
    assert g.classify_entity_match('h','p',tenant_id='t',at_time=when)['relation']=='unknown'
    assert g.resolve_metric_source('p-m',tenant_id='t',at_time=when)['parents']==[]
    g.register_entity(EntityNode('bridge','container',parent_ids=('h',),tenant_id='other'))
    assert g.classify_entity_match('h','p',tenant_id='t')['relation']=='unknown'
    assert g.classify_entity_match('p','h',tenant_id='t')['relation']=='unknown'


def test_valid_alternate_path_and_multiple_parent_indexes_preserved():
    g=HierarchicalEntityGraph();g.register_entity(EntityNode('h','host',tenant_id='t'))
    g.register_entity(EntityNode('a','container',parent_ids=('h',),tenant_id='t',valid_to='2025-01-01T00:00:00Z'))
    g.register_entity(EntityNode('b','container',parent_ids=('h',),tenant_id='t'))
    g.register_entity(EntityNode('p','service',parent_ids=('a','b'),metric_sources=('src',),tenant_id='t'))
    when='2026-01-01T00:00:00Z'
    assert g.classify_entity_match('h','p',tenant_id='t',at_time=when)['relation']=='ancestor'
    assert g.resolve_metric_source('src',tenant_id='t',at_time=when)['parents']==['b']
