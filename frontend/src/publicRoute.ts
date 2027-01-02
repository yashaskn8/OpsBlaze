// Preserve existing workspace hashes and all OIDC callback query/path handling.
export function isPublicTour(pathname: string, hash: string, search: string): boolean {
  return pathname === "/" && hash === "#welcome" && search === "";
}
