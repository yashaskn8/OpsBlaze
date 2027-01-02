# Round 9 — bounded operational evidence integration

Base main: `d55e97b3f101479d939922083a6fa248164b5725`.

## Qualified application changes

- The monitoring journal uses constant, parameter-bound SQL at the three newly introduced static-check findings. The query values, transaction boundaries, retention order, observation bodies and digests are unchanged. The same 13 ordinary journal tests pass against both revisions, including two concurrent migration/retention/idempotency controls. Scoped static check count: 3 to 0. This is not proof of a vulnerability or of repository-wide scan clearance.
- The incident command and detailed investigation views now display claim-specific stale, expired, unavailable, unloaded, ambiguous and unconfirmed cited evidence as distinct limitations. No recorded verdict changes and fresh references do not imply cause certification. Six frontend behavior checks passed; the actual TypeScript and Vite production build succeeded with the exact lockfile and restored 73 tracked frontend files. Browser/backend readback was not performed on this candidate.
- NAB evaluation rejects missing, null or otherwise non-explicit anomaly windows instead of treating them as verified negatives. Explicit empty windows remain valid. The report now identifies the counting and conditional latency scope. The same 8 existing evaluator integrity and 66 population controls passed before and after; 22 new contract tests passed on the candidate.

## Independent real-telemetry diagnostic replay (not fresh performance evaluation)

The three disclosed NAB realTraffic streams were re-fetched at revision `ea702d75cc2258d9d7dd35ca8e5e2539d71f3140`. Publisher window blob `2f1be355750a2fefa8d781215d3275fda3d83d23`; raw input blobs listed in manifest. Root independently reproduced index windows and results with the unchanged native default scorer. No threshold tuning or candidate promotion.

| Condition | Base | Corrected |
| --- | --- | --- |
| Complete single calibration stream | threshold 3.75, 2/2 events, 6 false starts, F1 .4000 | identical |
| Evaluation annotations missing | silently erases two labelled episodes, 8 false starts, F1 0 | rejects incomplete labels |
| Complete two-stream calibration | threshold 2.50, 2/2 events, 33 false starts, F1 .1081 | identical |
| Second calibration stream annotations missing | threshold 2.25, 49 false starts, F1 .0755 | rejects incomplete labels |

The observed metric change is a **truth-integrity correction**, not higher detection accuracy on valid observations. All 7,162 telemetry samples were preserved.

## Archived timing display (research only)

The ZIP contains a static HTML and typed JSON projection of the previously published Round 8 joint timing receipt. Verified 20 measured reports, 840 joint cells, 260 marginal cells and 20 row totals; 1,120 rendered numeric cells matched JSON. Eight offline validation checks passed independently. The underlying 16/16 set result and 8/16 fully resolved result did not change. The standalone display distinguishes measurement, missing values and unsupported causality. It has no live source, action, response or production authority. Browser unavailable; static HTML parsing only.

## Actual integration boundary

The original causal engine produces an admission ledger synchronously. Durable workbench storage retains projected claims and evidence references, not the original admitted envelope population and evaluation timestamp. Current records can differ in freshness and normalized multiplicity. We did not invent reconstructed historical ledger counts, overload fields, or publish an unconsumed API. The workbench claim-freshness integration is real; historical admission ledger persistence/readback remains an explicit gap. Production accuracy, full hosted qualification and recovery authority are not established.

Latest base hosted G3/G4 and frontend build passed; XI and XII static gates failed at the three journal expressions corrected here; hosted CodeQL analyze reported integration access errors, not an independently verified source finding. New hosted qualification is pending.
