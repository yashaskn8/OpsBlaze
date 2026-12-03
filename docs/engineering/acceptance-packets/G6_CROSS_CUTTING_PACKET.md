# G6 Independent Acceptance Packet — Cross-Cutting Production Release

- **Gate ID**: `G6` ([`docs/production-acceptance-gates.md`](../../production-acceptance-gates.md)) | **Tracker**: [`yashaskn8/OpsBlaze#1`](https://github.com/yashaskn8/OpsBlaze/issues/1)
- **Current Acceptance Disposition**: **`BLOCKED`** (Engineering Status: `IMPLEMENTED` / `PARTIALLY VERIFIED` locally)
- **Independent Owners Required**: Independent Security Tester + Privacy Reviewer + Accessibility Reviewer + Platform/Capacity Owner

## 1. Local Cross-Cutting Evidence Verified
- Static & supply-chain scans: Ruff, Bandit (`-ll`), CodeQL (`python` & `javascript-typescript`), `lint-imports` (`6/6`), `depcruise` (`0` violations across `34` modules), `check_secrets.py` (`0` findings), `check_migrations.py` (`62` migrations OK), `npm audit --omit=dev` (`0` vulnerabilities), `pip-audit` (`0` known vulnerabilities).
- **Live Two-Replica PG `LISTEN`/`NOTIFY` SSE, Retention & Backup-Purge Restore** ([`g6_multireplica_sse_and_purge.py`](../../../scripts/g6_multireplica_sse_and_purge.py) -> [`g6_multireplica_sse_purge_evidence.json`](../g6_multireplica_sse_purge_evidence.json)):
  - Sustained `10`-wave cross-replica load across `24` concurrent HTTP SSE subscribers on Replica 2 (`240` delivered events, `497.05` events/s): cross-replica delivery latency improved from poll baseline (`p50=2090.54 ms`, `p95=2111.53 ms`, `p99=2112.31 ms`) to **`p50=144.22 ms`, `p95=185.20 ms`, `p99=267.92 ms`** (Wave-1 HTTP handoff `p50=155.83 ms`, `p95=183.78 ms`). Fixed Win32 Toolhelp32 child-worker RSS/CPU attribution (`worker_pid=5836` vs `launcher_pid=5928`, replacing the `4.25 MB` launcher stub): baseline `92.52 MB`, under 24 streams `105.53 MB`, after 240 events `106.89 MB` (peak `106.91 MB`, CPU delta `890.63 ms`). Verified `Last-Event-ID` resume dedup, `STREAM_CAPACITY=32` -> 33rd `503` (`Retry-After: 3`) -> `200` slot recovery, `purge_ui_events` -> HTTP `410` expired cursor, and full retention scrub remaining purged/scrubbed after native PG16 `pg_dump`/`pg_restore`.
- Retention, SSE, Tenant Isolation & Automated Accessibility: `tests/test_retention.py`, `tests/test_budget_retention.py`, `tests/test_shadow_retention.py`, `tests/test_events_sse.py`, `packaged-accessibility.mjs` (all 11 workspaces + Replay Lab across 9 viewports & 55-row server pagination, `0` serious/critical axe violations), `sampling_overhead_curve.json` (`400`-req sustained stability, `0.0 MB` RSS growth).

## 2. Required External Actions Before G6 Can Leave `BLOCKED`
1. Independent external penetration test against staging deployment (SAST/automated suites never substitute for external pentest).
2. Independent privacy / data-minimization / retention & backup-purge verification audit.
3. Multi-replica SSE streaming & capacity/load validation across independent staging nodes.
4. Manual human screen-reader acceptance session (`P2-08`).
5. Exact candidate-SHA attestation sign-off binding migrations, adapter digests, data splits, hardware versions, and owner approvals.
