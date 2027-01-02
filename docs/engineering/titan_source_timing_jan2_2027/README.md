# OpsBlaze source-timing research and release provenance — January 2, 2027

This directory preserves the recent engineering experiments and their metadata as an **offline research archive, not production runtime**. All reachable main-branch commit provenance through d17937b573f4b9adc3c02677c92c55cd6e33085b is included (1,284 commits; every parent resolved).

- `main-history.jsonl`: exact commit/tree/parent identifiers, timestamps, and commit messages. GitHub itself remains the authoritative Git object store.
- `round2-research-history.zip`: earlier functional corrections and fresh local trace-ranking research; includes the preserved round1 package.
- `round3-research-history.zip`: independent direct-error channel experiment, functional corrections, captures, and replay.
- `round4-research-history.zip`: independently frozen server-boundary timing research, all withdrawn variants and pilot failures, local timing receipt helper, 1,632 server receipts, independent replay, and full score tables.
- `PUBLICATION_METADATA.json`: original archive hashes, published archive hashes, and the exact local-path-only publication transformations. Acquisition script copies accept a caller-supplied local context directory via `OPSBLAZE_WORKLOAD_CONTEXT_DIR` where applicable. The captured workload observations are unchanged.

The functional patches were published separately: 17 files in cb8a7289fc0e9c5d55b0f50d9f35bf766d5b341a; seven additional files in d17937b573f4b9adc3c02677c92c55cd6e33085b. Exact commit and tree identities are retained in each prior package.

Latest research (24 held local workload windows): factorized timing candidate sets 24/24, 16/16 true sites, zero false suggestions, F1 100% versus absolute-threshold 61.54% and strongest prior 96.97%. Fully resolved cases remain 14/24. No causal certifications or production acceptance. A durable source-bound trace ingestion and complete evidence-storage contract remains an explicit gap. The experimental code is not enabled in OpsBlaze, and the consumed local datasets must not be represented as fresh unseen holdouts.

No third-party repository was modified or externally tested by these experiments. The data here consists of owner-controlled loopback workloads, library calculations, and scoped local evaluation receipts. Private execution metadata is excluded.
