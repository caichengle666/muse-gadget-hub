// Muse Gadget Hub 自备中转 (Cloudflare Worker)
//
// 只转发 hub 用到的三条路由，其余一律 404，不是开放代理。
//   GET  https://<中转>/api/fetch_vms               -> https://api.muse.ai/fetch_vms
//   POST https://<中转>/api/device_token/refresh    -> https://api.muse.ai/device_token/refresh
//   WS   wss://<中转>/v1/noise?vm_id=...             -> wss://hatch.metaaivm.com/v1/noise?vm_id=...
//
// Noise 帧端到端加密，这里只原样透传。HTTPS API 这一段在 Cloudflare 上解开 TLS，
// 请求里带有设备令牌，所以本脚本不记录任何请求头或内容，也请不要自己加日志。

const API_ORIGIN = "https://api.muse.ai";
const NOISE_ORIGIN = "https://hatch.metaaivm.com";

const API_ROUTES = {
  "/api/fetch_vms": "GET",
  "/api/device_token/refresh": "POST",
};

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
    if (Object.prototype.hasOwnProperty.call(API_ROUTES, path)) {
      if (request.method !== API_ROUTES[path]) {
        return new Response("method not allowed", { status: 405 });
      }
      const target = API_ORIGIN + path.slice("/api".length) + url.search;
      const init = { method: request.method, headers: pickHeaders(request.headers), redirect: "manual" };
      if (request.method === "POST") init.body = await request.arrayBuffer();
      const upstream = await fetch(target, init);
      const headers = new Headers(upstream.headers);
      // 客户端只跟随指向中转自身的重定向：把指向 api.muse.ai 的改写回来。
      const loc = headers.get("location");
      if (loc) {
        try {
          const l = new URL(loc, API_ORIGIN);
          if (l.origin === API_ORIGIN) headers.set("location", url.origin + "/api" + l.pathname + l.search);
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
