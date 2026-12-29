// Muse Gadget Hub 自备中转 (Cloudflare Worker)
//
// 只转发 hub 用到的路由，其余一律 404，不是开放代理。
//   GET  https://<中转>/api/fetch_vms               -> https://api.muse.ai/fetch_vms
//   POST https://<中转>/api/device_token/refresh    -> https://api.muse.ai/device_token/refresh
//   同上两条的旧地址：https://<中转>/hatch-api/...    -> https://hatch-api.meta.ai/...
//   WS   wss://<中转>/v1/noise?vm_id=...             -> wss://hatch.metaaivm.com/v1/noise?vm_id=...
//   GET/HEAD https://<中转>/files/<路径>?<参数>       -> https://api.muse.ai/files/<路径>?<参数>
//        （公开文件链接，给 file.download 下载大文件：Range 断点续传、流式转发不缓冲、
//         只跟随 https 重定向、去掉 Set-Cookie、不走 Cloudflare 缓存）
//
// Noise 帧端到端加密，这里只原样透传。HTTPS API 这一段在 Cloudflare 上解开 TLS，
// 请求里带有设备令牌，所以本脚本不记录任何请求头或内容，也请不要自己加日志。
//
// 可选共享密钥：在 Worker 的环境变量（建议用 Secret）里设 RELAY_SECRET，则 /api、/hatch-api、
// /v1/noise 的请求都必须带请求头 X-Relay-Secret: <同一值>，否则 401。不设则和以前一样不校验。
// 注意：要客户端也会发这个头才能开，否则 hub 会连不上。
// /files/ 不校验密钥：它只转发本来就公开的文件链接（不带任何令牌），而下载端（hub、curl、
// 浏览器）不会发这个头。

const NOISE_ORIGIN = "https://hatch.metaaivm.com";

// 前缀 -> 上游。新地址 api.muse.ai，旧配对可能用 hatch-api.meta.ai。
const API_UPSTREAMS = {
  "/api": "https://api.muse.ai",
  "/hatch-api": "https://hatch-api.meta.ai",
};
const API_METHODS = {
  "/fetch_vms": "GET",
  "/device_token/refresh": "POST",
};

function apiRoute(path) {
  for (const prefix of Object.keys(API_UPSTREAMS)) {
    if (path.startsWith(prefix + "/")) {
      const rest = path.slice(prefix.length);
      if (Object.prototype.hasOwnProperty.call(API_METHODS, rest)) {
        return { prefix, rest, origin: API_UPSTREAMS[prefix], method: API_METHODS[rest] };
      }
    }
  }
  return null;
}

const FORWARD_HEADERS = ["authorization", "x-api-version", "content-type", "user-agent", "accept"];

function pickHeaders(src) {
  const out = new Headers();
  for (const name of FORWARD_HEADERS) {
    const v = src.get(name);
    if (v !== null) out.set(name, v);
  }
  return out;
}

function jsonError(status, error) {
  return new Response(JSON.stringify({ error }), {
    status, headers: { "content-type": "application/json; charset=utf-8" },
  });
}

// 定长比较：先各自 SHA-256 再逐字节异或，耗时与内容无关（也不泄露长度）。
async function secretMatches(given, expected) {
  const enc = new TextEncoder();
  const [a, b] = await Promise.all([
    crypto.subtle.digest("SHA-256", enc.encode(given)),
    crypto.subtle.digest("SHA-256", enc.encode(expected)),
  ]);
  const x = new Uint8Array(a), y = new Uint8Array(b);
  let diff = 0;
  for (let i = 0; i < x.length; i++) diff |= x[i] ^ y[i];
  return diff === 0;
}

// ---- /files/：公开文件下载 ----------------------------------------------------------
const FILES_ORIGIN = "https://muse.ai";   // public file links: https://muse.ai/files/...
const FILES_PREFIX = "/files/";
const FILES_MAX_REDIRECTS = 5;
// 转发给上游的请求头：断点续传和条件请求要用的，加上 UA/Accept。不转发 Cookie、Authorization。
const FILES_REQUEST_HEADERS = ["range", "if-range", "if-none-match", "if-modified-since",
                               "user-agent", "accept"];
// 回给客户端的响应头（白名单，Set-Cookie 等其余一律不带）。
const FILES_RESPONSE_HEADERS = ["content-length", "content-range", "accept-ranges", "etag",
                                "last-modified", "content-type", "content-disposition"];

function filesRequestHeaders(src) {
  const out = new Headers();
  for (const name of FILES_REQUEST_HEADERS) {
    const v = src.get(name);
    if (v !== null) out.set(name, v);
  }
  // 要原始字节：压缩后长度和 Range 偏移都对不上。
  out.set("accept-encoding", "identity");
  return out;
}

async function filesRoute(request, url) {
  if (request.method !== "GET" && request.method !== "HEAD") {
    return new Response("method not allowed", { status: 405, headers: { allow: "GET, HEAD" } });
  }
  const headers = filesRequestHeaders(request.headers);
  let target = FILES_ORIGIN + url.pathname + url.search;
  let upstream = null;
  for (let hop = 0; ; hop++) {
    try {
      upstream = await fetch(target, {
        method: request.method,
        headers,                     // Range 等在每次重定向后照样带上
        redirect: "manual",
        cf: { cacheEverything: false, cacheTtl: 0 },   // 不进 Cloudflare 缓存，Range 原样到源站
      });
    } catch (_) {
      return jsonError(502, "upstream unreachable");
    }
    const status = upstream.status;
    if (![301, 302, 303, 307, 308].includes(status)) break;
    const loc = upstream.headers.get("location");
    if (upstream.body) { try { await upstream.body.cancel(); } catch (_) { /* 忽略 */ } }
    if (!loc) return jsonError(502, "redirect without location");
    let next;
    try { next = new URL(loc, target); } catch (_) { return jsonError(502, "bad redirect"); }
    if (next.protocol !== "https:") return jsonError(502, "redirect is not https");
    if (hop + 1 > FILES_MAX_REDIRECTS) return jsonError(502, "too many redirects");
    target = next.toString();
  }
  const out = new Headers();
  for (const name of FILES_RESPONSE_HEADERS) {
    const v = upstream.headers.get(name);
    if (v !== null) out.set(name, v);
  }
  out.set("cache-control", "no-store");
  // 状态码原样（200/206/304/416/404...）；正文是上游的流，边收边发，不在 Worker 里缓冲。
  const noBody = request.method === "HEAD" || upstream.status === 204 || upstream.status === 304;
  return new Response(noBody ? null : upstream.body,
                      { status: upstream.status, statusText: upstream.statusText, headers: out });
}

function notFound() {
  return new Response("not found", { status: 404 });
}

export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    const path = url.pathname;

    // 0. 公开文件下载：不校验 RELAY_SECRET（见文件头说明）。
    if (path.startsWith(FILES_PREFIX) && path.length > FILES_PREFIX.length) {
      return filesRoute(request, url);
    }

    const secret = env && env.RELAY_SECRET;
    if (secret) {
      const given = request.headers.get("x-relay-secret");
      if (given === null || !(await secretMatches(given, String(secret)))) {
        return jsonError(401, "unauthorized");
      }
    }

    // 1. HTTPS API
    const route = apiRoute(path);
    if (route) {
      if (request.method !== route.method) {
        return new Response("method not allowed", { status: 405 });
      }
      const target = route.origin + route.rest + url.search;
      const init = { method: request.method, headers: pickHeaders(request.headers), redirect: "manual" };
      if (request.method === "POST") init.body = await request.arrayBuffer();
      let upstream;
      try {
        upstream = await fetch(target, init);
      } catch (_) {
        return jsonError(502, "upstream unreachable");
      }
      const headers = new Headers(upstream.headers);
      // 客户端只跟随指向中转自身的重定向：把指向上游的改写回来。
      const loc = headers.get("location");
      if (loc) {
        try {
          const l = new URL(loc, route.origin);
          if (l.origin === route.origin) headers.set("location", url.origin + route.prefix + l.pathname + l.search);
        } catch (_) { /* 保持原样 */ }
      }
      return new Response(upstream.body, { status: upstream.status, statusText: upstream.statusText, headers });
    }

    // 2. Noise WebSocket：Cloudflare 支持把 Upgrade 请求直接 fetch 出去，原样透传二进制帧。
    if (path === "/v1/noise") {
      if ((request.headers.get("upgrade") || "").toLowerCase() !== "websocket" || request.method !== "GET") {
        return new Response("websocket only", { status: 426 });
      }
      const headers = pickHeaders(request.headers);
      for (const name of ["upgrade", "connection", "sec-websocket-key", "sec-websocket-version",
                          "sec-websocket-protocol", "sec-websocket-extensions"]) {
        const v = request.headers.get(name);
        if (v !== null) headers.set(name, v);
      }
      // 上游握手的 401/403 等状态原样返回给客户端。
      try {
        return await fetch(NOISE_ORIGIN + path + url.search, { method: "GET", headers });
      } catch (_) {
        return jsonError(502, "upstream unreachable");
      }
    }

    return notFound();
  },
};
