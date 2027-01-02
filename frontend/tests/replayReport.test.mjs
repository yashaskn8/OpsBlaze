import test from "node:test";
import assert from "node:assert/strict";
import { parseReplayReport } from "../src/replayReport.ts";
const id="aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa";
const arm={kind:"RUNBOOK",outcome:"FAILED",oracle_passed:false,probe_cost:2,virtual_time:2};
const valid={id,fixture_id:"false-ack-v1",seed:0,status:"COMPLETE",integrity_status:"MATCHED",
  invalidation_reason:null,measured_ai_comparison:false,arms:[arm,{...arm,kind:"ADAPTIVE_BASELINE"}]};
test("valid pair preserves genuine observations",()=>assert.deepEqual(parseReplayReport(valid,id),valid));
test("withheld observations cannot be presented as measured results",()=>{
  const withheld={...valid,status:"INVALIDATED",integrity_status:"WITHHELD",invalidation_reason:"STORED_ARM_MISMATCH",
    arms:[{...arm,outcome:"INVALIDATED",oracle_passed:null,probe_cost:null,virtual_time:null}]};
  assert.equal(parseReplayReport(withheld,id).arms[0].probe_cost,null);
  assert.throws(()=>parseReplayReport({...withheld,arms:[arm]},id));
});
test("missing, conflicting, mistyped and duplicated arm results never pass",()=>{
  for(const args of [
    {...valid,arms:[arm]},
    {...valid,arms:[arm,arm]},
    {...valid,arms:[{...arm,oracle_passed:true},valid.arms[1]]},
    {...valid,arms:[{...arm,probe_cost:null},valid.arms[1]]},
    {...valid,status:"INVALIDATED"},
    {...valid,integrity_status:"WITHHELD"},
    {...valid,seed:"0"},
  ]) assert.throws(()=>parseReplayReport(args,id));
});
