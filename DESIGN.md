# OpsBlaze: incident desk design system

This is a working interface for an operator trying to answer **what happened, what supports it, and what action is permitted?** Use the same vocabulary on the public site and in the authenticated workbench. A demonstration is not a live workspace; a hypothesis is not a confirmed cause. Never let an effect imply a measurement that was not received.

## Identity and materials

Keep the existing OverviewFlame silhouette and OverviewLighting composition. The background is an obsidian field (#080809) with the original upper-right and lower-right warm fields (#26150c at 66% 4%, #1e110d at 90% 94%) and the three amber wave paths. Treat this as a material already in the product, not a gradient to redesign. Base foreground #f5f5f5; secondary copy #c0bfc1. Retain #ff781b for the principal action/selection and #ffb05d for visible keyboard focus. Use dark ink on solid orange buttons; white-on-orange body labels are not legible enough.

Layer 0: ember field. Layer 1: opaque charcoal work surface; stable under text and tables. Layer 2: a raised command or inspector with one fine top edge and a discernible silhouette. Layer 3: dialog with an opaque fallback, backdrop dimming, explicit title and close action. Do not apply every material to every panel. Use dividers for rows, not individual glowing containers. Reuse OverviewIcon's rounded 1.7-unit strokes and authentic glyphs; do not turn icons into a row of colorful medallions.

## Reading order and dimensions

- System UI sans, with the existing Segoe UI available on Windows. Keep headings in sentence case and use real text. Reserve monospace/tabular numbers for IDs, samples, time, units and plotted data.
- Landing: product name and launch link, one headline, one explanatory paragraph, then the interactive cutaway. Preferred wide layout is asymmetric text/figure; mobile stacks the figure below the action. The first frame must make sense without moving the pointer or running an animation.
- Instrument scale: 4 / 8 / 12 / 16 / 24 / 32 / 48 / 64px spacing. Use 12–13px supporting labels, 14–16px working text, approximately 20–30px app headings. Larger display type is for the public opening only. Leave breathing room around the principal scene rather than making dense operating controls enormous.
- App: global context and access state first; selected workspace and its primary task next; incident rows before secondary detail. Bind repeated labels, times and counts to common columns. Keep the navigation rail quieter than the decision surface. Do not position a safety sign-off below an unrelated decorative visual.
- At narrow widths collapse navigation without destroying its accessible names. Stack evidence detail after its selected item. Contain wide tables or graphs in visibly labeled scroll regions; never clip controls or force the entire document to scroll sideways.

## Evidence, status and actions

- Always distinguish selected tenant, source, observation time and fetch time where available. Current, stale, loading, unavailable, unauthorized and genuinely empty are different states. A dash with explanatory text is appropriate for missing data, not 0 or green. Do not mark stale data live.
- Name controls for their effect. A link to credentials is “Workspace access”, not “Investigate incident”. A time-since-creation column is “Opened” or “Age”, not execution duration. Use sentence case, meaningful verbs and the current data scope.
- Observed and inferred relationships require separate text labels and strokes; a directional dependency alone does not prove causality. Do not manufacture missing edges. Draw attention with one selected path; provide the same directions, underlying references and missing information as accessible text. A recorded incident may be real while its remediation is simulator-only. Say so next to the relevant control.
- Workspace cards are justified only for independent tasks. Use a table for comparing incidents, a timeline for ordered actions, an inspector for one selected entity and a modal only for a decision requiring focus. Show the prerequisites for destructive or gated actions; retain normal authorization checks.
- If controls change the public illustration rather than the system, label the scene as an example. A public CTA goes to the existing workbench; it never signs in, changes server state, or seeds test telemetry into production storage.

## Motion and input

Aim for 120–180ms for immediate feedback and 180–260ms for a drawer or inspector; ease out from the control that opened it. Existing telemetry should snap to actual data, not tween through invented numbers. No polling animation or position-based timeline colors masquerading as severity. Use the selected object or path as the only region of sustained movement. Respect pause, visibility and reduced motion; controls and evidence remain readable in the static first frame. Prefer CSS transforms and opacity over continuous blur or layout work.

Provide named keyboard controls, focus visible with a 2px warm outline, stable escape/return focus for dialogs and explicit selection. Keep status separate from color. Preserve exact-value tables for charts and movement-independent labels. Small icons can have a compact glyph with a larger transparent target.

## Design provenance and decisions

- [Impeccable critique](https://impeccable.style/docs/critique/): assess a specific operator task first, not the number of effects. This shaped the decision to prioritize accessible action, state and evidence over a grid of equal choices.
- [Unslop, Damir Sokolovsky](https://github.com/heydamir/unslop): the service cutaway carries the visual drama; the rest stays legible. Consulted as guidance, not installed or copied.
- [Taste Skill](https://github.com/Leonxlnx/taste-skill): one dominant subject and a plain-language opening. No template or build hook is required.
- [Linear's own redesign account](https://linear.app/now/how-we-redesigned-the-linear-ui): use alignment and quiet global chrome to distinguish navigation from working content. No part of Linear's brand was imported.
- [Datadog's incident investigation guide](https://docs.datadoghq.com/incident_response/incident_management/investigate/): distinguish incident context, key actions and the timeline. OpsBlaze's actual API, not Datadog's feature set, determines what is present.
- [Emil Kowalski on interaction](https://emilkowal.ski/ui/good-vs-great-animations): make entrances originate at their triggers; reserve ornamental interpolation for illustrations, not quantitative readings.
- [Awesome DESIGN.md](https://github.com/VoltAgent/awesome-design-md): use one local reference for tokens, surfaces and components instead of importing another brand's design-system file.
- Registry pages reviewed: [21st.dev](https://21st.dev/), [shadcn MCP](https://ui.shadcn.com/docs/mcp), [Watermelon UI](https://ui.watermelon.sh/), [React Bits](https://reactbits.dev/), [Aceternity tracing beam](https://ui.aceternity.com/components/tracing-beam), [Magic UI animated beam](https://magicui.design/docs/components/animated-beam). Registry availability does not justify a runtime MCP or an unnecessary dependency. Do not label an animation as data flow without evidence. The Mobbin connector required a paid plan; no Mobbin screenshot or paid lookup is represented.

## Review checklist

Inspect real renders at desktop, ultrawide, tablet and phone sizes with keyboard and reduced motion. Can a reader identify the main action and determine whether an incident is real, illustrative, stale or inaccessible? Can they reach exact evidence from the graphic and return to where they were? Can a disconnected user understand what is missing and how to connect? Are approved, rejected and pending distinct? Record actual screenshots, tested states, failures and outcomes separately; these guidelines are not a qualification result.

## Preserve the register-to-decision flow

The original console design emphasized the target, state and version together. Keep that useful structure even as the old light canvas is replaced inside the operational shell. The second art direction uses self-hosted Geist variable Sans and Mono (OFL 1.1, with swap); no remote font requests. The primary register, inspection, intake and review remain separate actions. Reopening intake must not reset its request key. A review decision stays next to the exact proposed simulator action, plan digest, version and expiry. Trace IDs must be selectable and long IDs must wrap; a redrive control must never imply authority the authenticated role lacks. Retain a 36px desktop/44px narrow control target where practical and the focus, table semantics and reduced-motion behavior of the original console.

## Second art-direction review: optical instrument, graphite workspace

The first revision preserved functionality but the frame, small illustrated plates and repetitive warm-gray panels read as a prototype rather than a finished brand. The second revision deliberately separates an expressive public face from a quiet operational instrument.

- Public page: use the supplied original, generated optical-instrument photograph as an artistic metaphor (not an existing product, measured apparatus or live diagram). Use one directional amber light, deep negative space and a restrained editorial composition. The interactive example below it is explicitly simulated and remains a separate functional control, not part of the image.
- Operations: near-black canvas (#080809) with neutral graphite (#0c0d0f and #141517) surfaces, fine separators, compact alignment, and clear distinction between the primary register and inspector. Preserve the ember background and orange flame; use orange primarily for active controls or actual warning states.
- Center real product material over visual decoration: the public demo links to actual workspaces and the genuine simulator screenshot is marked as such. Keep the complete incident, evidence and replay controls and the keyboard navigation.
- Catalogue research: [Framer InfraCore](https://www.framer.com/marketplace/templates/infracore/), [Framer Meraj](https://www.framer.com/marketplace/templates/meraj/), [Framer Nexgrid](https://www.framer.com/marketplace/templates/72517/), [Webflow Sluice](https://templates.webflow.com/html/sluice-website-template), [Webflow Foothold](https://webflow.com/templates/html/foothold-website-template), [Tremor blocks/templates](https://blocks.tremor.so/templates), [Awwwards Darkmoon](https://www.awwwards.com/sites/darkmoon-ai-pentest-platform), [Darkmoon design/engineering](https://dark-moon.org/blog/design-and-engineering-behind-dark-moon-org/), and the Vercel dark dashboard reference. The design borrows composition, typographic hierarchy and interaction principles, not artwork, template code, claims, or identity.
- The available Mobbin directory describes 600,000+ screens, not a million templates; its actual connector required a paid plan during prior qualification. No paid access was purchased. Other public catalogues were used as read-only references.

## Obsidian III: optical control surface

The owner rejected the relatively restrained second iteration. The third iteration establishes four material roles with visible physical depth: opaque mica-inspired carbon base; satin metallic raised instruments; smoked acrylic-inspired floating chrome/dialogs; recessed inputs and record wells. Orange remains a focused signal, not a blanket glow. Inactive surfaces remain legible and calm, while active paths and pointer-adjacent edges pick up specular light. The glass treatment is CSS-inspired, not native Apple or Windows material technology.

- [Apple material guidance](https://developer.apple.com/design/human-interface-guidelines/materials) and [Microsoft Mica/Acrylic](https://learn.microsoft.com/en-us/windows/apps/develop/ui/materials): foreground hierarchy, translucent dialog material with solid fallback and clear contrast.
- [Aceternity glowing effect](https://ui.aceternity.com/components/glowing-effect), [React Bits Spotlight Card](https://reactbits.dev/components/spotlight-card), [Magic UI animated beam](https://magicui.design/docs/components/animated-beam), [Framer Lucent 3D](https://www.framer.com/marketplace/templates/lucent-3d/): a restrained reflective edge and meaningful selected-path motion rather than random animation. No third-party component source was copied.
- The public hero uses an original concept image showing physically inspired optical layers as the lightweight static fallback. Native 3D scene capabilities are distinct from generated fallback artwork. Its selected stage is a simulated illustration, not live telemetry.
- The operator interface is not a fake dashboard. All state, counts, directions, receipt identifiers, and unavailable measurements still refer to real API data and simulator boundaries. Interaction highlights are presentation only.
- Public tour and operational workbench now load distinct entry chunks. This reduces unnecessary console JavaScript and CSS on the public tour while preserving existing root, auth callback, and incident fragments.

The owner's next visual correction moved the evidence-stage controls and optional native 3D view below the main hero. The dominant photographic instrument remains the first visual; a bounded cinematic camera move, moving lens glow and specular lighting add depth. The browser-based 3D inspector is explicitly requested, stylized rather than photorealistic, and lazily loaded. This delivers a visible hero motion effect without overwhelming the opening or claiming generated art is live 3D. Software rendering is constrained to a small raster and reduced update rate, with a static fallback if the device cannot sustain it.
