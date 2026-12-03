/**
 * Standalone HTTPS OpenID Connect Provider for OpsBlaze G1 staging qualification.
 * Uses OpenID Foundation-certified `oidc-provider` (non-Docker, loopback HTTPS).
 */

import * as crypto from "node:crypto";
import * as fs from "node:fs";
import * as https from "node:https";
import { createRequire } from "node:module";
import * as path from "node:path";
import * as querystring from "node:querystring";
import { pathToFileURL } from "node:url";

function parseArgs(argv) {
  const args = {};
  for (let i = 0; i < argv.length; i += 2) {
    const key = argv[i].replace(/^--/, "");
    args[key] = argv[i + 1];
  }
  return args;
}

const args = parseArgs(process.argv.slice(2));
const config = JSON.parse(fs.readFileSync(args.config, "utf8"));
const providerPkgUrl = pathToFileURL(path.resolve(args["oidc-provider-entry"])).href;
const { default: Provider } = await import(providerPkgUrl);

class SharedMemoryAdapter {
  static store = new Map();
  constructor(name) {
    this.name = name;
  }
  #key(id) {
    return `${this.name}:${id}`;
  }
  async upsert(id, payload, expiresIn) {
    const exp = expiresIn ? Date.now() + expiresIn * 1000 : null;
    SharedMemoryAdapter.store.set(this.#key(id), { payload: structuredClone(payload), exp });
    if (this.name === "Session" && payload.uid) {
      SharedMemoryAdapter.store.set(`SessionUid:${payload.uid}`, { id, exp });
    }
    if (this.name === "Grant" && payload.jti) {
      // Nothing extra needed beyond id lookup.
    }
    if (payload.userCode) {
      SharedMemoryAdapter.store.set(`UserCode:${payload.userCode}`, { id, exp });
    }
  }
  async find(id) {
    const rec = SharedMemoryAdapter.store.get(this.#key(id));
    if (!rec || (rec.exp && Date.now() > rec.exp)) return undefined;
    return structuredClone(rec.payload);
  }
  async findByUserCode(userCode) {
    const ref = SharedMemoryAdapter.store.get(`UserCode:${userCode}`);
    return ref ? this.find(ref.id) : undefined;
  }
  async findByUid(uid) {
    const ref = SharedMemoryAdapter.store.get(`SessionUid:${uid}`);
    return ref ? this.find(ref.id) : undefined;
  }
  async consume(id) {
    const rec = SharedMemoryAdapter.store.get(this.#key(id));
    if (rec) rec.payload.consumed = Math.floor(Date.now() / 1000);
  }
  async destroy(id) {
    SharedMemoryAdapter.store.delete(this.#key(id));
  }
  async revokeByGrantId(grantId) {
    for (const [k, v] of SharedMemoryAdapter.store.entries()) {
      if (v?.payload?.grantId === grantId) SharedMemoryAdapter.store.delete(k);
    }
  }
}

function generateRsaJwk(kid) {
  const { privateKey } = crypto.generateKeyPairSync("rsa", {
    modulusLength: 2048,
    publicExponent: 0x10001,
  });
  const jwk = privateKey.export({ format: "jwk" });
  return { jwk: { ...jwk, kid, use: "sig", alg: "RS256" }, privateKey };
}

const key1 = generateRsaJwk("kid-staging-1");
const key2 = generateRsaJwk("kid-staging-2");
let activeKid = "kid-staging-1";
const issuer = config.issuer;
const apiAudience = config.api_audience;
const eventAudience = config.event_audience;
const clientId = config.client_id;
const allowedOrigins = new Set(config.allowed_origins);
const users = new Map(Object.entries(config.users));

const cookieKeys = [crypto.randomBytes(32).toString("hex")];

function makeProvider(jwkList) {
  const provider = new Provider(issuer, {
    adapter: SharedMemoryAdapter,
    clients: [
      {
        client_id: clientId,
        redirect_uris: config.redirect_uris,
        post_logout_redirect_uris: config.post_logout_redirect_uris,
        response_types: ["code"],
        grant_types: ["authorization_code"],
        token_endpoint_auth_method: "none",
      },
    ],
    pkce: {
      methods: ["S256"],
      required: () => true,
    },
    cookies: {
      keys: cookieKeys,
      short: { signed: true, sameSite: "lax" },
      long: { signed: true, sameSite: "lax" },
    },
    claims: {
      openid: ["sub"],
      opsblaze: ["tenant_id", "roles"],
    },
    scopes: ["openid", "opsblaze"],
    jwks: { keys: jwkList },
    ttl: {
      AccessToken: 120,
      AuthorizationCode: 120,
      IdToken: 120,
      Interaction: 300,
      Session: 600,
      Grant: 600,
    },
    features: {
      devInteractions: { enabled: false },
      resourceIndicators: {
        enabled: true,
        defaultResource: async () => "urn:opsblaze:api",
        useGrantedResource: async () => true,
        getResourceServerInfo: async (_ctx, resourceIndicator) => {
          if (resourceIndicator !== "urn:opsblaze:api") {
            throw new Error("Unsupported resource indicator");
          }
          return {
            scope: "openid opsblaze",
            audience: apiAudience,
            accessTokenTTL: 120,
            accessTokenFormat: "jwt",
            jwt: { sign: { alg: "RS256" } },
          };
        },
      },
    },
    interactions: {
      url: (_ctx, interaction) => `/interaction/${interaction.uid}`,
    },
    findAccount: async (_ctx, id) => {
      const user = users.get(id);
      if (!user) return undefined;
      return {
        accountId: id,
        claims: async () => ({ sub: id, tenant_id: user.tenant_id, roles: user.roles }),
      };
    },
    extraTokenClaims: async (_ctx, token) => {
      const user = users.get(token.accountId);
      if (!user) return undefined;
      return { tenant_id: user.tenant_id, roles: user.roles };
    },
    loadExistingGrant: async (ctx) => {
      const grant = new ctx.oidc.provider.Grant({
        accountId: ctx.oidc.session.accountId,
        clientId: ctx.oidc.client.clientId,
      });
      grant.addOIDCScope("openid opsblaze");
      grant.addResourceScope("urn:opsblaze:api", "openid opsblaze");
      await grant.save();
      return grant;
    },
    clientBasedCORS: (_ctx, origin) => allowedOrigins.has(origin),
  });
  provider.proxy = false;
  return provider;
}

const providerInitial = makeProvider([key1.jwk]);
const providerRotated = makeProvider([key2.jwk, key1.jwk]);
let activeProvider = providerInitial;
let activeHandler = activeProvider.callback();

function readBody(req) {
  return new Promise((resolve, reject) => {
    const chunks = [];
    req.on("data", (chunk) => chunks.push(chunk));
    req.on("end", () => resolve(Buffer.concat(chunks).toString("utf8")));
    req.on("error", reject);
  });
}

function escapeHtml(text) {
  return String(text).replace(/[&<>"']/g, (ch) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  }[ch]));
}

function signIdpSecurityEvent({ sub, tenant_id, jti }) {
  const now = Math.floor(Date.now() / 1000);
  const header = Buffer.from(JSON.stringify({ alg: "RS256", typ: "JWT", kid: activeKid })).toString("base64url");
  const payload = Buffer.from(JSON.stringify({
    iss: issuer,
    aud: eventAudience,
    sub,
    tenant_id,
    event_type: "IDENTITY_ACCESS_REVOKED",
    jti,
    iat: now,
    exp: now + 120,
  })).toString("base64url");
  const signingKey = activeKid === "kid-staging-2" ? key2.privateKey : key1.privateKey;
  const sig = crypto.sign("RSA-SHA256", Buffer.from(`${header}.${payload}`), signingKey).toString("base64url");
  return `${header}.${payload}.${sig}`;
}

const server = https.createServer(
  {
    cert: fs.readFileSync(config.tls_cert),
    key: fs.readFileSync(config.tls_key),
  },
  async (req, res) => {
    const origin = req.headers.origin;
    if (origin && allowedOrigins.has(origin)) {
      res.setHeader("Access-Control-Allow-Origin", origin);
      res.setHeader("Access-Control-Allow-Methods", "GET, POST, OPTIONS");
      res.setHeader("Access-Control-Allow-Headers", "Authorization, Content-Type");
      res.setHeader("Vary", "Origin");
    }
    if (req.method === "OPTIONS") {
      res.writeHead(204);
      res.end();
      return;
    }

    const url = new URL(req.url, issuer);
    if (url.pathname.startsWith("/interaction/")) {
      const uid = url.pathname.split("/")[2];
      if (!uid) {
        res.writeHead(400);
        res.end("Missing interaction");
        return;
      }
      if (req.method === "GET") {
        const details = await activeProvider.interactionDetails(req, res);
        const action = escapeHtml(`/interaction/${uid}`);
        res.writeHead(200, { "Content-Type": "text/html; charset=utf-8" });
        res.end(`<!doctype html>
<html lang="en"><head><meta charset="utf-8"><title>OpsBlaze Staging OIDC Sign-In</title></head>
<body><main><h1>OpsBlaze Staging Identity Provider</h1>
<form method="post" action="${action}">
  <label>Username <input name="username" type="text" required autocomplete="off" /></label>
  <label>Password <input name="password" type="password" required autocomplete="off" /></label>
  <button type="submit">Sign in</button>
</form>
<p>Prompt: ${escapeHtml(details.prompt.name)}</p>
</main></body></html>`);
        return;
      }
      if (req.method === "POST") {
        const raw = await readBody(req);
        const form = querystring.parse(raw);
        const username = String(form.username || "");
        const password = String(form.password || "");
        const user = users.get(username);
        if (!user || user.password !== password) {
          res.writeHead(401, { "Content-Type": "text/html; charset=utf-8" });
          res.end("<p>Invalid staging credentials</p>");
          return;
        }
        await activeProvider.interactionFinished(
          req,
          res,
          { login: { accountId: username } },
          { mergeWithLastSubmission: false },
        );
        return;
      }
    }

    if (req.method === "POST" && url.pathname === "/__staging_admin/rotate-jwks") {
      const raw = await readBody(req);
      const body = raw ? JSON.parse(raw) : {};
      if (body.admin_secret !== config.admin_secret) {
        res.writeHead(403, { "Content-Type": "application/json" });
        res.end(JSON.stringify({ error: "forbidden" }));
        return;
      }
      activeProvider = providerRotated;
      activeHandler = activeProvider.callback();
      activeKid = "kid-staging-2";
      res.writeHead(200, { "Content-Type": "application/json" });
      res.end(JSON.stringify({ active_kid: activeKid, kids: ["kid-staging-2", "kid-staging-1"] }));
      return;
    }

    if (req.method === "POST" && url.pathname === "/__staging_admin/sign-idp-event") {
      const raw = await readBody(req);
      const body = JSON.parse(raw);
      if (body.admin_secret !== config.admin_secret) {
        res.writeHead(403, { "Content-Type": "application/json" });
        res.end(JSON.stringify({ error: "forbidden" }));
        return;
      }
      const token = signIdpSecurityEvent({
        sub: body.sub,
        tenant_id: body.tenant_id,
        jti: body.jti,
      });
      res.writeHead(200, { "Content-Type": "application/json" });
      res.end(JSON.stringify({ token, kid: activeKid }));
      return;
    }

    return activeHandler(req, res);
  },
);

server.listen(config.port, "127.0.0.1", () => {
  console.log(`OIDC_PROVIDER_READY=${issuer}`, );
});

for (const sig of ["SIGINT", "SIGTERM"]) {
  process.on(sig, () => {
    server.close(() => process.exit(0));
  });
}
