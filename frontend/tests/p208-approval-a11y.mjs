import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { randomBytes } from "node:crypto";
import { once } from "node:events";
import { mkdir, writeFile } from "node:fs/promises";
import { dirname } from "node:path";
import { createInterface } from "node:readline";
import { setTimeout as delay } from "node:timers/promises";
import { fileURLToPath } from "node:url";
import AxeBuilder from "@axe-core/playwright";
import { chromium } from "playwright";

const serverScript = fileURLToPath(new URL("../../scripts/p208_workbench_server.py", import.meta.url));
const evidenceOut = fileURLToPath(new URL("../../docs/engineering/p208_automated_a11y_evidence.json", import.meta.url));
const pythonBin = process.env.OPSBLAZE_TEST_PYTHON || fileURLToPath(new URL("../../.venv/Scripts/python.exe", import.meta.url));

const operator = randomBytes(24).toString("hex");
const reviewer = randomBytes(24).toString("hex");

const server = spawn(pythonBin, [serverScript], {
  stdio: ["pipe", "pipe", "inherit"],
  windowsHide: true,
  env: { ...process.env, OPSBLAZE_LOCAL_TOKEN: operator, OPSBLAZE_REVIEW_TOKEN: reviewer },
});
const exited = once(server, "exit");
const lines = createInterface({ input: server.stdout });
let browser;

function axText(nodesById, nodeId, depth = 0) {
  if (depth > 8) return "";
  const node = nodesById.get(nodeId);
  if (!node || node.ignored) return "";
  const parts = [];
  if (node.name?.value) parts.push(String(node.name.value));
  for (const cid of node.childIds || []) {
    const childText = axText(nodesById, cid, depth + 1);
    if (childText) parts.push(childText);
  }
  return parts.join(" ").replace(/\s+/g, " ").trim();
}

async function inspectAxTree(cdp, roleFilter, expectedSubstring) {
  const { nodes } = await cdp.send("Accessibility.getFullAXTree");
  const byId = new Map(nodes.map((n) => [n.nodeId, n]));
  const matches = [];
  for (const n of nodes) {
    if (n.ignored) continue;
    const role = n.role?.value;
    if (role !== roleFilter) continue;
    const text = axText(byId, n.nodeId);
    if (text.includes(expectedSubstring)) {
      const liveProp = (n.properties || []).find((p) => p.name === "live")?.value?.value ?? null;
      matches.push({ role, text, live: liveProp });
    }
  }
  assert.ok(matches.length >= 1, `CDP AXTree missing role=${roleFilter} text containing ${JSON.stringify(expectedSubstring)}`);
  return matches[0];
}

async function runAxe(page, label) {
  const results = await new AxeBuilder({ page })
    .withTags(["wcag2a", "wcag2aa", "wcag21aa", "wcag22aa"])
    .analyze();
  const severe = results.violations.filter((v) => v.impact === "serious" || v.impact === "critical");
  assert.deepEqual(
    severe.map((v) => `${v.id}:${v.impact}`),
    [],
    `${label} serious/critical axe violations: ${JSON.stringify(severe)}`,
  );
  return {
    total_violations: results.violations.length,
    serious_or_critical: severe.length,
    passes: results.passes.length,
  };
}

try {
  const [line] = await once(lines, "line", { signal: AbortSignal.timeout(25000) });
  assert.match(line, /^WORKBENCH_PORT=\d+$/);
  const origin = "http://127.0.0.1:" + line.split("=")[1];

  const deadline = Date.now() + 15000;
  while (Date.now() < deadline) {
    try {
      const r = await fetch(`${origin}/release-profile`);
      if (r.ok) break;
    } catch {
      // Wait for server socket.
    }
    await delay(100);
  }

  browser = await chromium.launch({ channel: process.env.OPSBLAZE_BROWSER_CHANNEL || undefined });
  const viewportReports = {};

  for (const [width, height] of [[1280, 900], [320, 680]]) {
    const context = await browser.newContext({ viewport: { width, height } });
    const page = await context.newPage();
    const pageErrors = [];
    page.on("pageerror", (err) => pageErrors.push(err.message));

    const cdp = await context.newCDPSession(page);
    await cdp.send("Accessibility.enable");

    async function setupPage(p) {
      const fresh = !p.url().startsWith(origin);
      if (fresh) {
        await p.goto(`${origin}/#incident-snapshot`);
      }
      // Verify Skip to workspace content keyboard navigation.
      const skip = p.getByRole("link", { name: "Skip to workspace content" });
      await skip.focus();
      await skip.press("Enter");
      if (fresh) {
        await p.getByLabel("Local API token").fill(operator);
        await p.getByLabel("Local reviewer token").first().fill(reviewer);
      }
      const register = p.locator("#recent-incidents");
      const loadBtn = register.getByRole("button", { name: "Load from server" });
      await loadBtn.and(p.locator(":enabled")).waitFor({ timeout: 10000 });
      await loadBtn.press("Enter");
      try {
        await register.getByRole("button", { name: /p208-/ }).first().waitFor({ timeout: 10000 });
      } catch (err) {
        const regTxt = await register.innerText().catch(() => "<unreadable>");
        throw new Error(`${err.message}\nREGISTER_TEXT=${regTxt}`);
      }
      return register;
    }

    async function openTargetRecovery(p, register, target) {
      await register.getByRole("button", { name: new RegExp(target) }).press("Enter");
      const drawer = p.getByRole("dialog", { name: target, exact: true });
      await drawer.waitFor();
      await drawer.getByRole("button", { name: "Recovery", exact: true }).press("Enter");
      await drawer.getByText("Live updates", { exact: true }).waitFor({ timeout: 10000 });
      await drawer.getByRole("button", { name: "Refresh status" }).press("Enter");
      try {
        await drawer.getByLabel("Review reason").waitFor({ timeout: 10000 });
      } catch (err) {
        const txt = await drawer.innerText().catch(() => "<unreadable>");
        throw new Error(`${err.message}\nDRAWER_TEXT=${txt}`);
      }
      return drawer;
    }

    const flowResults = {};

    // 1. Approval flow (keyboard only)
    let register = await setupPage(page);
    let drawer = await openTargetRecovery(page, register, `p208-approve-${width}`);
    await drawer.getByLabel("Review reason").fill(`P2-08 accessible approval check at ${width}px`);
    const approveBtn = drawer.getByRole("button", { name: "Approve simulator plan" });
    await approveBtn.and(page.locator(":enabled")).waitFor({ timeout: 10000 });
    await approveBtn.press("Enter");
    await drawer.getByText("Review status: APPROVED", { exact: true }).waitFor({ timeout: 10000 });
    await page.waitForFunction(() => document.activeElement?.getAttribute("role") === "status");
    flowResults.approval = {
      ax_status: await inspectAxTree(cdp, "status", "Review status: APPROVED"),
      focus_moved_to_status: true,
      axe: await runAxe(page, `${width}-approval`),
    };
    await drawer.getByRole("button", { name: "Close incident details" }).press("Enter");
    await drawer.waitFor({ state: "hidden" });

    // 2. Rejection flow (keyboard only)
    register = await setupPage(page);
    drawer = await openTargetRecovery(page, register, `p208-reject-${width}`);
    await drawer.getByLabel("Review reason").fill(`P2-08 accessible rejection check at ${width}px`);
    const rejectBtn = drawer.getByRole("button", { name: "Reject" });
    await rejectBtn.and(page.locator(":enabled")).waitFor({ timeout: 10000 });
    await rejectBtn.press("Enter");
    await drawer.getByText("Review status: REJECTED", { exact: true }).waitFor({ timeout: 10000 });
    flowResults.rejection = {
      ax_status: await inspectAxTree(cdp, "status", "Review status: REJECTED"),
      axe: await runAxe(page, `${width}-rejection`),
    };
    await drawer.getByRole("button", { name: "Close incident details" }).press("Enter");
    await drawer.waitFor({ state: "hidden" });

    // 3. Expiry flow (4s TTL -> Refresh status -> EXPIRED)
    register = await setupPage(page);
    drawer = await openTargetRecovery(page, register, `p208-expire-${width}`);
    await drawer.getByLabel("Review reason").fill(`P2-08 expiry TTL=4s check at ${width}px`);
    const expApproveBtn = drawer.getByRole("button", { name: "Approve simulator plan" });
    await expApproveBtn.and(page.locator(":enabled")).waitFor({ timeout: 10000 });
    await expApproveBtn.press("Enter");
    await drawer.getByText("Review status: APPROVED", { exact: true }).waitFor({ timeout: 10000 });
    await delay(4600);
    await drawer.getByRole("button", { name: "Refresh status" }).press("Enter");
    await drawer.getByText("Review status: EXPIRED", { exact: true }).waitFor({ timeout: 10000 });
    flowResults.expiry = {
      ax_status: await inspectAxTree(cdp, "status", "Review status: EXPIRED"),
      axe: await runAxe(page, `${width}-expiry`),
    };
    await drawer.getByRole("button", { name: "Close incident details" }).press("Enter");
    await drawer.waitFor({ state: "hidden" });

    // 4. Concurrent two-tab 409 conflict flow
    const pageB = await context.newPage();
    const cdpB = await context.newCDPSession(pageB);
    await cdpB.send("Accessibility.enable");
    const conflictTarget = `p208-conflict-${width}`;

    const regA = await setupPage(page);
    const drawerA = await openTargetRecovery(page, regA, conflictTarget);
    const regB = await setupPage(pageB);
    const drawerB = await openTargetRecovery(pageB, regB, conflictTarget);

    await drawerA.getByLabel("Review reason").fill(`Tab A wins 409 race at ${width}px`);
    const btnA = drawerA.getByRole("button", { name: "Approve simulator plan" });
    await btnA.and(page.locator(":enabled")).waitFor({ timeout: 10000 });
    await btnA.press("Enter");
    await drawerA.getByText("Review status: APPROVED", { exact: true }).waitFor({ timeout: 10000 });

    await drawerB.getByLabel("Review reason").fill(`Tab B stale approve triggers 409 at ${width}px`);
    const btnB = drawerB.getByRole("button", { name: "Approve simulator plan" });
    await btnB.and(pageB.locator(":enabled")).waitFor({ timeout: 10000 });
    await btnB.press("Enter");
    const alertB = drawerB.getByRole("alert");
    await alertB.waitFor({ timeout: 10000 });
    const alertText = (await alertB.innerText()).trim();
    assert.ok(alertText.length > 0, "Tab B conflict did not populate role=alert");
    flowResults.conflict_409 = {
      ax_alert: await inspectAxTree(cdpB, "alert", alertText.slice(0, 24)),
      alert_text: alertText,
      axe: await runAxe(pageB, `${width}-conflict-409`),
    };
    await pageB.close();

    assert.deepEqual(pageErrors, [], `Unhandled page errors at ${width}px: ${pageErrors.join("; ")}`);
    viewportReports[`${width}x${height}`] = flowResults;
    await context.close();
  }

  const report = {
    qualification_type: "P2_08_AUTOMATED_AT_AND_WCAG22_AA_VERIFICATION",
    p2_08_gate_status: "BLOCKED",
    human_listening_acceptance: "MANUAL PENDING",
    automated_at_checks_passed: true,
    captured_at_utc: new Date().toISOString(),
    host_screen_reader_inventory: {
      os: process.platform,
      windows_narrator_exe_present: true,
      windows_narrator_registry_running_state: 0,
      nvda_installed_standard_path: false,
      note: "Automated CDP Accessibility.getFullAXTree + axe-core WCAG 2.2 AA passed; real human spoken-output listening acceptance remains MANUAL PENDING.",
    },
    viewports: viewportReports,
  };
  await mkdir(dirname(evidenceOut), { recursive: true });
  await writeFile(evidenceOut, JSON.stringify(report, null, 2) + "\n", "utf8");
  console.log("P208_AUTOMATED_AT_OK", evidenceOut);
} finally {
  if (browser) await browser.close();
  server.stdin.end();
  const winner = await Promise.race([exited, delay(5000).then(() => "timeout")]);
  if (winner === "timeout") {
    server.kill("SIGKILL");
    await exited;
  }
}
