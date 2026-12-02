import assert from "node:assert/strict";
import { join } from "node:path";
import { chromium } from "playwright";

const origin = new URL(process.env.OPSBLAZE_BROWSER_ORIGIN);
assert.equal(origin.hostname, "127.0.0.1");
assert.equal(origin.protocol, "http:");
const browser = await chromium.launch();
try {
  const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
  const errors = [];
  page.on("pageerror", error => errors.push(error.name));
  await page.goto(origin.href);
  await page.getByLabel("Tenant ID", { exact: true }).fill(process.env.OPSBLAZE_BROWSER_TENANT);
  await page.getByLabel("Local API token", { exact: true }).fill(process.env.OPSBLAZE_LOCAL_TOKEN);
  const navigation = page.getByRole("navigation", { name: "Workbench sections" });
  for (const title of ["Services", "Telemetry"]) {
    await navigation.getByRole("link", { name: title, exact: true }).press("Enter");
    await page.getByLabel("Approved source ID").fill(process.env.OPSBLAZE_BROWSER_SOURCE);
    await page.getByRole("button", { name: "Load source", exact: true }).press("Enter");
    const latency = page.getByRole("article", { name: "Latency percentiles" });
    await latency.getByRole("img").waitFor();
    await page.getByRole("article", { name: "Request rate" }).getByRole("img").waitFor();
    const saturation = page.getByRole("article", { name: "Resource saturation" });
    await saturation.getByRole("img").waitFor();
    const errorValue = page.getByRole("article", { name: "Error ratio" }).locator(".overview-number");
    await errorValue.waitFor();
    assert.equal(await errorValue.textContent(), "50%");
    await page.getByText("Unmatched alerts", { exact: true }).waitFor();
    assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth));
    await saturation.getByRole("heading").scrollIntoViewIfNeeded();
    await page.screenshot({path: join(process.env.OPSBLAZE_BROWSER_EVIDENCE, `${title.toLowerCase()}.png`), animations: "disabled"});
  }
  assert.deepEqual(errors, []);
  console.log("Populated Services and Telemetry passed using PostgreSQL-backed native observations");
} finally {
  await browser.close();
}
