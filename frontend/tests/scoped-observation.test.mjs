import assert from "node:assert/strict";
import test from "node:test";
import { observationScopeNotice } from "../src/investigationGuidance.ts";

const boundedCases = [
  ["observed_operation_given_realized_inputs", "Recorded operation with its realized inputs only"],
  ["observed_local_loaded_revision_mismatch", "Local loaded-revision comparison only"],
  ["observed_local_database_concurrency_failure", "Local database concurrency observation only"],
  ["observed_local_postgresql_concurrency_failure", "Local PostgreSQL concurrency observation only"],
  ["observed_local_database_capacity_failure", "Local database capacity observation only"],
  ["observed_local_queue_admission_failure", "Local queue admission observation only"],
];
const suffix = ". Incident cause not certified by this observation.";

test("all supported measured-operation scopes explicitly withhold incident cause certification", () => {
  for (const [scope, label] of boundedCases) {
    assert.equal(observationScopeNotice({ scope, incident_cause_certificate: false }), label + suffix);
  }
});
test("missing or unknown scope does not introduce a certified observation", () => {
  for (const claim of [{scope:"unknown",incident_cause_certificate:false},
    {incident_cause_certificate:false}, {scope:boundedCases[0][0]}]) {
    assert.equal(observationScopeNotice(claim), "Observation scope unconfirmed" + suffix);
  }
  assert.equal(observationScopeNotice({}), null);
});
