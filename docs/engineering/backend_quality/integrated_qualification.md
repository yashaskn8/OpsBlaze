# Integrated backend reliability qualification

Scope: local deterministic functional controls against baseline 18d15b7, not field detection accuracy. The integrated source retains the existing API and UI. No deployment, hosted services, or production jobs were exercised.

| Independent control | Before | After |
|---|---:|---:|
| Fitted history/topology/basis validity | 0/16 | 16/16 |
| Anonymous calibration parity | 8/20 | 20/20 |
| Insufficient calibration abstention | 0/4 | 4/4 |
| Average-rank oracle | 24/96 | 96/96 |
| Extreme finite temporal bins | 0/8 | 8/8 |
| Scoped common-cause classification | 5/12 | 12/12 |
| Selective calibration tied and untied controls | 0/36 | 36/36 |
| Dispatcher lifecycle | 8/12 | 12/12 |
| Incident-worker complete cleanup | 0/9 | 9/9 |
| HTTP validation response contract | 6/18 | 18/18 |
| Request transport lifecycle | 3/10 | 10/10 |
| Entity inventory replacement and scoped graph paths | 12/26 | 26/26 |

Shared missingness no longer formed the false latent group and six false edges in the controlled null case; an actual measured clique remained intact. For entity registration, replacing a node removes obsolete reverse host and metric indexes while retaining children and new parents; scoped relationships require a valid path through registered, applicable intermediates. Ordinary finite HTTP validation response bytes were preserved; exceptional diagnostics remain valid JSON. Body read reservations are released before sending a rejection response.

Integrated targeted suite: 314 passed, 2 skipped (external integration prerequisites), 3 warnings. The independent controls use fixed or source-isolated local fixtures, and their denominators reflect the particular contracts, not real-world incident populations. Full hosted CI, Windows-native and deployed Temporal/PostgreSQL verification are not established by this run. Selected lint gates passed in worker qualification; the repository-wide stricter lint configuration still reports diagnostics in the affected files, including historical warnings. Secret scan and staged-diff whitespace checks passed. No historical forecast or causal-coverage score has been changed.
