# Replay Lab integrity boundary

The replay simulator is deterministic, but stored experiment state is not itself proof that a strategy succeeded. Previously, the detail endpoint could return a complete experiment after its fixture, trace, arm membership, outcome, or status no longer matched the deterministic replay. Terminal resume also skipped validation.

All read projections now share the same manifest, arm membership, deterministic replay and strict value checks as locked resume. History paginates experiment identities before joining the two known strategy arms, checks for unexpected arms without projecting them, and does not issue a separate query for each record. Reads do not change stored evidence. Locked resume can durably invalidate a malformed experiment without deleting the original evidence. The UI presents withheld observations as unavailable, not as zero-cost successful results.

Qualification at the previous main checkpoint and the candidate:
- Five deliberately malformed persisted simulator experiments formerly failed the trust-boundary test. All five now fail closed; valid complete, pending and partial experiments keep their intended state.
- Tenant isolation, malformed seeds, unexpected strategy rows, single-statement history and detail reads, and API history/detail/resume agreement were tested.
- 232 selected backend tests passed, with one integration-marked test deselected; 87 frontend unit tests and the production build passed.
- Browser launch could not be completed: the installed Chromium launcher refers to a missing executable. No browser pass is claimed.

This is integrity verification within the existing local deterministic simulator. It does not authenticate arbitrary external observations, establish real-world incident detection accuracy, or authorize production effects.
