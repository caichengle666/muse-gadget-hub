// Muse Gadget Hub: native Win32 dashboard for the Windows daemon.
//
// Structure
//   - A background thread reads the daemon's status files and the scheduled task, and posts a
//     fresh AppState to the UI thread. The UI thread never waits on PowerShell.
//   - Layout and painting share one geometry source (the Build* functions). A layout pass
//     (dc == nullptr) only places child controls; a paint pass only draws. Nothing creates or
//     moves windows while painting.
//   - Every Action owns one owner-drawn BUTTON with a fixed control ID, so focus and screen
//     reader names stay stable across pages.
//   - Shapes are drawn with GDI+ (anti-aliased); text uses GDI ClearType on opaque buffers.
//   - Per-monitor DPI v2 (manifest plus runtime fallback), WM_DPICHANGED rebuilds fonts.

#ifndef UNICODE
#define UNICODE
#endif
#ifndef _UNICODE
#define _UNICODE
#endif
#define NOMINMAX
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <windowsx.h>
#include <objidl.h>
#include <shellapi.h>
#include <shlobj.h>
#include <winreg.h>
#include <wingdi.h>
#include <gdiplus.h>
#include <string>
#include <vector>
#include <map>
#include <memory>
#include <atomic>
#include <algorithm>
#include <chrono>
#include <cwchar>
#include <cwctype>
#include <cmath>
#include <cstdlib>

namespace {

// ---------------------------------------------------------------------------------------------
// Constants
// ---------------------------------------------------------------------------------------------
constexpr wchar_t kClassName[] = L"MuseGadgetHub.NativeWindow";
constexpr wchar_t kContentClassName[] = L"MuseGadgetHub.Content";
constexpr wchar_t kMutexName[] = L"Local\\MuseGadgetHub.Gui.SingleInstance";
constexpr UINT kTrayMessage = WM_APP + 1;
constexpr UINT kStateMessage = WM_APP + 2;   // lParam: AppState* (owned by receiver)
constexpr UINT kJobMessage = WM_APP + 3;     // lParam: JobResult* (owned by receiver)
constexpr UINT kShowMessage = WM_APP + 4;    // sent by a second instance
constexpr UINT_PTR kTickTimer = 1;
constexpr UINT kTrayId = 1;
constexpr int kControlBase = 2000;
constexpr int kStatusControlId = 1900;
constexpr int kStatusTimeControlId = 1901;
constexpr int kWindowMinW = 940, kWindowMinH = 680;
constexpr int kHeaderH = 60, kSidebarW = 208, kStatusBarH = 32;
constexpr ULONGLONG kPendingTimeoutMs = 30000;

enum ThemeMode { THEME_DARK = 0, THEME_LIGHT = 1, THEME_SYSTEM = 2 };
struct AccentPalette { const wchar_t* name; COLORREF a, b, headA, headB; };
const AccentPalette kAccents[] = {
    {L"紫", RGB(99, 102, 241), RGB(168, 85, 247), RGB(49, 46, 129), RGB(88, 28, 135)},
    {L"蓝", RGB(59, 130, 246), RGB(6, 182, 212), RGB(30, 58, 138), RGB(21, 94, 117)},
    {L"粉", RGB(236, 72, 153), RGB(244, 63, 94), RGB(131, 24, 67), RGB(136, 19, 55)},
    {L"红", RGB(239, 68, 68), RGB(249, 115, 22), RGB(127, 29, 29), RGB(124, 45, 18)},
    {L"橙", RGB(249, 115, 22), RGB(245, 158, 11), RGB(124, 45, 18), RGB(120, 53, 15)},
    {L"绿", RGB(34, 197, 94), RGB(20, 184, 166), RGB(20, 83, 45), RGB(19, 78, 74)},
    {L"棕", RGB(160, 120, 86), RGB(196, 154, 108), RGB(63, 46, 34), RGB(92, 68, 51)},
    {L"石墨", RGB(100, 116, 139), RGB(148, 163, 184), RGB(30, 41, 59), RGB(51, 65, 85)},
};
constexpr int kAccentCount = static_cast<int>(sizeof(kAccents) / sizeof(kAccents[0]));

enum Page { PAGE_HOME, PAGE_ACCOUNTS, PAGE_SETTINGS };
enum Action {
    ACT_NONE = 0,
    ACT_NAV_HOME, ACT_NAV_ACCOUNTS, ACT_NAV_SETTINGS,
    ACT_TOGGLE, ACT_REFRESH, ACT_GOTO_ACCOUNTS,
    ACT_PAIR_MAIN, ACT_PAIR_EXTRA, ACT_PRIMARY, ACT_DEVICE_NAME,
    ACT_AUTOSTART, ACT_AUTOSTART_ADMIN, ACT_REMOVE_AUTOSTART, ACT_START_FOREGROUND, ACT_START_ADMIN,
    ACT_LOGS, ACT_ACTION_LOG, ACT_STATE_DIR, ACT_COMMANDS,
    ACT_RDP, ACT_MENU, ACT_EXIT,
    ACT_ACCENT_0 = 100,
    ACT_MODE_DARK = 120, ACT_MODE_LIGHT, ACT_MODE_SYSTEM,
};
enum ButtonStyle { STYLE_NORMAL, STYLE_PRIMARY, STYLE_DANGER, STYLE_ON_HERO, STYLE_ON_HERO_DANGER, STYLE_NAV, STYLE_SWATCH, STYLE_SEGMENT };
enum NoticeKind { NOTICE_INFO, NOTICE_SUCCESS, NOTICE_WARNING, NOTICE_ERROR };

// ---------------------------------------------------------------------------------------------
// Palette
// ---------------------------------------------------------------------------------------------
int g_accentIndex = 1;
int g_themeMode = THEME_LIGHT;
bool g_darkTheme = false;
COLORREF C_BG, C_CARD, C_CARD_ALT, C_LINE, C_TEXT, C_SUB, C_HINT;
COLORREF C_ACCENT, C_PRIMARY, C_GREEN, C_AMBER, C_RED;

COLORREF Blend(COLORREF fg, COLORREF bg, int alpha256) {
    auto mix = [alpha256](int f, int b) { return (f * alpha256 + b * (256 - alpha256)) / 256; };
    return RGB(mix(GetRValue(fg), GetRValue(bg)), mix(GetGValue(fg), GetGValue(bg)), mix(GetBValue(fg), GetBValue(bg)));
}
bool SystemPrefersDark() {
    HKEY key = nullptr;
    if (RegOpenKeyExW(HKEY_CURRENT_USER, L"Software\\Microsoft\\Windows\\CurrentVersion\\Themes\\Personalize", 0, KEY_QUERY_VALUE, &key) != ERROR_SUCCESS) return false;
    DWORD light = 1, size = sizeof(light), type = 0;
    LONG status = RegQueryValueExW(key, L"AppsUseLightTheme", nullptr, &type, reinterpret_cast<LPBYTE>(&light), &size);
    RegCloseKey(key);
    return status == ERROR_SUCCESS && type == REG_DWORD && light == 0;
}
void ApplyThemePalette() {
    g_darkTheme = g_themeMode == THEME_DARK || (g_themeMode == THEME_SYSTEM && SystemPrefersDark());
    const AccentPalette& accent = kAccents[g_accentIndex];
    if (g_darkTheme) {
        C_BG = RGB(15, 17, 22); C_CARD = RGB(24, 27, 34); C_CARD_ALT = RGB(30, 34, 42); C_LINE = RGB(44, 49, 60);
        C_TEXT = RGB(238, 240, 244); C_SUB = RGB(160, 167, 180); C_HINT = RGB(128, 136, 150);
        C_GREEN = RGB(52, 211, 120); C_AMBER = RGB(245, 170, 40); C_RED = RGB(248, 96, 96);
        C_ACCENT = Blend(accent.a, RGB(255, 255, 255), 210);
    } else {
        C_BG = RGB(243, 245, 248); C_CARD = RGB(255, 255, 255); C_CARD_ALT = RGB(248, 249, 251); C_LINE = RGB(225, 229, 236);
        C_TEXT = RGB(22, 25, 31); C_SUB = RGB(88, 96, 110); C_HINT = RGB(110, 118, 132);
        C_GREEN = RGB(21, 128, 61); C_AMBER = RGB(161, 98, 7); C_RED = RGB(185, 28, 28);
        C_ACCENT = Blend(accent.a, accent.headA, 150);
    }
    C_PRIMARY = Blend(accent.a, accent.headA, 150);
}

// ---------------------------------------------------------------------------------------------
// Optional system APIs (loaded at runtime so the exe still starts on older Windows 10 builds)
// ---------------------------------------------------------------------------------------------
template <class F> F LoadProc(const wchar_t* dll, const char* name) {
    HMODULE module = GetModuleHandleW(dll);
    if (!module) module = LoadLibraryW(dll);
    if (!module) return nullptr;
    return reinterpret_cast<F>(reinterpret_cast<void (*)()>(GetProcAddress(module, name)));
}
using SetDpiContextFn = BOOL(WINAPI*)(HANDLE);
using GetDpiForWindowFn = UINT(WINAPI*)(HWND);
using AdjustRectForDpiFn = BOOL(WINAPI*)(LPRECT, DWORD, BOOL, DWORD, UINT);
using DwmSetAttributeFn = HRESULT(WINAPI*)(HWND, DWORD, LPCVOID, DWORD);
using SetWindowThemeFn = HRESULT(WINAPI*)(HWND, LPCWSTR, LPCWSTR);

// ---------------------------------------------------------------------------------------------
// Minimal JSON reader for the daemon's status files
// ---------------------------------------------------------------------------------------------
struct Json {
    enum Kind { Null, Boolean, Number, String, Object, Array } kind = Null;
    bool boolean = false;
    double number = 0;
    std::wstring string;
    std::map<std::wstring, Json> object;
    std::vector<Json> array;
    const Json* get(const wchar_t* key) const {
        if (kind != Object) return nullptr;
        auto it = object.find(key);
        return it == object.end() ? nullptr : &it->second;
    }
};
class JsonParser {
public:
    explicit JsonParser(const std::wstring& text) : s(text) {}
    bool parse(Json& out) { skip(); if (!value(out, 0)) return false; skip(); return pos == s.size(); }
private:
    const std::wstring& s;
    size_t pos = 0;
    void skip() { while (pos < s.size() && iswspace(s[pos])) ++pos; }
    bool take(wchar_t c) { skip(); if (pos < s.size() && s[pos] == c) { ++pos; return true; } return false; }
    bool parseString(std::wstring& out) {
        if (!take(L'"')) return false;
        while (pos < s.size()) {
            wchar_t c = s[pos++];
            if (c == L'"') return true;
            if (c != L'\\') { out.push_back(c); continue; }
            if (pos >= s.size()) return false;
            c = s[pos++];
            switch (c) {
                case L'"': out.push_back(L'"'); break;
                case L'\\': out.push_back(L'\\'); break;
                case L'/': out.push_back(L'/'); break;
                case L'b': out.push_back(L'\b'); break;
                case L'f': out.push_back(L'\f'); break;
                case L'n': out.push_back(L'\n'); break;
                case L'r': out.push_back(L'\r'); break;
                case L't': out.push_back(L'\t'); break;
                case L'u': {
                    if (pos + 4 > s.size()) return false;
                    wchar_t code = 0;
                    for (int i = 0; i < 4; ++i) {
                        wchar_t h = towlower(s[pos++]);
                        int n = h >= L'0' && h <= L'9' ? h - L'0' : (h >= L'a' && h <= L'f' ? h - L'a' + 10 : -1);
                        if (n < 0) return false;
                        code = static_cast<wchar_t>((code << 4) | n);
                    }
                    out.push_back(code); break;
                }
                default: return false;
            }
        }
        return false;
    }
    bool value(Json& out, int depth) {
        if (depth > 64) return false;
        skip(); if (pos >= s.size()) return false;
        if (s[pos] == L'{') {
            ++pos; out.kind = Json::Object; if (take(L'}')) return true;
            while (pos < s.size()) {
                std::wstring key; if (!parseString(key) || !take(L':')) return false;
                Json child; if (!value(child, depth + 1)) return false;
                out.object.emplace(std::move(key), std::move(child));
                if (take(L'}')) return true;
                if (!take(L',')) return false;
            }
            return false;
        }
        if (s[pos] == L'[') {
            ++pos; out.kind = Json::Array; if (take(L']')) return true;
            while (pos < s.size()) {
                Json child; if (!value(child, depth + 1)) return false;
                out.array.push_back(std::move(child));
                if (take(L']')) return true;
                if (!take(L',')) return false;
            }
            return false;
        }
        if (s[pos] == L'"') { out.kind = Json::String; return parseString(out.string); }
        if (s.compare(pos, 4, L"true") == 0) { pos += 4; out.kind = Json::Boolean; out.boolean = true; return true; }
        if (s.compare(pos, 5, L"false") == 0) { pos += 5; out.kind = Json::Boolean; return true; }
        if (s.compare(pos, 4, L"null") == 0) { pos += 4; out.kind = Json::Null; return true; }
        const size_t start = pos;
        if (s[pos] == L'-') ++pos;
        while (pos < s.size() && iswdigit(s[pos])) ++pos;
        if (pos < s.size() && s[pos] == L'.') { ++pos; while (pos < s.size() && iswdigit(s[pos])) ++pos; }
        if (pos < s.size() && (s[pos] == L'e' || s[pos] == L'E')) { ++pos; if (pos < s.size() && (s[pos] == L'+' || s[pos] == L'-')) ++pos; while (pos < s.size() && iswdigit(s[pos])) ++pos; }
        if (pos == start) return false;
        out.kind = Json::Number; out.number = wcstod(s.c_str() + start, nullptr); return true;
    }
};

// ---------------------------------------------------------------------------------------------
// State
// ---------------------------------------------------------------------------------------------
struct Account {
    std::wstring name;
    bool connected = false, primary = false;
    std::wstring command;
    bool lastOk = false;
    int durationMs = 0;
};
struct AppState {
    bool valid = false;
    bool snapshotFresh = false, diagnosticsFresh = false, proxyLatencyValid = false, proxyProbeFailed = false;
    bool taskKnown = false, taskExists = false, taskRunning = false, taskElevated = false;
    bool daemonAlive = false, running = false;
    int daemonPid = 0, proxyLatencyMs = 0, controlLeft = 0;
    double snapshotUpdatedAt = 0, daemonStartedAt = 0;
    std::wstring version, hostname, proxy, controller;
    std::vector<Account> accounts;
    int OnlineCount() const { int n = 0; if (snapshotFresh) for (const auto& a : accounts) if (a.connected) ++n; return n; }
    bool HasMain() const { for (const auto& a : accounts) if (a.name == L"main") return true; return false; }
};
struct Control {
    HWND hwnd = nullptr, parent = nullptr;
    Action action = ACT_NONE;
    ButtonStyle style = STYLE_NORMAL;
    std::wstring label, accessible;
    COLORREF surface = 0;
    RECT rect{};
    bool placed = false, enabled = true, selected = false, hot = false;
};
struct PendingOp { Action action = ACT_NONE; bool startTarget = false; ULONGLONG since = 0; };
struct JobResult { Action action = ACT_NONE; bool launched = false; DWORD exitCode = 0; };
struct Notice { std::wstring text; NoticeKind kind = NOTICE_INFO; ULONGLONG expires = 0; };

HINSTANCE g_instance = nullptr;
HWND g_hwnd = nullptr, g_content = nullptr;
HWND g_statusControl = nullptr, g_statusTimeControl = nullptr;
HICON g_iconLarge = nullptr, g_iconSmall = nullptr;
WNDPROC g_buttonProc = nullptr;
UINT g_taskbarCreated = 0;
ULONG_PTR g_gdiplusToken = 0;
std::wstring g_appDir, g_psScript, g_stateDir, g_logFile, g_actionLogFile, g_commandsDir, g_settingsFile;
AppState g_state;
Page g_page = PAGE_HOME;
int g_dpi = 96, g_scrollPx = 0, g_contentHeightDip = 0;
bool g_inLayout = false, g_closeHintShown = false, g_consoleHintShown = false;
std::map<int, Control> g_controls;
std::map<int, HFONT> g_fonts;
std::vector<PendingOp> g_pending;
std::map<int, bool> g_busy;
Notice g_notice;
size_t g_pairBaseline = static_cast<size_t>(-1);

HANDLE g_workerThread = nullptr, g_quitEvent = nullptr, g_refreshEvent = nullptr;
std::atomic<bool> g_windowVisible{true}, g_taskCacheInvalid{false}, g_fastPoll{false};

// ---------------------------------------------------------------------------------------------
// Small utilities
// ---------------------------------------------------------------------------------------------
int D(int value) { return MulDiv(value, g_dpi, 96); }
int ToDip(int px) { return MulDiv(px, 96, g_dpi); }
std::wstring GetEnv(const wchar_t* name) {
    DWORD n = GetEnvironmentVariableW(name, nullptr, 0); if (!n) return L"";
    std::wstring value(n, L'\0'); DWORD written = GetEnvironmentVariableW(name, value.data(), n);
    value.resize(written);
    return value;
}
bool Exists(const std::wstring& path) { return GetFileAttributesW(path.c_str()) != INVALID_FILE_ATTRIBUTES; }
std::wstring ReadText(const std::wstring& path) {
    HANDLE h = CreateFileW(path.c_str(), GENERIC_READ, FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE, nullptr, OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, nullptr);
    if (h == INVALID_HANDLE_VALUE) return L"";
    LARGE_INTEGER size{}; GetFileSizeEx(h, &size);
    if (size.QuadPart < 0 || size.QuadPart > 4 * 1024 * 1024) { CloseHandle(h); return L""; }
    std::string bytes(static_cast<size_t>(size.QuadPart), '\0'); DWORD read = 0;
    if (!bytes.empty()) ReadFile(h, bytes.data(), static_cast<DWORD>(bytes.size()), &read, nullptr);
    CloseHandle(h); bytes.resize(read);
    if (bytes.size() >= 3 && static_cast<unsigned char>(bytes[0]) == 0xEF && static_cast<unsigned char>(bytes[1]) == 0xBB && static_cast<unsigned char>(bytes[2]) == 0xBF) bytes.erase(0, 3);
    if (bytes.empty()) return L"";
    int chars = MultiByteToWideChar(CP_UTF8, 0, bytes.data(), static_cast<int>(bytes.size()), nullptr, 0); if (chars <= 0) return L"";
    std::wstring text(static_cast<size_t>(chars), L'\0'); MultiByteToWideChar(CP_UTF8, 0, bytes.data(), static_cast<int>(bytes.size()), text.data(), chars);
    return text;
}
bool ParseJsonFile(const std::wstring& path, Json& root) {
    std::wstring text = ReadText(path); if (text.empty()) return false;
    if (text[0] == 0xFEFF) text.erase(0, 1);
    JsonParser parser(text); return parser.parse(root);
}
std::wstring JsonString(const Json* j, const std::wstring& fallback = L"") { return j && j->kind == Json::String ? j->string : fallback; }
bool JsonBool(const Json* j) { return j && j->kind == Json::Boolean && j->boolean; }
double JsonNumber(const Json* j, double fallback = 0) { return j && j->kind == Json::Number ? j->number : fallback; }
double UnixNowSeconds() { return std::chrono::duration<double>(std::chrono::system_clock::now().time_since_epoch()).count(); }
std::wstring ReadProjectVersion() {
    std::wstring text = ReadText(g_appDir + L"\\musegadget\\__init__.py");
    size_t pos = text.find(L"__version__"); if (pos == std::wstring::npos) return L"";
    pos = text.find(L'=', pos); if (pos == std::wstring::npos) return L"";
    pos = text.find_first_of(L"\"'", pos + 1); if (pos == std::wstring::npos) return L"";
    size_t end = text.find(text[pos], pos + 1); return end == std::wstring::npos ? L"" : text.substr(pos + 1, end - pos - 1);
}
std::wstring MachineName() {
    wchar_t name[MAX_COMPUTERNAME_LENGTH + 1]{}; DWORD length = MAX_COMPUTERNAME_LENGTH + 1;
    return GetComputerNameW(name, &length) ? std::wstring(name, length) : L"Windows 主机";
}
std::wstring LocalClock(double unixSeconds) {
    if (unixSeconds <= 0) return L"--:--:--";
    ULONGLONG ticks = static_cast<ULONGLONG>((unixSeconds + 11644473600.0) * 10000000.0);
    ULARGE_INTEGER value{}; value.QuadPart = ticks; FILETIME fileTime{value.LowPart, value.HighPart};
    SYSTEMTIME utc{}, local{}; if (!FileTimeToSystemTime(&fileTime, &utc) || !SystemTimeToTzSpecificLocalTime(nullptr, &utc, &local)) return L"--:--:--";
    wchar_t buffer[16]{}; std::swprintf(buffer, 16, L"%02u:%02u:%02u", local.wHour, local.wMinute, local.wSecond); return buffer;
}
std::wstring DurationText(double seconds) {
    if (seconds < 0) return L"未知";
    unsigned long long total = static_cast<unsigned long long>(seconds), days = total / 86400, hours = (total / 3600) % 24, minutes = (total / 60) % 60, secs = total % 60;
    wchar_t buffer[48]{};
    if (days) std::swprintf(buffer, 48, L"%llu 天 %02llu:%02llu:%02llu", days, hours, minutes, secs);
    else std::swprintf(buffer, 48, L"%02llu:%02llu:%02llu", total / 3600, minutes, secs);
    return buffer;
}
std::wstring ProxyLabel(std::wstring proxy) {
    if (proxy.empty()) return L"未同步";
    if (proxy == L"direct") return L"直连";
    size_t scheme = proxy.find(L"://"); if (scheme != std::wstring::npos) proxy.erase(0, scheme + 3);
    size_t auth = proxy.find_last_of(L'@'); if (auth != std::wstring::npos) proxy.erase(0, auth + 1);
    size_t path = proxy.find_first_of(L"/?#"); if (path != std::wstring::npos) proxy.resize(path);
    return proxy;
}
std::wstring QuoteArg(const std::wstring& arg) {
    std::wstring out = L"\""; unsigned slashes = 0;
    for (wchar_t c : arg) {
        if (c == L'\\') { ++slashes; continue; }
        if (c == L'\"') { out.append(slashes * 2 + 1, L'\\'); out.push_back(L'\"'); slashes = 0; continue; }
        out.append(slashes, L'\\'); slashes = 0; out.push_back(c);
    }
    out.append(slashes * 2, L'\\'); out.push_back(L'\"'); return out;
}
std::wstring PowerShellPath() {
    std::wstring root = GetEnv(L"SystemRoot"); return root.empty() ? L"powershell.exe" : root + L"\\System32\\WindowsPowerShell\\v1.0\\powershell.exe";
}
std::wstring Lower(std::wstring s) { for (auto& c : s) c = static_cast<wchar_t>(towlower(c)); return s; }

// ---------------------------------------------------------------------------------------------
// Background state reader (runs on the worker thread only)
// ---------------------------------------------------------------------------------------------
// Runs a hidden command and captures stdout. Reads while waiting so a chatty child can never
// fill the pipe and block until the timeout.
bool RunCaptured(const std::wstring& command, std::string& output, DWORD timeoutMs) {
    SECURITY_ATTRIBUTES sa{sizeof(sa), nullptr, TRUE}; HANDLE readPipe = nullptr, writePipe = nullptr;
    if (!CreatePipe(&readPipe, &writePipe, &sa, 0)) return false;
    SetHandleInformation(readPipe, HANDLE_FLAG_INHERIT, 0);
    STARTUPINFOW si{}; si.cb = sizeof(si); si.dwFlags = STARTF_USESTDHANDLES | STARTF_USESHOWWINDOW; si.wShowWindow = SW_HIDE;
    si.hStdOutput = writePipe; si.hStdError = writePipe; si.hStdInput = nullptr;
    PROCESS_INFORMATION pi{}; std::wstring cmd = command;
    BOOL ok = CreateProcessW(nullptr, cmd.data(), nullptr, nullptr, TRUE, CREATE_NO_WINDOW, nullptr, g_appDir.c_str(), &si, &pi);
    CloseHandle(writePipe); if (!ok) { CloseHandle(readPipe); return false; }
    const ULONGLONG deadline = GetTickCount64() + timeoutMs; bool finished = false; char buffer[1024];
    for (;;) {
        DWORD available = 0;
        while (PeekNamedPipe(readPipe, nullptr, 0, nullptr, &available, nullptr) && available) {
            DWORD n = 0; if (!ReadFile(readPipe, buffer, std::min<DWORD>(available, sizeof(buffer)), &n, nullptr) || !n) break;
            output.append(buffer, n);
        }
        if (WaitForSingleObject(pi.hProcess, 0) == WAIT_OBJECT_0) { finished = true; break; }
        if (GetTickCount64() >= deadline) break;
        if (WaitForSingleObject(g_quitEvent, 50) == WAIT_OBJECT_0) break;
    }
    if (!finished) { TerminateProcess(pi.hProcess, 1); WaitForSingleObject(pi.hProcess, 500); }
    DWORD n = 0; while (ReadFile(readPipe, buffer, sizeof(buffer), &n, nullptr) && n) output.append(buffer, n);
    CloseHandle(pi.hThread); CloseHandle(pi.hProcess); CloseHandle(readPipe);
    return finished;
}
struct TaskCache { bool known = false, exists = false, running = false, elevated = false; ULONGLONG until = 0; };
void QueryTaskState(TaskCache& cache) {
    const ULONGLONG now = GetTickCount64();
    if (g_taskCacheInvalid.exchange(false)) cache.until = 0;
    if (cache.known && now < cache.until) return;
    std::string out;
    std::wstring cmd = QuoteArg(PowerShellPath()) + L" -NoLogo -NoProfile -NonInteractive -Command \"$t=Get-ScheduledTask -TaskName 'MuseGadgetWin' -ErrorAction SilentlyContinue; if($t){Write-Output ('MUSE_TASK:'+$t.State+':'+$t.Principal.RunLevel)} else {Write-Output 'MUSE_TASK:none'}\"";
    if (!RunCaptured(cmd, out, 8000) || out.find("MUSE_TASK:") == std::string::npos) {
        cache.until = now + 5000;  // keep the last known values; try again soon
        return;
    }
    cache.known = true;
    cache.exists = out.find("MUSE_TASK:none") == std::string::npos;
    cache.running = out.find("MUSE_TASK:Running") != std::string::npos;
    cache.elevated = out.find(":Highest") != std::string::npos;
    cache.until = now + 10000;
}
bool PidIsPython(int pid) {
    if (pid <= 0) return false;
    HANDLE process = OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, FALSE, static_cast<DWORD>(pid));
    if (!process) return GetLastError() == ERROR_ACCESS_DENIED;  // exists but belongs to a higher integrity level
    DWORD code = 0; bool alive = GetExitCodeProcess(process, &code) && code == STILL_ACTIVE;
    if (alive) {
        wchar_t image[MAX_PATH * 2]{}; DWORD size = static_cast<DWORD>(sizeof(image) / sizeof(image[0]));
        if (QueryFullProcessImageNameW(process, 0, image, &size)) alive = Lower(image).find(L"python") != std::wstring::npos;
    }
    CloseHandle(process); return alive;
}
std::vector<std::wstring> PairedNames() {
    std::vector<std::wstring> names; if (Exists(g_stateDir + L"\\pairing.json")) names.push_back(L"main");
    WIN32_FIND_DATAW fd{}; std::wstring pattern = g_stateDir + L"\\accounts\\*"; HANDLE h = FindFirstFileW(pattern.c_str(), &fd);
    if (h != INVALID_HANDLE_VALUE) {
        do {
            if ((fd.dwFileAttributes & FILE_ATTRIBUTE_DIRECTORY) && wcscmp(fd.cFileName, L".") && wcscmp(fd.cFileName, L".."))
                if (Exists(g_stateDir + L"\\accounts\\" + fd.cFileName + L"\\pairing.json")) names.emplace_back(fd.cFileName);
        } while (FindNextFileW(h, &fd));
        FindClose(h);
    }
    std::sort(names.begin(), names.end()); return names;
}
AppState ReadState(TaskCache& cache) {
    AppState state; state.valid = true; state.version = ReadProjectVersion(); state.hostname = MachineName();
    const double now = UnixNowSeconds();
    Json root;
    if (ParseJsonFile(g_stateDir + L"\\control-status.json", root) && root.kind == Json::Object) {
        double updated = JsonNumber(root.get(L"updated_at"), 0), age = now - updated;
        state.snapshotUpdatedAt = updated; state.snapshotFresh = updated > 0 && age >= -5 && age <= 10;
        if (const Json* control = root.get(L"control")) { state.controller = JsonString(control->get(L"holder")); state.controlLeft = static_cast<int>(JsonNumber(control->get(L"left_s"))); }
        const Json* accounts = root.get(L"accounts");
        if (accounts && accounts->kind == Json::Array) for (const auto& item : accounts->array) {
            if (item.kind != Json::Object) continue;
            Account a; a.name = JsonString(item.get(L"name"), L"Muse 账号");
            a.connected = JsonBool(item.get(L"connected")); a.primary = JsonBool(item.get(L"primary"));
            const Json* recent = item.get(L"recent_commands");
            if (recent && recent->kind == Json::Array && !recent->array.empty()) {
                const Json& last = recent->array.front(); a.command = JsonString(last.get(L"command")); a.lastOk = JsonBool(last.get(L"ok"));
                a.durationMs = static_cast<int>(JsonNumber(last.get(L"duration_ms")));
            }
            state.accounts.push_back(std::move(a));
        }
    }
    Json diagnostics;
    if (ParseJsonFile(g_stateDir + L"\\daemon-status.json", diagnostics) && diagnostics.kind == Json::Object) {
        double updated = JsonNumber(diagnostics.get(L"updated_at"), 0), age = now - updated;
        state.diagnosticsFresh = updated > 0 && age >= -5 && age <= 10;
        const int pid = static_cast<int>(JsonNumber(diagnostics.get(L"pid"), 0));
        state.daemonAlive = PidIsPython(pid);
        if (state.diagnosticsFresh || state.daemonAlive) state.daemonPid = pid;
        if (state.diagnosticsFresh) {
            state.daemonStartedAt = JsonNumber(diagnostics.get(L"started_at"), 0);
            state.version = JsonString(diagnostics.get(L"version"), state.version);
            state.hostname = JsonString(diagnostics.get(L"hostname"), state.hostname);
            state.proxy = JsonString(diagnostics.get(L"proxy"), L"direct");
            const Json* proxies = diagnostics.get(L"proxies");
            if (proxies && proxies->kind == Json::Array) for (const auto& entry : proxies->array) {
                if (entry.kind != Json::Object || !JsonBool(entry.get(L"in_use"))) continue;
                const Json* latency = entry.get(L"latency_ms");
                if (latency && latency->kind == Json::Number) { state.proxyLatencyMs = static_cast<int>(latency->number); state.proxyLatencyValid = true; }
                const Json* error = entry.get(L"error"); state.proxyProbeFailed = error && error->kind == Json::String && !error->string.empty();
                break;
            }
        }
    }
    if (state.accounts.empty()) {
        for (const auto& name : PairedNames()) { Account a; a.name = name; state.accounts.push_back(std::move(a)); }
        std::wstring primary = ReadText(g_stateDir + L"\\primary.txt"); while (!primary.empty() && iswspace(primary.back())) primary.pop_back();
        for (auto& a : state.accounts) a.primary = a.name == primary;
        if (primary.empty() && !state.accounts.empty()) state.accounts.front().primary = true;
    }
    QueryTaskState(cache);
    state.taskKnown = cache.known; state.taskExists = cache.exists; state.taskRunning = cache.running; state.taskElevated = cache.elevated;
    state.running = state.snapshotFresh || state.taskRunning || state.daemonAlive;
    return state;
}
DWORD WINAPI StateWorker(LPVOID) {
    TaskCache cache;
    for (;;) {
        auto* state = new AppState(ReadState(cache));
        if (!PostMessageW(g_hwnd, kStateMessage, 0, reinterpret_cast<LPARAM>(state))) delete state;
        const DWORD interval = g_fastPoll ? 1000 : (g_windowVisible ? 2000 : 8000);
        HANDLE events[2] = {g_quitEvent, g_refreshEvent};
        if (WaitForMultipleObjects(2, events, FALSE, interval) == WAIT_OBJECT_0) break;
    }
    return 0;
}
void RequestRefresh(bool includeTask = false) {
    if (includeTask) g_taskCacheInvalid = true;
    if (g_refreshEvent) SetEvent(g_refreshEvent);
}

// ---------------------------------------------------------------------------------------------
// Settings file
// ---------------------------------------------------------------------------------------------
void LoadSettings() {
    CreateDirectoryW(g_stateDir.c_str(), nullptr);
    g_accentIndex = static_cast<int>(GetPrivateProfileIntW(L"appearance", L"accent", 1, g_settingsFile.c_str()));
    g_themeMode = static_cast<int>(GetPrivateProfileIntW(L"appearance", L"mode", THEME_SYSTEM, g_settingsFile.c_str()));
    g_closeHintShown = GetPrivateProfileIntW(L"window", L"close_hint_shown", 0, g_settingsFile.c_str()) != 0;
    if (g_accentIndex < 0 || g_accentIndex >= kAccentCount) g_accentIndex = 1;
    if (g_themeMode < THEME_DARK || g_themeMode > THEME_SYSTEM) g_themeMode = THEME_SYSTEM;
    ApplyThemePalette();
}
void SaveSetting(const wchar_t* section, const wchar_t* key, int value) {
    CreateDirectoryW(g_stateDir.c_str(), nullptr);
    WritePrivateProfileStringW(section, key, std::to_wstring(value).c_str(), g_settingsFile.c_str());
}

// ---------------------------------------------------------------------------------------------
// Drawing primitives
// ---------------------------------------------------------------------------------------------
HFONT Font(int px, bool bold = false) {
    const int key = px * 2 + (bold ? 1 : 0); auto it = g_fonts.find(key); if (it != g_fonts.end()) return it->second;
    HFONT f = CreateFontW(-D(px), 0, 0, 0, bold ? FW_SEMIBOLD : FW_NORMAL, FALSE, FALSE, FALSE, DEFAULT_CHARSET,
        OUT_TT_PRECIS, CLIP_DEFAULT_PRECIS, CLEARTYPE_QUALITY, DEFAULT_PITCH | FF_DONTCARE, L"Microsoft YaHei UI");
    if (!f) f = static_cast<HFONT>(GetStockObject(DEFAULT_GUI_FONT));
    g_fonts[key] = f; return f;
}
void ClearFonts() {
    for (auto& pair : g_fonts) if (pair.second && pair.second != GetStockObject(DEFAULT_GUI_FONT)) DeleteObject(pair.second);
    g_fonts.clear();
}
constexpr UINT kLine = DT_LEFT | DT_VCENTER | DT_SINGLELINE | DT_END_ELLIPSIS | DT_NOPREFIX;
void Text(HDC dc, const std::wstring& text, RECT rc, COLORREF color, int size, bool bold = false, UINT flags = kLine) {
    if (!dc || text.empty()) return;
    COLORREF oldColor = SetTextColor(dc, color); int oldMode = SetBkMode(dc, TRANSPARENT);
    HGDIOBJ old = SelectObject(dc, Font(size, bold));
    DrawTextW(dc, text.c_str(), static_cast<int>(text.size()), &rc, flags | DT_NOPREFIX);
    SelectObject(dc, old); SetBkMode(dc, oldMode); SetTextColor(dc, oldColor);
}
int TextWidthPx(HDC dc, const std::wstring& text, int size, bool bold) {
    HDC measure = dc ? dc : GetDC(nullptr);
    HGDIOBJ old = SelectObject(measure, Font(size, bold)); SIZE s{};
    GetTextExtentPoint32W(measure, text.c_str(), static_cast<int>(text.size()), &s);
    SelectObject(measure, old); if (!dc) ReleaseDC(nullptr, measure);
    return s.cx;
}
Gdiplus::Color GpColor(COLORREF c, BYTE alpha = 255) { return Gdiplus::Color(alpha, GetRValue(c), GetGValue(c), GetBValue(c)); }
void RoundPath(Gdiplus::GraphicsPath& path, Gdiplus::RectF r, float radius) {
    float d = std::min({radius * 2.0f, r.Width, r.Height});
    if (d <= 0.5f) { path.AddRectangle(r); return; }
    path.AddArc(r.X, r.Y, d, d, 180, 90);
    path.AddArc(r.X + r.Width - d, r.Y, d, d, 270, 90);
    path.AddArc(r.X + r.Width - d, r.Y + r.Height - d, d, d, 0, 90);
    path.AddArc(r.X, r.Y + r.Height - d, d, d, 90, 90);
    path.CloseFigure();
}
struct Gp {
    Gdiplus::Graphics g;
    explicit Gp(HDC dc) : g(dc) { g.SetSmoothingMode(Gdiplus::SmoothingModeAntiAlias); g.SetPixelOffsetMode(Gdiplus::PixelOffsetModeHalf); }
};
// Fills a rounded rect and strokes its border inside the bounds (border alpha 0 = none).
void RoundRectFill(HDC dc, RECT rc, COLORREF fill, COLORREF border, int radiusDip, BYTE borderAlpha = 255) {
    if (!dc) return;
    Gp gp(dc);
    const float inset = borderAlpha ? D(1) / 2.0f : 0.0f;
    Gdiplus::RectF r(static_cast<float>(rc.left) + inset, static_cast<float>(rc.top) + inset,
                     static_cast<float>(rc.right - rc.left) - inset * 2, static_cast<float>(rc.bottom - rc.top) - inset * 2);
    Gdiplus::GraphicsPath path; RoundPath(path, r, static_cast<float>(D(radiusDip)));
    Gdiplus::SolidBrush brush(GpColor(fill)); gp.g.FillPath(&brush, &path);
    if (borderAlpha) { Gdiplus::Pen pen(GpColor(border, borderAlpha), static_cast<float>(D(1))); gp.g.DrawPath(&pen, &path); }
}
void RoundRectGradient(HDC dc, RECT rc, COLORREF a, COLORREF b, int radiusDip) {
    if (!dc) return;
    Gp gp(dc);
    Gdiplus::RectF r(static_cast<float>(rc.left), static_cast<float>(rc.top), static_cast<float>(rc.right - rc.left), static_cast<float>(rc.bottom - rc.top));
    Gdiplus::GraphicsPath path; RoundPath(path, r, static_cast<float>(D(radiusDip)));
    Gdiplus::LinearGradientBrush brush(r, GpColor(a), GpColor(b), Gdiplus::LinearGradientModeForwardDiagonal);
    gp.g.FillPath(&brush, &path);
}
void Circle(HDC dc, int cx, int cy, int diameterPx, COLORREF color, BYTE alpha = 255) {
    if (!dc) return;
    Gp gp(dc); Gdiplus::SolidBrush brush(GpColor(color, alpha));
    const float r = diameterPx / 2.0f; gp.g.FillEllipse(&brush, cx - r, cy - r, r * 2, r * 2);
}
void Ring(HDC dc, int cx, int cy, int diameterPx, COLORREF color, float widthPx, BYTE alpha = 255) {
    if (!dc) return;
    Gp gp(dc); Gdiplus::Pen pen(GpColor(color, alpha), widthPx);
    const float r = diameterPx / 2.0f; gp.g.DrawEllipse(&pen, cx - r, cy - r, r * 2, r * 2);
}
void FillRect(HDC dc, RECT rc, COLORREF color) {
    if (!dc) return;
    HBRUSH b = CreateSolidBrush(color); ::FillRect(dc, &rc, b); DeleteObject(b);
}
void Badge(HDC dc, RECT rc, const std::wstring& label, COLORREF color) {
    if (!dc) return;
    RoundRectFill(dc, rc, Blend(color, C_CARD, g_darkTheme ? 46 : 30), color, (rc.bottom - rc.top) * 96 / g_dpi / 2, 0);
    Text(dc, label, rc, color, 12, true, DT_CENTER | DT_VCENTER | DT_SINGLELINE);
}
void Card(HDC dc, RECT rc, COLORREF fill = 0xFFFFFFFF, int radius = 12) {
    RoundRectFill(dc, rc, fill == 0xFFFFFFFF ? C_CARD : fill, C_LINE, radius);
}
void DrawNavIcon(HDC dc, RECT rc, Page page, COLORREF color) {
    Gp gp(dc);
    Gdiplus::Pen pen(GpColor(color), static_cast<float>(D(2)) * 0.9f);
    pen.SetLineJoin(Gdiplus::LineJoinRound); pen.SetStartCap(Gdiplus::LineCapRound); pen.SetEndCap(Gdiplus::LineCapRound);
    const float cx = (rc.left + rc.right) / 2.0f, cy = (rc.top + rc.bottom) / 2.0f, u = D(1) * 1.0f;
    if (page == PAGE_HOME) {
        Gdiplus::PointF roof[3] = {{cx - 9 * u, cy - 1 * u}, {cx, cy - 9 * u}, {cx + 9 * u, cy - 1 * u}};
        gp.g.DrawLines(&pen, roof, 3);
        Gdiplus::GraphicsPath body; RoundPath(body, Gdiplus::RectF(cx - 6.5f * u, cy - 3 * u, 13 * u, 11 * u), 2 * u); gp.g.DrawPath(&pen, &body);
    } else if (page == PAGE_ACCOUNTS) {
        gp.g.DrawEllipse(&pen, cx - 4 * u, cy - 9 * u, 8 * u, 8 * u);
        gp.g.DrawArc(&pen, cx - 8.5f * u, cy + 1 * u, 17 * u, 14 * u, 180, 180);
    } else {
        gp.g.DrawEllipse(&pen, cx - 3 * u, cy - 3 * u, 6 * u, 6 * u);
        for (int i = 0; i < 8; ++i) {
            const float angle = static_cast<float>(i) * 3.14159265f / 4.0f;
            gp.g.DrawLine(&pen, cx + std::cos(angle) * 6.5f * u, cy + std::sin(angle) * 6.5f * u, cx + std::cos(angle) * 9 * u, cy + std::sin(angle) * 9 * u);
        }
    }
}

// ---------------------------------------------------------------------------------------------
// Status model shared by the sidebar, the overview and the tray
// ---------------------------------------------------------------------------------------------
const PendingOp* FindPending(Action action) {
    for (const auto& p : g_pending) if (p.action == action) return &p;
    return nullptr;
}
struct StatusInfo { std::wstring title; COLORREF color; };
StatusInfo CurrentStatus() {
    if (!g_state.valid) return {L"正在读取状态…", C_HINT};
    if (const PendingOp* p = FindPending(ACT_TOGGLE)) return {p->startTarget ? L"正在启动守护进程…" : L"正在停止守护进程…", C_AMBER};
    const int total = static_cast<int>(g_state.accounts.size()), online = g_state.OnlineCount();
    if (g_state.snapshotFresh) {
        if (online > 0) return {L"在线 · " + std::to_wstring(online) + L"/" + std::to_wstring(total) + L" 个账号已连接", C_GREEN};
        return {L"已启动 · 尚未连上 Muse", C_AMBER};
    }
    if (g_state.running) return {L"运行中 · 等待状态同步", C_AMBER};
    if (total == 0) return {L"未配对 · 请先配对账号", C_HINT};
    return {g_state.taskExists ? L"已停止 · 已安装登录自启" : L"已停止", C_HINT};
}
std::wstring StatusTimeText() {
    return g_state.snapshotFresh ? L"状态更新于 " + LocalClock(g_state.snapshotUpdatedAt) : L"状态未同步";
}

// ---------------------------------------------------------------------------------------------
// Child controls
// ---------------------------------------------------------------------------------------------
HWND g_layoutParent = nullptr;
// Layout pass only (dc == nullptr): record where an action's button goes on this page.
void Place(HDC dc, Action action, RECT rc, const std::wstring& label, ButtonStyle style, COLORREF surface,
           bool enabled = true, bool selected = false, const std::wstring& accessible = L"") {
    if (dc) return;
    Control& c = g_controls[static_cast<int>(action)];
    c.action = action; c.parent = g_layoutParent; c.placed = true; c.rect = rc; c.label = label; c.style = style;
    c.surface = surface; c.enabled = enabled && !g_busy.count(static_cast<int>(action)); c.selected = selected;
    c.accessible = accessible.empty() ? label : accessible;
}
void EnsureVisible(RECT rc);
LRESULT CALLBACK ButtonSubclassProc(HWND hwnd, UINT msg, WPARAM wp, LPARAM lp) {
    auto it = g_controls.find(static_cast<int>(GetWindowLongPtrW(hwnd, GWLP_USERDATA)));
    if (it != g_controls.end()) {
        Control& c = it->second;
        switch (msg) {
            case WM_MOUSEMOVE:
                if (!c.hot) {
                    c.hot = true; TRACKMOUSEEVENT tme{sizeof(tme), TME_LEAVE, hwnd, 0}; TrackMouseEvent(&tme);
                    InvalidateRect(hwnd, nullptr, FALSE);
                }
                break;
            case WM_MOUSELEAVE: c.hot = false; InvalidateRect(hwnd, nullptr, FALSE); break;
            case WM_ERASEBKGND: return 1;
            case WM_MOUSEWHEEL: return SendMessageW(g_content, msg, wp, lp);
            case WM_SETFOCUS: if (c.parent == g_content) EnsureVisible(c.rect); break;
            default: break;
        }
    }
    return CallWindowProcW(g_buttonProc, hwnd, msg, wp, lp);
}
void ApplyControls(HWND parent) {
    HDWP batch = BeginDeferWindowPos(static_cast<int>(g_controls.size()));
    HWND focus = GetFocus(); bool focusLost = false;
    for (auto& [id, c] : g_controls) {
        if (c.parent != parent) continue;
        if (!c.placed) {
            if (c.hwnd && IsWindowVisible(c.hwnd)) {
                if (focus == c.hwnd) focusLost = true;
                if (batch) batch = DeferWindowPos(batch, c.hwnd, nullptr, 0, 0, 0, 0, SWP_HIDEWINDOW | SWP_NOMOVE | SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE);
            }
            continue;
        }
        if (!c.hwnd) {
            c.hwnd = CreateWindowExW(0, L"BUTTON", c.accessible.c_str(), WS_CHILD | WS_TABSTOP | BS_OWNERDRAW,
                c.rect.left, c.rect.top, c.rect.right - c.rect.left, c.rect.bottom - c.rect.top, parent,
                reinterpret_cast<HMENU>(static_cast<INT_PTR>(kControlBase + id)), g_instance, nullptr);
            if (!c.hwnd) continue;
            SetWindowLongPtrW(c.hwnd, GWLP_USERDATA, id);
            WNDPROC previous = reinterpret_cast<WNDPROC>(SetWindowLongPtrW(c.hwnd, GWLP_WNDPROC, reinterpret_cast<LONG_PTR>(ButtonSubclassProc)));
            if (!g_buttonProc) g_buttonProc = previous;
        }
        wchar_t current[256]{}; GetWindowTextW(c.hwnd, current, 256);
        if (c.accessible != current) SetWindowTextW(c.hwnd, c.accessible.c_str());
        if ((IsWindowEnabled(c.hwnd) != FALSE) != c.enabled) { if (!c.enabled && focus == c.hwnd) focusLost = true; EnableWindow(c.hwnd, c.enabled); }
        if (batch) batch = DeferWindowPos(batch, c.hwnd, nullptr, c.rect.left, c.rect.top, c.rect.right - c.rect.left, c.rect.bottom - c.rect.top,
            SWP_SHOWWINDOW | SWP_NOZORDER | SWP_NOACTIVATE | SWP_NOCOPYBITS);
        InvalidateRect(c.hwnd, nullptr, FALSE);
    }
    if (batch) EndDeferWindowPos(batch);
    if (focusLost) {
        const Action nav = g_page == PAGE_HOME ? ACT_NAV_HOME : g_page == PAGE_ACCOUNTS ? ACT_NAV_ACCOUNTS : ACT_NAV_SETTINGS;
        auto it = g_controls.find(nav); if (it != g_controls.end() && it->second.hwnd) SetFocus(it->second.hwnd);
    }
}

// ---------------------------------------------------------------------------------------------
// Page builders: one geometry source for layout (dc == nullptr) and paint (dc != nullptr).
// Coordinates are DIPs relative to the content window; Rc() applies DPI and scroll.
// ---------------------------------------------------------------------------------------------
RECT Rc(int x, int y, int w, int h) { return RECT{D(x), D(y) - g_scrollPx, D(x + w), D(y + h) - g_scrollPx}; }
constexpr int kPad = 28;

int BuildHeading(HDC dc, int width, const std::wstring& title, const std::wstring& subtitle) {
    Text(dc, title, Rc(kPad, 22, width - kPad * 2, 34), C_TEXT, 24, true);
    Text(dc, subtitle, Rc(kPad, 58, width - kPad * 2, 22), C_SUB, 13);
    return 96;
}
struct FlowItem { Action action; std::wstring label; ButtonStyle style; bool enabled = true; };
// Lays buttons out left to right, wrapping when they run out of room. Returns the height used.
int FlowButtons(HDC dc, int x, int y, int maxW, const std::vector<FlowItem>& items, COLORREF surface, int h = 38) {
    int cx = x, cy = y;
    for (const auto& item : items) {
        const int w = std::max(96, ToDip(TextWidthPx(nullptr, item.label, 13, true)) + 36);
        if (cx > x && cx + w > x + maxW) { cx = x; cy += h + 10; }
        Place(dc, item.action, Rc(cx, cy, w, h), item.label, item.style, surface, item.enabled);
        cx += w + 10;
    }
    return items.empty() ? 0 : cy - y + h;
}

int BuildHome(HDC dc, int width) {
    int y = BuildHeading(dc, width, L"设备总览", L"守护进程、Muse 连接与最近命令");
    const int w = width - kPad * 2, x = kPad;
    const AccentPalette& accent = kAccents[g_accentIndex];
    const StatusInfo status = CurrentStatus();

    // Hero: one place for the daemon's state and the main action.
    const int heroH = 168;
    RECT hero = Rc(x, y, w, heroH);
    RoundRectGradient(dc, hero, accent.headA, accent.headB, 16);
    if (dc) {
        Ring(dc, hero.right - D(120), hero.top + D(60), D(150), RGB(255, 255, 255), static_cast<float>(D(1)), 26);
        Ring(dc, hero.right - D(120), hero.top + D(60), D(230), RGB(255, 255, 255), static_cast<float>(D(1)), 16);
    }
    const PendingOp* pending = FindPending(ACT_TOGGLE);
    const bool hasAccounts = !g_state.accounts.empty();
    std::wstring toggleLabel = pending ? (pending->startTarget ? L"启动中…" : L"停止中…") : (g_state.running ? L"停止守护进程" : L"启动守护进程");
    const int refreshW = 96, toggleW = 140, buttonsX = x + w - 24 - refreshW - 10 - toggleW;
    Place(dc, ACT_TOGGLE, Rc(buttonsX, y + 24, toggleW, 40), toggleLabel, g_state.running && !pending ? STYLE_ON_HERO_DANGER : STYLE_ON_HERO,
          accent.headA, !pending && g_state.valid && (g_state.running || hasAccounts));
    Place(dc, ACT_REFRESH, Rc(buttonsX + toggleW + 10, y + 24, refreshW, 40), L"刷新", STYLE_ON_HERO, accent.headB);
    const COLORREF dot = status.color == C_GREEN ? RGB(74, 222, 128) : status.color == C_AMBER ? RGB(251, 191, 36) : RGB(203, 213, 225);
    if (dc) { Circle(dc, D(x + 30), D(y + 44) - g_scrollPx, D(18), dot, 60); Circle(dc, D(x + 30), D(y + 44) - g_scrollPx, D(10), dot); }
    Text(dc, status.title, Rc(x + 50, y + 26, buttonsX - x - 62, 34), RGB(255, 255, 255), 20, true);
    std::wstring detail = hasAccounts ? std::to_wstring(g_state.accounts.size()) + L" 个已配对账号" : L"还没有配对的账号";
    if (!g_state.controller.empty()) detail += L"  ·  键鼠控制者 " + g_state.controller + L"（剩余 " + std::to_wstring(g_state.controlLeft) + L" 秒）";
    Text(dc, detail, Rc(x + 50, y + 62, buttonsX - x - 62, 22), Blend(RGB(255, 255, 255), accent.headA, 215), 13);
    if (dc) FillRect(dc, Rc(x + 24, y + 100, w - 48, 1), Blend(RGB(255, 255, 255), accent.headA, 50));

    std::wstring proxy = !g_state.diagnosticsFresh ? L"未同步" : ProxyLabel(g_state.proxy);
    if (g_state.diagnosticsFresh) {
        if (g_state.proxyLatencyValid) proxy += L"  ·  " + std::to_wstring(g_state.proxyLatencyMs) + L" ms";
        else if (g_state.proxyProbeFailed) proxy += L"  ·  测速失败";
    }
    std::wstring daemon = g_state.diagnosticsFresh && g_state.daemonPid > 0
        ? L"PID " + std::to_wstring(g_state.daemonPid) + L"  ·  已运行 " + DurationText(UnixNowSeconds() - g_state.daemonStartedAt)
        : (g_state.running ? L"运行中（诊断未同步）" : L"未运行");
    std::wstring beat = g_state.snapshotFresh ? LocalClock(g_state.snapshotUpdatedAt) : L"未同步";
    const std::wstring labels[3] = {L"网络代理", L"守护进程", L"最近心跳"};
    const std::wstring values[3] = {proxy, daemon, beat};
    const int colW = (w - 48) / 3;
    for (int i = 0; i < 3; ++i) {
        const int cx = x + 24 + i * colW;
        Text(dc, labels[i], Rc(cx, y + 114, colW - 16, 18), Blend(RGB(255, 255, 255), accent.headA, 170), 12);
        Text(dc, values[i], Rc(cx, y + 134, colW - 16, 22), RGB(255, 255, 255), 14, true);
    }
    y += heroH + 16;

    // Accounts and recent commands.
    const int gap = 16, leftW = (w - gap) * 55 / 100, rightW = w - gap - leftW, rowH = 52;
    const int rows = std::max<int>(1, static_cast<int>(g_state.accounts.size()));
    const int cardH = std::max(220, 76 + rows * rowH + 16);
    RECT left = Rc(x, y, leftW, cardH), right = Rc(x + leftW + gap, y, rightW, cardH);
    Card(dc, left); Card(dc, right);
    Text(dc, L"账号", Rc(x + 20, y + 18, leftW - 40, 24), C_TEXT, 16, true);
    Text(dc, L"配对角色与实时连接", Rc(x + 20, y + 44, leftW - 40, 20), C_SUB, 12);
    Text(dc, L"最近命令", Rc(x + leftW + gap + 20, y + 18, rightW - 40, 24), C_TEXT, 16, true);
    Text(dc, L"每个账号最近一次执行结果", Rc(x + leftW + gap + 20, y + 44, rightW - 40, 20), C_SUB, 12);
    int rowY = y + 80;
    if (!hasAccounts) {
        Text(dc, L"配对后，这里会显示每个账号的在线状态。", Rc(x + 20, rowY, leftW - 40, 22), C_SUB, 13);
        Place(dc, ACT_GOTO_ACCOUNTS, Rc(x + 20, rowY + 34, 128, 38), L"去配对账号", STYLE_PRIMARY, C_CARD);
    } else {
        for (size_t i = 0; i < g_state.accounts.size(); ++i) {
            const Account& a = g_state.accounts[i]; const int ry = rowY + static_cast<int>(i) * rowH;
            const COLORREF c = !g_state.snapshotFresh ? C_HINT : (a.connected ? C_GREEN : C_RED);
            if (i > 0 && dc) FillRect(dc, Rc(x + 20, ry - 8, leftW - 40, 1), C_LINE);
            if (dc) Circle(dc, D(x + 26), D(ry + 18) - g_scrollPx, D(10), c);
            Text(dc, a.name, Rc(x + 42, ry, leftW - 150, 22), C_TEXT, 14, true);
            std::wstring role = a.primary ? L"主账号" : L"辅助账号";
            if (!g_state.controller.empty() && g_state.controller == a.name) role += L"  ·  正在控制键鼠";
            Text(dc, role, Rc(x + 42, ry + 22, leftW - 150, 18), C_SUB, 12);
            Badge(dc, Rc(x + leftW - 20 - 72, ry + 6, 72, 26), !g_state.snapshotFresh ? L"未知" : (a.connected ? L"在线" : L"离线"), c);
        }
    }
    bool anyCommand = false; int cy = rowY;
    for (const auto& a : g_state.accounts) {
        if (a.command.empty()) continue;
        if (anyCommand && dc) FillRect(dc, Rc(x + leftW + gap + 20, cy - 8, rightW - 40, 1), C_LINE);
        anyCommand = true;
        const COLORREF c = a.lastOk ? C_GREEN : C_RED;
        if (dc) Circle(dc, D(x + leftW + gap + 26), D(cy + 11) - g_scrollPx, D(8), c);
        Text(dc, a.command, Rc(x + leftW + gap + 40, cy, rightW - 60, 22), C_TEXT, 14, true);
        Text(dc, a.name + L"  ·  " + (a.lastOk ? L"成功" : L"失败") + L"  ·  " + std::to_wstring(a.durationMs) + L" ms",
             Rc(x + leftW + gap + 40, cy + 22, rightW - 60, 18), C_SUB, 12);
        cy += rowH; if (cy > y + cardH - 40) break;
    }
    if (!anyCommand) Text(dc, L"暂无命令记录", Rc(x + leftW + gap + 20, rowY, rightW - 40, 22), C_SUB, 13);
    return y + cardH + 28;
}

int BuildAccounts(HDC dc, int width) {
    int y = BuildHeading(dc, width, L"账号管理", L"配对 Muse 账号、设置主账号与设备名称");
    const int w = width - kPad * 2, x = kPad;
    const size_t count = g_state.accounts.size();
    std::vector<FlowItem> tools;
    if (!g_state.HasMain()) tools.push_back({ACT_PAIR_MAIN, L"配对主账号", STYLE_PRIMARY, true});
    else tools.push_back({ACT_PAIR_EXTRA, L"添加账号", STYLE_PRIMARY, true});
    if (count >= 2) tools.push_back({ACT_PRIMARY, L"设置主账号", STYLE_NORMAL, true});
    if (count >= 1) tools.push_back({ACT_DEVICE_NAME, L"修改设备名称", STYLE_NORMAL, true});
    y += FlowButtons(dc, x, y, w, tools, C_BG) + 18;

    if (count == 0) {
        const int h = 176; Card(dc, Rc(x, y, w, h));
        Text(dc, L"先配对一个 Muse 账号", Rc(x + 24, y + 26, w - 48, 32), C_TEXT, 20, true);
        Text(dc, L"配对时会打开命令行窗口：粘贴 SDK token，然后在手机 Muse App 里添加设备。需要先用 Zadig 把蓝牙适配器切到 WinUSB。",
             Rc(x + 24, y + 70, w - 48, 48), C_SUB, 13, false, DT_LEFT | DT_TOP | DT_WORDBREAK | DT_NOPREFIX);
        Text(dc, L"配对完成后，选“启动守护进程”或在设置里安装登录自启。", Rc(x + 24, y + 128, w - 48, 22), C_ACCENT, 13, true);
        y += h + 16;
    } else {
        const int cols = w >= 720 ? 2 : 1, gap = 16, cardW = (w - gap * (cols - 1)) / cols, cardH = 150;
        for (size_t i = 0; i < count; ++i) {
            const Account& a = g_state.accounts[i];
            const int cx = x + static_cast<int>(i % cols) * (cardW + gap), cy = y + static_cast<int>(i / cols) * (cardH + gap);
            const COLORREF c = !g_state.snapshotFresh ? C_HINT : (a.connected ? C_GREEN : C_RED);
            Card(dc, Rc(cx, cy, cardW, cardH));
            if (dc) RoundRectFill(dc, Rc(cx, cy + 18, 4, cardH - 36), c, c, 2, 0);
            Text(dc, a.name, Rc(cx + 22, cy + 18, cardW - 130, 28), C_TEXT, 18, true);
            Badge(dc, Rc(cx + cardW - 20 - 84, cy + 20, 84, 26), !g_state.snapshotFresh ? L"状态未知" : (a.connected ? L"在线" : L"离线"), c);
            std::wstring role = a.primary ? L"主账号 · 可随时取得键鼠控制权" : L"辅助账号";
            if (!g_state.controller.empty() && g_state.controller == a.name) role = (a.primary ? L"主账号" : L"辅助账号") + std::wstring(L" · 正在控制键鼠");
            Text(dc, role, Rc(cx + 22, cy + 54, cardW - 44, 20), C_ACCENT, 13, true);
            if (dc) FillRect(dc, Rc(cx + 22, cy + 86, cardW - 44, 1), C_LINE);
            Text(dc, L"最近命令", Rc(cx + 22, cy + 96, 80, 20), C_HINT, 12);
            Text(dc, a.command.empty() ? L"暂无" : a.command, Rc(cx + 100, cy + 96, cardW - 122, 20), C_TEXT, 13, true);
            Text(dc, a.command.empty() ? L"收到命令后显示执行结果" : (a.lastOk ? L"执行成功" : L"执行失败") + std::wstring(L" · ") + std::to_wstring(a.durationMs) + L" ms",
                 Rc(cx + 100, cy + 118, cardW - 122, 18), a.command.empty() ? C_HINT : (a.lastOk ? C_GREEN : C_RED), 12);
        }
        y += static_cast<int>((count + cols - 1) / cols) * (cardH + gap);
    }
    Text(dc, L"主账号修改后几秒内生效；新增的账号需要重启守护进程后才会上线。", Rc(x, y + 2, w, 40), C_HINT, 12, false, DT_LEFT | DT_TOP | DT_WORDBREAK | DT_NOPREFIX);
    return y + 48;
}

int BuildSettings(HDC dc, int width) {
    int y = BuildHeading(dc, width, L"设置", L"外观、启动方式、日志与高级选项");
    const int w = width - kPad * 2, x = kPad, gap = 16;

    // Appearance
    {
        const int h = 150; Card(dc, Rc(x, y, w, h));
        Text(dc, L"外观", Rc(x + 22, y + 18, w - 44, 24), C_TEXT, 16, true);
        Text(dc, L"主题色", Rc(x + 22, y + 52, 120, 20), C_SUB, 12);
        const int cell = 42;
        for (int i = 0; i < kAccentCount; ++i) {
            const int sx = x + 22 + i * cell;
            const bool selected = i == g_accentIndex;
            Place(dc, static_cast<Action>(ACT_ACCENT_0 + i), Rc(sx, y + 78, 32, 32), kAccents[i].name, STYLE_SWATCH, C_CARD, true, selected,
                  std::wstring(L"主题色 ") + kAccents[i].name + (selected ? L"（已选）" : L""));
            Text(dc, kAccents[i].name, Rc(sx - 5, y + 114, 42, 18), selected ? C_TEXT : C_HINT, 12, selected, DT_CENTER | DT_VCENTER | DT_SINGLELINE);
        }
        const int modeX = x + 22 + kAccentCount * cell + 20;
        if (dc) FillRect(dc, Rc(modeX - 14, y + 56, 1, 76), C_LINE);
        Text(dc, L"背景", Rc(modeX, y + 52, 120, 20), C_SUB, 12);
        const wchar_t* labels[3] = {L"深色", L"浅色", L"跟随系统"};
        const int modeW = std::max(64, (x + w - 22 - modeX - 12) / 3);
        for (int i = 0; i < 3; ++i) {
            const bool selected = g_themeMode == i;
            Place(dc, static_cast<Action>(ACT_MODE_DARK + i), Rc(modeX + i * (modeW + 6), y + 78, modeW, 34), labels[i], STYLE_SEGMENT, C_CARD, true, selected,
                  std::wstring(L"背景 ") + labels[i] + (selected ? L"（已选）" : L""));
        }
        y += h + gap;
    }
    // Startup
    {
        const PendingOp* installing = FindPending(ACT_AUTOSTART); const PendingOp* installingAdmin = FindPending(ACT_AUTOSTART_ADMIN);
        const PendingOp* removing = FindPending(ACT_REMOVE_AUTOSTART);
        std::wstring taskLine = !g_state.taskKnown ? L"登录自启：正在查询…" :
            (g_state.taskExists ? (g_state.taskElevated ? L"登录自启：已安装（管理员权限）" : L"登录自启：已安装（普通权限）") : L"登录自启：未安装");
        const int top = y;
        const bool busy = installingAdmin || installing || removing;
        const int buttons1Y = top + 82;
        const int h1 = FlowButtons(dc, x + 22, buttons1Y, w - 44, {
            {ACT_AUTOSTART_ADMIN, installingAdmin ? L"安装中…" : L"以管理员安装自启（推荐）", STYLE_PRIMARY, !busy},
            {ACT_AUTOSTART, installing ? L"安装中…" : L"以普通权限安装自启", STYLE_NORMAL, !busy},
            {ACT_REMOVE_AUTOSTART, removing ? L"卸载中…" : L"卸载自启", STYLE_NORMAL, g_state.taskExists && !busy},
        }, C_CARD);
        const int sepY = buttons1Y + h1 + 20, buttons2Y = sepY + 72;
        const int h2 = FlowButtons(dc, x + 22, buttons2Y, w - 44, {
            {ACT_START_FOREGROUND, L"前台启动", STYLE_NORMAL, !g_state.running},
            {ACT_START_ADMIN, L"以管理员前台启动", STYLE_NORMAL, !g_state.running},
        }, C_CARD);
        const int bottom = buttons2Y + h2 + 22;
        Card(dc, Rc(x, top, w, bottom - top));
        Text(dc, L"启动方式", Rc(x + 22, top + 18, w - 44, 24), C_TEXT, 16, true);
        Text(dc, taskLine, Rc(x + 22, top + 50, w - 44, 20), g_state.taskExists ? C_GREEN : C_SUB, 13, true);
        if (dc) FillRect(dc, Rc(x + 22, sepY, w - 44, 1), C_LINE);
        Text(dc, L"前台诊断", Rc(x + 22, sepY + 14, w - 44, 20), C_TEXT, 14, true);
        Text(dc, L"在命令行窗口里运行守护进程，便于查看实时输出；关闭窗口即停止。已在运行时需先停止。", Rc(x + 22, sepY + 38, w - 44, 20), C_SUB, 12);
        const int inner = bottom;
        y = inner + gap;
    }
    // Logs and files
    {
        const int top = y; int inner = top + 18;
        const std::pair<const wchar_t*, std::wstring> paths[3] = {{L"状态目录", g_stateDir}, {L"运行日志", g_logFile}, {L"命令目录", g_commandsDir}};
        inner += 32;
        inner += 3 * 24 + 12;
        inner += FlowButtons(dc, x + 22, inner, w - 44, {
            {ACT_LOGS, L"打开运行日志", STYLE_NORMAL, true}, {ACT_ACTION_LOG, L"打开操作日志", STYLE_NORMAL, true},
            {ACT_STATE_DIR, L"打开状态目录", STYLE_NORMAL, true}, {ACT_COMMANDS, L"自定义命令文件夹", STYLE_NORMAL, true},
        }, C_CARD) + 20;
        Card(dc, Rc(x, top, w, inner - top));
        Text(dc, L"日志与文件", Rc(x + 22, top + 18, w - 44, 24), C_TEXT, 16, true);
        for (int i = 0; i < 3; ++i) {
            Text(dc, paths[i].first, Rc(x + 22, top + 50 + i * 24, 80, 20), C_HINT, 12);
            Text(dc, paths[i].second, Rc(x + 104, top + 50 + i * 24, w - 126, 20), C_SUB, 12, false, DT_LEFT | DT_VCENTER | DT_SINGLELINE | DT_PATH_ELLIPSIS | DT_NOPREFIX);
        }
        y = inner + gap;
    }
    // Advanced
    {
        struct Row { Action action; const wchar_t* title; const wchar_t* desc; const wchar_t* button; };
        const Row rows[3] = {
            {ACT_RDP, L"切换到本机控制台", L"断开当前远程桌面窗口，桌面保持运行，Muse 仍可操作。", L"切换"},
            {ACT_MENU, L"数字管理菜单", L"打开原 PowerShell 菜单，包含全部操作。", L"打开菜单"},
            {ACT_EXIT, L"退出 Muse Gadget Hub", L"关闭控制中心和托盘图标，不会停止守护进程。", L"退出"},
        };
        const int rowH = 64, h = 18 + 32 + 3 * rowH + 8;
        Card(dc, Rc(x, y, w, h));
        Text(dc, L"高级", Rc(x + 22, y + 18, w - 44, 24), C_TEXT, 16, true);
        for (int i = 0; i < 3; ++i) {
            const int ry = y + 50 + i * rowH;
            if (dc) FillRect(dc, Rc(x + 22, ry, w - 44, 1), C_LINE);
            Text(dc, rows[i].title, Rc(x + 22, ry + 12, w - 200, 22), C_TEXT, 14, true);
            Text(dc, rows[i].desc, Rc(x + 22, ry + 34, w - 200, 20), C_SUB, 12);
            Place(dc, rows[i].action, Rc(x + w - 22 - 112, ry + 14, 112, 36), rows[i].button, STYLE_NORMAL, C_CARD);
        }
        y += h + 28;
    }
    return y;
}
int BuildPage(HDC dc, int widthDip) {
    switch (g_page) {
        case PAGE_HOME: return BuildHome(dc, widthDip);
        case PAGE_ACCOUNTS: return BuildAccounts(dc, widthDip);
        case PAGE_SETTINGS: return BuildSettings(dc, widthDip);
    }
    return 0;
}

// ---------------------------------------------------------------------------------------------
// Layout
// ---------------------------------------------------------------------------------------------
void SetStatic(HWND& control, int id, RECT rc, const std::wstring& text) {
    if (!control) control = CreateWindowExW(0, L"STATIC", text.c_str(), WS_CHILD | WS_VISIBLE | SS_OWNERDRAW | SS_NOPREFIX,
        rc.left, rc.top, rc.right - rc.left, rc.bottom - rc.top, g_hwnd, reinterpret_cast<HMENU>(static_cast<INT_PTR>(id)), g_instance, nullptr);
    if (!control) return;
    wchar_t current[256]{}; GetWindowTextW(control, current, 256);
    if (text != current) { SetWindowTextW(control, text.c_str()); InvalidateRect(control, nullptr, FALSE); }
    RECT now{}; GetWindowRect(control, &now); MapWindowPoints(nullptr, g_hwnd, reinterpret_cast<POINT*>(&now), 2);
    if (!EqualRect(&now, &rc)) MoveWindow(control, rc.left, rc.top, rc.right - rc.left, rc.bottom - rc.top, TRUE);
}
RECT SidebarStatusCard(int clientH) { return RECT{D(14), clientH - D(14 + 84), D(kSidebarW - 14), clientH - D(14)}; }
void LayoutContent() {
    if (!g_content || g_inLayout) return;
    g_inLayout = true;
    for (int pass = 0; pass < 3; ++pass) {
        RECT client{}; GetClientRect(g_content, &client);
        const int widthDip = std::max(560, ToDip(client.right)), viewPx = client.bottom;
        for (auto& [id, c] : g_controls) if (c.parent == g_content || c.parent == nullptr) c.placed = false;
        g_layoutParent = g_content;
        g_contentHeightDip = BuildPage(nullptr, widthDip);
        const int maxScroll = std::max(0, D(g_contentHeightDip) - viewPx);
        const int clamped = std::clamp(g_scrollPx, 0, maxScroll);
        SCROLLINFO si{sizeof(si), SIF_RANGE | SIF_PAGE | SIF_POS, 0, std::max(0, D(g_contentHeightDip) - 1), static_cast<UINT>(std::max(0, viewPx)), clamped, 0};
        SetScrollInfo(g_content, SB_VERT, &si, TRUE);
        RECT after{}; GetClientRect(g_content, &after);
        if (clamped != g_scrollPx) { g_scrollPx = clamped; continue; }
        if (after.right != client.right || after.bottom != client.bottom) continue;  // scrollbar appeared or vanished
        break;
    }
    ApplyControls(g_content);
    g_inLayout = false;
    InvalidateRect(g_content, nullptr, FALSE);
}
void LayoutMain() {
    if (!g_hwnd) return;
    RECT client{}; GetClientRect(g_hwnd, &client);
    for (auto& [id, c] : g_controls) if (c.parent == g_hwnd) c.placed = false;
    g_layoutParent = g_hwnd;
    const struct { Action action; Page page; const wchar_t* label; } nav[3] = {
        {ACT_NAV_HOME, PAGE_HOME, L"设备总览"}, {ACT_NAV_ACCOUNTS, PAGE_ACCOUNTS, L"账号管理"}, {ACT_NAV_SETTINGS, PAGE_SETTINGS, L"设置"}};
    for (int i = 0; i < 3; ++i) {
        RECT rc{D(12), D(kHeaderH + 16 + i * 52), D(kSidebarW - 12), D(kHeaderH + 16 + i * 52 + 46)};
        Place(nullptr, nav[i].action, rc, nav[i].label, STYLE_NAV, C_BG, true, g_page == nav[i].page,
              std::wstring(nav[i].label) + (g_page == nav[i].page ? L"（当前页）" : L""));
    }
    ApplyControls(g_hwnd);
    const RECT card = SidebarStatusCard(client.bottom);
    SetStatic(g_statusControl, kStatusControlId, RECT{card.left + D(34), card.top + D(14), card.right - D(12), card.top + D(40)}, CurrentStatus().title);
    SetStatic(g_statusTimeControl, kStatusTimeControlId, RECT{card.left + D(16), card.top + D(46), card.right - D(12), card.top + D(70)}, StatusTimeText());
    if (g_content) {
        RECT rc{D(kSidebarW), D(kHeaderH), client.right, client.bottom - D(kStatusBarH)};
        RECT now{}; GetWindowRect(g_content, &now); MapWindowPoints(nullptr, g_hwnd, reinterpret_cast<POINT*>(&now), 2);
        if (!EqualRect(&now, &rc)) MoveWindow(g_content, rc.left, rc.top, std::max(0L, rc.right - rc.left), std::max(0L, rc.bottom - rc.top), TRUE);
        else LayoutContent();
    }
    InvalidateRect(g_hwnd, nullptr, FALSE);
}
void ScrollTo(int px) {
    RECT client{}; GetClientRect(g_content, &client);
    const int clamped = std::clamp(px, 0, std::max(0, D(g_contentHeightDip) - static_cast<int>(client.bottom)));
    if (clamped == g_scrollPx) return;
    g_scrollPx = clamped; LayoutContent();
}

// Keyboard focus moved to a button that is scrolled out of view: bring it in.
void EnsureVisible(RECT rc) {
    RECT client{}; GetClientRect(g_content, &client);
    const int margin = D(16);
    if (rc.top < margin) ScrollTo(g_scrollPx + rc.top - margin);
    else if (rc.bottom > client.bottom - margin) ScrollTo(g_scrollPx + rc.bottom - client.bottom + margin);
}

// ---------------------------------------------------------------------------------------------
// Painting
// ---------------------------------------------------------------------------------------------
void PaintMain(HDC dc, int width, int height) {
    FillRect(dc, RECT{0, 0, width, height}, C_BG);
    // Header
    FillRect(dc, RECT{0, 0, width, D(kHeaderH)}, C_CARD);
    FillRect(dc, RECT{0, D(kHeaderH) - D(1), width, D(kHeaderH)}, C_LINE);
    if (g_iconLarge) DrawIconEx(dc, D(22), D(14), g_iconLarge, D(32), D(32), 0, nullptr, DI_NORMAL);
    Text(dc, L"Muse Gadget Hub", RECT{D(66), 0, D(400), D(kHeaderH)}, C_TEXT, 18, true);
    const std::wstring machine = g_state.hostname.empty() ? MachineName() : g_state.hostname;
    const std::wstring version = g_state.version.empty() ? L"" : L"  ·  v" + g_state.version;
    Text(dc, machine + version, RECT{D(400), 0, width - D(24), D(kHeaderH)}, C_SUB, 13, false, kLine | DT_RIGHT);
    // Sidebar
    FillRect(dc, RECT{D(kSidebarW) - D(1), D(kHeaderH), D(kSidebarW), height}, C_LINE);
    const RECT card = SidebarStatusCard(height);
    RoundRectFill(dc, card, C_CARD, C_LINE, 12);
    Circle(dc, card.left + D(22), card.top + D(27), D(10), CurrentStatus().color);
    // Status bar
    RECT bar{D(kSidebarW), height - D(kStatusBarH), width, height};
    FillRect(dc, bar, C_CARD); FillRect(dc, RECT{bar.left, bar.top, bar.right, bar.top + D(1)}, C_LINE);
    if (!g_notice.text.empty()) {
        const COLORREF c = g_notice.kind == NOTICE_SUCCESS ? C_GREEN : g_notice.kind == NOTICE_WARNING ? C_AMBER : g_notice.kind == NOTICE_ERROR ? C_RED : C_ACCENT;
        Circle(dc, bar.left + D(20), (bar.top + bar.bottom) / 2, D(8), c);
        Text(dc, g_notice.text, RECT{bar.left + D(32), bar.top, bar.right - D(200), bar.bottom}, c, 12, true);
    } else {
        Text(dc, L"Ctrl+1/2/3 切换页面  ·  F5 刷新", RECT{bar.left + D(16), bar.top, bar.right - D(200), bar.bottom}, C_HINT, 12);
    }
    Text(dc, StatusTimeText(), RECT{bar.right - D(200), bar.top, bar.right - D(16), bar.bottom}, C_HINT, 12, false, kLine | DT_RIGHT);
}
void PaintContent(HDC dc, int width, int height) {
    FillRect(dc, RECT{0, 0, width, height}, C_BG);
    BuildPage(dc, std::max(560, ToDip(width)));
}
template <class F> void Buffered(HWND hwnd, F paint) {
    PAINTSTRUCT ps{}; HDC target = BeginPaint(hwnd, &ps); RECT client{}; GetClientRect(hwnd, &client);
    const int w = std::max(1L, client.right), h = std::max(1L, client.bottom);
    HDC mem = CreateCompatibleDC(target); HBITMAP bmp = CreateCompatibleBitmap(target, w, h); HGDIOBJ old = SelectObject(mem, bmp);
    paint(mem, w, h);
    BitBlt(target, 0, 0, w, h, mem, 0, 0, SRCCOPY);
    SelectObject(mem, old); DeleteObject(bmp); DeleteDC(mem); EndPaint(hwnd, &ps);
}
void PaintButton(HDC dc, RECT rc, const Control& c, UINT state) {
    FillRect(dc, rc, c.surface);
    const bool disabled = (state & ODS_DISABLED) != 0 || !c.enabled, pressed = (state & ODS_SELECTED) != 0;
    const bool hot = c.hot && !disabled, focused = (state & ODS_FOCUS) != 0;
    const AccentPalette& accent = kAccents[g_accentIndex];
    COLORREF fill = C_CARD, border = C_LINE, text = C_TEXT; BYTE borderAlpha = 255; int size = 13; bool bold = true; int radius = 9;
    switch (c.style) {
        case STYLE_SWATCH: {
            const int cx = (rc.left + rc.right) / 2, cy = (rc.top + rc.bottom) / 2, d = std::min(rc.right - rc.left, rc.bottom - rc.top);
            if (c.selected || hot) Ring(dc, cx, cy, d - D(2), c.selected ? C_TEXT : C_HINT, static_cast<float>(D(2)));
            const int inner = d - D(c.selected ? 10 : 8);
            Gp gp(dc);
            Gdiplus::RectF r(cx - inner / 2.0f, cy - inner / 2.0f, static_cast<float>(inner), static_cast<float>(inner));
            Gdiplus::LinearGradientBrush brush(r, GpColor(kAccents[c.action - ACT_ACCENT_0].a), GpColor(kAccents[c.action - ACT_ACCENT_0].b), Gdiplus::LinearGradientModeForwardDiagonal);
            gp.g.FillEllipse(&brush, r);
            if (focused) Ring(dc, cx, cy, d + D(1), C_ACCENT, 1.0f);
            return;
        }
        case STYLE_NAV: {
            const Page page = c.action == ACT_NAV_HOME ? PAGE_HOME : c.action == ACT_NAV_ACCOUNTS ? PAGE_ACCOUNTS : PAGE_SETTINGS;
            const bool active = g_page == page;
            if (active) RoundRectFill(dc, rc, Blend(C_ACCENT, C_BG, g_darkTheme ? 40 : 28), C_LINE, 10, 0);
            else if (hot) RoundRectFill(dc, rc, Blend(C_TEXT, C_BG, 14), C_LINE, 10, 0);
            if (active) RoundRectFill(dc, RECT{rc.left, rc.top + D(12), rc.left + D(3), rc.bottom - D(12)}, C_ACCENT, C_ACCENT, 2, 0);
            const COLORREF tint = active ? C_ACCENT : C_SUB;
            DrawNavIcon(dc, RECT{rc.left + D(12), rc.top, rc.left + D(40), rc.bottom}, page, tint);
            Text(dc, c.label, RECT{rc.left + D(48), rc.top, rc.right - D(8), rc.bottom}, active ? C_TEXT : C_SUB, 14, active);
            if (focused) {
                Gp gp(dc); Gdiplus::Pen pen(GpColor(C_ACCENT), static_cast<float>(D(2))); const float o = static_cast<float>(D(1));
                Gdiplus::GraphicsPath path; RoundPath(path, Gdiplus::RectF(rc.left + o, rc.top + o, rc.right - rc.left - 2 * o, rc.bottom - rc.top - 2 * o), static_cast<float>(D(10)));
                gp.g.DrawPath(&pen, &path);
            }
            return;
        }
        case STYLE_PRIMARY:
            fill = disabled ? Blend(C_PRIMARY, C_CARD, 90) : (pressed ? Blend(C_PRIMARY, RGB(0, 0, 0), 210) : (hot ? Blend(C_PRIMARY, RGB(255, 255, 255), 225) : C_PRIMARY));
            borderAlpha = 0; text = disabled ? Blend(RGB(255, 255, 255), C_CARD, 170) : RGB(255, 255, 255);
            break;
        case STYLE_DANGER:
            fill = Blend(C_RED, C_CARD, hot ? 46 : 26); border = Blend(C_RED, C_CARD, 120); text = C_RED;
            break;
        case STYLE_ON_HERO:
        case STYLE_ON_HERO_DANGER: {
            const COLORREF white = RGB(255, 255, 255);
            fill = disabled ? Blend(white, accent.headA, 60) : (pressed ? Blend(white, accent.headA, 200) : (hot ? white : Blend(white, accent.headA, 236)));
            borderAlpha = 0;
            text = disabled ? Blend(white, accent.headA, 170) : (c.style == STYLE_ON_HERO_DANGER ? RGB(185, 28, 28) : accent.headA);
            break;
        }
        case STYLE_SEGMENT:
            if (c.selected) { fill = Blend(C_ACCENT, C_CARD, g_darkTheme ? 44 : 30); border = C_ACCENT; text = g_darkTheme ? C_TEXT : C_ACCENT; }
            else { fill = hot ? Blend(C_TEXT, C_CARD, 12) : C_CARD; text = C_SUB; }
            bold = c.selected; radius = 8;
            break;
        case STYLE_NORMAL:
        default:
            fill = disabled ? C_CARD_ALT : (pressed ? Blend(C_ACCENT, C_CARD, 40) : (hot ? Blend(C_ACCENT, C_CARD, 20) : C_CARD));
            border = hot && !disabled ? Blend(C_ACCENT, C_CARD, 150) : C_LINE; text = disabled ? C_HINT : C_TEXT;
            break;
    }
    RoundRectFill(dc, rc, fill, border, radius, borderAlpha);
    RECT tx = rc; InflateRect(&tx, -D(10), 0);
    Text(dc, c.label, tx, text, size, bold, DT_CENTER | DT_VCENTER | DT_SINGLELINE | DT_END_ELLIPSIS);
    if (focused) {
        Gp gp(dc); Gdiplus::Pen pen(GpColor(c.style == STYLE_ON_HERO || c.style == STYLE_ON_HERO_DANGER ? RGB(255, 255, 255) : C_ACCENT), static_cast<float>(D(2)));
        const float o = static_cast<float>(D(1));
        Gdiplus::GraphicsPath path; RoundPath(path, Gdiplus::RectF(rc.left + o, rc.top + o, rc.right - rc.left - 2 * o, rc.bottom - rc.top - 2 * o), static_cast<float>(D(radius)));
        gp.g.DrawPath(&pen, &path);
    }
}
bool HandleDrawItem(const DRAWITEMSTRUCT* item) {
    if (!item) return false;
    if (item->CtlType == ODT_STATIC && (item->CtlID == kStatusControlId || item->CtlID == kStatusTimeControlId)) {
        const RECT rc = item->rcItem; HDC mem = CreateCompatibleDC(item->hDC);
        HBITMAP bmp = CreateCompatibleBitmap(item->hDC, std::max(1L, rc.right - rc.left), std::max(1L, rc.bottom - rc.top)); HGDIOBJ old = SelectObject(mem, bmp);
        RECT local{0, 0, rc.right - rc.left, rc.bottom - rc.top}; FillRect(mem, local, C_CARD);
        wchar_t label[256]{}; GetWindowTextW(item->hwndItem, label, 256);
        if (item->CtlID == kStatusControlId) Text(mem, label, local, C_TEXT, 13, true);
        else Text(mem, label, local, C_SUB, 12);
        BitBlt(item->hDC, rc.left, rc.top, local.right, local.bottom, mem, 0, 0, SRCCOPY);
        SelectObject(mem, old); DeleteObject(bmp); DeleteDC(mem);
        return true;
    }
    if (item->CtlType == ODT_BUTTON && item->CtlID >= static_cast<UINT>(kControlBase)) {
        auto it = g_controls.find(static_cast<int>(item->CtlID) - kControlBase);
        if (it == g_controls.end()) return false;
        UINT state = item->itemState; if (GetFocus() != item->hwndItem || (state & ODS_NOFOCUSRECT)) state &= ~ODS_FOCUS;
        const RECT rc = item->rcItem; const int w = std::max(1L, rc.right - rc.left), h = std::max(1L, rc.bottom - rc.top);
        HDC mem = CreateCompatibleDC(item->hDC); HBITMAP bmp = CreateCompatibleBitmap(item->hDC, w, h); HGDIOBJ old = SelectObject(mem, bmp);
        PaintButton(mem, RECT{0, 0, w, h}, it->second, state);
        BitBlt(item->hDC, rc.left, rc.top, w, h, mem, 0, 0, SRCCOPY);
        SelectObject(mem, old); DeleteObject(bmp); DeleteDC(mem);
        return true;
    }
    return false;
}

// ---------------------------------------------------------------------------------------------
// Theme application (title bar, scrollbar)
// ---------------------------------------------------------------------------------------------
void ApplyWindowChrome() {
    static auto dwmSet = LoadProc<DwmSetAttributeFn>(L"dwmapi.dll", "DwmSetWindowAttribute");
    static auto setTheme = LoadProc<SetWindowThemeFn>(L"uxtheme.dll", "SetWindowTheme");
    if (dwmSet && g_hwnd) {
        BOOL dark = g_darkTheme ? TRUE : FALSE;
        if (FAILED(dwmSet(g_hwnd, 20, &dark, sizeof(dark)))) dwmSet(g_hwnd, 19, &dark, sizeof(dark));
    }
    if (setTheme && g_content) setTheme(g_content, g_darkTheme ? L"DarkMode_Explorer" : L"Explorer", nullptr);
}
void RefreshTheme() {
    ApplyThemePalette(); ApplyWindowChrome();
    LayoutMain();
    RedrawWindow(g_hwnd, nullptr, nullptr, RDW_INVALIDATE | RDW_ALLCHILDREN | RDW_FRAME);
}

// ---------------------------------------------------------------------------------------------
// Tray
// ---------------------------------------------------------------------------------------------
void CopyTip(wchar_t* dst, size_t capacity, const std::wstring& text) {
    if (!capacity) return;
    wcsncpy(dst, text.c_str(), capacity - 1); dst[capacity - 1] = L'\0';
}
void AddTrayIcon() {
    if (!g_hwnd) return;
    NOTIFYICONDATAW nid{}; nid.cbSize = sizeof(nid); nid.hWnd = g_hwnd; nid.uID = kTrayId;
    nid.uFlags = NIF_MESSAGE | NIF_ICON | NIF_TIP; nid.uCallbackMessage = kTrayMessage; nid.hIcon = g_iconSmall;
    CopyTip(nid.szTip, sizeof(nid.szTip) / sizeof(nid.szTip[0]), L"Muse Gadget · " + CurrentStatus().title);
    Shell_NotifyIconW(NIM_ADD, &nid);
}
void UpdateTray() {
    if (!g_hwnd) return;
    NOTIFYICONDATAW nid{}; nid.cbSize = sizeof(nid); nid.hWnd = g_hwnd; nid.uID = kTrayId; nid.uFlags = NIF_TIP;
    CopyTip(nid.szTip, sizeof(nid.szTip) / sizeof(nid.szTip[0]), L"Muse Gadget · " + CurrentStatus().title);
    Shell_NotifyIconW(NIM_MODIFY, &nid);
}
void TrayBalloon(const std::wstring& title, const std::wstring& text) {
    NOTIFYICONDATAW nid{}; nid.cbSize = sizeof(nid); nid.hWnd = g_hwnd; nid.uID = kTrayId; nid.uFlags = NIF_INFO; nid.dwInfoFlags = NIIF_INFO;
    CopyTip(nid.szInfoTitle, sizeof(nid.szInfoTitle) / sizeof(nid.szInfoTitle[0]), title);
    CopyTip(nid.szInfo, sizeof(nid.szInfo) / sizeof(nid.szInfo[0]), text);
    Shell_NotifyIconW(NIM_MODIFY, &nid);
}

// ---------------------------------------------------------------------------------------------
// Actions
// ---------------------------------------------------------------------------------------------
void SetNotice(const std::wstring& text, NoticeKind kind, ULONGLONG lifetimeMs = 10000) {
    g_notice = Notice{text, kind, GetTickCount64() + lifetimeMs};
    if (g_hwnd) { RECT client{}; GetClientRect(g_hwnd, &client); RECT bar{D(kSidebarW), client.bottom - D(kStatusBarH), client.right, client.bottom}; InvalidateRect(g_hwnd, &bar, FALSE); }
}
struct JobStart { Action action; std::wstring command; DWORD flags; bool hidden; };
DWORD WINAPI JobThread(LPVOID param) {
    std::unique_ptr<JobStart> job(static_cast<JobStart*>(param));
    auto* result = new JobResult{job->action, false, 0};
    STARTUPINFOW si{}; si.cb = sizeof(si); PROCESS_INFORMATION pi{};
    if (job->hidden) { si.dwFlags = STARTF_USESHOWWINDOW; si.wShowWindow = SW_HIDE; }
    std::wstring cmd = job->command;
    if (CreateProcessW(nullptr, cmd.data(), nullptr, nullptr, FALSE, job->flags, nullptr, g_appDir.c_str(), &si, &pi)) {
        result->launched = true;
        WaitForSingleObject(pi.hProcess, INFINITE);
        GetExitCodeProcess(pi.hProcess, &result->exitCode);
        CloseHandle(pi.hThread); CloseHandle(pi.hProcess);
    }
    if (!PostMessageW(g_hwnd, kJobMessage, 0, reinterpret_cast<LPARAM>(result))) delete result;
    return 0;
}
// item: Muse-Gadget.ps1 argument. console: show a console window (keyboard input or live output).
bool RunScript(Action action, const std::wstring& item, bool console, bool keepOpen = false) {
    if (!Exists(g_psScript)) {
        SetNotice(L"找不到 Muse-Gadget.ps1，请确认它和本程序在同一目录。", NOTICE_ERROR); return false;
    }
    if (console && !keepOpen && !g_consoleHintShown) {
        g_consoleHintShown = true;
        if (MessageBoxW(g_hwnd, L"这一步需要在命令行窗口里输入，将打开一个临时 PowerShell 窗口。\n完成后关闭该窗口即可，状态会自动刷新。",
                        L"Muse Gadget Hub", MB_ICONINFORMATION | MB_OKCANCEL) != IDOK) return false;
    }
    std::wstring cmd = QuoteArg(PowerShellPath()) + L" -NoLogo -NoProfile -ExecutionPolicy Bypass" + (keepOpen ? L" -NoExit" : L"") + L" -File " + QuoteArg(g_psScript);
    if (!item.empty()) cmd += L" " + QuoteArg(item);
    auto* job = new JobStart{action, cmd, static_cast<DWORD>(console ? CREATE_NEW_CONSOLE : CREATE_NO_WINDOW), !console};
    g_busy[static_cast<int>(action)] = true;
    HANDLE thread = CreateThread(nullptr, 0, JobThread, job, 0, nullptr);
    if (!thread) { delete job; g_busy.erase(static_cast<int>(action)); SetNotice(L"无法启动后台任务。", NOTICE_ERROR); return false; }
    CloseHandle(thread);
    LayoutContent();
    return true;
}
void AddPending(Action action, bool startTarget) {
    g_pending.erase(std::remove_if(g_pending.begin(), g_pending.end(), [action](const PendingOp& p) { return p.action == action; }), g_pending.end());
    g_pending.push_back(PendingOp{action, startTarget, GetTickCount64()});
    g_fastPoll = true;
}
const wchar_t* ActionName(Action action) {
    switch (action) {
        case ACT_TOGGLE: return L"启停守护进程";
        case ACT_AUTOSTART: return L"安装登录自启";
        case ACT_AUTOSTART_ADMIN: return L"以管理员安装登录自启";
        case ACT_REMOVE_AUTOSTART: return L"卸载登录自启";
        case ACT_RDP: return L"切换本机控制台";
        default: return L"操作";
    }
}
void ToggleDaemon() {
    if (FindPending(ACT_TOGGLE) || g_busy.count(ACT_TOGGLE)) return;
    if (g_state.running) {
        if (MessageBoxW(g_hwnd, L"停止守护进程会中断这台电脑与 Muse 的连接和远程控制。\n\n仍要停止吗？",
                        L"确认停止守护进程", MB_ICONWARNING | MB_YESNO | MB_DEFBUTTON2) != IDYES) return;
        if (RunScript(ACT_TOGGLE, L"daemon-stop", false)) AddPending(ACT_TOGGLE, false);
    } else {
        if (g_state.accounts.empty()) { SetNotice(L"还没有配对的账号，请先在账号管理里配对。", NOTICE_WARNING); return; }
        if (RunScript(ACT_TOGGLE, L"daemon-start", false)) AddPending(ACT_TOGGLE, true);
    }
    LayoutMain();
}
void OpenTextFile(const std::wstring& path, const std::wstring& placeholder, const wchar_t* title) {
    CreateDirectoryW(g_stateDir.c_str(), nullptr);
    HANDLE file = CreateFileW(path.c_str(), GENERIC_READ | GENERIC_WRITE, FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE, nullptr, OPEN_ALWAYS, FILE_ATTRIBUTE_NORMAL, nullptr);
    if (file == INVALID_HANDLE_VALUE) { MessageBoxW(g_hwnd, (L"无法创建或读取文件。\n\n" + path).c_str(), title, MB_ICONERROR | MB_OK); return; }
    LARGE_INTEGER size{};
    if (GetFileSizeEx(file, &size) && size.QuadPart == 0) {
        const int bytes = WideCharToMultiByte(CP_UTF8, 0, placeholder.data(), static_cast<int>(placeholder.size()), nullptr, 0, nullptr, nullptr);
        std::string utf8 = "\xEF\xBB\xBF"; utf8.resize(3 + static_cast<size_t>(std::max(0, bytes)));
        WideCharToMultiByte(CP_UTF8, 0, placeholder.data(), static_cast<int>(placeholder.size()), utf8.data() + 3, bytes, nullptr, nullptr);
        DWORD written = 0; WriteFile(file, utf8.data(), static_cast<DWORD>(utf8.size()), &written, nullptr);
    }
    CloseHandle(file);
    std::wstring notepad = GetEnv(L"SystemRoot") + L"\\System32\\notepad.exe"; if (!Exists(notepad)) notepad = L"notepad.exe";
    INT_PTR result = reinterpret_cast<INT_PTR>(ShellExecuteW(g_hwnd, L"open", notepad.c_str(), QuoteArg(path).c_str(), g_stateDir.c_str(), SW_SHOWNORMAL));
    if (result <= 32) result = reinterpret_cast<INT_PTR>(ShellExecuteW(g_hwnd, L"open", path.c_str(), nullptr, g_stateDir.c_str(), SW_SHOWNORMAL));
    if (result <= 32) SetNotice(L"无法打开文件：" + path, NOTICE_ERROR);
}
void OpenFolder(const std::wstring& path) {
    CreateDirectoryW(path.c_str(), nullptr);
    if (reinterpret_cast<INT_PTR>(ShellExecuteW(g_hwnd, L"open", L"explorer.exe", QuoteArg(path).c_str(), g_appDir.c_str(), SW_SHOWNORMAL)) <= 32)
        SetNotice(L"无法打开文件夹：" + path, NOTICE_ERROR);
}
void ShowPanel() {
    if (!g_hwnd) return;
    if (IsIconic(g_hwnd)) ShowWindow(g_hwnd, SW_RESTORE); else ShowWindow(g_hwnd, SW_SHOW);
    SetForegroundWindow(g_hwnd);
    g_windowVisible = true; RequestRefresh();
}
void HideToTray() {
    ShowWindow(g_hwnd, SW_HIDE); g_windowVisible = false;
    if (!g_closeHintShown) {
        g_closeHintShown = true; SaveSetting(L"window", L"close_hint_shown", 1);
        TrayBalloon(L"Muse Gadget Hub 仍在运行", L"控制中心已收进托盘。左键托盘图标重新打开，右键可退出。");
    }
}
void SelectPage(Page page) {
    if (g_page == page) return;
    g_page = page; g_scrollPx = 0;
    LayoutMain();
}
void Dispatch(Action action) {
    const int code = static_cast<int>(action);
    if (code >= ACT_ACCENT_0 && code < ACT_ACCENT_0 + kAccentCount) {
        g_accentIndex = code - ACT_ACCENT_0; SaveSetting(L"appearance", L"accent", g_accentIndex); RefreshTheme(); return;
    }
    if (code >= ACT_MODE_DARK && code <= ACT_MODE_SYSTEM) {
        g_themeMode = code - ACT_MODE_DARK; SaveSetting(L"appearance", L"mode", g_themeMode); RefreshTheme(); return;
    }
    switch (action) {
        case ACT_NAV_HOME: SelectPage(PAGE_HOME); break;
        case ACT_NAV_ACCOUNTS: case ACT_GOTO_ACCOUNTS: SelectPage(PAGE_ACCOUNTS); break;
        case ACT_NAV_SETTINGS: SelectPage(PAGE_SETTINGS); break;
        case ACT_TOGGLE: ToggleDaemon(); break;
        case ACT_REFRESH: RequestRefresh(true); SetNotice(L"正在刷新状态…", NOTICE_INFO, 2500); break;
        case ACT_PAIR_MAIN: g_pairBaseline = g_state.accounts.size(); RunScript(action, L"1", true); break;
        case ACT_PAIR_EXTRA: g_pairBaseline = g_state.accounts.size(); RunScript(action, L"11", true); break;
        case ACT_PRIMARY: RunScript(action, L"12", true); break;
        case ACT_DEVICE_NAME: RunScript(action, L"13", true); break;
        case ACT_AUTOSTART: if (RunScript(action, L"4", false)) AddPending(action, true); LayoutContent(); break;
        case ACT_AUTOSTART_ADMIN: if (RunScript(action, L"5", false)) AddPending(action, true); LayoutContent(); break;
        case ACT_REMOVE_AUTOSTART:
            if (MessageBoxW(g_hwnd, L"卸载后，登录 Windows 时不再自动启动守护进程。\n\n确定卸载吗？", L"确认卸载登录自启", MB_ICONQUESTION | MB_YESNO | MB_DEFBUTTON2) == IDYES)
                if (RunScript(action, L"6", false)) { AddPending(action, false); LayoutContent(); }
            break;
        case ACT_START_FOREGROUND:
        case ACT_START_ADMIN:
            if (g_state.running) { SetNotice(L"守护进程已在运行。前台启动前请先停止它，避免两个实例争用同一身份。", NOTICE_WARNING); break; }
            RunScript(action, action == ACT_START_ADMIN ? L"3" : L"2", true, true);
            break;
        case ACT_LOGS: OpenTextFile(g_logFile, L"尚无守护进程日志。启动守护进程后，运行日志会追加到此文件。\r\n", L"运行日志"); break;
        case ACT_ACTION_LOG: OpenTextFile(g_actionLogFile, L"尚无操作记录。控制中心在后台执行的操作会记录到此文件。\r\n", L"操作日志"); break;
        case ACT_STATE_DIR: OpenFolder(g_stateDir); break;
        case ACT_COMMANDS: OpenFolder(g_commandsDir); break;
        case ACT_RDP:
            if (MessageBoxW(g_hwnd, L"切换到本机控制台会断开当前远程桌面窗口，但桌面会继续运行。\n\n确定继续吗？",
                            L"确认切换 Windows 会话", MB_ICONWARNING | MB_YESNO | MB_DEFBUTTON2) == IDYES)
                RunScript(action, L"rdp-confirmed", false);
            break;
        case ACT_MENU: RunScript(action, L"menu", true, true); break;
        case ACT_EXIT: DestroyWindow(g_hwnd); break;
        default: break;
    }
}
void OnJobDone(std::unique_ptr<JobResult> result) {
    g_busy.erase(static_cast<int>(result->action));
    if (!result->launched) {
        g_pending.erase(std::remove_if(g_pending.begin(), g_pending.end(), [&](const PendingOp& p) { return p.action == result->action; }), g_pending.end());
        SetNotice(L"无法启动 Windows PowerShell，操作未执行。", NOTICE_ERROR, 15000);
    } else if (result->exitCode != 0 && (result->action == ACT_TOGGLE || result->action == ACT_AUTOSTART || result->action == ACT_AUTOSTART_ADMIN ||
                                          result->action == ACT_REMOVE_AUTOSTART || result->action == ACT_RDP)) {
        g_pending.erase(std::remove_if(g_pending.begin(), g_pending.end(), [&](const PendingOp& p) { return p.action == result->action; }), g_pending.end());
        SetNotice(std::wstring(ActionName(result->action)) + L"失败（退出码 " + std::to_wstring(result->exitCode) + L"），详情见设置 › 操作日志。", NOTICE_ERROR, 20000);
    } else if (result->action == ACT_RDP) {
        SetNotice(L"已提交切换本机控制台。", NOTICE_SUCCESS);
    }
    RequestRefresh(true);
    LayoutMain();
}
// Settles pending operations against the latest state.
void ResolvePending() {
    const ULONGLONG now = GetTickCount64();
    for (auto it = g_pending.begin(); it != g_pending.end();) {
        bool done = false;
        switch (it->action) {
            case ACT_TOGGLE: done = it->startTarget ? g_state.running : !g_state.running; break;
            case ACT_AUTOSTART: done = g_state.taskKnown && g_state.taskExists && !g_state.taskElevated; break;
            case ACT_AUTOSTART_ADMIN: done = g_state.taskKnown && g_state.taskExists && g_state.taskElevated; break;
            case ACT_REMOVE_AUTOSTART: done = g_state.taskKnown && !g_state.taskExists; break;
            default: done = true; break;
        }
        if (done) {
            if (it->action == ACT_TOGGLE) SetNotice(it->startTarget ? L"守护进程已启动。" : L"守护进程已停止。", NOTICE_SUCCESS);
            else if (it->action == ACT_REMOVE_AUTOSTART) SetNotice(L"登录自启已卸载。", NOTICE_SUCCESS);
            else SetNotice(L"登录自启已安装。", NOTICE_SUCCESS);
            it = g_pending.erase(it); continue;
        }
        if (now - it->since > kPendingTimeoutMs && !g_busy.count(it->action)) {
            SetNotice(std::wstring(ActionName(it->action)) + L"在 30 秒内没有生效。若弹出了管理员确认请先处理，详情见设置 › 操作日志。", NOTICE_WARNING, 20000);
            it = g_pending.erase(it); continue;
        }
        ++it;
    }
    bool needTask = false;
    for (const auto& p : g_pending) if (p.action != ACT_TOGGLE) needTask = true;
    if (needTask) g_taskCacheInvalid = true;
    g_fastPoll = !g_pending.empty();
}
void OnState(std::unique_ptr<AppState> state) {
    g_state = std::move(*state);
    if (g_pairBaseline != static_cast<size_t>(-1) && !g_busy.count(ACT_PAIR_MAIN) && !g_busy.count(ACT_PAIR_EXTRA)) {
        if (g_state.accounts.size() > g_pairBaseline)
            SetNotice(g_state.running ? L"配对成功。重启守护进程后新账号即可上线。" : L"配对成功。启动守护进程后账号即可上线。", NOTICE_SUCCESS, 20000);
        g_pairBaseline = static_cast<size_t>(-1);
    }
    ResolvePending();
    if (!g_notice.text.empty() && GetTickCount64() > g_notice.expires) g_notice = Notice{};
    UpdateTray();
    LayoutMain();  // cheap: only moves controls whose geometry or label changed
}
void ShowTrayMenu() {
    HMENU menu = CreatePopupMenu(); if (!menu) return;
    const StatusInfo status = CurrentStatus();
    AppendMenuW(menu, MF_STRING | MF_GRAYED, 0, status.title.c_str());
    for (const auto& account : g_state.accounts) {
        std::wstring row = account.name + L" · " + (!g_state.snapshotFresh ? L"状态未知" : (account.connected ? L"在线" : L"离线"));
        if (account.primary) row += L" · 主账号";
        if (!g_state.controller.empty() && g_state.controller == account.name) row += L" · 控制中";
        AppendMenuW(menu, MF_STRING | MF_GRAYED, 0, row.c_str());
    }
    AppendMenuW(menu, MF_SEPARATOR, 0, nullptr);
    AppendMenuW(menu, MF_STRING, 501, L"打开控制中心");
    const bool pending = FindPending(ACT_TOGGLE) != nullptr;
    const bool canToggle = !pending && (g_state.running || !g_state.accounts.empty());
    AppendMenuW(menu, MF_STRING | (canToggle ? 0 : MF_GRAYED), 502, pending ? L"处理中…" : (g_state.running ? L"停止守护进程" : L"启动守护进程"));
    AppendMenuW(menu, MF_SEPARATOR, 0, nullptr);
    AppendMenuW(menu, MF_STRING, 503, L"退出 Muse Gadget Hub");
    SetMenuDefaultItem(menu, 501, FALSE);
    POINT p{}; GetCursorPos(&p); SetForegroundWindow(g_hwnd);
    UINT selected = TrackPopupMenu(menu, TPM_RIGHTBUTTON | TPM_RETURNCMD | TPM_NONOTIFY, p.x, p.y, 0, g_hwnd, nullptr);
    DestroyMenu(menu); PostMessageW(g_hwnd, WM_NULL, 0, 0);
    switch (selected) {
        case 501: ShowPanel(); break;
        case 502: ToggleDaemon(); break;
        case 503: Dispatch(ACT_EXIT); break;
        default: break;
    }
    RequestRefresh();
}

// ---------------------------------------------------------------------------------------------
// Window procedures
// ---------------------------------------------------------------------------------------------
LRESULT CALLBACK ContentProc(HWND hwnd, UINT msg, WPARAM wp, LPARAM lp) {
    switch (msg) {
        case WM_ERASEBKGND: return 1;
        case WM_PAINT: Buffered(hwnd, [](HDC dc, int w, int h) { PaintContent(dc, w, h); }); return 0;
        case WM_SIZE: LayoutContent(); return 0;
        case WM_DRAWITEM: if (HandleDrawItem(reinterpret_cast<const DRAWITEMSTRUCT*>(lp))) return TRUE; break;
        case WM_COMMAND:
            if (HIWORD(wp) == BN_CLICKED && LOWORD(wp) >= kControlBase) { Dispatch(static_cast<Action>(LOWORD(wp) - kControlBase)); return 0; }
            break;
        case WM_MOUSEWHEEL: {
            const int delta = GET_WHEEL_DELTA_WPARAM(wp);
            UINT lines = 3; SystemParametersInfoW(SPI_GETWHEELSCROLLLINES, 0, &lines, 0);
            ScrollTo(g_scrollPx - MulDiv(delta, D(24) * static_cast<int>(std::max(1u, std::min(lines, 10u))), WHEEL_DELTA));
            return 0;
        }
        case WM_VSCROLL: {
            RECT client{}; GetClientRect(hwnd, &client);
            SCROLLINFO si{sizeof(si), SIF_ALL, 0, 0, 0, 0, 0}; GetScrollInfo(hwnd, SB_VERT, &si);
            int pos = g_scrollPx;
            switch (LOWORD(wp)) {
                case SB_LINEUP: pos -= D(40); break;
                case SB_LINEDOWN: pos += D(40); break;
                case SB_PAGEUP: pos -= client.bottom - D(40); break;
                case SB_PAGEDOWN: pos += client.bottom - D(40); break;
                case SB_TOP: pos = 0; break;
                case SB_BOTTOM: pos = D(g_contentHeightDip); break;
                case SB_THUMBTRACK: case SB_THUMBPOSITION: pos = si.nTrackPos; break;
                default: break;
            }
            ScrollTo(pos); return 0;
        }
        default: break;
    }
    return DefWindowProcW(hwnd, msg, wp, lp);
}
LRESULT CALLBACK WindowProc(HWND hwnd, UINT msg, WPARAM wp, LPARAM lp) {
    if (msg == g_taskbarCreated && g_taskbarCreated) { AddTrayIcon(); return 0; }
    switch (msg) {
        case WM_CREATE: g_hwnd = hwnd; SetTimer(hwnd, kTickTimer, 1000, nullptr); return 0;
        case WM_TIMER:
            if (wp == kTickTimer) {
                if (!g_notice.text.empty() && GetTickCount64() > g_notice.expires) { g_notice = Notice{}; InvalidateRect(hwnd, nullptr, FALSE); }
                // The daemon's run time ticks every second on the overview.
                if (g_page == PAGE_HOME && IsWindowVisible(hwnd) && g_state.diagnosticsFresh && g_content) InvalidateRect(g_content, nullptr, FALSE);
            }
            return 0;
        case kStateMessage: OnState(std::unique_ptr<AppState>(reinterpret_cast<AppState*>(lp))); return 0;
        case kJobMessage: OnJobDone(std::unique_ptr<JobResult>(reinterpret_cast<JobResult*>(lp))); return 0;
        case kShowMessage: ShowPanel(); return 0;
        case WM_SETTINGCHANGE:
            if (g_themeMode == THEME_SYSTEM && lp && wcscmp(reinterpret_cast<const wchar_t*>(lp), L"ImmersiveColorSet") == 0) RefreshTheme();
            break;
        case WM_THEMECHANGED: case WM_SYSCOLORCHANGE: if (g_themeMode == THEME_SYSTEM) RefreshTheme(); break;
        case WM_DPICHANGED: {
            g_dpi = HIWORD(wp); ClearFonts();
            const RECT* suggested = reinterpret_cast<const RECT*>(lp);
            SetWindowPos(hwnd, nullptr, suggested->left, suggested->top, suggested->right - suggested->left, suggested->bottom - suggested->top, SWP_NOZORDER | SWP_NOACTIVATE);
            LayoutMain(); RedrawWindow(hwnd, nullptr, nullptr, RDW_INVALIDATE | RDW_ALLCHILDREN);
            return 0;
        }
        case WM_DRAWITEM: if (HandleDrawItem(reinterpret_cast<const DRAWITEMSTRUCT*>(lp))) return TRUE; break;
        case WM_COMMAND:
            if (HIWORD(wp) == BN_CLICKED && LOWORD(wp) >= kControlBase) { Dispatch(static_cast<Action>(LOWORD(wp) - kControlBase)); return 0; }
            break;
        case WM_ERASEBKGND: return 1;
        case WM_PAINT: Buffered(hwnd, [](HDC dc, int w, int h) { PaintMain(dc, w, h); }); return 0;
        case WM_SIZE:
            if (wp != SIZE_MINIMIZED) LayoutMain();
            g_windowVisible = wp != SIZE_MINIMIZED && IsWindowVisible(hwnd);
            return 0;
        case WM_GETMINMAXINFO: {
            auto* mmi = reinterpret_cast<MINMAXINFO*>(lp); mmi->ptMinTrackSize.x = D(kWindowMinW); mmi->ptMinTrackSize.y = D(kWindowMinH); return 0;
        }
        case WM_MOUSEWHEEL: if (g_content) return SendMessageW(g_content, msg, wp, lp); return 0;
        case WM_CLOSE: HideToTray(); return 0;
        case kTrayMessage:
            switch (LOWORD(lp)) {
                case WM_LBUTTONUP: case WM_LBUTTONDBLCLK: case NIN_SELECT: case NIN_KEYSELECT: ShowPanel(); break;
                case WM_RBUTTONUP: case WM_CONTEXTMENU: ShowTrayMenu(); break;
                default: break;
            }
            return 0;
        case WM_DESTROY: {
            KillTimer(hwnd, kTickTimer);
            NOTIFYICONDATAW nid{}; nid.cbSize = sizeof(nid); nid.hWnd = hwnd; nid.uID = kTrayId; Shell_NotifyIconW(NIM_DELETE, &nid);
            if (g_quitEvent) SetEvent(g_quitEvent);
            if (g_workerThread) { WaitForSingleObject(g_workerThread, 3000); CloseHandle(g_workerThread); g_workerThread = nullptr; }
            ClearFonts(); PostQuitMessage(0); return 0;
        }
        default: break;
    }
    return DefWindowProcW(hwnd, msg, wp, lp);
}
// Keyboard shortcuts that work wherever focus is.
bool HandleShortcut(const MSG& msg) {
    if (msg.message != WM_KEYDOWN) return false;
    const bool ctrl = (GetKeyState(VK_CONTROL) & 0x8000) != 0;
    if (ctrl && msg.wParam >= '1' && msg.wParam <= '3') { SelectPage(static_cast<Page>(msg.wParam - '1')); return true; }
    if (msg.wParam == VK_F5) { Dispatch(ACT_REFRESH); return true; }
    RECT client{}; if (g_content) GetClientRect(g_content, &client);
    switch (msg.wParam) {
        case VK_PRIOR: ScrollTo(g_scrollPx - (client.bottom - D(40))); return true;
        case VK_NEXT: ScrollTo(g_scrollPx + (client.bottom - D(40))); return true;
        case VK_HOME: if (ctrl) { ScrollTo(0); return true; } break;
        case VK_END: if (ctrl) { ScrollTo(D(g_contentHeightDip)); return true; } break;
        default: break;
    }
    return false;
}
HICON LoadAppIcon(int size) {
    HICON icon = static_cast<HICON>(LoadImageW(g_instance, MAKEINTRESOURCEW(1), IMAGE_ICON, size, size, LR_DEFAULTCOLOR));
    if (!icon) icon = static_cast<HICON>(LoadImageW(nullptr, (g_appDir + L"\\windows\\muse-gadget.ico").c_str(), IMAGE_ICON, size, size, LR_LOADFROMFILE));
    if (!icon) icon = LoadIconW(nullptr, IDI_APPLICATION);
    return icon;
}
}  // namespace

int WINAPI wWinMain(HINSTANCE instance, HINSTANCE, PWSTR, int showCmd) {
    g_instance = instance;
    // Per-monitor v2 when the manifest is missing (e.g. a build without the resource file).
    if (auto setContext = LoadProc<SetDpiContextFn>(L"user32.dll", "SetProcessDpiAwarenessContext")) setContext(reinterpret_cast<HANDLE>(static_cast<INT_PTR>(-4)));
    else SetProcessDPIAware();

    HANDLE mutex = CreateMutexW(nullptr, TRUE, kMutexName);
    if (mutex && GetLastError() == ERROR_ALREADY_EXISTS) {
        if (HWND existing = FindWindowW(kClassName, nullptr)) {
            DWORD owner = 0; GetWindowThreadProcessId(existing, &owner);
            AllowSetForegroundWindow(owner ? owner : ASFW_ANY);
            PostMessageW(existing, kShowMessage, 0, 0);
        }
        CloseHandle(mutex); return 0;
    }

    Gdiplus::GdiplusStartupInput gdiplusInput; Gdiplus::GdiplusStartup(&g_gdiplusToken, &gdiplusInput, nullptr);
    wchar_t module[MAX_PATH]{}; GetModuleFileNameW(nullptr, module, MAX_PATH); g_appDir = module;
    size_t slash = g_appDir.find_last_of(L"\\/"); if (slash != std::wstring::npos) g_appDir.resize(slash);
    g_psScript = g_appDir + L"\\Muse-Gadget.ps1";
    std::wstring local = GetEnv(L"LOCALAPPDATA"); if (local.empty()) local = g_appDir;
    g_stateDir = local + L"\\MuseGadgetWin"; g_logFile = g_stateDir + L"\\windaemon.log"; g_actionLogFile = g_stateDir + L"\\gui-actions.log";
    g_settingsFile = g_stateDir + L"\\ui-theme.ini";
    g_commandsDir = GetEnv(L"MUSEGADGET_COMMANDS_DIR"); if (g_commandsDir.empty()) g_commandsDir = g_stateDir + L"\\commands";
    LoadSettings();
    g_taskbarCreated = RegisterWindowMessageW(L"TaskbarCreated");

    HDC screen = GetDC(nullptr); g_dpi = screen ? GetDeviceCaps(screen, LOGPIXELSX) : 96; if (screen) ReleaseDC(nullptr, screen);
    g_iconLarge = LoadAppIcon(GetSystemMetrics(SM_CXICON) * 2);
    g_iconSmall = LoadAppIcon(GetSystemMetrics(SM_CXSMICON));

    WNDCLASSEXW wc{}; wc.cbSize = sizeof(wc); wc.lpfnWndProc = WindowProc; wc.hInstance = instance;
    wc.hIcon = LoadAppIcon(GetSystemMetrics(SM_CXICON)); wc.hIconSm = g_iconSmall; wc.hCursor = LoadCursorW(nullptr, IDC_ARROW);
    wc.hbrBackground = nullptr; wc.lpszClassName = kClassName;
    WNDCLASSEXW content{}; content.cbSize = sizeof(content); content.lpfnWndProc = ContentProc; content.hInstance = instance;
    content.hCursor = LoadCursorW(nullptr, IDC_ARROW); content.lpszClassName = kContentClassName;
    if (!RegisterClassExW(&wc) || !RegisterClassExW(&content)) { MessageBoxW(nullptr, L"无法注册窗口类。", L"Muse Gadget Hub", MB_ICONERROR); return 1; }

    g_hwnd = CreateWindowExW(WS_EX_CONTROLPARENT, kClassName, L"Muse Gadget Hub", WS_OVERLAPPEDWINDOW | WS_CLIPCHILDREN,
        CW_USEDEFAULT, CW_USEDEFAULT, 1200, 800, nullptr, nullptr, instance, nullptr);
    if (!g_hwnd) { MessageBoxW(nullptr, L"无法创建 Muse Gadget Hub 窗口。", L"Muse Gadget Hub", MB_ICONERROR); return 1; }
    if (auto getDpi = LoadProc<GetDpiForWindowFn>(L"user32.dll", "GetDpiForWindow")) g_dpi = static_cast<int>(getDpi(g_hwnd));
    ClearFonts();
    RECT frame{0, 0, D(1160), D(780)};
    if (auto adjust = LoadProc<AdjustRectForDpiFn>(L"user32.dll", "AdjustWindowRectExForDpi")) adjust(&frame, WS_OVERLAPPEDWINDOW, FALSE, WS_EX_CONTROLPARENT, static_cast<UINT>(g_dpi));
    else AdjustWindowRectEx(&frame, WS_OVERLAPPEDWINDOW, FALSE, WS_EX_CONTROLPARENT);
    MONITORINFO mi{}; mi.cbSize = sizeof(mi); GetMonitorInfoW(MonitorFromWindow(g_hwnd, MONITOR_DEFAULTTONEAREST), &mi);
    const int fw = std::min<int>(frame.right - frame.left, mi.rcWork.right - mi.rcWork.left), fh = std::min<int>(frame.bottom - frame.top, mi.rcWork.bottom - mi.rcWork.top);
    SetWindowPos(g_hwnd, nullptr, mi.rcWork.left + (mi.rcWork.right - mi.rcWork.left - fw) / 2, mi.rcWork.top + (mi.rcWork.bottom - mi.rcWork.top - fh) / 2, fw, fh, SWP_NOZORDER | SWP_NOACTIVATE);
    g_content = CreateWindowExW(WS_EX_CONTROLPARENT, kContentClassName, L"", WS_CHILD | WS_VISIBLE | WS_VSCROLL | WS_CLIPCHILDREN,
        0, 0, 10, 10, g_hwnd, nullptr, instance, nullptr);
    ApplyWindowChrome();
    LayoutMain();
    AddTrayIcon();

    g_quitEvent = CreateEventW(nullptr, TRUE, FALSE, nullptr); g_refreshEvent = CreateEventW(nullptr, FALSE, FALSE, nullptr);
    g_workerThread = CreateThread(nullptr, 0, StateWorker, nullptr, 0, nullptr);

    ShowWindow(g_hwnd, showCmd == SW_HIDE || showCmd == SW_MINIMIZE || showCmd == SW_SHOWMINNOACTIVE ? SW_SHOWNORMAL : showCmd);
    UpdateWindow(g_hwnd);
    MSG msg{};
    while (GetMessageW(&msg, nullptr, 0, 0) > 0) {
        if (HandleShortcut(msg)) continue;
        if (!IsDialogMessageW(g_hwnd, &msg)) { TranslateMessage(&msg); DispatchMessageW(&msg); }
    }
    if (g_iconLarge) DestroyIcon(g_iconLarge);
    if (g_iconSmall) DestroyIcon(g_iconSmall);
    Gdiplus::GdiplusShutdown(g_gdiplusToken);
    if (mutex) CloseHandle(mutex);
    return static_cast<int>(msg.wParam);
}
