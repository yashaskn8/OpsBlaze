// Central boundary for application API requests carrying identity headers.
export function apiFetch(path: string, init: RequestInit = {}): Promise<Response> {
  if (!path.startsWith("/v1/") || /[\\\u0000-\u0020\u007f#]/u.test(path)) {
    throw new Error("Invalid API request path");
  }
  const base = "https://opsblaze.invalid";
  const url = new URL(path, base);
  if (url.origin !== base || !url.pathname.startsWith("/v1/")) {
    throw new Error("Invalid API request path");
  }
  return fetch(path, {
    ...init,
    mode: "same-origin",
    credentials: "same-origin",
    redirect: "error",
    cache: "no-store",
    referrerPolicy: "no-referrer",
  });
}
