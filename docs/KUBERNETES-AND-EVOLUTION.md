# Kubernetes and evolution (post-V1)

Stack: Python, FastAPI, PostgreSQL, Temporal, React/TypeScript, Kubernetes,
Prometheus, OpenTelemetry. Kubernetes is an observed infrastructure target;
deploying the complete OpsBlaze backend on Kubernetes is a separate
qualification task. Docker is not required for local development.

## Kubernetes integration

An authorized operator may configure a dedicated identity with list-only
permission for deployments in one namespace. The example Role and RoleBinding
are in deploy/kubernetes/observer-rbac.yaml. Review effective permissions,
namespace and credential lifetime before deployment. The collector accepts a
trusted HTTPS API server origin, namespace, optional CA bundle and
OPSBLAZE_KUBERNETES_TOKEN from the operator environment. Never store tokens
in Git or expose this operator CLI to agent-provided URLs or arguments.

```sh
python -m backend.kubernetes_inventory --api-server https://cluster.example --namespace demo --ca-file /path/to/ca.pem
```

The output is a bounded, redacted observation, not a full cluster snapshot.
It excludes pod specs, annotations, secrets and raw logs. Incomplete pages
and stale observed generations are explicit. Replica availability is a
symptom, not a root cause or application health guarantee. There is no
tenant API, live effect, remediation, or persistent customer data path.

Official references:
- https://kubernetes.io/docs/concepts/security/rbac-good-practices/
- https://kubernetes.io/docs/reference/using-api/api-concepts/

## Evolution campaign

The callable backend.evaluation.evolution_campaign.run_evolution_campaign
runs the existing A1 comparative simulator on its training fixtures, selects
a candidate using the offline learner and runs separate developer validation
fixtures only when improvement is observed. It uses an explicitly disposable
development database. Advisory must remain disabled. If no candidate
improves the baseline, retain the incumbent. No policy is activated.

Distinct fixture IDs and target versions are not independently held-out
incident families. No generalization, production safety, cost or latency
improvement is claimed.

Focused tests:
```sh
python -m pytest -q tests/test_evolution.py tests/test_evolution_campaign.py tests/test_kubernetes_inventory.py tests/test_local_benchmarks.py
```

These changes have not been run against a live Kubernetes cluster or the full
native PostgreSQL/Temporal acceptance environment. V1 and G1–G6 remain
unchanged. Next: test exact revision, add independent evaluation corpus,
tenant-authorized ingestion and provenance, causal model, failure reflection,
skill lifecycle, scheduled durable campaigns, dashboard, onboarding and
commercial accounting. Do not enable automatic production effects.

## Follow-on evolution increment

The reflection layer in `backend/evaluation/reflection.py` derives family-level
failure classifications, probe inefficiency, coverage gaps and prioritized
curriculum proposals from paired developer trials. Skill proposals are inactive
drafts bound to training and validation digests; no new production permissions
or policy activation are possible. This is not a persistent skill registry,
a generative curriculum engine or proof of transfer learning.

The dedicated Temporal lab worker requires development settings, disabled model
advisory and a separate `opsblaze-evolution-lab` namespace. Its activity creates
a fresh in-memory SQLite schema per run; it never connects to the configured
customer database. Register the namespace through the authorized lab administrator,
install the development dependencies and set the Temporal namespace accordingly.
The operator can run a local review or register a paused daily schedule:

```sh
python -m backend.workers.evolution local > evolution-review.json
python -m backend.workers.evolution worker
# Separate terminal, with the same dedicated lab configuration:
python -m backend.workers.evolution submit
python -m backend.workers.evolution schedule
python -m backend.workers.evolution result --workflow-id <workflow-id> > evolution-review.json
```

Inspect the local report in the existing Operational Memory workspace. The
browser file import does not upload data or authorize activation. It is an
unverified local report, not an authenticated server-side history. No schedule
was started by the implementation commit.

`backend/kubernetes_correlation.py` exposes a pure correlation function for
operator-provided inventory and Prometheus snapshots with explicit service-to-
deployment bindings. Stale or missing observations become unknown. Edges
represent configured bindings, not proven causal dependencies. Tenant-scoped
ingestion and live investigation integration are not implemented.

### Verification and remaining blockers

The new Kubernetes correlation source and its test file were copied to an
isolated environment and their Git blob hashes matched the repository. Both
focused pytest tests passed. The TypeScript report parser and its test file
were verified the same way; strict standalone TypeScript checking and both
Node tests passed. These checks do not certify the whole backend or browser UI.

Full repository checkout was blocked by GitHub DNS resolution in the execution
environment. Temporal and aiosqlite were unavailable there. The reflection,
worker and schedule regression tests are committed but not executed in that
environment. Full native and exact-commit CI remain unverified.

Remaining work: tenant-authorized live telemetry correlation, persistent
causal world model and skills, generative training scenarios, independent
held-out incident corpus, cross-generation evaluation, authenticated evolution
history, full Kubernetes deployment and qualification, identity-backed customer
onboarding, metering/entitlements and subscription/billing provider integration.
V1 acceptance and G1–G6 remain unchanged.
