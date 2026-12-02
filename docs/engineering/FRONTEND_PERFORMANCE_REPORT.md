# Frontend Bundle Optimization & Accessibility Verification Report

## 1. Bundle Split Optimization (`frontend/vite.config.ts`)

Configured Rollup `manualChunks` in [frontend/vite.config.ts](../../frontend/vite.config.ts) to isolate `react`/`react-dom` (`vendor-react`) and `oidc-client-ts` (`vendor-oidc`) from application code while preserving **100% of the frozen layout, CSS, shell geometry, and scroll ownership rules**.

| Artifact / Metric | Stage 1 Monolithic Build | Stage 5 Chunked Build | Delta |
|---|---:|---:|---|
| Application JS (`index-*.js`) | `480.46 kB` (`137.73 kB` gzip) | **`186.62 kB` (`50.81 kB` gzip)** | **`-61.2%` raw / `-63.1%` gzip on app updates** |
| Vendor React (`vendor-react-*.js`) | bundled in `index` | `223.08 kB` (`69.17 kB` gzip) | Long-term immutable browser cache boundary |
| Vendor OIDC (`vendor-oidc-*.js`) | bundled in `index` | `69.13 kB` (`17.67 kB` gzip) | Isolated OIDC client dependency chunk |
| Stylesheet (`index-*.css`) | `47.73 kB` (`11.34 kB` gzip) | `47.73 kB` (`11.34 kB` gzip) | Preserved byte-for-byte |
| Font asset | `22.98 kB` | `22.98 kB` | Preserved byte-for-byte |
| Vite production build time (`tsc --noEmit && vite build`) | — | `1.99 s` (`57` modules) | Zero TypeScript errors |

## 2. Functional, Architecture & Packaged Accessibility Verification

| Check | Command | Result |
|---|---|---|
| Frontend unit & contract suite | `node --test frontend/tests/*.test.mjs` | **59 passed, 0 failed** (`449.22 ms`) |
| Architecture dependency boundaries | `npx --prefix frontend depcruise --config frontend/.dependency-cruiser.cjs frontend/src` | **0 violations** (`34` modules, `79` dependencies) |
| Packaged accessibility & frozen layout suite | `OPSBLAZE_TEST_PYTHON=.venv\Scripts\python.exe node frontend/tests/packaged-accessibility.mjs` | **PASS** across `320x680` to `1920x1080`, all `12` workspaces, independent open-drawer scroll, `0` serious/critical axe violations |

- Screen-reader spoken output manual acceptance (`P2-08`) remains explicitly pending outside automated Playwright axe checks.


## Phase E Lazy OIDC & Workspace Code-Splitting (`fcbab89`)

Deferred `oidc-client-ts` behind dynamic `import("oidc-client-ts")` inside `loadAuthManager()` in [frontend/src/auth.ts](../../frontend/src/auth.ts) (loaded only when OIDC configuration is active) and split secondary workspace panels/drawers (`InvestigationPanel`, `LineageGraph`, and `WorkspaceFeatures`) via `React.lazy` + `<Suspense fallback={null}>` in [frontend/src/main.tsx](../../frontend/src/main.tsx) while preserving the frozen shell geometry, viewport scroll ownership, and orange lighting tokens.

### 1. Real Chromium Multi-Trial Startup Measurement (`phaseE-frontend-before.json` -> `phaseE-frontend-after.json`, 3 Trials)

| Metric | Before (`6aceec1`) | After (`fcbab89`) | Delta |
|---|---:|---:|---:|
| Initial JS transfer bytes (mean) | `479,731 B` | **`405,237 B`** | **`-74,494 B` (`-15.5%`)** |
| Initial JS decoded bytes (mean) | `478,831 B` | **`404,337 B`** | **`-74,494 B` (`-15.6%`)** |
| Main entry chunk (`index-*.js`) | `186,620 B` | **`138,694 B`** | **`-47,926 B` (`-25.7%`)** |
| `vendor-oidc-*.js` loaded on initial shell (`!hasOidcConfig`) | `true` (`69,433 B` transfer) | **`false` (`0 B` transfer)** | **Deferred** |
| Secondary lazy bundles (`InvestigationPanel`, `LineageGraph`, `vendor-oidc`) | Eager in `index` / `vendor-oidc` | `7,012 B`, `2,057 B`, `69,503 B` on demand | Loaded on demand |
| Mean FCP / LCP | `201.33 ms` | **`154.67 ms`** | **`-46.66 ms` (`-23.2%`)** |
| Max CLS | `0` | **`0`** | Preserved |

### 2. Frontend Verification Gates
- **Node unit tests**: **`59 passed, 0 failed`**.
- **Dependency-Cruiser (`depcruise`)**: **`0` violations** across `34` modules / `79` dependencies.
- **Packaged Accessibility (`node frontend/tests/packaged-accessibility.mjs`)**: **`PASS`** across all `9` viewports (`320x680` to `1920x1080`) and all `12` workspaces (`0` serious/critical axe violations, independent drawer scroll preserved).
