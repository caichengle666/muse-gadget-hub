#!/usr/bin/env bash
# Muse Gadget Linux 图形界面（GTK 3 控制窗口）：状态、账号、运行、权限、设置、日志与文件。
# 以桌面用户运行（不要 sudo）；读写 /var/lib/muse-gadget 和启停服务时弹出一次管理员授权（pkexec）。
#   bash linux/muse-gadget-gui.sh                    打开窗口（第一次会建 .venv、装依赖，和菜单一样）
#   bash linux/muse-gadget-gui.sh --install-desktop  在应用菜单里加「Muse Gadget」（只为当前用户）
# 数字菜单仍是 ./muse-gadget.sh；两者用同一份状态目录，可以混用。
set -u
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
VENV="$HERE/.venv"
PY="$VENV/bin/python"
APP="$HERE/linux/app/main.py"

msg() {
    echo "$*" >&2
    if [ ! -t 2 ] && command -v notify-send >/dev/null 2>&1; then notify-send "Muse Gadget" "$*" 2>/dev/null || true; fi
}

gi_hint() {
    msg "需要 GTK 3 的 Python 绑定（PyGObject）。Ubuntu/Debian：sudo apt install python3-gi gir1.2-gtk-3.0　Fedora：sudo dnf install python3-gobject gtk3"
}

# 程序目录不归当前用户（如 /opt/muse-gadget，安装脚本以 root 装的）时，经管理员授权执行。
as_owner() {
    if [ -w "$HERE" ] || [ "$(id -u)" -eq 0 ]; then "$@"
    elif command -v pkexec >/dev/null 2>&1; then pkexec "$@"
    else sudo "$@"; fi
}

has_gi() { "$1" -c "import gi; gi.require_version('Gtk', '3.0'); from gi.repository import Gtk" >/dev/null 2>&1; }

# 和 muse-gadget.sh 的 ensure_deps 一样：.venv（带系统包，PyGObject 来自系统）+ requirements.txt。
ensure_deps() {
    local py3
    py3="$(command -v python3 2>/dev/null)" || { msg "没找到 python3。Ubuntu/Debian：sudo apt install python3 python3-venv"; return 1; }
    if [ ! -x "$PY" ]; then
        echo "正在建立 Python 环境..."
        as_owner "$py3" -m venv --system-site-packages "$VENV" || {
            msg "建环境失败。Ubuntu/Debian 先装：sudo apt install python3-venv"
            return 1
        }
    fi
    if ! "$PY" -c "import cryptography, websockets, mss, PIL, numpy, python_socks" 2>/dev/null; then
        echo "正在安装依赖..."
        as_owner "$PY" -m pip install -q --disable-pip-version-check -r "$HERE/requirements.txt" || {
            msg "依赖安装失败（配对和守护进程要用）。窗口照样打开，稍后可在终端运行 ./muse-gadget.sh 重试。"
        }
    fi
    return 0
}

install_desktop() {
    local dir="${XDG_DATA_HOME:-$HOME/.local/share}/applications" exe
    exe="$HERE/linux/muse-gadget-gui.sh"
    mkdir -p "$dir" || return 1
    sed "s#@DIR@#$HERE#g" "$HERE/linux/muse-gadget.desktop" > "$dir/muse-gadget.desktop" || return 1
    chmod 644 "$dir/muse-gadget.desktop"
    chmod +x "$exe" 2>/dev/null || true
    echo "已加到应用菜单：$dir/muse-gadget.desktop"
}

if [ "${1:-}" = "--install-desktop" ]; then
    install_desktop
    exit
fi
if [ "$(id -u)" -eq 0 ] && [ -n "${SUDO_USER:-}" ]; then
    echo "提示：图形界面请直接以桌面用户运行（不要 sudo），需要 root 的操作会弹出授权。"
fi

ensure_deps || exit 1
GUIPY=""
for candidate in "$PY" /usr/bin/python3 "$(command -v python3 2>/dev/null)"; do
    if [ -n "$candidate" ] && [ -x "$candidate" ] && has_gi "$candidate"; then GUIPY="$candidate"; break; fi
done
if [ -z "$GUIPY" ]; then
    gi_hint
    exit 1
fi
exec "$GUIPY" "$APP" "$@"
