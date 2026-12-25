#!/usr/bin/env bash
# Muse Gadget Linux 菜单：配对、启动、开机自启、开关、日志、多账号、导入导出配对。
# ./muse-gadget.sh <数字> 直接执行某一项。和官方一样以 root 运行。
set -u
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$HERE" || exit 1
STATE="${MUSEGADGET_STATE_DIR:-/var/lib/muse-gadget}"
if [ "$(id -u)" -ne 0 ] && [ ! -w "$STATE" ]; then
    exec sudo MUSEGADGET_STATE_DIR="$STATE" bash "$HERE/muse-gadget.sh" "$@"
fi
LOG="$STATE/windaemon.log"
COMMANDS="${MUSEGADGET_COMMANDS_DIR:-$STATE/commands}"
UNIT=muse-gadget.service
UNIT_FILE="/etc/systemd/system/$UNIT"
VENV="$HERE/.venv"
PY="$VENV/bin/python"
DAEMON="$HERE/windaemon.py"

ensure_deps() {
    if ! command -v python3 >/dev/null 2>&1; then
        echo "没找到 python3。Ubuntu/Debian：apt install python3 python3-venv"
        return 1
    fi
    if [ ! -x "$PY" ]; then
        echo "正在建立 Python 环境..."
        python3 -m venv --system-site-packages "$VENV" || {
            echo "建环境失败。Ubuntu/Debian 先装：apt install python3-venv"
            return 1
        }
    fi
    if ! "$PY" -c "import cryptography, websockets, mss, PIL, numpy, python_socks" 2>/dev/null; then
        echo "正在安装依赖..."
        "$PY" -m pip install -q --disable-pip-version-check -r "$HERE/requirements.txt" || {
            echo "依赖安装失败，看上面的报错。"
            return 1
        }
    fi
}

running() { pgrep -u "$(id -u)" -f "$DAEMON" >/dev/null 2>&1; }
unit_installed() { [ -f "$UNIT_FILE" ]; }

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
        echo "  开机自启：已安装（$(systemctl is-enabled "$UNIT" 2>/dev/null || echo 未启用)）"
    else
        echo "  开机自启：未安装"
    fi
    if running; then echo "  守护进程：运行中"; else echo "  守护进程：未运行"; fi
}

stop_daemon() {
    if unit_installed; then systemctl stop "$UNIT" 2>/dev/null; fi
    pkill -u "$(id -u)" -f "$DAEMON" 2>/dev/null
    sleep 1
}

# 配对时把蓝牙从 BlueZ 手里借来，配完还回去。
pair() {
    ensure_deps || return
    echo ""
    echo "手机 Muse App - 添加设备 - 点 MuseGadget-XXXXXX。要求确认时在这里按回车。"
    echo "需要代理就写进同目录 proxy.txt（http://地址:端口 或 socks5://用户名:密码@地址:端口，可多行）。"
    echo ""
    MUSEGADGET_STATE_DIR="$STATE" "$PY" "$HERE/winpair.py" --random-addr "$@"
}

install_autostart() {
    ensure_deps || return
    stop_daemon
    mkdir -p "$(dirname "$UNIT_FILE")"
    cat > "$UNIT_FILE" <<EOF
[Unit]
Description=Muse Gadget daemon
After=network-online.target
Wants=network-online.target

[Service]
ExecStart="$PY" "$DAEMON" --no-token-prompt
WorkingDirectory=$HERE
Environment="MUSEGADGET_STATE_DIR=$STATE"
Restart=on-failure
RestartSec=60
# device.update's helper must outlive the old daemon to start the new one.
KillMode=process

[Install]
WantedBy=multi-user.target
EOF
    systemctl daemon-reload && systemctl enable --now "$UNIT" || {
        echo "systemd 服务启动失败。看：systemctl status $UNIT"
        return
    }
    echo "已安装并启动，开机不用登录就运行。"
}

uninstall_autostart() {
    if ! unit_installed; then echo "没有安装开机自启。"; return; fi
    systemctl disable --now "$UNIT" 2>/dev/null
    rm -f "$UNIT_FILE"
    systemctl daemon-reload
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
        systemctl start "$UNIT"
    else
        mkdir -p "$STATE"
        nohup "$PY" "$DAEMON" --no-token-prompt >/dev/null 2>&1 &
        disown
    fi
    echo "已在后台启动，几秒后上线。再选 5 停止，选 6 看日志。"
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
    if [ "${#ids[@]}" -eq 0 ]; then echo "还没有配对的账号（或依赖没装好，先选 1）。"; return; fi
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
    [ -f "$(account_state_dir "$ACCOUNT")/sdk_token" ] || echo "还缺 SDK token：再选一次导入，把 token 也粘进来。"
    echo "导入后请在原来的设备上停用这个账号（同一份配对只能一台设备在线）。"
    if running; then
        stop_daemon; toggle_daemon >/dev/null; echo "已重启守护进程，几秒后上线。"
    else
        echo "选 5 后台启动，或选 3 安装开机自启。"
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

run_item() {
    case "$1" in
        1) pair && echo "配对成功。接下来选 3 安装开机自启，或选 2 先手动启动。" ;;
        2) ensure_deps || return; stop_daemon
           echo "启动中，看到 registered with the Muse 即在线。Ctrl+C 停止。"
           "$PY" "$DAEMON" ;;
        3) install_autostart ;;
        4) uninstall_autostart ;;
        5) toggle_daemon ;;
        6) if [ -f "$LOG" ]; then tail -n 30 "$LOG"; else echo "还没有日志（守护进程运行后才有）：$LOG"; fi ;;
        7) mkdir -p "$COMMANDS"
           echo "自定义命令文件夹：$COMMANDS"
           echo "每个命令放一个 JSON 文件，文件名就是命令名，格式见 README。改完选 5 停止再选 5 开启才生效。" ;;
        8) read -r -p "给这个账号起个名字（字母、数字、- 或 _，如 work）：" name
           if ! [[ "$name" =~ ^[A-Za-z0-9_-]{1,32}$ ]] || [ "$name" = "main" ]; then echo "名字不合规。"; return; fi
           echo "用另一个账号的手机 Muse App 添加设备，SDK token 填那个账号的。"
           pair --account "$name" && echo "配对成功。选 5 停止再选 5 开启后所有账号一起在线。" ;;
        9) set_primary ;;
        10) set_note ;;
        11) if [ -x "$PY" ]; then MUSEGADGET_STATE_DIR="$STATE" "$PY" -m musegadget.chatview
            else echo "还没装依赖：先选 2 或 3 启动一次。"; fi ;;
        12) import_pairing ;;
        13) export_pairing ;;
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
    echo "  Muse Gadget Linux"
    echo "=========================================="
    show_status
    echo ""
    echo "  1  配对设备（只做一次）"
    echo "  2  启动（当前窗口，Ctrl+C 停止）"
    echo "  3  安装开机自启（systemd 服务）"
    echo "  4  卸载开机自启"
    if running; then echo "  5  停止守护进程（开关）"; else echo "  5  后台启动守护进程（开关）"; fi
    echo "  6  查看最近日志"
    echo "  7  自定义命令文件夹"
    echo "  8  再配对一个 Muse 账号（多账号控制这台电脑）"
    echo "  9  设定主账号（多账号时，它随时能拿到控制权）"
    echo " 10  给账号写备注（显示在账号名字旁边）"
    echo " 11  对话（账号之间互发的消息，像群聊一样看）"
    echo " 12  导入配对（别的电脑 / 手机导出的，可直接粘贴）"
    echo " 13  导出配对（搬到别的设备，不用重新配对）"
    echo "  0  退出"
    echo ""
    read -r -p "请输入数字后回车：" pick
    [ "$pick" = "0" ] && break
    run_item "$pick"
    read -r -p $'\n按回车返回菜单' _
done
