# Community PostgreSQL data inventory

The field register covers the application tables and the Alembic revision table at the migrated head. Each column has one primary classification and one retention rule. Joinable actor and tenant identifiers remain sensitive even when pseudonymous. JSON fields containing observations, reasons and annotations inherit the sensitivity of their contents. Operator and reviewer credentials are supplied to the process separately. No PostgreSQL column is designated to hold bearer credentials. [Field register](postgres-fields.csv)

| Lifecycle | Retention and removal in the Community simulator |
|---|---|
| database | Retained while the disposable database exists, subject to normal state updates. No general time-based erasure job is implemented for these fields. Disposal of the database removes the local copy. This includes historical digests, consent tombstones and redacted lesson summaries. |
| evidence_content | Suppressed at expiry and scrubbed by maintenance. New simulator observations use a 30-day expiry. Digests and audit references persist. |
| capsule_content | Cleared when the capsule expires or consent is revoked. The configured default capsule lifetime is seven days. |
| lesson_content | The target digest is cleared when source capsule expiry or consent revocation reaches the lesson. Revoked lessons become ineligible for retrieval. |
| event_window | Event rows older than the configured UI retention window are pruned in batches. Default seven days. A cursor watermark survives. |
| budget_window | Admission and token counter rows older than the configured accounting window are pruned in batches. Default seven days. |
| host_window | Maintenance prunes host-presence rows once they have been inactive for seven days. |

Expiry and revocation of a grant or lease changes its authority before historical records are removed. Maintenance can lag its deadline while work is queued. Backups and external exports have their own retention and restore obligations. The native database test compares actual table and column names to the committed inventory and fails on a missing or obsolete entry.

The optional A2A extension retains task identities, a pseudonymous peer digest, and resource references under the database lifecycle. It stores no bearer tokens or raw artifacts in task rows. Authorized reads resolve evidence through the existing visibility and freshness rules.
