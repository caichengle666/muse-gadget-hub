#!/usr/bin/env bash
# Muse Gadget Linux 菜单：配对、启动、开机自启、开关、日志、多账号。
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

show_status() {
    if [ -f "$STATE/pairing.json" ]; then echo "  配对：    已配对"; else echo "  配对：    未配对"; fi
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
    local names=() n now
    [ -f "$STATE/pairing.json" ] && names+=("main")
    if [ -d "$STATE/accounts" ]; then
        for dir in "$STATE"/accounts/*/; do
            [ -f "$dir/pairing.json" ] && names+=("$(basename "$dir")")
        done
    fi
    if [ "${#names[@]}" -lt 2 ]; then echo "只有一个账号，不用设主账号。"; return; fi
    now="$(cat "$STATE/primary.txt" 2>/dev/null | tr -d '[:space:]')"
    [ -z "$now" ] && now="${names[0]}"
    for i in "${!names[@]}"; do
        mark=""; [ "${names[$i]}" = "$now" ] && mark="  （当前主账号）"
        echo "  $((i + 1))  ${names[$i]}$mark"
    done
    read -r -p "选哪个当主账号？输入数字后回车：" n
    if ! [[ "$n" =~ ^[0-9]+$ ]] || [ "$n" -lt 1 ] || [ "$n" -gt "${#names[@]}" ]; then
        echo "已取消。"; return
    fi
    printf '%s\n' "${names[$((n - 1))]}" > "$STATE/primary.txt"
    echo "主账号改成 ${names[$((n - 1))]}，守护进程在运行的话几秒内生效，不用重启。"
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
    echo "  0  退出"
    echo ""
    read -r -p "请输入数字后回车：" pick
    [ "$pick" = "0" ] && break
    run_item "$pick"
    read -r -p $'\n按回车返回菜单' _
done
