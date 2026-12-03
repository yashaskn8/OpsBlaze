# P2-08 Manual Screen-Reader Acceptance Packet

- **Requirement ID**: `P2-08` ([`README.md#verify-spoken-approval-announcements-on-windows`](../../../README.md#L352-L365)) | **Tracker**: [`yashaskn8/OpsBlaze#1`](https://github.com/yashaskn8/OpsBlaze/issues/1)
- **Current Acceptance Disposition**: **`MANUAL PENDING`** (`BLOCKED` — automated Playwright/axe/DOM checks pass; human spoken-output listening required)
- **Automated Software Pre-Check Status**: `PASS` (`node frontend/tests/packaged-accessibility.mjs` verified keyboard order, focus management, ARIA names, live regions, stream loss, operator handoff, 55-row pagination, and 320px/1280px/1533px reflow across all 11 workspaces + Replay Lab with zero serious/critical axe violations; [`frontend/tests/p208-approval-a11y.mjs`](../../../frontend/tests/p208-approval-a11y.mjs) -> [`p208_automated_a11y_evidence.json`](../p208_automated_a11y_evidence.json) verified Approval, Rejection, Expiry `EXPIRED` at `TTL=4s`, and 2-tab `409` Conflict with CDP `Accessibility.getFullAXTree` `status`/`alert` live regions and `0` axe WCAG 2.2 AA serious/critical violations at both `1280x900` and `320x680` after fixing [`frontend/src/incidents.css`](../../../frontend/src/incidents.css) mobile tab hiding).
- **Assistive Technology Environment Observed**: `C:\Windows\system32\Narrator.exe` present (`HKCU:\Software\Microsoft\Narrator\NoRoam RunningState = 0` — disabled in unattended sandbox); NVDA free alternative (`C:\Program Files (x86)\NVDA\nvda.exe = False`) can be installed locally via `winget install NVAccess.NVDA` if Narrator stays disabled.

## Exact Human Acceptance Procedure (Simulator Only — Preserve Existing Layout Freeze)

Run from repository root against freshly built `frontend/dist` (`npm --prefix frontend run build`) using separate disposable operator & reviewer tokens:

1. Start local simulator backend + built UI (`OPSBLAZE_APPROVAL_TTL_SECONDS=30` for the expiry scenario) and open in Microsoft Edge with **Windows Narrator** (`Win+Ctrl+Enter`) or **NVDA** active.
2. Press **Tab** once, verify screen reader speaks `"Skip to workspace content"`, press **Enter**, and confirm workspace/incident region announcement.
3. **Rejection & Approval Flows**: Admit two simulator incidents, wait for `AWAITING_APPROVAL`, activate **Refresh status**, Tab through **Review reason**, **Approve simulator plan**, and **Reject** in visual order:
   - Incident A (**Reject**): Press Enter on **Reject**. Record exact spoken status, confirm focus lands on result banner, and Tab cannot reach stale action buttons.
   - Incident B (**Approve**): Press Enter on **Approve simulator plan**. Record exact spoken status and post-transition focus.
4. **Expiry Flow**: Stop dispatcher while incident is `AWAITING_APPROVAL`, Tab to **Revoke unconsumed approval** before TTL elapses, wait for expiry and listen for `"Review status: EXPIRED"`, verify focus returns to result and revoke controls disappear; restart dispatcher afterward.
5. **Conflict (`409`) Flow**: Open the same pending incident in two tabs, refresh both, **Reject** in Tab 2, then submit the stale proposal in Tab 1. Listen for spoken conflict message and refreshed rejected status.
6. Repeat at narrow mobile width (`320px`–`390px`) verifying no clipped controls or lost focus.

## Sign-Off Checklist (Human Maintainer & Accessibility Reviewer Only)
- Candidate Git SHA: `________________________` | Windows & Screen-Reader Version: `________________________`
- Browser & Viewports (`Desktop` + `Narrow`): `________________________` | UTC Review Date: `____________`
- [ ] Approval spoken output & focus verified | [ ] Rejection verified | [ ] Expiry (`EXPIRED`) verified | [ ] Conflict (`409`) verified
- **Disposition**: `MANUAL PENDING` (Must NOT be checked off by automation or LLM transcripts)
