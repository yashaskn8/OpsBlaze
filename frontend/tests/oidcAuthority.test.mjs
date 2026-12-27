import assert from "node:assert/strict";
import { test } from "node:test";
import { validOidcAuthority } from "../src/oidcAuthority.ts";

test("accepts stable HTTPS issuer origins and realm paths", () => {
  for (const s of ["https://issuer.example", "https://issuer.example:8443/realms/test", "https://issuer.example/"]) {
    assert.equal(validOidcAuthority(s), true);
  }
});

test("rejects ambiguous or nonconforming issuer configuration before discovery", () => {
  for (const s of ["", "not-a-url", "http://issuer.example", "https://name@issuer.example", "https://@issuer.example", "https:///issuer.example",
    "https://issuer.example/realm?mode=test", "https://issuer.example/realm?", "https://issuer.example/realm#",
    "https://issuer.example/one/../two", "https://issuer.example/realm%2Fchild", "https://issuer.example/p;param", "https://issuer.example:0/invalid",
    "https://issuer.example/" + "x".repeat(1024)]) {
    assert.equal(validOidcAuthority(s), false, s);
  }
});
