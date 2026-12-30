const ALLOW = ["instabox.tech", "hf.space", "all-hands.dev", "workers.dev", "trycloudflare.com"];
const FLEET_KEY = "fleet:host";
// One job cannot carry thirty servers well, so a job may claim a named shard and
// own its tunnel. /s/<shard>/f/<path> routes to that shard; /f/<path> stays on
// the default lease so existing endpoints keep working.
const SHARD_RE = /^[a-z0-9_-]{1,32}$/;
const leaseKey = (shard) => (shard ? `${FLEET_KEY}:${shard}` : FLEET_KEY);
const splitShard = (u) => {
  const m = u.pathname.match(/^\/s\/([^/]+)(\/.*)$/);
  return m ? { shard: m[1].toLowerCase(), path: m[2] } : { shard: "", path: u.pathname };
};
const RETRY_STATUS = new Set([520, 521, 522, 523, 530]);
const FLEET_TTL = 900; // 15m: the job heartbeats every 5m, so a dead job expires fast

function json(o, status = 200) {
  return new Response(JSON.stringify(o), {
    status,
    headers: { "content-type": "application/json", "access-control-allow-origin": "*",
               "access-control-expose-headers": "mcp-session-id" },
  });
}

const CORS = {
  "access-control-allow-origin": "*",
  "access-control-allow-headers": "content-type, authorization, mcp-session-id, x-proxy-key, x-api-key",
  "access-control-allow-methods": "GET, POST, DELETE, OPTIONS",
  "access-control-expose-headers": "mcp-session-id",
  "access-control-max-age": "86400",
};

function hostAllowed(host) {
  return ALLOW.some((d) => host === d || host.endsWith("." + d));
}

// Compare digests with a full-width XOR accumulate: string === leaks length and
// prefix timing, and a missing PROXY_KEY must never mean "open".
async function keyMatches(presented, expected) {
  if (!presented) return false;
  const enc = new TextEncoder();
  const [a, b] = await Promise.all([
    crypto.subtle.digest("SHA-256", enc.encode(presented)),
    crypto.subtle.digest("SHA-256", enc.encode(expected)),
  ]);
  const x = new Uint8Array(a), y = new Uint8Array(b);
  let diff = 0;
  for (let i = 0; i < x.length; i++) diff |= x[i] ^ y[i];
  return diff === 0;
}

async function authState(req, env) {
  const expected = env.PROXY_KEY || "";
  if (!expected) return { viaAuth: false, ok: false, configured: false };
  const viaHeader = await keyMatches(req.headers.get("x-proxy-key"), expected);
  const viaAuth = await keyMatches((req.headers.get("authorization") || "").replace(/^Bearer /i, ""), expected);
  return { viaAuth, ok: viaHeader || viaAuth, configured: true };
}

async function proxy(req, host, path, viaAuth, fleetToken) {
  const headers = new Headers(req.headers);
  headers.delete("host");
  headers.delete("x-proxy-key");
  if (viaAuth && !req.headers.get("x-api-key")) headers.delete("authorization");
  headers.set("host", host);
  // The tunnel hostname is public, so Caddy refuses requests that do not carry
  // this. It is what makes the worker, not the hostname, the way in.
  if (fleetToken) headers.set("x-fleet-auth", fleetToken);
  // A retry cannot replay a consumed stream, so buffer the request body.
  const body = req.method === "GET" || req.method === "HEAD" ? undefined : await req.arrayBuffer();
  let upstream = null;
  let lastErr = null;
  for (let attempt = 0; attempt < 5; attempt++) {
    try {
      const res = await fetch("https://" + host + path, {
        method: req.method,
        headers,
        body,
        redirect: "manual",
      });
      upstream = res;
      // Cloudflare answers 1016/530 when its edge cannot resolve a
      // Cloudflare-fronted origin; quick tunnels flap like this often enough
      // that a retry is cheaper than failing the caller.
      if (!RETRY_STATUS.has(res.status)) break;
    } catch (e) {
      lastErr = e;
    }
    if (attempt < 4) await new Promise((r) => setTimeout(r, 100 * (attempt + 1)));
  }
  if (!upstream) {
    return json({ ok: false, error: "upstream fetch failed", detail: String(lastErr), target: host + path }, 502);
  }
  const out = new Headers(upstream.headers);
  for (const [k, v] of Object.entries(CORS)) out.set(k, v);
  return new Response(upstream.body, { status: upstream.status, headers: out });
}

export default {
  async fetch(req, env) {
    const url = new URL(req.url);
    const split = splitShard(url);
    const shard = (url.searchParams.get("shard") || split.shard).toLowerCase();
    const routePath = split.path;

    // Browsers (MCP Inspector among them) send a preflight without credentials,
    // and it must be answered before the auth check or the real request never goes.
    if (req.method === "OPTIONS") return new Response(null, { status: 204, headers: CORS });

    if (routePath === "/health") {
      const fleet = env.FLEET ? await env.FLEET.get(leaseKey(shard)) : null;
      const out = {
        ok: true,
        service: "mmcp",
        auth: env.PROXY_KEY ? "bearer" : "open",
        // A lease outlives the job that made it by up to the KV TTL, so this
        // says "a job registered", not "it answers". Ask for a probe to know.
        fleet_lease: !!fleet,
        fleet_online: !!fleet,
        fleet_bound: !!env.FLEET,
      };
      if (shard) out.shard = shard;
      if (fleet && url.searchParams.get("probe")) {
        try {
          const r = await fetch(`https://${fleet}/health`, {
            headers: { "x-fleet-auth": env.PROXY_KEY || "" },
            signal: AbortSignal.timeout(2500),
          });
          out.fleet_reachable = r.ok;
        } catch (_) {
          out.fleet_reachable = false;
        }
      }
      return json(out);
    }

    if (url.pathname === "/") {
      return json({
        ok: true,
        service: "mmcp",
        usage: "https://<worker>/p/<upstream-host>/<path>  |  https://<worker>/f/<path>",
        allow: ALLOW,
        auth: "Authorization: Bearer <PROXY_KEY>",
        endpoints: {
          direct: "/p/<upstream-host>/<path>",
          fleet: "/f/<path>",
          shard: "/s/<shard>/f/<path>",
        },
        health: "/health",
      });
    }

    const a = await authState(req, env);

    if (routePath.startsWith("/f/")) {
      if (!a.ok) return json({ ok: false, error: "unauthorized", hint: "X-Proxy-Key: <key>" }, 401);
      if (!env.FLEET) return json({ ok: false, error: "kv not bound" }, 500);

      // POST /f/_register {"host":"xxx.trycloudflare.com"} -> repoints every /f/* path
      if (routePath === "/f/_register" && req.method === "POST") {
        let body;
        try {
          body = await req.json();
        } catch {
          return json({ ok: false, error: "bad json" }, 400);
        }
        const host = String((body && body.host) || "").trim().toLowerCase();
        if (!host || !hostAllowed(host) || host.includes("/")) {
          return json({ ok: false, error: "host not allowed", host }, 403);
        }
        const want = String((body && body.shard) || shard || "").toLowerCase();
        if (want && !SHARD_RE.test(want)) {
          return json({ ok: false, error: "bad shard name", shard: want }, 400);
        }
        await env.FLEET.put(leaseKey(want), host, { expirationTtl: FLEET_TTL });
        return json({ ok: true, host, shard: want || null, ttl: FLEET_TTL });
      }

      if (routePath === "/f/_unregister") {
        // Only the job that owns the lease may clear it: a cancelled job whose
        // cleanup lands after a newer job registered must not take it down.
        let mine = null;
        let want = shard;
        try {
          const b = await req.clone().json();
          mine = (b && b.host) || null;
          want = String((b && b.shard) || shard || "").toLowerCase();
        } catch (_) {}
        const held = await env.FLEET.get(leaseKey(want));
        if (held && mine && held !== mine) {
          return json({ ok: true, cleared: false, reason: "lease belongs to another job" });
        }
        await env.FLEET.delete(leaseKey(want));
        return json({ ok: true, cleared: true, shard: want || null });
      }

      const host = await env.FLEET.get(leaseKey(shard));
      if (!host) return json({ ok: false, error: "fleet offline", shard: shard || null }, 503);
      return proxy(req, host, "/" + routePath.slice(3) + url.search, a.viaAuth, env.PROXY_KEY);
    }

    if (routePath === "/shards") {
      if (!a.ok) return json({ ok: false, error: "unauthorized" }, 401);
      const out = {};
      const listed = await env.FLEET.list({ prefix: `${FLEET_KEY}:` });
      for (const k of listed.keys) out[k.name.slice(FLEET_KEY.length + 1)] = await env.FLEET.get(k.name);
      const base = await env.FLEET.get(FLEET_KEY);
      if (base) out[""] = base;
      return json({ ok: true, shards: out });
    }

    if (!routePath.startsWith("/p/")) {
      return json({ ok: false, error: "unknown route", usage: "/p/<host>/<path>  |  /f/<path>" }, 404);
    }
    if (!a.ok) return json({ ok: false, error: "unauthorized", hint: "X-Proxy-Key: <key>" }, 401);

    const rest = url.pathname.slice(3) + url.search;
    const host = rest.split("/")[0].split("?")[0];
    const path = rest.slice(host.length) || "/";
    if (!hostAllowed(host)) return json({ ok: false, error: "host not allowed", host }, 403);

    return proxy(req, host, path, a.viaAuth, env.PROXY_KEY);
  },
};
