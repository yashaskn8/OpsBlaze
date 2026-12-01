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


## Multi-generation and startup sandbox increment

The lab worker now runs two generated curriculum generations per UTC day.
Training reflection prioritizes additional developer scenarios in the following
generation; validation observations never select the next training focus.
Every generation runs a separate validation split, including when no candidate
is selected, and records measured baseline counts, data digests, decisions and
inactive skill proposals. The Operational Memory import viewer displays those
generation records. These are variations of three simulator families, not
independent operational incident families or proof of cross-generation uplift.

Optional persistence: configure `OPSBLAZE_EVOLUTION_JOURNAL` to an operator-owned,
private SQLite file inside a private directory. The local and Temporal lab
execution paths retain up to 100 immutable review results keyed by run UUID.
The journal detects conflicting retries and content corruption. It contains
only developer results, not customer experiences. On POSIX, directory/file
permissions must be owner-only. Run `python -m backend.workers.evolution history`
to list retained run IDs and `python -m backend.workers.evolution load --run-id
<run-uuid>` to retrieve a report. This journal is not a tenant-authenticated
server-side registry; it does not carry learned policies between daily runs.

The new `backend/evaluation/diagnostic_learning.py` lab fits empirical
hypotheses on a synthetic four-signal world, chooses observations using
weighted Gini impurity and abstains on missing or contradictory evidence.
Its local developer comparison used 48 training records (repeated synthetic
patterns) and 20 validation records: both fixed and adaptive investigation
were correct on 20/20 cases; fixed used 80 probes and adaptive used 62.
No incorrect non-abstaining decision was observed in either arm.
This is a constructed pattern benchmark, not production diagnosis, independent
field evidence, or a calibrated probability. The lab result is included in the
worker review; the model is not used on production telemetry.

### Kubernetes deployment source

`scripts/render_kubernetes_backend.py` renders a Kubernetes List with five
backend role deployments and a ClusterIP API service. It requires an explicit
digest-pinned OCI image and namespace, enforces non-root/read-only containers,
separate app/projector secret references, disabled automatic service-account
token mounts and node anti-affinity for replicated roles. It generates JSON
only, never contacts a cluster. The API is not publicly exposed by the source.
The cluster owner must supply an independently built and verified image,
external PostgreSQL/Temporal services, restricted database roles, role-specific
secrets (see deploy/systemd/README.md), database migrations, identity configuration,
TLS reverse proxy, same-origin frontend, and network policy. A pod UID is only
a process identity; it is not independent physical-host proof. No Kubernetes
deployment, image build or external cluster acceptance was performed.

### Commercial sandbox

`backend/commercial_sandbox.py` implements operator-provisioned synthetic
subscription intervals, configurable pricing/quotas, tenant-scoped retry-safe
investigation usage, entitlement checks and minor-unit charge previews.
Use a dedicated SQLite connection, never the production database. The
module has no public endpoint, external provider integration, identity
provisioning, or live charge/admission authority. Prices must be supplied
explicitly by the operator; no price point or real subscription is assumed.

### Verification of this increment

In the isolated execution environment, 21 focused Python tests passed
(curriculum, generation sequence, history, diagnostic learning, Kubernetes
renderer and commercial sandbox); standalone Python compilation passed.
Strict standalone TypeScript checking of the generation-report parser and
three Node tests also passed. The newly tested files' Git blob hashes match
the repository. This is not a full repository build, native PostgreSQL/Temporal
test, Kubernetes server validation or browser acceptance. Repository cloning
remains unavailable in the environment; the full exact-revision CI and
native integration gates are not verified here.

Production blockers remain: live tenant-authorized telemetry ingestion and
causal inference, customer consent-scoped persistent knowledge and skill
lifecycle, independent real-world evaluation and policy approval, authenticated
evolution history, image/build/deployed cluster qualification, real IdP
onboarding, production usage events, billing provider and subscription
reconciliation. V1 and G1–G6 have not been changed. No customer was onboarded,
no payment was initiated, and no schedule or cluster deployment was started.
