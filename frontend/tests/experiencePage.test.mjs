import test from "node:test";
import assert from "node:assert/strict";
import { parseExperiencePage } from "../src/experiencePage.ts";

const key = n => `00000000-0000-0000-0000-${String(n).padStart(12, "0")}`;
const row = n => ({
  id: key(n), incident_id: key(100), outcome_revision_id: key(101), consent_epoch: 1,
  tenant_consent_epoch: 0, evidence_ids: [key(102)], expires_at: "2027-02-01T00:00:00+00:00",
  target_digest:"not exposed",
});
const page = (records,next_cursor) => ({ redacted:true, records, next_cursor });
test("genuine eligible records, counts and advancing scanned cursor are retained",()=>{
  assert.deepEqual(parseExperiencePage(page([row(1),row(3)],key(4))), {
    next: key(4), records: [1,3].map(n=>({id:key(n),incident:key(100),outcome:key(101),
      epoch:1,tenantEpoch:0,evidenceCount:1,expires:"2027-02-01T00:00:00+00:00"})),
  });
});
test("empty filtered page still provides a forward cursor",()=>{
  assert.deepEqual(parseExperiencePage(page([],key(6)),key(4)),{next:key(6),records:[]});
  assert.deepEqual(parseExperiencePage(page([row(8)],null),key(6)).records.map(r=>r.id),[key(8)]);
});
test("invalid, duplicate, backwards and out-of-window pages fail closed",()=>{
  for(const input of [
    page([row(3)],key(5)),page([row(6)],key(5)),page([row(7),row(7)],key(8)),
    page([row(9),row(8)],key(10)),page([],key(4)),page([],key(2)),
    page([{...row(7),evidence_ids:[key(102),key(102)]}],null),
    page([{...row(7),consent_epoch:0}],null),page([{...row(7),expires_at:"invalid"}],null),
  ]) assert.throws(()=>parseExperiencePage(input,key(4)));
});
test("SQLite's offset-less UTC expiry is never interpreted as browser local time",()=>{
  const parsed = parseExperiencePage(page([{...row(1),expires_at:"2027-02-01T00:00:00.123456"}],null));
  assert.equal(parsed.records[0].expires,"2027-02-01T00:00:00.123456Z");
  assert.equal(Date.parse(parsed.records[0].expires),Date.UTC(2027,1,1,0,0,0,123));
});
