// Exercise the actual public-to-workspace UI without tenant credentials or backend writes.
// Usage: node tests/command-switcher.browser.mjs http://127.0.0.1:5173/
// Optional: CHROMIUM_EXECUTABLE=/path/to/chromium for an existing local browser.
import assert from "node:assert/strict";
import { chromium } from "playwright";
import AxeBuilder from "@axe-core/playwright";

const url = new URL(process.argv[2] ?? "http://127.0.0.1:5173/");
if (!["localhost", "127.0.0.1", "[::1]"].includes(url.hostname)) {
  throw new Error("This browser check is for a local development preview.");
}
url.hash = "operations-overview";
const browser = await chromium.launch({
  ...(process.env.CHROMIUM_EXECUTABLE ? { executablePath: process.env.CHROMIUM_EXECUTABLE } : {}),
});
try {
  const context = await browser.newContext({ viewport: { width: 1280, height: 720 } });
  const page = await context.newPage();
  await page.goto(url.href);
  const open = page.getByRole("button", { name: "Switch workspace", exact: true });
  const dialog = page.getByRole("dialog", { name: "Switch workspace" });
  const input = page.getByRole("searchbox", { name: "Find a workspace" });
  async function verifyVisibleLabel() {
    const audit = await new AxeBuilder({page}).withRules(["label-content-name-mismatch"]).analyze();
    assert.deepEqual(audit.violations.map(item => [item.id,item.nodes.map(node=>node.target)]), []);
  }
  await open.waitFor();
  const instrument = page.locator(".desk-operational-context");
  const bounds = await instrument.boundingBox();
  assert.ok(bounds, "operational context is visible");
  await page.mouse.move(bounds.x + bounds.width*.65, bounds.y + bounds.height*.5);
  await page.waitForFunction(() => document.querySelector(".desk-operational-context")?.getAttribute("data-optical-highlight")==="true");
  assert.ok(await instrument.evaluate(el => el.style.getPropertyValue("--ops-light-x").endsWith("%")));
  await page.mouse.move(8,8);
  await page.waitForFunction(() => !document.querySelector("[data-optical-highlight]"));
  await page.emulateMedia({reducedMotion:"reduce"});
  await page.mouse.move(bounds.x+bounds.width*.65,bounds.y+bounds.height*.5);
  assert.equal(await instrument.getAttribute("data-optical-highlight"), null, "reduced motion disables pointer reflection");
  await page.emulateMedia({reducedMotion:"no-preference"});
  await verifyVisibleLabel();
  await page.getByRole("button", { name: "Collapse navigation" }).click();
  await verifyVisibleLabel();
  await open.click();
  await verifyVisibleLabel();
  await input.fill("recorded hypotheses");
  assert.equal(await dialog.getByRole("link").count(), 1);
  await input.press("Enter");
  await page.waitForURL(candidate => candidate.hash === "#investigations");
  await dialog.waitFor({state:"hidden"});
  await page.keyboard.press("Alt+/");
  await input.fill("no-workspace-matches-this-name");
  await dialog.getByText(/^No workspace matches/).waitFor();
  await input.press("Escape");
  await dialog.waitFor({state:"hidden"});
  await open.click();
  await input.fill("queue");
  await input.press("ArrowDown");
  assert.equal(await page.locator(":focus").getAttribute("href"), "#queue-health");
  await page.keyboard.press("Enter");
  await page.waitForURL(candidate => candidate.hash === "#queue-health");
  await dialog.waitFor({state:"hidden"});
  console.log("Command navigation: signed-out filter, no-match, keyboard, routes, modal closure and three label-in-name states passed.");
} finally {
  await browser.close();
}
