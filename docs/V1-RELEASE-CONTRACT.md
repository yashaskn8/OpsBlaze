# OpsBlaze V1 — frozen release contract

Scope decision: 2026-12-01. This contract freezes product requirements, not
engineering quality. It supplements TITAN-20, AGENTS.md, CONSTRAINTS.md and
the existing release gates; it does not override or waive them.

## Supported release profile

V1 is a native PostgreSQL/Temporal, same-origin incident operations workbench,
with trusted read-only monitoring integrations and approval-gated simulator
recovery. It is not a replacement for a general observability data lake, CMDB,
paging provider, or external infrastructure controller. Preserve eleven primary
workspaces and Replay Lab. No Docker, extra branches or new primary navigation.

The release may be called **V1 Community qualified** only after its complete
acceptance suite passes for the same candidate revision and declared environment.
Production deployment with real identity, availability commitments or external
effects still requires the applicable existing G1–G6 evidence. A simulator pass
cannot qualify an external action or remove a production gate.

## Fixed capability acceptance matrix

| ID | Required capability | Acceptance test / observable result |
| --- | --- | --- |
| V1-01 | Unified Overview, Incidents, Investigations, Services, Telemetry, Approvals, Runbooks, Trace Explorer, Operational Memory, Audit Logs, Settings | All eleven routes render actual tenant-scoped records; browser back/forward, direct links, keyboard navigation, full-width drawer, and 320/1280px reflow work. Loading, empty, denied, unavailable and stale states are distinct. |
| V1-02 | Signal intake and deterministic noise reduction | One trusted configured Prometheus source is sufficient. Exact repeated alert identities within a snapshot count once; distinct full-label identities remain distinct; conflicting duplicates fail closed. Service grouping preserves unmatched counts. Immutable snapshot replay is idempotent. Grouping does not claim root cause or automatically execute recovery. |
| V1-03 | Durable incident coordination | Idempotent admission, bounded queues, lifecycle, severity/team, acknowledgement/deadline tracking, attention inbox, handoff and event timeline survive restart; concurrent edits conflict, tenant crossing fails. External paging and on-call calendar are not required. |
| V1-04 | Evidence-backed investigation | Bounded diagnostic probes, competing hypotheses and evidence citations, freshness/provenance, explicit insufficient-evidence handoff, no fabricated confidence. A sealed deterministic test corpus includes healthy, unhealthy, missing/stale data, budget exhaustion and denied probe cases. Optional AI advisory cannot bypass safety. |
| V1-05 | Read-only service reliability | Configured service inventory, observed alert counts, latency/error history and SLO multiwindow burn. Missing observations are unavailable, not zero. History and current bindings are tenant/source scoped. Dependency/impact may be displayed only if a trusted mapping exists; no invented edges. Full CMDB and arbitrary log search excluded. |
| V1-06 | Controlled simulator recovery | Versioned procedure, exact plan identity and independent approval, expiry/revocation, idempotent effect identity, independent outcome and UNKNOWN/handoff behavior. Paired Replay Lab; no general-purpose execution, live adapter or unsupported rollback. |
| V1-07 | Learning and follow-up | Retained consent-scoped experiences, outcome disputes, validated lessons, audit metadata and a read-only incident closure summary with evidence/outcome references. Expiry and revoked consent deny retrieval. Editable postmortem collaboration and external ticket sync excluded. |
| V1-08 | Operational governance | Authenticated API/role checks, bounded query and retention behavior, read-only approved source discovery, retained audit views, queue/worker health, session invalidation, restricted database roles, secret-free repository. No browser-side role grant or policy promotion. |

## Release decision (all applicable checks mandatory)

- **R1** Clean checkout at the candidate commit: Python compile, lint,
  dependency rules and security scans; npm clean install, TypeScript and
  Vite production build; no high/critical runtime dependency audit findings.
- **R2** All existing and V1 regression tests pass, including backend unit and
  API tests, frontend contract tests, native PostgreSQL migrations and schema
  drift check. No skipped gate or unexplained waived failure.
- **R3** Packaged browser suite covers all eleven workspaces and the
  cross-workspace incident flow, responsive widths, accessibility, recovery
  approval restrictions and failure-state handling. Record actual output.
- **R4** Native disposable PostgreSQL/Temporal candidate exercise using
  scripts/verify_community_candidate.py and documented fixture prerequisites:
  successful controlled simulator flow, duplicate admission, overload,
  restart/drain, UNKNOWN handling and independent simulator outcome.
  Existing candidate workload and acceptance limits remain authoritative.
- **R5** Existing security/authorization, retention/privacy, release and
  restore gates for the declared Community profile pass. Record the commit,
  environment, exact commands and actual results; record applicable G1–G6
  external qualification separately without changing their status.
- **R6** Every V1-01–V1-08 criterion has named test evidence from the candidate;
  no unresolved release-blocking defect. Unknown, skipped or unavailable
  evidence is NOT VERIFIED, never PASS. No numeric readiness percentage.

Once these conditions pass, freeze V1. A later audit may discover defects
against this contract; it may not add new V1 requirements without explicit
maintainer approval. Ordinary defect fixes do not change the contract.

## Explicitly deferred to future releases

External notification delivery/on-call calendar; ML cross-source correlation;
predictive anomaly forecasting; full dependency discovery/business-impact
measurement; generalized error-budget accounting beyond configured burn
windows; full CMDB/raw telemetry storage; collaborative postmortem editing
and tasks; generalized runbook authoring, real effects or rollback; browser
administration of identities or policy promotion. These are not V1 defects.
Existing external production qualification obligations are not waived.

## Research basis

- Google SRE PRR and launch checklist:
  https://sre.google/sre-book/evolving-sre-engagement-model/
  https://sre.google/sre-book/launch-checklist/
- AWS operational readiness and reliability:
  https://docs.aws.amazon.com/wellarchitected/latest/framework/ops05-bp04.html
  https://docs.aws.amazon.com/wellarchitected/latest/framework/reliability.html
- PagerDuty alert grouping:
  https://docs.pagerduty.com/ai-automation/aiops/noise-reduction/alert-grouping
- Datadog evidence-backed/inconclusive investigations:
  https://docs.datadoghq.com/bits_ai/bits_investigation/investigate_issues/
- Grafana SLO and service graph:
  https://grafana.com/docs/plugins/grafana-slo-app/latest/introduction/
  https://grafana.com/docs/grafana/latest/datasources/tempo/service-graph/
- incident.io post-incident workflow: https://incident.io/post-mortems
- ServiceNow service-aware event management:
  https://www.servicenow.com/docs/r/it-operations-management/event-management/c_EM.html

These references motivate the selected capabilities. They do not certify
OpsBlaze or impose a requirement for full competitor parity.
