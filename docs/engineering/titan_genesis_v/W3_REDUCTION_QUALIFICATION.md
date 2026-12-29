# Narrow follow-on: undefined exposure reduction is not success

Separate from the sealed advisory/remediation red-team correction
`e6aa33d5f6e8c7b38394fd7f7bace99d899fd729`. No change to the original source
receipts, calibrated metrics, recommendation predicate, authorization or
response/recovery components. This is current-report accounting, not measured
production accuracy or a verified reduction in real exposures.

The previous current-inventory correlation returned 1.0 on a zero denominator.
No inputs, missing advisory or inventory counterpart, or corrected version
produced no admitted finding, but that does not establish any measured
historical reduction or completed independent remediation. The corrected
[method](../../../backend/supply_chain_intel.py) returns null when the current
native finding denominator is empty. If the current denominator is nonzero,
the existing descriptive fraction remains (including zero for an affected
finding disputed by a caller-supplied remediation key). An explicit
qualification reports arithmetic definition, numerator/denominator, native
current-inventory scope, absent independent baseline and absent independent
remediation receipt. Verified reduction is null and qualification false.
This procedure has no input for historical independent baseline or verified
response receipt and therefore cannot certify their availability. Other
combined appearances (for example optional RepoLens findings added later)
are not included in this native denominator. An empty report is not proof of
universal safety, and a corrected current package is not proof of verified
historic remediation. No suppression of a valid affected finding or newly
authorized response was introduced.

## Compatibility

Repository-wide tracked search found no arithmetic consumer of this field
outside its producer and W3 controlled evidence/witness. The three real
security-investigation route functions in
[security router](../../../backend/routers/security.py) return
`dict[str, Any]` without a property-type-constraining response model. The
[frontend response interface](../../../frontend/src/securityApi.ts) does not
declare the exposure-management field. The persisted durable result is a
generic nullable JSON dictionary in [database
models](../../../backend/models.py), not a required typed numeric field.
Thus null fits the actual checked repository's API contract. No external
clients or unobserved integrations are certified; no historical durable
payload was rewritten.

[Matched control generator](../../../scripts/genesis5_w3_reduction_receipt.py),
[baseline](W3_REDUCTION_BEFORE.json), [corrected](W3_REDUCTION_AFTER.json).

| Local direct case | e6 descriptive ratio | corrected ratio |
|---|---:|---:|
| No input | 1.0 | null |
| No advisory counterpart | 1.0 | null |
| No inventory counterpart | 1.0 | null |
| Corrected version, no findings | 1.0 | null |
| Corrected version with asserted key | 1.0 | null |
| Current affected version | 0.0 | 0.0 |
| Current affected + asserted remediation | 0.0 | 0.0 |

Both actual registered routes `/v1/security/investigate` and
`/v1/security/omega-x/investigate` were called via in-process TestClient on
the exact e6 baseline and corrected revision. Both remain HTTP 200 with the
**identical** OpenAPI object response schema `additionalProperties:true`;
empty exposure ratio serializes as real JSON null, not text or NaN, with
effect and promotion authorization false. Only local fixture identity
dependencies were overridden for this serialization check, not the native
analytical computation. No authentication certification or live server
action. Durable storage compatibility follows from inspected generic JSON
contract; no new database execution claimed here.

Final compatible focused suite including both new test methods: **155 passed,
45 subtests, zero failures in 19.18s**. Warnings: Starlette TestClient
deprecation, sklearn C parameter future warning and pre-existing asyncio
fixture-scope warning. No new global coverage, full cross-platform CI or
end-to-end effect qualification.
