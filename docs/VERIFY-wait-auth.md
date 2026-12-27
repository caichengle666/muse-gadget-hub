# 验证：wait-auth 等授权（功能四）

适用：Windows、Linux（X11 / Wayland）、安卓。iPhone 暂无。指令 `device.wait_auth`（`musegadget/waitauth.py`）。

## 设计要点
- Muse 遇到只能人做的事（UAC、登录/密码、权限弹窗、二次验证码）时调用，自己不发任何输入；不是动作命令（没有 outcome，不受「有人在用」拦截）。
- 等待期间：浮层显示「Muse 在等你 · <reason>」（Windows、Linux X11；安卓显示在胶囊文字里）；`humaninput.exempt`：人的操作不算干扰，不上报 `human_input_started`；结束后 3 秒内 Muse 可立刻动作。
- 返回 `resolved`：`gone`（安全桌面或标题含 `window` 的窗口出现过又消失 ≥1 秒）、`done`（等待开始后人有输入，然后安静 `quiet_s` 秒，默认 3）、`timeout`（默认 180 秒，最多 600）、`never_appeared`（`until=gone` 时 `appear_s` 内没出现）。`until`：auto（默认，gone 或 done 谁先到）/ gone / done。
- Windows 安全桌面：输入桌面不是 `Default`（UAC 或锁屏）即视为在等。

## 已验证
- 单元测试（假时钟、假探测）：UAC 消失、打字后停下、窗口消失、没出现、超时、等待中豁免、参数错误、三平台注册。
- 沙盒 Xvfb（Linux X11）：标题「系统登录」的窗口 2.5 秒后关掉 → `gone`，浮层显示「Muse 在等你 · 输入密码」，结束后隐藏。

## 真机步骤

| # | 平台 | 步骤 | 期望 | 结果 |
|---|---|---|---|---|
| 1 | Windows | Muse 打开需要管理员的程序，弹 UAC 后调 `device.wait_auth reason=点是` | 浮层「Muse 在等你 · 点是」；点「是」后约 1 秒返回 `gone`，`secure_desktop_seen=true` | 未验证 |
| 2 | Windows | 同上但点「否」 | 也返回 `gone`（Muse 再截图判断结果） | 未验证 |
| 3 | Windows | 网页登录框，`device.wait_auth reason=输入密码`，人输入密码后停手 | 停手 3 秒后 `done`，`human_seen=true`；期间主聊没有 human_input_started | 未验证 |
| 4 | Windows | `device.wait_auth window=登录 until=gone`，登录完窗口关闭 | `gone`，`window_seen=true` | 未验证 |
| 5 | 任意 | `device.wait_auth timeout_s=10` 不理它 | 10 秒后 `timeout` 带 hint | 未验证 |
| 6 | 安卓 | 权限弹窗时 `device.wait_auth reason=允许定位`，人点允许 | 胶囊显示「等你操作：允许定位」，点完 3 秒后 `done` | 未验证 |
| 7 | Linux X11 | 弹出 polkit 授权框，`window=认证 until=gone` | 输入密码确认后 `gone` | 未验证 |
