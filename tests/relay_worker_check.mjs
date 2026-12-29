// Exercises relay-worker/worker.js under plain Node (18+), no wrangler/miniflare:
// globalThis.fetch is replaced by a fake upstream. Run by tests/test_relay_worker.py.
// Usage: node relay_worker_check.mjs <path to a .mjs copy of worker.js>
import assert from "node:assert/strict";

const worker = (await import(process.argv[2])).default;
const calls = [];
let script = [];        // responses the fake upstream gives, in order

globalThis.fetch = async (url, init) => {
  calls.push({ url: String(url), init });
  const next = script.shift();
  if (!next) throw new Error("upstream unreachable (no scripted response)");
  if (next instanceof Error) throw next;
  return next();
};

function big(n) {
  // A streamed body: the worker must hand it on without reading it.
  let sent = 0;
  return new ReadableStream({
    pull(controller) {
      const size = Math.min(65536, n - sent);
      if (size <= 0) { controller.close(); return; }
      controller.enqueue(new Uint8Array(size).fill(7));
      sent += size;
    },
  });
}

async function run(name, fn) {
  calls.length = 0; script = [];
  try { await fn(); console.log("ok", name); }
  catch (e) { console.log("FAIL", name, e && e.stack); process.exitCode = 1; }
}

const RELAY = "https://relay.example.com";

await run("range GET is passed through as 206 with its headers, cookies stripped", async () => {
  script.push(() => new Response(big(100), { status: 206, headers: {
    "content-length": "100", "content-range": "bytes 0-99/104857600", "accept-ranges": "bytes",
    "etag": '"abc"', "last-modified": "Tue, 29 Dec 2026 00:00:00 GMT",
    "content-type": "application/octet-stream", "content-disposition": "attachment; filename=a.bin",
    "set-cookie": "session=1", "x-internal": "no" } }));
  const res = await worker.fetch(new Request(`${RELAY}/files/abc/def.bin?sig=1&e=2`, {
    headers: { range: "bytes=0-99", "if-range": '"abc"', cookie: "c=1", authorization: "Bearer x",
               "x-relay-secret": "whatever" } }), {});
  assert.equal(res.status, 206);
  assert.equal(calls.length, 1);
  assert.equal(calls[0].url, "https://api.muse.ai/files/abc/def.bin?sig=1&e=2");
  const sent = calls[0].init.headers;
  assert.equal(sent.get("range"), "bytes=0-99");
  assert.equal(sent.get("if-range"), '"abc"');
  assert.equal(sent.get("cookie"), null);
  assert.equal(sent.get("authorization"), null);
  assert.equal(sent.get("x-relay-secret"), null);
  assert.equal(calls[0].init.redirect, "manual");
  assert.equal(calls[0].init.cf.cacheEverything, false);
  for (const [k, v] of [["content-range", "bytes 0-99/104857600"], ["accept-ranges", "bytes"],
                        ["etag", '"abc"'], ["content-type", "application/octet-stream"],
                        ["content-disposition", "attachment; filename=a.bin"],
                        ["last-modified", "Tue, 29 Dec 2026 00:00:00 GMT"]]) {
    assert.equal(res.headers.get(k), v, k);
  }
  assert.equal(res.headers.get("set-cookie"), null);
  assert.equal(res.headers.get("x-internal"), null);
  assert.equal((await res.arrayBuffer()).byteLength, 100);
});

await run("a 100 MB body streams through", async () => {
  const n = 100 * 1024 * 1024;
  script.push(() => new Response(big(n), { status: 200, headers: { "content-length": String(n) } }));
  const res = await worker.fetch(new Request(`${RELAY}/files/big`), {});
  assert.equal(res.status, 200);
  const reader = res.body.getReader();
  let total = 0;
  for (;;) { const { done, value } = await reader.read(); if (done) break; total += value.length; }
  assert.equal(total, n);
});

await run("HEAD has no body and keeps the length", async () => {
  script.push(() => new Response(null, { status: 200, headers: { "content-length": "5000", "etag": "e" } }));
  const res = await worker.fetch(new Request(`${RELAY}/files/x`, { method: "HEAD" }), {});
  assert.equal(res.status, 200);
  assert.equal(calls[0].init.method, "HEAD");
  assert.equal(res.headers.get("content-length"), "5000");
  assert.equal(res.body, null);
});

await run("304 and 416 come back as they are", async () => {
  script.push(() => new Response(null, { status: 304, headers: { etag: "e" } }));
  let res = await worker.fetch(new Request(`${RELAY}/files/x`, { headers: { "if-none-match": "e" } }), {});
  assert.equal(res.status, 304);
  assert.equal(calls[0].init.headers.get("if-none-match"), "e");
  script.push(() => new Response("", { status: 416, headers: { "content-range": "bytes */10" } }));
  res = await worker.fetch(new Request(`${RELAY}/files/x`, { headers: { range: "bytes=10-" } }), {});
  assert.equal(res.status, 416);
  assert.equal(res.headers.get("content-range"), "bytes */10");
});

await run("redirects are followed on https only, Range kept, at most 5", async () => {
  script.push(() => new Response(null, { status: 302, headers: { location: "https://cdn.example.net/blob?t=1" } }));
  script.push(() => new Response(null, { status: 307, headers: { location: "/blob2" } }));
  script.push(() => new Response("abc", { status: 206, headers: { "content-range": "bytes 5-7/8" } }));
  let res = await worker.fetch(new Request(`${RELAY}/files/r`, { headers: { range: "bytes=5-" } }), {});
  assert.equal(res.status, 206);
  assert.deepEqual(calls.map(c => c.url), ["https://api.muse.ai/files/r", "https://cdn.example.net/blob?t=1",
                                           "https://cdn.example.net/blob2"]);
  assert.ok(calls.every(c => c.init.headers.get("range") === "bytes=5-"));
  calls.length = 0;
  script.push(() => new Response(null, { status: 302, headers: { location: "http://cdn.example.net/x" } }));
  res = await worker.fetch(new Request(`${RELAY}/files/r`), {});
  assert.equal(res.status, 502);
  for (let i = 0; i < 7; i++) script.push(() => new Response(null, { status: 302, headers: { location: "https://a.example/x" } }));
  res = await worker.fetch(new Request(`${RELAY}/files/r`), {});
  assert.equal(res.status, 502);
  assert.match(await res.text(), /too many redirects/);
});

await run("only GET and HEAD; upstream down is 502", async () => {
  let res = await worker.fetch(new Request(`${RELAY}/files/x`, { method: "POST", body: "a" }), {});
  assert.equal(res.status, 405);
  assert.equal(calls.length, 0);
  script.push(new Error("down"));
  res = await worker.fetch(new Request(`${RELAY}/files/x`), {});
  assert.equal(res.status, 502);
});

await run("/files needs no RELAY_SECRET; the other routes still do", async () => {
  script.push(() => new Response("x", { status: 200 }));
  let res = await worker.fetch(new Request(`${RELAY}/files/x`), { RELAY_SECRET: "s3cret" });
  assert.equal(res.status, 200);
  res = await worker.fetch(new Request(`${RELAY}/api/fetch_vms`), { RELAY_SECRET: "s3cret" });
  assert.equal(res.status, 401);
  script.push(() => new Response("{}", { status: 200 }));
  res = await worker.fetch(new Request(`${RELAY}/api/fetch_vms`, { headers: { "x-relay-secret": "s3cret" } }),
                           { RELAY_SECRET: "s3cret" });
  assert.equal(res.status, 200);
  assert.equal(calls.at(-1).url, "https://api.muse.ai/fetch_vms");
});

await run("other paths stay 404", async () => {
  for (const p of ["/files", "/files/", "/filesx/a", "/other"]) {
    const res = await worker.fetch(new Request(`${RELAY}${p}`), {});
    assert.equal(res.status, 404, p);
  }
  assert.equal(calls.length, 0);
});
