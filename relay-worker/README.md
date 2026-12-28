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

- 只转发：`/api/fetch_vms`（GET）、`/api/device_token/refresh`（POST）及旧地址对应的 `/hatch-api/...` 两条、`/v1/noise`（WebSocket），其余 404。
- Noise 端到端加密，Worker 只透传密文。HTTPS API 那一段 TLS 在 Cloudflare 解开，请求里有设备令牌：Worker 不记日志，请不要自己加，也别开 Logpush / 实时日志查看请求头。
- 默认不需要任何密钥或环境变量。
- 可选共享密钥：Worker「设置 → 变量和机密」加机密 `RELAY_SECRET`，之后每个请求都要带请求头 `X-Relay-Secret: <同一值>`，否则返回 401（定长比较）。只有在客户端会发这个头时才开，否则 hub 连不上；不设就和以前一样。
- 上游连不上时 API 和 WebSocket 都返回 502 JSON `{"error":"upstream unreachable"}`。
