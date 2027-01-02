# Obsidian UI branch

Run the existing frontend with `npm ci` and `npm run dev` in this directory. The public product tour is at `/#welcome`; the operator console remains at its original root and workspace fragments. The tour contains no service calls or authentication flow and launches the existing console, where authentication and server authorization remain unchanged. The product screenshot is of a disposable simulator fixture, not production telemetry.

## Implementation

- Local SVG isometric apparatus with bounded view rotation, evidence layers, example observations, explicit motion pause and offscreen/hidden/reduced-motion behavior.
- Command-navigation dialog for existing workspace destinations (Alt+/); Ctrl+K retains its existing incident search. Dashboard leads with active incident records and truthful source states.
- Source-linked lineage neighborhood, relationship transcript, and evidence ledger; missing records remain explicit, never inferred as causal links.
- Real numeric updates remain exact and animate only on visible matched observations; no interpolation of telemetry.
- Shared materials, palette and scope in [DESIGN.md](../DESIGN.md). No package or lock-file changes; no runtime MCP dependencies.

## Design resources and compatibility

Impeccable, Taste, Unslop and Awesome DESIGN.md were consulted for art direction. Linear and Datadog supplied design/workflow reference patterns, not copied layouts or claims. 21st.dev, shadcn, Watermelon UI, React Bits, Aceternity, Magic UI, Rare UI and Planes were researched as component/interaction registries; this implementation uses original React/CSS/SVG rather than adding a parallel Tailwind/Motion stack. Emil Kowalski's interaction guidance informed direct control feedback. Mobbin's MCP returned a paid-plan requirement, so no Mobbin screenshot or paid call is claimed. No external design service, paid package, or runtime model is required.

## Local qualification

```
npm run build
node --experimental-strip-types --test tests/*.test.mjs
cd ..
frontend/node_modules/.bin/depcruise --config frontend/.dependency-cruiser.cjs frontend/src
node frontend/tests/tour-browser.mjs
node frontend/tests/packaged-accessibility.mjs
```

The tour browser test uses installed Playwright Chromium by default; set `OPSBLAZE_BROWSER_EXECUTABLE` to an explicitly compatible Chromium executable and `OPSBLAZE_TOUR_EVIDENCE` for screenshots. The existing packaged workbench tests use the genuine disposable backend fixture and require its locked runtime dependencies plus aiosqlite. These tests do not demonstrate external production readiness.

## Premium visual iteration

The second revision introduces original generated low-key optical-instrument artwork and a restrained photo-based hero. The artwork represents the idea of evidence inspection; it is not a product or sensor photograph. The interactive example remains actual front-end behavior and does not claim live measurements. The local workbench uses a tighter graphite workspace and self-hosted Geist Sans/Mono variable WOFF2 fonts from Vercel's official `geist@1.7.2` package (SIL OFL 1.1; license in `public/third-party/Geist-OFL.txt`). No runtime package changes.

## Obsidian III: stronger materials

The revised public tour and operational control surfaces use original optical artwork, glass-inspired chrome, satin-metal rims, restrained grain, directional specular effects, and a native optical scene where supported. These are visual mechanisms, not fabricated monitoring. Reduced-motion, unsupported rendering, and static fallback are supported. The public and operator code now use separate lazy entry chunks; the original workbench implementation is in `src/WorkbenchApp.tsx` and the existing incident reconnect test continues to inspect the exact production source.

The cinematic hero uses animated concept artwork by default; its separately labelled native WebGL instrument is an explicit opt-in. Reduced motion suppresses ambient effects, and the case controls remain available when the renderer is unavailable. No fake data, mandatory GPU, additional runtime dependency or external rendering service is required.
