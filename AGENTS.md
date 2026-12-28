# OpsBlaze engineering rules

Follow the TITAN-20 blueprint, with the smallest verifiable implementation first.

For V1, follow the fixed capability and acceptance matrix in `docs/V1-RELEASE-CONTRACT.md`. Do not add V1 requirements during audits without explicit maintainer approval. Keep existing G1–G6 release obligations intact.

- Work directly on main. No branches, pull requests, or Docker.
- Prefer short, explicit Python and TypeScript over frameworks and abstractions.
- Never claim a feature is complete until its failure modes are tested.
- PostgreSQL owns incident admission, approvals, and effects. Temporal will own durable workflow execution.
- Commit incident and outbox intent atomically. Never call external systems inside a database transaction.
- Keep tenant data isolated. The development token is NOT production authentication.
- Agents cannot grant themselves permissions or run unapproved mutations.
- Add tests for changed behavior. Run them before claiming verification.
- Never commit credentials, local .env files, or raw incident evidence.
- Read CONSTRAINTS.md before writing code. Do not weaken it to make a change pass.

## Local review

No coding assistant, external code index, MCP server or review plugin is required.
Run `python scripts/check_python_imports.py --impact backend.plans` with the module
being changed. Add `--symbols backend.plans` to report lexical references,
definitions, inheritance and unresolved calls. Inspect importers, confirm callers in source and
test the failure case before changing behavior. Prefer an existing helper or
standard library operation. Review the diff for duplicated work, resource
bounds, evidence ownership and authorization. Run the full gates in
`CONSTRAINTS.md`. Import reachability cannot prove runtime dispatch or replace
review of dynamic registrations.

## Frontend layout freeze

- Preserve the approved shared workspace layout and orange lighting. Changes to shell geometry, navigation placement, workspace scroll ownership, drawer placement or responsive breakpoints require explicit maintainer approval.
- The shell and main workspace fill the browser viewport. The document is the only vertical workspace scroller when the incident drawer is closed. The open incident drawer scrolls independently without moving the workspace.
- Keep fixed test viewports in isolated browser tests. Use the native window viewport when opening the operator preview.
- Run `node frontend/tests/packaged-accessibility.mjs` after a fresh frontend build. Keep its layout and scrolling regressions active for all workspaces.
