// Validate operator-supplied HTTPS issuer configuration before the OIDC SDK
// starts discovery. Reject ambiguous spelling rather than trusting URL normalization.
export function validOidcAuthority(authority: string): boolean {
  if (!authority || authority.length > 1024 || /[?#;\\\u0000-\u0020\u007f]/u.test(authority)) return false;
  // URL normalizes dot segments automatically; reject ambiguities on the original spelling.
  const parts = /^https:\/\/([^/]+)(\/.*)?$/u.exec(authority);
  if (!parts || parts[1].includes("@")) return false;
  const path = parts[2] ?? "";
  if (/%(?:2e|2f|5c)/iu.test(path) || path.split("/").some(part => part === "." || part === "..")) return false;
  try {
    const url = new URL(authority);
    return authority.startsWith("https://") && url.protocol === "https:" && Boolean(url.hostname)
      && url.port !== "0" && !url.username && !url.password;
  } catch {
    return false;
  }
}
