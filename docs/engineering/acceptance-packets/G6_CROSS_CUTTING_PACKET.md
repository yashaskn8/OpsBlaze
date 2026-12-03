# G6 Independent Acceptance Packet — Cross-Cutting Production Release

- **Gate ID**: `G6` ([`docs/production-acceptance-gates.md`](../../production-acceptance-gates.md)) | **Tracker**: [`yashaskn8/OpsBlaze#1`](https://github.com/yashaskn8/OpsBlaze/issues/1)
- **Current Acceptance Disposition**: **`BLOCKED`** (Engineering Status: `IMPLEMENTED` / `PARTIALLY VERIFIED` locally)
- **Independent Owners Required**: Independent Security Tester + Privacy Reviewer + Accessibility Reviewer + Platform/Capacity Owner

## 1. Local Cross-Cutting Evidence Verified
- Static & supply-chain scans: Ruff, Bandit (`-ll`), CodeQL (`python` & `javascript-typescript`), `lint-imports` (`6/6`), `depcruise` (`0` violations across `34` modules), `check_secrets.py` (`0` findings), `check_migrations.py` (`61` migrations OK), `npm audit --audit-level=high` (`0` vulnerabilities), `pip-audit` (in CI).
- Retention, SSE, Tenant Isolation & Automated Accessibility: `tests/test_retention.py`, `tests/test_budget_retention.py`, `tests/test_shadow_retention.py`, `tests/test_events_sse.py`, `packaged-accessibility.mjs` (all 11 workspaces + Replay Lab across 9 viewports & 55-row server pagination, `0` serious/critical axe violations), `sampling_overhead_curve.json` (`400`-req sustained stability, `0.0 MB` RSS growth).

## 2. Required External Actions Before G6 Can Leave `BLOCKED`
1. Independent external penetration test against staging deployment (SAST/automated suites never substitute for external pentest).
2. Independent privacy / data-minimization / retention & backup-purge verification audit.
3. Multi-replica SSE streaming & capacity/load validation across independent staging nodes.
4. Manual human screen-reader acceptance session (`P2-08`).
5. Exact candidate-SHA attestation sign-off binding migrations, adapter digests, data splits, hardware versions, and owner approvals.
