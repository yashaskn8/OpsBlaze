import { test } from "node:test";
import assert from "node:assert/strict";
import { isPublicTour } from "../src/publicRoute.ts";

test("public tour uses one explicit hash and never intercepts existing workspaces", () => {
  assert.equal(isPublicTour("/", "#welcome", ""), true);
  for (const hash of ["", "#operations-overview", "#incident-snapshot", "#services", "#replay-lab", "#incident-evidence/12345678-1234-1234-1234-123456789abc", "#workspace-access", "#welcome/other"]) {
    assert.equal(isPublicTour("/", hash, ""), false);
  }
});
test("authentication callback and redirect query are never handled as public tour", () => {
  assert.equal(isPublicTour("/auth/callback", "#welcome", "?code=test&state=test"), false);
  assert.equal(isPublicTour("/auth/callback", "#welcome", ""), false);
  assert.equal(isPublicTour("/", "#welcome", "?code=test&state=test"), false);
});
