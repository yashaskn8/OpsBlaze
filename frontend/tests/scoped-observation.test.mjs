import assert from "node:assert/strict";
import test from "node:test";
import { observationScopeNotice, recordedOutcomeScopeNotice, recordedClaimFreshnessNotice, evidenceReadbackNotice, evidenceClockText } from "../src/investigationGuidance.ts";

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

test("recorded outcome labels retain their bounded verification scope", () => {
  const base = { latest_outcome_label: "VERIFIED", production_recovery_certified: false };
  assert.equal(recordedOutcomeScopeNotice({ ...base, scope: "READ_ONLY_MONITORING_OUTCOME",
    latest_outcome_witness_source: "REPOLENS_MONITORING" }),
    "Read-only monitoring outcome. Production recovery is not certified by this record.");
  assert.equal(recordedOutcomeScopeNotice({ ...base, scope: "SIMULATOR_LEDGER_ONLY",
    latest_outcome_witness_source: "SIMULATOR_WITNESS" }),
    "Simulator ledger outcome only. Production recovery is not certified by this record.");
  assert.equal(recordedOutcomeScopeNotice({ ...base, latest_outcome_label: "DISPUTED",
    scope: "SIMULATOR_LEDGER_ONLY", latest_outcome_witness_source: "OPERATOR_DISPUTE" }),
    "Simulator ledger outcome only. Production recovery is not certified by this record.");
});

test("missing or contradictory outcome scope does not imply production recovery", () => {
  const base = { latest_outcome_label: "VERIFIED", latest_outcome_witness_source: "REPOLENS_MONITORING" };
  const unknown = "Recorded outcome scope is unconfirmed. Production recovery certification is not established.";
  for (const record of [
    base,
    { ...base, production_recovery_certified: false, scope: "SIMULATOR_LEDGER_ONLY" },
    { ...base, production_recovery_certified: true, scope: "READ_ONLY_MONITORING_OUTCOME" },
    { ...base, production_recovery_certified: false, scope: "unknown" },
  ]) assert.equal(recordedOutcomeScopeNotice(record), unknown);
  assert.equal(recordedOutcomeScopeNotice(null), null);
  assert.equal(recordedOutcomeScopeNotice({ ...base, latest_outcome_label: null }), null);
});

test("historical, unavailable and absent supporting references stay visibly distinct", () => {
  const claim = {status:"SUPPORTED",supporting_evidence_ids:["stale","expired","invalid","absent","legacy","fresh"],
    counter_evidence_ids:[]};
  const evidence = [
    {id:"stale",validity:"VALID",freshness:"STALE"},
    {id:"expired",validity:"VALID",freshness:"EXPIRED"},
    {id:"invalid",validity:"INVALID",freshness:"UNAVAILABLE"},
    {id:"legacy",validity:"VALID"},
    {id:"fresh",validity:"VALID",freshness:"FRESH"},
    {id:"unrelated",validity:"VALID",freshness:"STALE"},
  ];
  assert.equal(recordedClaimFreshnessNotice(claim,evidence),
    "Supporting evidence: stale historical records; expired records; unavailable records; references not loaded in this step; records with unconfirmed freshness. The full cited basis is not confirmed fresh in this view.");
  assert.equal(recordedClaimFreshnessNotice({...claim,supporting_evidence_ids:["fresh"]},evidence),null);
  assert.equal(recordedClaimFreshnessNotice({...claim,supporting_evidence_ids:[]},evidence),
    "Supporting evidence: no cited record is available in this claim. Freshness of the cited basis is not established.");
});

test("refuted claims use counterevidence, not stale unrelated support; ambiguous identity stays unconfirmed", () => {
  const claim = {status:"REFUTED",supporting_evidence_ids:["s"],counter_evidence_ids:["c"]};
  const evidence = [{id:"s",validity:"VALID",freshness:"STALE"}, {id:"c",validity:"VALID",freshness:"FRESH"}];
  assert.equal(recordedClaimFreshnessNotice(claim,evidence),null);
  assert.equal(recordedClaimFreshnessNotice(claim,[...evidence,{id:"c",validity:"VALID",freshness:"STALE"}]),
    "Counterevidence: ambiguous record identities. The full cited basis is not confirmed fresh in this view.");
  assert.equal(recordedClaimFreshnessNotice(claim,[evidence[0]]),
    "Counterevidence: references not loaded in this step. The full cited basis is not confirmed fresh in this view.");
  assert.equal(recordedClaimFreshnessNotice({...claim,status:"CANDIDATE"},[]),null);
});

test("displayed cited rows do not become historical admission counts", () => {
  const view = {scope:"DISPLAYED_CITED_ROWS_ONLY",freshness_basis:"AT_READ_TIME",historical_admission_counts:null,unique_records:2};
  assert.match(evidenceReadbackNotice(view,2), /^2 distinct cited records.*Original admission counts are unavailable/);
  assert.match(evidenceReadbackNotice({...view,unique_records:0},0), /^0 distinct cited records/);
  const unknown = "The original evidence admission counts are not available in this view.";
  for (const changed of [undefined,{...view,scope:"UNKNOWN"},{...view,unique_records:3},
    {...view,historical_admission_counts:0},{...view,freshness_basis:"UNKNOWN"}]) {
    assert.equal(evidenceReadbackNotice(changed,2),unknown);
  }
});
test("clock display preserves microseconds and offset and never guesses an absent zone", () => {
  assert.equal(evidenceClockText("2025-01-02T03:04:05.123456+00:00"),"2025-01-02 03:04:05.123456 UTC");
  assert.equal(evidenceClockText("2025-01-02T08:34:05+05:30"),"2025-01-02 08:34:05+05:30");
  for (const value of [null, undefined, ""]) assert.equal(evidenceClockText(value), "Not recorded");
  for (const value of ["2025-01-02T03:04:05", "bad"]) {
    assert.equal(evidenceClockText(value),"Not recorded with a time zone");
  }
});
