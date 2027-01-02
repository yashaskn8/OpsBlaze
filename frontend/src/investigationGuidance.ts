import type { HistoricalEvidenceAdmission } from "./api";

const evidenceGuidance = "Obtain fresh evidence for this target and compare it with the recorded observations.";

const nextStep = new Map([
  ["BUDGET_EXHAUSTED", "Review the recorded observations and follow the incident runbook for escalation."],
  ["TOOL_BLOCKED", "Ask the incident owner to review the probe's authorization and target scope."],
  ["TOOL_UNAVAILABLE", "Check probe and worker availability, then obtain a current read-only observation."],
  ["MODEL_UNCERTAINTY", "Review the linked evidence and obtain an independent read-only observation."],
  ["TARGET_ALREADY_HEALTHY", "Confirm target health with an independent observation before closing the incident."],
  ["VERSION_CHANGED", "Compare the current target version with the recorded version before requesting review."],
  ["MISSING_EVIDENCE", evidenceGuidance],
  ["INVALID_REFERENCE", evidenceGuidance],
  ["INVALID_EVIDENCE", evidenceGuidance],
  ["HASH_MISMATCH", evidenceGuidance],
  ["STALE_EVIDENCE", evidenceGuidance],
  ["UNLINKED_EVIDENCE", evidenceGuidance],
  ["INVALID_OBSERVATION", evidenceGuidance],
]);

export function handoffGuidance(reason: string | undefined): string {
  return nextStep.get(reason ?? "") ?? "Review the recorded evidence and follow the incident runbook.";
}

const fallbackReason = new Map([
  ["UNCONFIRMED", "The advisory request could not be confirmed."],
  ["PROVIDER_UNAVAILABLE", "The advisory provider did not return usable guidance."],
  ["PROVIDER_TIMEOUT", "The advisory provider exceeded the response deadline."],
  ["BUDGET_DENIED", "The advisory token budget was unavailable."],
  ["BUDGET_EXCEEDED", "The provider exceeded the reserved token budget."],
  ["INVALID_RESPONSE", "The provider returned a response outside the investigation contract."],
  ["CONTEXT_UNAVAILABLE", "The advisory requires a fresh health observation for this target."],
  ["DISABLED", "The advisory provider was disabled."],
]);

export function advisoryFallbackMessage(reason: string): string {
  return fallbackReason.get(reason) ?? "The advisory result was unavailable.";
}

const observationScopes = new Map([
  ["observed_operation_given_realized_inputs", "Recorded operation with its realized inputs only"],
  ["observed_local_loaded_revision_mismatch", "Local loaded-revision comparison only"],
  ["observed_local_database_concurrency_failure", "Local database concurrency observation only"],
  ["observed_local_postgresql_concurrency_failure", "Local PostgreSQL concurrency observation only"],
  ["observed_local_database_capacity_failure", "Local database capacity observation only"],
  ["observed_local_queue_admission_failure", "Local queue admission observation only"],
]);

// Keep an observed local failure distinct from an account of why the incident occurred.
export function observationScopeNotice(hypothesis: { scope?: string; incident_cause_certificate?: false }): string | null {
  if (hypothesis.scope === undefined && hypothesis.incident_cause_certificate !== false) return null;
  const scope = hypothesis.incident_cause_certificate === false
    ? observationScopes.get(hypothesis.scope ?? "") ?? "Observation scope unconfirmed"
    : "Observation scope unconfirmed";
  return `${scope}. Incident cause not certified by this observation.`;
}

/** The persisted outcome label does not itself establish production recovery. */
export function recordedOutcomeScopeNotice(recovery: {
  latest_outcome_label: string | null;
  latest_outcome_witness_source: string | null;
  scope?: string;
  production_recovery_certified?: boolean;
} | null): string | null {
  if (!recovery?.latest_outcome_label) return null;
  if (recovery.production_recovery_certified === false) {
    if (recovery.scope === "READ_ONLY_MONITORING_OUTCOME" &&
        recovery.latest_outcome_witness_source === "REPOLENS_MONITORING") {
      return "Read-only monitoring outcome. Production recovery is not certified by this record.";
    }
    if (recovery.scope === "SIMULATOR_LEDGER_ONLY" &&
        recovery.latest_outcome_witness_source !== "REPOLENS_MONITORING") {
      return "Simulator ledger outcome only. Production recovery is not certified by this record.";
    }
  }
  return "Recorded outcome scope is unconfirmed. Production recovery certification is not established.";
}

/** Recorded support and counterevidence can include historically usable but stale rows. */
export function recordedClaimFreshnessNotice(
  claim: {
    status: string;
    supporting_evidence_ids: readonly string[];
    counter_evidence_ids: readonly string[];
  },
  evidence: readonly { id: string; freshness?: string; validity?: string }[],
): string | null {
  if (claim.status !== "SUPPORTED" && claim.status !== "REFUTED") return null;
  const supporting = claim.status === "SUPPORTED";
  const label = supporting ? "Supporting evidence" : "Counterevidence";
  const ids = supporting ? claim.supporting_evidence_ids : claim.counter_evidence_ids;
  if (!Array.isArray(ids) || ids.length === 0) {
    return `${label}: no cited record is available in this claim. Freshness of the cited basis is not established.`;
  }
  const problems = new Set<string>();
  for (const id of new Set(ids)) {
    const matches = evidence.filter(item => item.id === id);
    if (matches.length !== 1) {
      problems.add(matches.length === 0 ? "references not loaded in this step" : "ambiguous record identities");
      continue;
    }
    const item = matches[0];
    if (item.freshness === "EXPIRED" || item.validity === "EXPIRED") {
      problems.add("expired records");
    } else if (item.freshness === "UNAVAILABLE" || (item.validity !== undefined && item.validity !== "VALID")) {
      problems.add("unavailable records");
    } else if (item.validity === "VALID" && item.freshness === "STALE") {
      problems.add("stale historical records");
    } else if (item.validity !== "VALID" || item.freshness !== "FRESH") {
      problems.add("records with unconfirmed freshness");
    }
  }
  return problems.size > 0
    ? `${label}: ${[...problems].join("; ")}. The full cited basis is not confirmed fresh in this view.`
    : null;
}

/** An API read-back is not an original admission ledger. Do not add per-step citations. */
export function evidenceReadbackNotice(
  view: {scope: string; unique_records: number; freshness_basis: string; historical_admission_counts: null} | undefined,
  loadedDistinct: number,
  hasRecordedAdmissions = false,
): string {
  const unavailable = hasRecordedAdmissions
    ? "Aggregate original admission counts are not available; recorded step-level receipts are shown separately."
    : "The original evidence admission counts are not available in this view.";
  if (view?.scope !== "DISPLAYED_CITED_ROWS_ONLY" || view.freshness_basis !== "AT_READ_TIME" ||
      view.historical_admission_counts !== null || !Number.isSafeInteger(view.unique_records) ||
      view.unique_records < 0 || view.unique_records !== loadedDistinct) return unavailable;
  const n = view.unique_records;
  const suffix = hasRecordedAdmissions ? unavailable : "Original admission counts are unavailable.";
  return `${n} distinct cited ${n === 1 ? "record" : "records"} in the loaded steps. Freshness is evaluated when the report is read, not when the step was recorded. ${suffix}`;
}

/** Preserve the API's precision and zone; never infer an instant from an unzoned value. */
export function evidenceClockText(value?: string | null): string {
  if (value == null || value === "") return "Not recorded";
  if (typeof value !== "string" || !/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,9})?(?:Z|[+-]\d{2}:\d{2})$/u.test(value) ||
      !Number.isFinite(Date.parse(value))) return "Not recorded with a time zone";
  return value.replace("T", " ").replace(/(?:Z|\+00:00)$/u, " UTC");
}

const admissionCategories = [
  "ADMITTED_FRESH", "STALE", "MISSING", "UNAVAILABLE", "CORRUPTED",
  "INVALID_ENVELOPE", "CONFLICTING_IDENTITY", "INVALID_IDENTITY", "UNCLASSIFIED",
] as const;
const notEstablished = "NOT_ESTABLISHED_BY_ADMISSION_LEDGER";
const admissionReceiptFields = [
  "version", "evaluated_at", "scope", "counting_unit", "total_supplied_records",
  "admitted_fresh_records", "withheld_records", "exclusive_admission_counts",
  "ordinary_analysis_fresh_records", "separately_routed_request_trace_records", "admission_state",
  "required_telemetry_coverage", "source_authenticity", "causal_certification",
] as const;

function isDataObject(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}
function safeCount(value: unknown): value is number {
  return typeof value === "number" && Number.isSafeInteger(value) && value >= 0 && value <= 1_000_000;
}

/** Only a complete, self-consistent historical receipt may supply original decision-time counts. */
export function recordedEvidenceAdmission(value: unknown): HistoricalEvidenceAdmission | null {
  if (!isDataObject(value) || Object.keys(value).length !== admissionReceiptFields.length ||
      admissionReceiptFields.some(field => !Object.hasOwn(value, field)) || value.version !== "historical-admission-v1" ||
      value.scope !== "SUPPLIED_RECORD_ENVELOPES_ONLY_NOT_DIAGNOSTIC_COVERAGE" ||
      value.counting_unit !== "SUPPLIED_RECORDS_NOT_UNIQUE_OR_INDEPENDENT_OBSERVATIONS" ||
      value.required_telemetry_coverage !== notEstablished || value.source_authenticity !== notEstablished ||
      value.causal_certification !== notEstablished ||
      typeof value.evaluated_at !== "string" ||
      !/^(?!0000)\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.(?!000000)\d{6})?\+00:00$/u.test(value.evaluated_at) ||
      !evidenceClockText(value.evaluated_at).endsWith(" UTC") ||
      new Date(value.evaluated_at).toISOString().slice(0, 19) !== value.evaluated_at.slice(0, 19)) return null;

  const total = value.total_supplied_records, fresh = value.admitted_fresh_records;
  const withheld = value.withheld_records, ordinary = value.ordinary_analysis_fresh_records;
  const separatelyRouted = value.separately_routed_request_trace_records;
  const counts = value.exclusive_admission_counts;
  if (!safeCount(total) || !safeCount(fresh) || !safeCount(withheld) || !safeCount(ordinary) ||
      !safeCount(separatelyRouted) || fresh > total || withheld !== total - fresh ||
      separatelyRouted > fresh || ordinary !== fresh - separatelyRouted || !isDataObject(counts) ||
      Object.keys(counts).length !== admissionCategories.length) return null;

  let remaining = total;
  const publishedCounts: Record<string, number> = {};
  for (const category of admissionCategories) {
    const count = counts[category];
    if (!Object.hasOwn(counts, category) || !safeCount(count) || count > remaining) return null;
    remaining -= count;
    publishedCounts[category] = count;
  }
  if (remaining !== 0 || publishedCounts.ADMITTED_FRESH !== fresh) return null;
  const state = total === 0 ? "NO_RECORDS_SUPPLIED" : fresh === 0 ? "NO_FRESH_ENVELOPE_ADMITTED" :
    total === fresh ? "ALL_SUPPLIED_ENVELOPES_ADMITTED" : "PARTIAL_ENVELOPE_ADMISSION";
  if (value.admission_state !== state) return null;

  return {
    version: "historical-admission-v1", evaluated_at: value.evaluated_at,
    scope: "SUPPLIED_RECORD_ENVELOPES_ONLY_NOT_DIAGNOSTIC_COVERAGE",
    counting_unit: "SUPPLIED_RECORDS_NOT_UNIQUE_OR_INDEPENDENT_OBSERVATIONS",
    total_supplied_records: total, admitted_fresh_records: fresh, withheld_records: withheld,
    exclusive_admission_counts: publishedCounts, ordinary_analysis_fresh_records: ordinary,
    separately_routed_request_trace_records: separatelyRouted, admission_state: state,
    required_telemetry_coverage: notEstablished, source_authenticity: notEstablished, causal_certification: notEstablished,
  };
}
