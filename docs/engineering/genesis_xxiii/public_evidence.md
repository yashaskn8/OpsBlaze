# P0 independent authentication and atomic replay prototype

The previous local HMAC evidence gate verifies channel authenticity, but a verifier that knows the shared channel key can also forge a message. This optional Ed25519 adapter instead enrolls independently controlled public verification keys. It uses the existing tracked `cryptography` library (installed test version 50.0.0; project lock 50.0.2), not an external signing service or new runtime dependency. No actual signers, credentials, customer data or operational systems were accessed.

## Boundary

- The externally approved public registry is hash-pinned and binds each source ID to tenant, independent principal, designated role, public key and key validity interval. Reused IDs/keys, overlapping independent role principals, mixed tenant scopes, wrong role and expired/premature keys fail closed. Registry/experiment provenance must still be legitimately enrolled outside the verifier.
- Every externally submitted receipt is independently verifiable using **only** the enrolled Ed25519 public key. The signed canonical envelope includes payload SHA-256, source/role, tenant/experiment/epoch/challenge, site/block, event ID and issue time. Receipt MAC transport field holds a detached 64-byte Ed25519 signature in this adapter. Symmetric MACs, forged signing keys, modified content, altered scope and altered time do not pass. The adapter translates only fully signature-verified receipts to ephemeral in-process dispatch authentication for reuse of the previous exact evidence-checking engine. These ephemeral symmetric dispatch keys are not external signer keys and are not retained. The verifier never receives any Ed25519 private key.
- The optional local replay entry point uses SQLite `BEGIN IMMEDIATE` to serialize trusted-clock high-watermark and exact tenant/experiment/epoch/challenge claims. The four-field scope is a unique composite primary key. Complete or partial model-conditional results are returned only after the challenge insertion commits; duplicate requests and unavailable stores return unsupported. Clock rollback relative to the recorded high-watermark is rejected. No evidence, private key or physical action is stored. A pure verification-only function exists for inspection but **must not** be mistaken for transactional replay enforcement.
- Caller owns the trustworthy, accessible ledger path and clock, external source/key lifecycle and public-registry pin. File rollback/cloning, multiple paths/hosts without a common trusted store, OS compromise, dishonest trusted time, stolen signer keys, relabeled observations, and trusted principals lying are outside this prototype's guarantee. Local test concurrency is not a distributed exactly-once claim. Do not wire this research prototype into live operational certification.

## Genuine tests

Six unit methods pass with generated disposable Ed25519 fixture keys and temporary local databases:

| Test | Observed verdict |
|---|---|
| Valid signed complete panel | Model-conditional result; no causal certification |
| Fake signatures (including pseudo-MAC made using the public key), content/time/scope edits and unapproved or cross-tenant key | Rejected |
| Expired signer versus newly enrolled rotated signer with fresh matching manifest | Old rejected, rotated accepted conditionally |
| Six simultaneous duplicate requests using independent SQLite connections to the same local database | Exactly one admitted; five replay rejects; one committed challenge row |
| Repeat after connection close and backwards trusted clock; unavailable database | Replay rejected; rollback rejected; unavailable store unsupported |
| Cryptographically valid but deceitful authorized-source panel | Incorrect model-conditional local effect remains possible; causal certification false |

The authenticated-observation model is still conditional. A valid signature on a false exclusion restriction cannot establish physical causal validity. The previous 92/96 false-attestation reproduction and stronger signed-deception counterexample remain binding limitations, not erased by this adapter. No passive causal coverage or earlier accuracy score changes.

Reproduce in the locally supported Python environment:

    python -m unittest discover -s tests -p test_genesis23_public_evidence.py -v

No production default, UI, repository branch or deployment changed.

### Separate held independent checks

Independent evaluator: 12 valid Ed25519 evidence bundles accepted, 48 concurrent claims for their already-reserved scopes yielded precisely 12 conditional results and 36 duplicate rejections, and 96 additional forged-signature/key-lifetime/tenant/replay/clock-rollback guards rejected. Zero causal certifications are emitted; no certified precision is inferred. See [aggregate](independent_public_evidence.json). Local SQLite atomicity is not distributed atomicity or protection from a maliciously restored filesystem/ledger. No genuine production credentials or live intervention were involved.
