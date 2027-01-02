// A cursor tracks the last scanned record, not the last eligible record.
// A server page can legitimately be empty while there are further records.
const UUID = /^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$/u;
function object(value: unknown): Record<string, unknown> {
  if (!value || typeof value !== "object" || Array.isArray(value)) throw new Error("Invalid experience page");
  return value as Record<string, unknown>;
}
function id(value: unknown): string {
  if (typeof value !== "string" || !UUID.test(value)) throw new Error("Invalid experience identifier");
  return value;
}
function epoch(value: unknown, minimum: number): number {
  if (typeof value !== "number" || !Number.isSafeInteger(value) || value < minimum) throw new Error("Invalid consent epoch");
  return value;
}

export function parseExperiencePage(value: unknown, cursor?: string) {
  const page = object(value);
  if (page.redacted !== true || !Array.isArray(page.records) || page.records.length > 50) throw new Error("Invalid experience page");
  const next = page.next_cursor === null ? null : id(page.next_cursor);
  if (cursor !== undefined && (id(cursor) !== cursor || (next !== null && next <= cursor))) throw new Error("Non-advancing experience cursor");
  let previous = cursor ?? "";
  const records = page.records.map(value => {
    const row = object(value), key = id(row.id);
    if (key <= previous || (next !== null && key > next)) throw new Error("Invalid experience ordering");
    previous = key;
    if (typeof row.expires_at !== "string" || row.expires_at.length > 64 ||
        !/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?(?:Z|[+-]\d{2}:\d{2})?$/u.test(row.expires_at))
      throw new Error("Invalid expiry");
    // SQLite's datetime adapter returns UTC without an offset. Date.parse
    // would otherwise interpret it in the browser's local timezone.
    const expires = /(?:Z|[+-]\d{2}:\d{2})$/u.test(row.expires_at) ? row.expires_at : row.expires_at + "Z";
    if (!Number.isFinite(Date.parse(expires))) throw new Error("Invalid expiry");
    if (!Array.isArray(row.evidence_ids) || row.evidence_ids.length > 25 ||
        new Set(row.evidence_ids.map(id)).size !== row.evidence_ids.length) throw new Error("Invalid experience evidence");
    return { id: key, incident: id(row.incident_id), outcome: id(row.outcome_revision_id),
      expires, epoch: epoch(row.consent_epoch, 1),
      tenantEpoch: epoch(row.tenant_consent_epoch, 0), evidenceCount: row.evidence_ids.length };
  });
  return { next, records };
}
