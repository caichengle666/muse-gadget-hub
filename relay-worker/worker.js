// Muse Gadget Hub 自备中转 (Cloudflare Worker)
//
// 只转发 hub 用到的路由，其余一律 404，不是开放代理。
//   GET  https://<中转>/api/fetch_vms               -> https://api.muse.ai/fetch_vms
//   POST https://<中转>/api/device_token/refresh    -> https://api.muse.ai/device_token/refresh
//   同上两条的旧地址：https://<中转>/hatch-api/...    -> https://hatch-api.meta.ai/...
//   WS   wss://<中转>/v1/noise?vm_id=...             -> wss://hatch.metaaivm.com/v1/noise?vm_id=...
//
// Noise 帧端到端加密，这里只原样透传。HTTPS API 这一段在 Cloudflare 上解开 TLS，
// 请求里带有设备令牌，所以本脚本不记录任何请求头或内容，也请不要自己加日志。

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

function notFound() {
  return new Response("not found", { status: 404 });
}

export default {
  async fetch(request) {
    const url = new URL(request.url);
    const path = url.pathname;

    // 1. HTTPS API
    const route = apiRoute(path);
    if (route) {
      if (request.method !== route.method) {
        return new Response("method not allowed", { status: 405 });
      }
      const target = route.origin + route.rest + url.search;
      const init = { method: request.method, headers: pickHeaders(request.headers), redirect: "manual" };
      if (request.method === "POST") init.body = await request.arrayBuffer();
      const upstream = await fetch(target, init);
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
      return fetch(NOISE_ORIGIN + path + url.search, { method: "GET", headers });
    }

    return notFound();
  },
};
