// Preserve existing workspace hashes and all OIDC callback query/path handling.
export function isPublicTour(pathname: string, hash: string, search: string): boolean {
  return pathname === "/" && hash === "#welcome" && search === "";
}

/** Responsive original artwork; use identical descriptors for preload and element. */
export function publicHeroImage(base: string) {
  const full = base + "previews/obsidian-instrument.webp";
  const small = base + "previews/obsidian-instrument-1000.webp";
  return { full, srcSet: small + " 1000w, " + full + " 1672w", sizes: "100vw" };
}
