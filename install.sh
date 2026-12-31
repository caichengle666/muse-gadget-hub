#!/usr/bin/env bash
# Muse Gadget Linux 一键安装 / 更新：
#   curl -fsSL https://raw.githubusercontent.com/caichengle666/muse-gadget-hub/main/install.sh | bash
# 不问问题、全用默认值：
#   curl -fsSL .../install.sh | bash -s -- -y
# 选项（也可用环境变量）：
#   -y, --yes          全部用默认值，不提问              MUSEGADGET_YES=1
#   -d, --dir 目录     安装目录                           MUSEGADGET_DIR=目录
#                      不指定时：已经装过的（正在运行的守护进程、systemd 服务、
#                      muse-gadget 命令指向的目录）原地更新；新机器默认 /opt/muse-gadget
#   --version 标签     安装指定版本，如 v0.2.15           MUSEGADGET_VERSION=v0.2.15
#   --no-menu          装完不打开菜单                     MUSEGADGET_NO_MENU=1
#   --no-launcher      不建 /usr/local/bin/muse-gadget    MUSEGADGET_NO_LAUNCHER=1
#   （有桌面的电脑会在应用菜单加「Muse Gadget」图形界面；不要：MUSEGADGET_NO_DESKTOP=1）
# 配对数据在 /var/lib/muse-gadget，安装和更新都不会动它。
# 整个脚本包在 main 里，下载不完整时什么也不会执行。

main() {
    set -euo pipefail

    local REPO="${MUSEGADGET_REPO:-caichengle666/muse-gadget-hub}"
    local ASSET="muse-gadget-linux.zip"
    local DEFAULT_DIR="${MUSEGADGET_DEFAULT_DIR:-/opt/muse-gadget}"
    local LAUNCHER="${MUSEGADGET_LAUNCHER:-/usr/local/bin/muse-gadget}"
    UNIT_FILE="${MUSEGADGET_UNIT_FILE:-/etc/systemd/system/muse-gadget.service}"
    local MARK="# muse-gadget launcher (install.sh)"
    local YES="${MUSEGADGET_YES:-}"
    local DIR="${MUSEGADGET_DIR:-}"
    local VERSION="${MUSEGADGET_VERSION:-}"
    local NO_MENU="${MUSEGADGET_NO_MENU:-}"
    local NO_LAUNCHER="${MUSEGADGET_NO_LAUNCHER:-}"

    while [ $# -gt 0 ]; do
        case "$1" in
            -y|--yes) YES=1 ;;
            -d|--dir) [ $# -ge 2 ] || die "--dir 后面要写目录"; DIR="$2"; shift ;;
            --dir=*) DIR="${1#--dir=}" ;;
            --version) [ $# -ge 2 ] || die "--version 后面要写版本，如 v0.2.15"; VERSION="$2"; shift ;;
            --version=*) VERSION="${1#--version=}" ;;
            --no-menu) NO_MENU=1 ;;
            --no-launcher) NO_LAUNCHER=1 ;;
            -h|--help) sed -n '2,15p' "${BASH_SOURCE[0]:-/dev/null}" 2>/dev/null || true
                       echo "用法：install.sh [-y] [--dir 目录] [--version 标签] [--no-menu] [--no-launcher]"; return 0 ;;
            *) die "不认识的参数：$1（用 --help 看用法）" ;;
        esac
        shift
    done

    # Test hook: print what an existing-install search finds ("dir<TAB>source" lines), nothing else.
    if [ -n "${MUSEGADGET_DETECT_ONLY:-}" ]; then
        find_installs "$DEFAULT_DIR" "$LAUNCHER"
        return 0
    fi

    # 管道运行时标准输入是脚本本身，提问只能从终端（/dev/tty）读。
    TTY=""
    if [ -z "$YES" ] && { : </dev/tty; } 2>/dev/null; then TTY=/dev/tty; fi
    if [ -z "$YES" ] && [ -z "$TTY" ]; then
        say "没有可交互的终端，全部使用默认值。"
        YES=1
    fi

    echo "=========================================="
    echo "  Muse Gadget Linux 一键安装"
    echo "=========================================="

    [ "$(uname -s)" = "Linux" ] || die "这个脚本只用于 Linux。Windows 请在 PowerShell 里运行：irm https://raw.githubusercontent.com/$REPO/main/install.ps1 | iex"
    SUDO=""
    [ "$(id -u)" -eq 0 ] || SUDO="sudo"

    local fetch
    if command -v curl >/dev/null 2>&1; then fetch=curl
    elif command -v wget >/dev/null 2>&1; then fetch=wget
    else die "需要 curl 或 wget 才能下载。"; fi

    # ---- 1. Python ----
    ensure_python

    # ---- 2. 安装目录 ----
    # 已经装过的就地更新（不管当初装在哪）；只有新机器才用默认目录或提问。--dir 优先。
    local detected=""
    if [ -z "$DIR" ]; then
        local found first_src
        found="$(find_installs "$DEFAULT_DIR" "$LAUNCHER")" || found=""
        if [ -n "$found" ]; then
            DIR="$(printf '%s\n' "$found" | sed -n 1p | cut -f1)"
            first_src="$(printf '%s\n' "$found" | sed -n 1p | cut -f2)"
            detected=1
            say "检测到已安装在 $DIR，将原地更新。"
            if [ "$(printf '%s\n' "$found" | wc -l)" -gt 1 ]; then
                say "（按 $(source_name "$first_src") 找到的这一份为准；另外还找到：）"
                printf '%s\n' "$found" | sed 1d | while IFS="$(printf '\t')" read -r d src; do
                    say "    $d（$(source_name "$src")）"
                done
                say "  要更新别的那份，请用 --dir 或 MUSEGADGET_DIR 指定。"
            fi
        fi
    fi
    if [ -z "$DIR" ]; then
        if [ -n "$YES" ]; then DIR="$DEFAULT_DIR"
        else
            local answer
            answer="$(ask "安装到哪个目录？直接回车用默认 [$DEFAULT_DIR]：")"
            DIR="${answer:-$DEFAULT_DIR}"
        fi
    fi
    # shellcheck disable=SC2088  # a literal ~ typed at the prompt
    case "$DIR" in "~") DIR="$HOME" ;; "~/"*) DIR="$HOME/${DIR#"~/"}" ;; esac
    case "$DIR" in /*) ;; *) DIR="$(pwd)/$DIR" ;; esac
    DIR="${DIR%/}"
    if [ -z "$DIR" ] || [ "$DIR" = "/" ]; then die "不能安装到根目录 /。"; fi

    # 目录（或最近一层已存在的上级）能写就不用 sudo。
    local probe="$DIR" AS=""
    while [ ! -e "$probe" ]; do probe="$(dirname "$probe")"; done
    if [ ! -w "$probe" ]; then
        [ -n "$SUDO" ] || die "$probe 不可写。"
        command -v sudo >/dev/null 2>&1 || die "$DIR 需要 root 权限才能写，但系统没有 sudo。请用 root 运行，或换一个目录（--dir ~/muse-gadget）。"
        AS="sudo"
        say "写入 $DIR 需要管理员权限，接下来可能会要求输入 sudo 密码。"
    fi

    local existing="" old_version=""
    if [ -n "$detected" ] || install_like "$DIR"; then
        existing=1
        [ -f "$DIR/musegadget/__init__.py" ] &&
            old_version="$(sed -n 's/^__version__ *= *"\([^"]*\)".*/\1/p' "$DIR/musegadget/__init__.py" | head -n1)"
        if [ -n "$detected" ]; then
            say "当前版本 ${old_version:-未知（旧的手动安装）}；配对、账号、自定义命令都在 /var/lib/muse-gadget，不受影响。"
        else
            say "$DIR 里已经装了 Muse Gadget ${old_version:+$old_version }，将就地更新（配对、账号、自定义命令都在 /var/lib/muse-gadget，不受影响）。"
        fi
    elif [ -d "$DIR" ] && [ -n "$(ls -A "$DIR" 2>/dev/null)" ]; then
        if [ -n "$YES" ]; then
            die "$DIR 已有其他文件，不是 Muse Gadget 的安装目录。请换一个空目录（--dir 或 MUSEGADGET_DIR）。"
        fi
        confirm "$DIR 已有其他文件，不像 Muse Gadget 的安装目录。仍然装到这里？[y/N]：" n ||
            die "已取消，什么都没改。"
    fi

    # ---- 3. 找版本并下载 ----
    WORK="$(mktemp -d "${TMPDIR:-/tmp}/muse-gadget-install.XXXXXX")"
    trap 'rm -rf "$WORK"' EXIT
    say "正在查找最新版本..."
    local info tag url digest
    info="$(find_release "$fetch" "$REPO" "$ASSET" "$VERSION")" || die "找不到可下载的 $ASSET。请检查网络，或稍后再试。"
    tag="$(printf '%s\n' "$info" | sed -n 1p)"
    url="$(printf '%s\n' "$info" | sed -n 2p)"
    digest="$(printf '%s\n' "$info" | sed -n 3p)"
    if [ -n "$existing" ] && [ -n "$old_version" ] && [ "v$old_version" = "$tag" ]; then
        say "已经是最新版 $tag，重新安装一遍（修复缺失或损坏的文件）。"
    fi
    if [ "$tag" = latest ]; then say "GitHub API 暂时连不上（可能是访问次数限制），直接下载最新版，跳过校验..."
    else say "下载 $tag ..."; fi
    download "$fetch" "$url" "$WORK/$ASSET" || die "下载失败：$url"
    if [ -n "$digest" ]; then
        local got
        got="$(python3 -c 'import hashlib,sys; print(hashlib.sha256(open(sys.argv[1],"rb").read()).hexdigest())' "$WORK/$ASSET")"
        [ "$got" = "$digest" ] || die "下载的文件校验不对（sha256 不符），已停止。请重试。"
        say "校验通过。"
    fi

    # ---- 4. 解压到临时目录并检查 ----
    mkdir -p "$WORK/new"
    python3 - "$WORK/$ASSET" "$WORK/new" <<'PY' || die "压缩包有问题，已停止，什么都没改。"
import os, sys, zipfile
src, dst = sys.argv[1], sys.argv[2]
keep = {"proxy.txt", "relay.txt"}        # the owner's files: never written (as musegadget.updater)
with zipfile.ZipFile(src) as z:
    names = []
    for info in z.infolist():
        name = info.filename.replace("\\", "/")
        if info.is_dir():
            continue
        parts = name.split("/")
        if name.startswith("/") or ".." in parts or ":" in parts[0]:
            sys.exit("unsafe path in zip: " + name)
        if parts[-1] in keep:
            continue
        z.extract(info, dst)
        if (info.external_attr >> 16) & 0o111:
            os.chmod(os.path.join(dst, name), 0o755)
        names.append(name)
for needed in ("windaemon.py", "musegadget/__init__.py", "muse-gadget.sh", "requirements.txt"):
    if needed not in names:
        sys.exit("missing " + needed)
PY
    local new_version
    new_version="$(sed -n 's/^__version__ *= *"\([^"]*\)".*/\1/p' "$WORK/new/musegadget/__init__.py" | head -n1)"
    [ -z "$new_version" ] || tag="v$new_version"

    # ---- 5. 停掉正在运行的守护进程 ----
    local unit=muse-gadget.service was_active=""
    if [ -n "$existing" ]; then
        if command -v systemctl >/dev/null 2>&1 && systemctl is-active --quiet "$unit" 2>/dev/null; then
            was_active=1
            say "先停止开机自启服务 $unit ..."
            $SUDO systemctl stop "$unit" || say "服务没停下来，继续更新文件。"
        fi
        # Exact pids from /proc (pkill -f would also hit any shell whose command line names the folder).
        local pids pid
        pids="$(daemon_pids "$DIR")"
        if [ -n "$pids" ]; then
            say "先停止正在运行的守护进程..."
            for pid in $pids; do
                kill "$pid" 2>/dev/null || { [ -n "$SUDO" ] && sudo kill "$pid" 2>/dev/null; } || true
            done
            sleep 1
            [ -n "$was_active" ] || say "之前手动运行的守护进程已停止，请在菜单里重新启动它（选 10 开机自启也行），新版本才生效。"
        fi
    fi

    # ---- 6. 复制文件（只清理程序自己目录里多出来的旧文件） ----
    local old_req=""
    [ -f "$DIR/requirements.txt" ] && old_req="$(cat "$DIR/requirements.txt")"
    $AS mkdir -p "$DIR"
    if [ -n "$existing" ]; then
        local d rel
        for d in musegadget tests; do
            [ -d "$DIR/$d" ] || continue
            while IFS= read -r -d '' rel; do
                rel="${rel#"$DIR/"}"
                [ -e "$WORK/new/$rel" ] || $AS rm -f "$DIR/$rel"
            done < <(find "$DIR/$d" -type f -not -path '*/__pycache__/*' -print0)
        done
    fi
    $AS cp -R "$WORK/new/." "$DIR/" || die "复制文件到 $DIR 失败。"
    $AS chmod 755 "$DIR/muse-gadget.sh" 2>/dev/null || true
    say "文件已装到 $DIR（版本 $tag）。"

    # 依赖变了而且已经有环境：照新的 requirements.txt 补装（没有环境时，菜单第一次用会自己装）。
    if [ -n "$existing" ] && [ -x "$DIR/.venv/bin/python" ] && [ "$old_req" != "$(cat "$DIR/requirements.txt")" ]; then
        say "依赖有变化，正在更新 Python 依赖..."
        $AS "$DIR/.venv/bin/python" -m pip install -q --disable-pip-version-check -r "$DIR/requirements.txt" ||
            say "依赖更新失败，稍后在菜单里启动时会再试。"
    fi

    if [ -n "$was_active" ]; then
        if $SUDO systemctl start "$unit"; then say "开机自启服务已重新启动。"
        else say "服务没能启动，看：systemctl status $unit"; fi
    fi

    # ---- 7. muse-gadget 命令 ----
    if [ -z "$NO_LAUNCHER" ]; then
        if [ -e "$LAUNCHER" ] && ! grep -qF "$MARK" "$LAUNCHER" 2>/dev/null; then
            say "$LAUNCHER 已被别的程序占用，跳过。"
        elif [ -e "$LAUNCHER" ] || [ -n "$YES" ] || confirm "建一个 muse-gadget 命令，以后在任何地方输入 muse-gadget 就能打开菜单？[Y/n]：" y; then
            local tmp="$WORK/launcher"
            printf '#!/bin/sh\n%s\nexec bash "%s/muse-gadget.sh" "$@"\n' "$MARK" "$DIR" > "$tmp"
            if { [ -w "$(dirname "$LAUNCHER")" ] && install -m 755 "$tmp" "$LAUNCHER"; } ||
               { [ -n "$SUDO" ] && command -v sudo >/dev/null 2>&1 && sudo install -m 755 "$tmp" "$LAUNCHER"; }; then
                say "已建好命令：muse-gadget"
            else
                say "没能写入 $LAUNCHER，跳过。"
            fi
        fi
    fi

    # ---- 7b. 应用菜单里的图形界面（linux/muse-gadget-gui.sh；没有桌面的服务器跳过） ----
    local apps="${MUSEGADGET_APPS_DIR:-/usr/share/applications}"
    if [ -z "${MUSEGADGET_NO_DESKTOP:-}" ] && [ -d "$apps" ] && [ -f "$DIR/linux/muse-gadget.desktop" ]; then
        $AS chmod 755 "$DIR/linux/muse-gadget-gui.sh" 2>/dev/null || true
        sed "s#@DIR@#$DIR#g" "$DIR/linux/muse-gadget.desktop" > "$WORK/muse-gadget.desktop"
        if { [ -w "$apps" ] && install -m 644 "$WORK/muse-gadget.desktop" "$apps/muse-gadget.desktop"; } ||
           { [ -n "$SUDO" ] && command -v sudo >/dev/null 2>&1 && sudo install -m 644 "$WORK/muse-gadget.desktop" "$apps/muse-gadget.desktop"; }; then
            say "已在应用菜单加上「Muse Gadget」图形界面（也可以运行 bash \"$DIR/linux/muse-gadget-gui.sh\"）。"
        fi
    fi

    echo ""
    say "安装完成。以后打开菜单：bash \"$DIR/muse-gadget.sh\"（建了命令的话直接输入 muse-gadget）"
    say "第一次使用：菜单里先选 1 配对，再选 10 开机自启（国内直连不通先选 14 设中转或代理）。"

    # ---- 8. 打开菜单 ----
    if [ -n "$NO_MENU" ] || [ -z "$TTY" ]; then
        return 0
    fi
    rm -rf "$WORK"; trap - EXIT
    say "正在打开菜单..."
    exec bash "$DIR/muse-gadget.sh" </dev/tty
}

say() { printf '%s\n' "$*"; }

# An install folder: windaemon.py plus the program's package, or the menu of an older manual install.
install_like() {
    [ -n "$1" ] && [ -f "$1/windaemon.py" ] &&
        { [ -d "$1/musegadget" ] || [ -f "$1/muse-gadget.sh" ] || [ -f "$1/Muse-Gadget.ps1" ]; }
}

source_name() {
    case "$1" in
        running) printf '正在运行的守护进程' ;;
        systemd) printf 'systemd 服务' ;;
        launcher) printf 'muse-gadget 命令' ;;
        *) printf '默认目录' ;;
    esac
}

# "pid<TAB>folder of its windaemon.py" for every running python daemon. A relative script path
# is placed with /proc/<pid>/cwd; a process whose cwd cannot be read (another user's) is skipped.
running_daemons() {
    local p pid arg first script cwd
    for p in /proc/[0-9]*; do
        pid="${p#/proc/}"
        [ -r "$p/cmdline" ] || continue
        first="" script=""
        while IFS= read -r -d '' arg; do
            [ -n "$first" ] || first="$arg"
            case "$arg" in windaemon.py|*/windaemon.py) script="$arg"; break ;; esac
        done <"$p/cmdline" 2>/dev/null || true
        [ -n "$script" ] || continue
        case "${first##*/}" in python*) ;; *) continue ;; esac
        case "$script" in
            /*) ;;
            *) cwd="$(readlink "$p/cwd" 2>/dev/null)" || continue
               [ -n "$cwd" ] || continue
               script="$cwd/$script" ;;
        esac
        printf '%s\t%s\n' "$pid" "$(dirname "$script")"
    done
}

# Pids of the daemons running from folder $1.
daemon_pids() {
    local want pid d
    want="$(canon_dir "$1")"
    running_daemons | while IFS="$(printf '\t')" read -r pid d; do
        [ "$(canon_dir "$d")" = "$want" ] && printf '%s\n' "$pid"
    done || true
    return 0
}

canon_dir() { (cd "$1" 2>/dev/null && pwd -P) || printf '%s' "${1%/}"; }

# The folder the systemd unit runs windaemon.py from (ExecStart, else WorkingDirectory).
unit_install_dir() {
    local unit="$1" wd exec script
    [ -f "$unit" ] || return 0
    wd="$(sed -n 's/^[[:space:]]*WorkingDirectory=-\{0,1\}//p' "$unit" | head -n1 | sed 's/^"\(.*\)"$/\1/')"
    exec="$(sed -n 's/^[[:space:]]*ExecStart=//p' "$unit" | head -n1)"
    script="$(printf '%s\n' "$exec" | sed -n 's/.*"\([^"]*windaemon\.py\)".*/\1/p')"
    [ -n "$script" ] || script="$(printf '%s\n' "$exec" | grep -o '[^[:space:]"=]*windaemon\.py' | head -n1)"
    case "$script" in
        /*) dirname "$script" ;;
        *) [ -z "$wd" ] || printf '%s\n' "$wd" ;;
    esac
    return 0
}

# The folder the muse-gadget command opens (the launcher install.sh writes, or a symlink).
launcher_install_dir() {
    local l="$1" target
    [ -e "$l" ] || return 0
    if [ -L "$l" ]; then
        target="$(readlink -f "$l" 2>/dev/null)" && [ -n "$target" ] && dirname "$target"
        return 0
    fi
    sed -n 's/^exec bash "\(.*\)\/muse-gadget\.sh".*/\1/p' "$l" 2>/dev/null | head -n1
    return 0
}

# Every distinct install, most telling first: running daemon, systemd unit, launcher, default
# folder. Prints "dir<TAB>source" lines; never fails.
find_installs() {
    local default="$1" launcher="$2" seen="" d c src pid
    {
        running_daemons | while IFS="$(printf '\t')" read -r pid d; do printf 'running\t%s\n' "$d"; done || true
        unit_install_dir "$UNIT_FILE" | sed 's/^/systemd\t/'
        launcher_install_dir "$launcher" | sed 's/^/launcher\t/'
        printf 'default\t%s\n' "$default"
    } | while IFS="$(printf '\t')" read -r src d; do
        [ -n "$d" ] || continue
        c="$(canon_dir "$d")"
        case "$seen" in *"|$c|"*) continue ;; esac
        seen="$seen|$c|"
        install_like "$c" && printf '%s\t%s\n' "$c" "$src"
    done || true
    return 0
}
die() { printf '\n错误：%s\n' "$*" >&2; exit 1; }

# One line from the terminal; prompt on stderr so $(ask ...) captures only the answer.
ask() {
    local reply=""
    printf '%s' "$1" >&2
    IFS= read -r reply <"$TTY" || true
    printf '%s' "$reply"
}

# confirm "问题 [y/N]：" n|y  -> 0 for yes. Default applies on Enter or without a terminal.
confirm() {
    local reply
    if [ -n "${YES:-}" ] || [ -z "${TTY:-}" ]; then [ "$2" = y ]; return; fi
    reply="$(ask "$1")"
    case "$reply" in
        [yY]|[yY][eE][sS]|是) return 0 ;;
        [nN]|[nN][oO]|否) return 1 ;;
        *) [ "$2" = y ] ;;
    esac
}

python_ok() {
    command -v python3 >/dev/null 2>&1 &&
        python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)' 2>/dev/null
}
venv_ok() { python3 -c 'import venv, ensurepip' >/dev/null 2>&1; }

ensure_python() {
    if python_ok && venv_ok; then return 0; fi
    local what="Python 3.10 以上和 venv"
    if command -v python3 >/dev/null 2>&1 && ! python_ok; then
        what="Python 3.10 以上（现在是 $(python3 -c 'import platform; print(platform.python_version())' 2>/dev/null || echo 未知版本)）"
    elif python_ok; then
        what="python3-venv（建 Python 环境要用）"
    fi
    say "缺少 $what。"
    if command -v apt-get >/dev/null 2>&1; then
        if confirm "用 apt 安装 python3 python3-venv？[Y/n]：" y; then
            $SUDO apt-get update -q || true
            $SUDO apt-get install -y python3 python3-venv || die "apt 安装失败，看上面的报错。"
        fi
    else
        say "请先用系统的包管理器安装，例如："
        say "  Fedora：sudo dnf install python3"
        say "  Arch：  sudo pacman -S python"
        say "  openSUSE：sudo zypper install python3"
    fi
    python_ok || die "没有可用的 Python 3.10 以上，装好后再运行这条安装命令。"
    venv_ok || die "Python 缺 venv 模块，装好（Debian/Ubuntu：apt install python3-venv）后再运行这条安装命令。"
}

download() {    # download curl|wget URL FILE
    if [ "$1" = curl ]; then curl -fL# --retry 3 --connect-timeout 20 -o "$3" "$2"
    else wget -q -O "$3" "$2"; fi
}

fetch_text() {  # fetch_text curl|wget URL
    local auth=()
    if [ -n "${MUSEGADGET_GITHUB_TOKEN:-}" ]; then   # optional, raises the API limit; never printed
        auth=(-H "Authorization: Bearer $MUSEGADGET_GITHUB_TOKEN")
    fi
    if [ "$1" = curl ]; then
        curl -fsSL --retry 2 --connect-timeout 20 -H "Accept: application/vnd.github+json" ${auth[@]+"${auth[@]}"} "$2"
    else
        wget -q -O - --header="Accept: application/vnd.github+json" \
            ${MUSEGADGET_GITHUB_TOKEN:+--header="Authorization: Bearer $MUSEGADGET_GITHUB_TOKEN"} "$2"
    fi
}

# Prints three lines: tag, download URL, sha256 (may be empty).
# The newest final release that has the asset (ios-v* and pre-releases are skipped);
# a pre-release only when no final release has it. If the API cannot be reached
# (rate limit), github.com's /releases/latest download link, unchecked.
find_release() {
    local fetch="$1" repo="$2" asset="$3" version="$4" json="" sums=""
    if [ -n "$version" ]; then
        case "$version" in v*|ios-*) ;; *) version="v$version" ;; esac
        json="$(fetch_text "$fetch" "https://api.github.com/repos/$repo/releases/tags/$version" 2>/dev/null)" || {
            printf '%s\n%s\n\n' "$version" "https://github.com/$repo/releases/download/$version/$asset"; return 0; }
        json="[$json]"
    else
        json="$(fetch_text "$fetch" "https://api.github.com/repos/$repo/releases?per_page=50" 2>/dev/null)" || json=""
    fi
    if [ -z "$json" ]; then
        printf '%s\n%s\n\n' "latest" "https://github.com/$repo/releases/latest/download/$asset"
        return 0
    fi
    local picked
    picked="$(printf '%s' "$json" | python3 -c '
import json, sys
asset = sys.argv[1]
try:
    releases = json.load(sys.stdin)
except ValueError:
    sys.exit(1)
def usable(r):
    return not r.get("draft") and not str(r.get("tag_name", "")).startswith("ios-") and \
        any(a.get("name") == asset for a in r.get("assets", []))
ok = [r for r in releases if usable(r)]
final = [r for r in ok if not r.get("prerelease")]
pick = (final or ok or [None])[0]
if pick is None:
    sys.exit(1)
a = next(a for a in pick["assets"] if a.get("name") == asset)
digest = str(a.get("digest") or "")
digest = digest[7:] if digest.startswith("sha256:") else ""
sums = next((x.get("browser_download_url", "") for x in pick["assets"] if x.get("name") == "SHA256SUMS"), "")
print(pick["tag_name"]); print(a["browser_download_url"]); print(digest); print(sums)
' "$asset")" || return 1
    local tag url digest
    tag="$(printf '%s\n' "$picked" | sed -n 1p)"
    url="$(printf '%s\n' "$picked" | sed -n 2p)"
    digest="$(printf '%s\n' "$picked" | sed -n 3p)"
    sums="$(printf '%s\n' "$picked" | sed -n 4p)"
    if [ -z "$digest" ] && [ -n "$sums" ]; then
        digest="$(download "$fetch" "$sums" - 2>/dev/null | awk -v n="$asset" '$2 == n || $2 == "*" n {print $1; exit}')" || digest=""
    fi
    printf '%s\n%s\n%s\n' "$tag" "$url" "$digest"
}

main "$@"
