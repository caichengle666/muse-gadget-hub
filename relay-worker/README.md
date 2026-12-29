# 自备中转（Cloudflare Worker）

给国内直连官方被重置的设备用。只给你自己用，不要公开域名。

## 部署（网页版，不用装工具）

hub 里也有这份说明：「中转」页的「部署说明与代码」按钮，可直接复制本代码（安卓还能保存为文件）、打开 Cloudflare 控制台。

1. 登录 Cloudflare 控制台 → Workers & Pages → 创建 → 创建 Worker，名字随意，点部署。
2. 点「编辑代码」，把 `worker.js` 全部内容粘贴进去替换，点部署。
3. Worker 的「设置 → 域和路由」里添加**自定义域**，例如 `relay.你的域名`（域名需已托管在 Cloudflare）。
   `*.workers.dev` 在国内经常连不上，建议用自定义域。
4. 在 hub 里填中转域名：
   - 安卓：「网络代理与中转」卡片 → 点「中转」→ 填 `relay.你的域名` → 保存。
   - Windows：设置 →「编辑代理和中转」→「中转」→ 填域名 → 保存（勾选重启）。
   - 或在程序目录（安卓为状态目录）建 `relay.txt`，第一行写域名。
5. 状态行出现「经中转：relay.你的域名」且账号在线，就是通了。

## 命令行部署（可选）

```
npm i -g wrangler
wrangler login
cd relay-worker
# 先在 wrangler.toml 里打开 routes 那行并改成你的域名
wrangler deploy
```

## 说明

- 只转发：`/api/fetch_vms`（GET）、`/api/device_token/refresh`（POST）及旧地址对应的 `/hatch-api/...` 两条、`/v1/noise`（WebSocket）、`/files/...`（GET / HEAD，公开文件下载，见下），其余 404。
- Noise 端到端加密，Worker 只透传密文。HTTPS API 那一段 TLS 在 Cloudflare 解开，请求里有设备令牌：Worker 不记日志，请不要自己加，也别开 Logpush / 实时日志查看请求头。
- 默认不需要任何密钥或环境变量。
- 可选共享密钥：Worker「设置 → 变量和机密」加机密 `RELAY_SECRET`，之后 `/api`、`/hatch-api`、`/v1/noise` 的请求都要带请求头 `X-Relay-Secret: <同一值>`，否则返回 401（定长比较）。只有在客户端会发这个头时才开，否则 hub 连不上；不设就和以前一样。`/files/` **不校验**这个密钥：它只转发本来就公开、不带令牌的文件链接，而下载端（hub 的 `file.download`、curl、浏览器）不会发这个头。
- 上游连不上时 API 和 WebSocket 都返回 502 JSON `{"error":"upstream unreachable"}`。

## 大文件下载：`/files/` 路由

给 hub 的 `file.download` 用：设备下载 Muse 公开文件链接 `https://muse.ai/files/<路径>?<参数>`（`api.muse.ai/files/` 也认） 时，会改成 `https://<中转>/files/<路径>?<参数>` 走中转（中转连不上或没有这条路由时，hub 自动改走代理或直连）。

- 只接受 `GET` 和 `HEAD`（其他方法 405），路径和查询参数原样转给 `https://muse.ai/files/...`。
- 转发请求头 `Range`、`If-Range`、`If-None-Match`、`If-Modified-Since`（以及 `User-Agent`、`Accept`），并要求上游不压缩，保证断点续传的偏移对得上。不转发 `Cookie`、`Authorization`。
- 状态码原样返回（200 / 206 / 304 / 416 / 404…）；响应头只带 `Content-Length`、`Content-Range`、`Accept-Ranges`、`ETag`、`Last-Modified`、`Content-Type`、`Content-Disposition`，`Set-Cookie` 和其余一律去掉，另加 `Cache-Control: no-store`。
- 正文直接把上游的流交给客户端，Worker 不缓冲，几百 MB、几 GB 的文件也一样。
- 重定向由 Worker 自己跟随（最多 5 次），只跟随到 https，每一跳都带上原来的 `Range`；跳到 http 或超过 5 次返回 502。
- 不进 Cloudflare 缓存（`cf.cacheEverything = false`），Range 请求每次都到源站。
- 上游连不上返回 502 JSON `{"error":"upstream unreachable"}`。

### 重新部署（已经部署过旧版的）

旧版 Worker 没有 `/files/` 路由，需要更新一次代码，域名和设置都不用改：

1. Cloudflare 控制台 → Workers & Pages → 点你的中转 Worker →「编辑代码」。
2. 用本目录最新的 `worker.js` 全部替换，点「部署」。（命令行：`cd relay-worker && wrangler deploy`。）
3. 不用重启 hub；下一次 `file.download` 就会用上。

### 验证

找一个能下载的 Muse 公开文件链接，把 `https://api.muse.ai` 换成你的中转域名，请求前 100 个字节：

```
curl -I -H 'Range: bytes=0-99' https://<中转>/files/<id>
```

应看到 `HTTP/2 206`，以及 `content-range: bytes 0-99/<总大小>`、`content-length: 100`、`accept-ranges: bytes`，没有 `set-cookie`。返回 404 且内容是 `not found`（纯文本）说明 Worker 还是旧版；502 说明 Worker 连不上官方服务器。

仓库里的 `tests/relay_worker_check.mjs` 用 Node 18+ 和假的上游跑这条路由的测试（`node tests/relay_worker_check.mjs <worker.js 复制成 .mjs 的路径>`，pytest 会自动跑）。
