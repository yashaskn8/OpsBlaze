# EnAS admission stop

The custodian's one bounded request to the original Zenodo file
`https://zenodo.org/records/4742256/files/EnAS_20200923-20210202.csv`
returned HTTP 403, curl error 22. No source bytes, labels, source hashes computed
from local bytes, projected cohorts, predictions or fresh accuracy were produced.
No retry, mirror, alternate encoding, credential or authorization workaround.
Publisher metadata (CC BY 4.0, DOI 10.5281/zenodo.4742256, reported MD5
eb4bb9920e84993047e37514a48897ad) establishes a proposed source, not successful
source admission. The annotation/ordering/support gates remain unresolved.

The frozen learner remains unchanged at e91074fabff32f501a218092a6f5016c7d80e2b0a74e5d70ac8713ca3ab79785.
The separate custodian-only adapter was implemented without access to the denied
archive. Four local mechanism controls pass. It independently projects physical
changes before deriving relative segment clocks, excludes an unverified first
snapshot time and duplicate physical rows (including marker-only records), resets
on gaps, uses physical LS3 rises to define eligible cycles, segregates all private
marker keys, and exposes crossings/partial labels for source-owner adjudication.
It does not authorize scoring even on a numerical-support pass. Synthetic controls
are engineering checks, not an empirical scientific result. Any future lawful
source would need independent admission and verification of recorder ordering,
label semantics, cycle boundaries and denominators before feature release.
