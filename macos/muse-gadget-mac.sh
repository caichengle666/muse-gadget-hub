#!/usr/bin/env bash
# Muse Gadget macOS 菜单：和 Linux 菜单（muse-gadget.sh）同样的编号和功能。
# ./macos/muse-gadget-mac.sh <数字> 直接执行某一项（1-15）。以当前登录用户运行（不是 root）：
# macOS 只允许登录用户的会话截屏和模拟键鼠。配对默认用 Mac 自带蓝牙（不用 sudo）；用 USB 蓝牙适配器时才要 sudo。
set -u
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"   # the program folder (macos/ is inside it)
cd "$HERE" || exit 1
STATE="${MUSEGADGET_STATE_DIR:-$HOME/Library/Application Support/MuseGadget}"
if [ "$(id -u)" -eq 0 ]; then
    echo "请不要用 sudo 运行这个菜单：守护进程要以登录用户身份运行才能截屏和操作键鼠。"
    echo "配对时菜单会自己在需要的那一步请求 sudo。"
    exit 1
fi
export MUSEGADGET_STATE_DIR="$STATE"
LOG="$STATE/windaemon.log"
COMMANDS="${MUSEGADGET_COMMANDS_DIR:-$STATE/commands}"
LABEL=com.musegadget.daemon
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
DOMAIN="gui/$(id -u)"
VENV="$HERE/.venv"
PY="$VENV/bin/python"
DAEMON="$HERE/windaemon.py"

# Muse Gadget.app carries its own Python 3.12 and every dependency: with no Python 3.10+
# on this Mac (macOS ships 3.9), the menu runs the program with the app instead.
APP_RUNTIME=""
for app in "/Applications/Muse Gadget.app" "$HOME/Applications/Muse Gadget.app"; do
    [ -x "$app/Contents/MacOS/Muse Gadget" ] && { APP_RUNTIME="$app/Contents/MacOS/Muse Gadget"; break; }
done

ensure_deps() {
    if ! python3 -c 'import sys; sys.exit(sys.version_info < (3, 10))' 2>/dev/null; then
        if [ -n "$APP_RUNTIME" ]; then
            PY="$APP_RUNTIME"       # runs windaemon.py / macpair.py like python would
            mac_hints
            return 0
        fi
        echo "需要 Python 3.10 或更新（现在是 $(python3 --version 2>&1 || echo 没有)）。"
        echo "最简单：装 Muse Gadget.app（自带 Python）；或 brew install python@3.12"
        return 1
    fi
    if [ ! -x "$PY" ]; then
        echo "正在建立 Python 环境..."
        python3 -m venv "$VENV" || { echo "建环境失败，看上面的报错。"; return 1; }
    fi
    if ! "$PY" -c "import cryptography, websockets, mss, PIL, numpy, python_socks, Quartz, AppKit, ApplicationServices, CoreBluetooth, Vision" 2>/dev/null; then
        echo "正在安装依赖..."
        "$PY" -m pip install -q --disable-pip-version-check -r "$HERE/requirements.txt" || {
            echo "依赖安装失败，看上面的报错。"
            return 1
        }
    fi
    mac_hints
}

# What the desktop in use needs for screen control, when something is missing (a hint only).
# The two permissions macOS asks for once (a hint only; the daemon also asks).
mac_hints() {
    local ax sr
    ax="$("$PY" -c 'from musegadget.platforms.macos import macsession as m; print(m.accessibility())' 2>/dev/null)"
    sr="$("$PY" -c 'from musegadget.platforms.macos import macsession as m; print(m.screen_recording())' 2>/dev/null)"
    if [ "$ax" = "False" ] || [ "$sr" = "False" ]; then
        echo "macOS 权限：系统设置 → 隐私与安全性 →"
        [ "$ax" = "False" ] && echo "  · 辅助功能：加入「终端」（或你运行它的程序）和 $PY  —— 模拟鼠标键盘、操作窗口要用"
        [ "$sr" = "False" ] && echo "  · 录屏与系统录音：同上加入 —— 截屏、读窗口标题要用"
        echo "  勾选后重启守护进程（选 9 两次）。"
    fi
    return 0
}

# pgrep/pkill -f take a regular expression: escape the path ("…/Muse (copy)/windaemon.py").
DAEMON_RE="$(printf '%s' "$DAEMON" | sed 's/[][\\.^$*+?(){}|]/\\&/g')"
running() { pgrep -u "$(id -u)" -f "$DAEMON_RE" >/dev/null 2>&1; }
unit_installed() { [ -f "$PLIST" ]; }

# Every paired account as all screens show it: id<TAB>shown name<TAB>note (shown = its
# Muse's name, numbered 1, 2, 3 when repeated, else the id; see config.display_names).
account_lines() {
    [ -x "$PY" ] || return 0
    MUSEGADGET_STATE_DIR="$STATE" "$PY" -m musegadget.transfer names --plain 2>/dev/null
}

# "小弟1（main） · 书房那台"
format_account() {
    local id="$1" shown="$2" note="$3" text
    if [ "$shown" = "$id" ] || [ -z "$shown" ]; then text="$id"; else text="$shown（$id）"; fi
    [ -n "$note" ] && text="$text · $note"
    printf '%s' "$text"
}

show_status() {
    if [ -f "$STATE/pairing.json" ]; then echo "  配对：    已配对"; else echo "  配对：    未配对"; fi
    local id shown note
    while IFS=$'\t' read -r id shown note; do
        [ -n "$id" ] && echo "  账号：    ${shown:-$id}${note:+ · $note}"
    done < <(account_lines)
    if unit_installed; then
        if launchctl print "$DOMAIN/$LABEL" >/dev/null 2>&1; then
            echo "  开机自启：已安装（已加载）"
        else
            echo "  开机自启：已安装（未加载）"
        fi
    else
        echo "  开机自启：未安装"
    fi
    if running; then echo "  守护进程：运行中"; else echo "  守护进程：未运行"; fi
}

stop_daemon() {
    if unit_installed; then launchctl bootout "$DOMAIN/$LABEL" 2>/dev/null; fi
    pkill -u "$(id -u)" -f "$DAEMON_RE" 2>/dev/null
    sleep 1
}

# 配对时把蓝牙从 BlueZ 手里借来，配完还回去。
# 配对：默认用 Mac 自带蓝牙（CoreBluetooth，不用 sudo）；MUSEGADGET_USB=1 时用 USB 适配器（要 sudo）。
pair() {
    ensure_deps || return
    echo ""
    echo "手机 Muse App - 添加设备 - 点 MuseGadget-XXXXXX。要求确认时在这里按回车。"
    echo "第一次会请求「蓝牙」权限，请允许。国内直连不通时，先选 14 填中转域名或代理，再来配对。"
    echo ""
    mkdir -p "$STATE"
    if [ "${MUSEGADGET_USB:-0}" = "1" ]; then
        local code=0
        echo "用 USB 蓝牙适配器配对（先执行过一次 sudo nvram bluetoothHostControllerSwitchBehavior=never）。"
        sudo MUSEGADGET_STATE_DIR="$STATE" "$PY" "$HERE/winpair.py" --random-addr "$@" || code=$?
        sudo chown -R "$(id -u):$(id -g)" "$STATE" 2>/dev/null
        return $code
    fi
    MUSEGADGET_STATE_DIR="$STATE" "$PY" "$HERE/macos/macpair.py" "$@"
}

install_autostart() {
    ensure_deps || return
    stop_daemon
    mkdir -p "$(dirname "$PLIST")" "$STATE"
    cat > "$PLIST" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>Label</key><string>$LABEL</string>
    <key>ProgramArguments</key>
    <array>
        <string>$PY</string>
        <string>$DAEMON</string>
        <string>--no-token-prompt</string>
    </array>
    <key>WorkingDirectory</key><string>$HERE</string>
    <key>EnvironmentVariables</key>
    <dict>
        <key>MUSEGADGET_STATE_DIR</key><string>$STATE</string>
    </dict>
    <key>RunAtLoad</key><true/>
    <key>KeepAlive</key><dict><key>SuccessfulExit</key><false/></dict>
    <key>ThrottleInterval</key><integer>60</integer>
    <key>ProcessType</key><string>Interactive</string>
    <key>StandardOutPath</key><string>$STATE/launchd.log</string>
    <key>StandardErrorPath</key><string>$STATE/launchd.log</string>
</dict>
</plist>
EOF
    launchctl bootout "$DOMAIN/$LABEL" 2>/dev/null
    launchctl bootstrap "$DOMAIN" "$PLIST" || {
        echo "launchd 加载失败。看：launchctl print $DOMAIN/$LABEL"
        return
    }
    echo "已安装并启动，登录 Mac 后自动运行（launchd 用户代理）。"
    echo "第一次会弹出「辅助功能」「录屏」权限请求，允许后选 9 两次重启。"
}

uninstall_autostart() {
    if ! unit_installed; then echo "没有安装开机自启。"; return; fi
    launchctl bootout "$DOMAIN/$LABEL" 2>/dev/null
    rm -f "$PLIST"
    echo "已卸载。"
}

toggle_daemon() {
    if running; then
        stop_daemon
        if running; then echo "没停掉，看 ps 里的 windaemon.py。"; else echo "已停止。"; fi
        return
    fi
    ensure_deps || return
    if unit_installed; then
        launchctl bootstrap "$DOMAIN" "$PLIST" 2>/dev/null || launchctl kickstart -k "$DOMAIN/$LABEL"
    else
        mkdir -p "$STATE"
        nohup "$PY" "$DAEMON" --no-token-prompt >/dev/null 2>&1 &
        disown
    fi
    echo "已在后台启动，几秒后上线。再选 9 停止，选 12 看日志。"
}

set_primary() {
    local names=() shown=() n now id label note
    while IFS=$'\t' read -r id label note; do
        [ -n "$id" ] && names+=("$id") && shown+=("$(format_account "$id" "$label" "$note")")
    done < <(account_lines)
    if [ "${#names[@]}" -eq 0 ]; then
        [ -f "$STATE/pairing.json" ] && names+=("main") && shown+=("main")
        if [ -d "$STATE/accounts" ]; then
            for dir in "$STATE"/accounts/*/; do
                [ -f "$dir/pairing.json" ] && names+=("$(basename "$dir")") && shown+=("$(basename "$dir")")
            done
        fi
    fi
    if [ "${#names[@]}" -lt 2 ]; then echo "只有一个账号，不用设主账号。"; return; fi
    now="$(cat "$STATE/primary.txt" 2>/dev/null | tr -d '[:space:]')"
    [ -z "$now" ] && now="${names[0]}"
    for i in "${!names[@]}"; do
        mark=""; [ "${names[$i]}" = "$now" ] && mark="  （当前主账号）"
        echo "  $((i + 1))  ${shown[$i]}$mark"
    done
    read -r -p "选哪个当主账号？输入数字后回车：" n
    if ! [[ "$n" =~ ^[0-9]+$ ]] || [ "$n" -lt 1 ] || [ "$n" -gt "${#names[@]}" ]; then
        echo "已取消。"; return
    fi
    printf '%s\n' "${names[$((n - 1))]}" > "$STATE/primary.txt"
    echo "主账号改成 ${shown[$((n - 1))]}，守护进程在运行的话几秒内生效，不用重启。"
}

set_note() {
    local ids=() labels=() notes=() id label note n pick=0 text
    while IFS=$'\t' read -r id label note; do
        [ -n "$id" ] && ids+=("$id") && labels+=("$label") && notes+=("$note")
    done < <(account_lines)
    if [ "${#ids[@]}" -eq 0 ]; then echo "还没有配对的账号（先选 1 配对，或选 3 导入）。"; return; fi
    if [ "${#ids[@]}" -gt 1 ]; then
        for i in "${!ids[@]}"; do echo "  $((i + 1))  $(format_account "${ids[$i]}" "${labels[$i]}" "${notes[$i]}")"; done
        read -r -p "给哪个账号写备注？输入数字后回车：" n
        if ! [[ "$n" =~ ^[0-9]+$ ]] || [ "$n" -lt 1 ] || [ "$n" -gt "${#ids[@]}" ]; then echo "已取消。"; return; fi
        pick=$((n - 1))
    fi
    read -r -p "${labels[$pick]} 的备注，现在是 ${notes[$pick]:-（无）}（最多 32 字；直接回车 = 不变，输入 - = 删除）：" text
    [ -z "$text" ] && { echo "没有改。"; return; }
    [ "$text" = "-" ] && text=""
    if MUSEGADGET_STATE_DIR="$STATE" "$PY" -m musegadget.transfer --account "${ids[$pick]}" note --text "$text" >/dev/null; then
        echo "已保存，守护进程在运行的话几秒内显示。"
    else
        echo "没保存：备注最多 32 字，不能有控制字符。"
    fi
}

# 选一个账号：已有账号的编号，或新账号名字。结果放 $ACCOUNT。
pick_account() {
    local ids=() labels=() notes=() id label note n
    ACCOUNT=""
    while IFS=$'\t' read -r id label note; do
        [ -n "$id" ] && ids+=("$id") && labels+=("$label") && notes+=("$note")
    done < <(account_lines)
    if [ "${#ids[@]}" -eq 0 ] && [ "$1" = "import" ]; then ACCOUNT="main"; return 0; fi
    if [ "${#ids[@]}" -eq 0 ]; then echo "还没有配对的账号。"; return 1; fi
    for i in "${!ids[@]}"; do echo "  $((i + 1))  $(format_account "${ids[$i]}" "${labels[$i]}" "${notes[$i]}")"; done
    if [ "$1" = "import" ]; then
        read -r -p "导入到哪个账号？输入数字，或输入新账号名字（字母、数字、- 或 _）：" n
    else
        if [ "${#ids[@]}" -eq 1 ]; then ACCOUNT="${ids[0]}"; return 0; fi
        read -r -p "导出哪个账号？输入数字后回车：" n
    fi
    if [[ "$n" =~ ^[0-9]+$ ]] && [ "$n" -ge 1 ] && [ "$n" -le "${#ids[@]}" ]; then
        ACCOUNT="${ids[$((n - 1))]}"; return 0
    fi
    if [ "$1" = "import" ] && [[ "$n" =~ ^[A-Za-z0-9_-]{1,32}$ ]]; then ACCOUNT="$n"; return 0; fi
    echo "已取消。"; return 1
}

import_error_text() {
    case "$1" in
        *"already paired"*) echo "这个账号已经配了另一个 Muse，不能覆盖。请导入到新账号名字。" ;;
        *"newer tokens"*) echo "这台电脑上这份配对比要导入的更新，没有用旧的覆盖。" ;;
        *"not a pairing"*) echo "内容不是 pairing.json 也不是 SDK token，检查是否复制完整。" ;;
        *) echo "导入失败：$1" ;;
    esac
}

# 导入别的电脑 / 手机导出的 pairing.json 和 sdk_token：给文件路径，或直接粘贴内容。
import_pairing() {
    ensure_deps || return
    pick_account import || return
    local tmp files=() how path line result err
    tmp="$(mktemp -d)"
    echo ""
    echo "  1  粘贴内容（pairing.json 的全部内容，或 SDK token）"
    echo "  2  输入文件路径"
    read -r -p "选哪种？" how
    if [ "$how" = "2" ]; then
        echo "输入文件路径，一行一个（可以把文件拖进终端），输完空行回车："
        while IFS= read -r path; do
            [ -z "$path" ] && break
            path="${path#\'}"; path="${path%\'}"; path="${path#\"}"; path="${path%\"}"
            if [ -f "$path" ]; then files+=("$path"); else echo "  找不到：$path"; fi
        done
    else
        local n=0
        while true; do
            n=$((n + 1))
            echo "粘贴第 $n 份内容（pairing.json 或 SDK token），粘完在新的一行输入 END 回车："
            : > "$tmp/$n"
            while IFS= read -r line; do
                [ "$line" = "END" ] && break
                printf '%s\n' "$line" >> "$tmp/$n"
            done
            [ -s "$tmp/$n" ] && files+=("$tmp/$n")
            read -r -p "还要粘贴另一份吗（token 和 pairing.json 各一份）？[y/N] " line
            [[ "$line" =~ ^[Yy] ]] || break
        done
    fi
    if [ "${#files[@]}" -eq 0 ]; then echo "没有可导入的内容。"; rm -rf "$tmp"; return; fi
    result="$(MUSEGADGET_STATE_DIR="$STATE" "$PY" -m musegadget.transfer --account "$ACCOUNT" import "${files[@]}" 2>&1)"
    local ok=$?
    rm -rf "$tmp"
    if [ $ok -ne 0 ]; then
        err="$(printf '%s' "$result" | "$PY" -c 'import json,sys
try: print(json.loads(sys.stdin.read().splitlines()[-1]).get("error",""))
except Exception: print("")' 2>/dev/null)"
        import_error_text "${err:-$result}"
        return
    fi
    echo "已导入到账号 $ACCOUNT。"
    [ -f "$(account_state_dir "$ACCOUNT")/sdk_token" ] || echo "还缺 SDK token：再选一次 3，把 token 也粘进来。"
    echo "导入后请在原来的设备上停用这个账号（同一份配对只能一台设备在线）。"
    if running; then
        stop_daemon; toggle_daemon >/dev/null; echo "已重启守护进程，几秒后上线。"
    else
        echo "选 9 后台启动，或选 10 安装开机自启。"
    fi
}

account_state_dir() {
    if [ "$1" = "main" ]; then echo "$STATE"; else echo "$STATE/accounts/$1"; fi
}

# 导出配对，拿到另一台电脑或手机上导入，不用重新配对。
export_pairing() {
    ensure_deps || return
    pick_account export || return
    local out="$STATE/export/$ACCOUNT" r1 r2
    mkdir -p "$out" && chmod 700 "$out"
    MUSEGADGET_STATE_DIR="$STATE" "$PY" -m musegadget.transfer --account "$ACCOUNT" export --kind pairing --out "$out/pairing.json" >/dev/null; r1=$?
    MUSEGADGET_STATE_DIR="$STATE" "$PY" -m musegadget.transfer --account "$ACCOUNT" export --kind token --out "$out/sdk_token" >/dev/null; r2=$?
    if [ $r1 -ne 0 ]; then echo "这个账号没有有效的配对，导出失败。"; return; fi
    chmod 600 "$out"/* 2>/dev/null
    echo "已导出到：$out"
    echo "  pairing.json$([ $r2 -eq 0 ] && echo " 和 sdk_token")"
    echo "里面是这个账号的登录凭据，像密码一样保管。在新设备导入后，记得在这台电脑停用它。"
}

restart_hint() {
    if running; then echo "选 9 停止再选 9 开启后生效。"; else echo "下次启动生效。"; fi
}

# 只改 Muse 里显示的名字（状态目录的 device.json），不改系统主机名。和 Windows 菜单 7 一样。
set_device_names() {
    ensure_deps || return
    local file="$STATE/device.json" now_name now_id now_model v_name v_id v_model
    now_name="$(dev_field display_name)"; now_id="$(dev_field model_id)"; now_model="$(dev_field model_name)"
    echo "只改 Muse 里显示的名字，不改系统主机名。直接回车 = 不变，输入 - = 恢复默认。"
    read -r -p "显示名称（中文可以，最多 64 字），现在是 ${now_name:-$(hostname)（默认）}：" v_name
    read -r -p "型号 ID（小写字母、数字、-），现在是 ${now_id:-muse-gadget-macos（默认）}：" v_id
    read -r -p "型号名称（只能英文，不能有引号和反斜杠），现在是 ${now_model:-Mac（默认）}：" v_model
    if MUSEGADGET_STATE_DIR="$STATE" V_NAME="$v_name" V_ID="$v_id" V_MODEL="$v_model" "$PY" -c '
import os, re, sys
from musegadget import config
now = config.load_json(config.DEVICE_FILE) or {}
now = {k: v for k, v in now.items() if k in config.DEVICE_KEYS and isinstance(v, str)}
rules = {"display_name": r"[^\x00-\x1f]{1,64}", "model_id": r"[a-z0-9-]{1,64}",
         "model_name": r"[ !#-\[\]-~]{1,128}"}
for key, env in (("display_name", "V_NAME"), ("model_id", "V_ID"), ("model_name", "V_MODEL")):
    value = os.environ.get(env, "").strip()
    if value == "-":
        now.pop(key, None)
    elif value:
        if not re.fullmatch(rules[key], value):
            sys.exit(2)
        now[key] = value
try:
    now = config.check_device(now)
except ValueError:
    sys.exit(2)
config.save_json(config.DEVICE_FILE, now)
'; then
        echo "已保存。$(restart_hint)"
    else
        echo "格式不对，没保存。"
    fi
}

dev_field() {
    [ -f "$STATE/device.json" ] || return 0
    "$PY" -c 'import json, sys
try: print(json.load(open(sys.argv[1], encoding="utf-8-sig")).get(sys.argv[2], ""))
except Exception: pass' "$STATE/device.json" "$1" 2>/dev/null
}

# 非注释的第一行（中转）或所有行（代理，用，连起来）。
route_lines() {
    [ -f "$1" ] || return 0
    grep -v '^[[:space:]]*#' "$1" | sed 's/^[[:space:]]*//; s/[[:space:]]*$//' | grep -v '^$' | {
        if [ "$2" = first ]; then head -n 1; else awk 'NR > 1 { printf "，" } { printf "%s", $0 } END { if (NR) print "" }'; fi
    }
}

# 代理 / 中转域名：程序目录的 proxy.txt、relay.txt（winpair.py 和 windaemon.py 从这里读）。
set_network_route() {
    local proxy_file="$HERE/proxy.txt" relay_file="$HERE/relay.txt" proxy_now relay_now which text checked
    proxy_now="$(route_lines "$proxy_file" all)"; relay_now="$(route_lines "$relay_file" first)"
    echo "  代理：${proxy_now:-（没设）}"
    echo "  中转：${relay_now:-（没设，直连官方）}"
    echo ""
    echo "  1  填中转域名（自备的 Cloudflare Worker，国内可代替代理）"
    echo "  2  填代理"
    read -r -p "选 1 或 2 后回车（直接回车 = 取消）：" which
    if [ "$which" = "1" ]; then
        ensure_deps || return
        echo "只填域名，例如 relay.example.com（可带 :端口），不要 https://。部署代码在程序目录 relay-worker 文件夹。"
        read -r -p "中转域名（直接回车 = 不变，输入 - = 删除、直连官方）：" text
        text="$(printf '%s' "$text" | sed 's/^[[:space:]]*//; s/[[:space:]]*$//')"
        [ -z "$text" ] && { echo "没有改。"; return; }
        if [ "$text" = "-" ]; then
            rm -f "$relay_file"
            echo "已删除中转，改回直连官方。"
        else
            checked="$(printf '%s' "$text" | "$PY" -c 'import sys
from musegadget import server_hosts as s
try: print(s.normalize_relay(sys.stdin.read().strip()))
except s.RelayError as e: print(e); sys.exit(2)')" || { echo "没保存：$checked"; return; }
            if [ -z "$checked" ]; then echo "没保存：中转域名是空的。"; return; fi
            printf '%s\n' "$checked" > "$relay_file"
            echo "已保存中转：$checked"
        fi
    elif [ "$which" = "2" ]; then
        echo "格式 http://地址:端口 或 socks5://用户名:密码@地址:端口。多条请直接编辑程序目录的 proxy.txt（一行一条，自动选最快）。"
        read -r -p "代理（直接回车 = 不变，输入 - = 删除）：" text
        text="$(printf '%s' "$text" | sed 's/^[[:space:]]*//; s/[[:space:]]*$//')"
        [ -z "$text" ] && { echo "没有改。"; return; }
        if [ "$text" = "-" ]; then
            rm -f "$proxy_file"
            echo "已删除代理。"
        elif ! [[ "$text" =~ ^(http|https|socks5h?)://[^[:space:]]+$ ]]; then
            echo "没保存：要以 http://、https:// 或 socks5:// 开头。"; return
        else
            printf '%s\n' "$text" > "$proxy_file"
            chmod 600 "$proxy_file" 2>/dev/null
            echo "已保存代理。"
        fi
    else
        echo "已取消。"; return
    fi
    if running; then echo "选 9 停止再选 9 开启后生效。"; else echo "下次启动生效；配对（选 1 或 2）也会用它。"; fi
}

run_item() {
    case "$1" in
        1) pair && echo "配对成功。接下来选 10 安装开机自启，或选 8 先手动启动。" ;;
        2) read -r -p "给这个账号起个名字（字母、数字、- 或 _，如 work）：" name
           if ! [[ "$name" =~ ^[A-Za-z0-9_-]{1,32}$ ]] || [ "$name" = "main" ]; then echo "名字不合规。"; return; fi
           echo "用另一个账号的手机 Muse App 添加设备，SDK token 填那个账号的。"
           pair --account "$name" && echo "配对成功。选 9 停止再选 9 开启后所有账号一起在线。" ;;
        3) import_pairing ;;
        4) export_pairing ;;
        5) set_primary ;;
        6) set_note ;;
        7) set_device_names ;;
        8) ensure_deps || return; stop_daemon
           echo "启动中，看到 registered with the Muse 即在线。Ctrl+C 停止。"
           "$PY" "$DAEMON" ;;
        9) toggle_daemon ;;
        10) install_autostart ;;
        11) uninstall_autostart ;;
        12) if [ -f "$LOG" ]; then tail -n 30 "$LOG"; else echo "还没有日志（守护进程运行后才有）：$LOG"; fi ;;
        13) ensure_deps || return
            MUSEGADGET_STATE_DIR="$STATE" "$PY" -m musegadget.chatview ;;
        14) set_network_route ;;
        15) mkdir -p "$COMMANDS"
            echo "自定义命令文件夹：$COMMANDS"
            echo "每个命令放一个 JSON 文件，文件名就是命令名，格式见 README。改完选 9 停止再选 9 开启才生效。" ;;
        18) ensure_deps || return
            MUSEGADGET_STATE_DIR="$STATE" "$PY" -m musegadget.options ;;
        *) echo "没有这个选项。" ;;
    esac
}

if [ $# -gt 0 ]; then
    run_item "$1"
    exit
fi

while true; do
    clear
    echo "=========================================="
    echo "  Muse Gadget macOS"
    echo "=========================================="
    show_status
    echo ""
    echo "【账号】"
    echo "  1  配对设备（只做一次）"
    echo "  2  再配对一个 Muse 账号（多账号控制这台电脑）"
    echo "  3  导入配对（粘贴或文件）"
    echo "  4  导出配对（搬到别的设备，不用重新配对）"
    echo "  5  设定主账号（多账号时，它随时能拿到控制权）"
    echo "  6  给账号写备注（显示在账号名字旁边）"
    echo "  7  改设备名称（Muse 里显示的名字）"
    echo "【运行】"
    echo "  8  启动（当前窗口，Ctrl+C 停止）"
    if running; then echo "  9  停止守护进程（开关）"; else echo "  9  后台启动守护进程（开关）"; fi
    echo " 10  安装开机自启（登录后自动运行，launchd）"
    echo " 11  卸载开机自启"
    echo " 12  查看最近日志"
    echo " 13  对话（账号之间互发的消息）"
    echo "【设置】"
    echo " 14  网络：代理 / 中转域名"
    echo " 15  自定义命令文件夹"
    echo " 18  操作提示：屏幕浮层 / 平滑鼠标 / 操作反馈发到聊天"
    echo "  0  退出"
    echo ""
    read -r -p "请输入数字后回车：" pick
    [ "$pick" = "0" ] && break
    run_item "$pick"
    read -r -p $'\n按回车返回菜单' _
done
