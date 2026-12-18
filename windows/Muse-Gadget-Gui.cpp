#define _UNICODE
#define NOMINMAX
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <windowsx.h>
#include <shellapi.h>
#include <commctrl.h>
#include <tlhelp32.h>
#include <shlobj.h>
#include <winreg.h>
#include <wingdi.h>
#include <string>
#include <vector>
#include <map>
#include <fstream>
#include <sstream>
#include <algorithm>
#include <chrono>
#include <cwchar>
#include <cwctype>
#include <cstdlib>

namespace {
constexpr wchar_t kClassName[] = L"MuseGadgetHub.NativeWindow";
constexpr UINT kTrayMessage = WM_APP + 1;
constexpr UINT kSyncControlsMessage = WM_APP + 2;
constexpr UINT_PTR kTimerId = 1;
constexpr UINT kTrayId = 1;
constexpr int kNativeControlBase = 2000;
constexpr int kStatusControlId = 2200;
constexpr int kStatusTimeControlId = 2201;
constexpr int kWindowMinW = 940;
constexpr int kWindowMinH = 690;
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
constexpr int kThemeAccentActionBase = 100;
constexpr int kThemeModeActionBase = 120;
int g_accentIndex = 1;
int g_themeMode = THEME_LIGHT;
bool g_darkTheme = false, g_settingsDrawing = false;
COLORREF C_BG = RGB(246, 247, 249), C_CARD = RGB(255, 255, 255), C_LINE = RGB(224, 228, 234);
COLORREF C_TEXT = RGB(32, 39, 51), C_SUB = RGB(85, 96, 112), C_HINT = RGB(101, 113, 130);
COLORREF C_PURPLE = RGB(45, 109, 218), C_PURPLE2 = RGB(26, 87, 182);
COLORREF C_GREEN = RGB(24, 142, 84), C_AMBER = RGB(176, 113, 0), C_RED = RGB(194, 55, 67), C_CYAN = RGB(40, 114, 219);
COLORREF C_HEADER_A = RGB(30, 58, 138), C_HEADER_B = RGB(21, 94, 117);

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
    bool parse(Json& out) { skip(); if (!value(out)) return false; skip(); return pos == s.size(); }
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
    bool value(Json& out) {
        skip(); if (pos >= s.size()) return false;
        if (s[pos] == L'{') {
            ++pos; out.kind = Json::Object; skip(); if (take(L'}')) return true;
            while (pos < s.size()) {
                std::wstring key; if (!parseString(key) || !take(L':')) return false;
                Json child; if (!value(child)) return false;
                out.object.emplace(std::move(key), std::move(child));
                if (take(L'}')) return true;
                if (!take(L',')) return false;
            }
            return false;
        }
        if (s[pos] == L'[') {
            ++pos; out.kind = Json::Array; skip(); if (take(L']')) return true;
            while (pos < s.size()) {
                Json child; if (!value(child)) return false;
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

struct Account {
    std::wstring name;
    bool connected = false, primary = false;
    std::wstring command;
    bool lastOk = false;
    int durationMs = 0;
};
struct AppState {
    bool snapshotFresh = false, diagnosticsFresh = false, proxyLatencyValid = false, proxyProbeFailed = false;
    bool taskExists = false, taskRunning = false, running = false;
    int daemonPid = 0, proxyLatencyMs = 0;
    double snapshotUpdatedAt = 0, daemonStartedAt = 0;
    std::wstring version, hostname, proxy;
    std::wstring controller; int controlLeft = 0;
    std::vector<Account> accounts;
};
enum Page { PAGE_HOME, PAGE_ACCOUNTS, PAGE_OPERATIONS, PAGE_SETTINGS };
enum Action {
    ACT_HOME = 1, ACT_ACCOUNTS, ACT_OPERATIONS, ACT_SETTINGS, ACT_TOGGLE, ACT_MENU, ACT_LOGS,
    ACT_PAIR_MAIN, ACT_START_FOREGROUND, ACT_START_ADMIN, ACT_AUTOSTART, ACT_AUTOSTART_ADMIN,
    ACT_REMOVE_AUTOSTART, ACT_RDP, ACT_COMMANDS, ACT_PAIR_EXTRA, ACT_PRIMARY, ACT_DEVICE_NAME,
    ACT_REFRESH, ACT_EXIT,
    ACT_THEME_ACCENT_0 = kThemeAccentActionBase, ACT_THEME_ACCENT_1, ACT_THEME_ACCENT_2, ACT_THEME_ACCENT_3,
    ACT_THEME_ACCENT_4, ACT_THEME_ACCENT_5, ACT_THEME_ACCENT_6, ACT_THEME_ACCENT_7,
    ACT_THEME_MODE_DARK = kThemeModeActionBase, ACT_THEME_MODE_LIGHT, ACT_THEME_MODE_SYSTEM
};
struct Hit { RECT rect; Action action; bool primary; std::wstring label; };
struct NativeControl {
    HWND hwnd = nullptr;
    RECT rect{};
    Action action = ACT_HOME;
    Page page = PAGE_HOME;
    std::wstring name, subtitle;
    bool nav = false, primary = false, small = false, dirty = true, visible = true;
};

HWND g_hwnd = nullptr;
HWND g_statusControl = nullptr, g_statusTimeControl = nullptr;
HICON g_icon = nullptr;
std::wstring g_appDir, g_psScript, g_stateDir, g_logFile, g_commandsDir, g_themeFile;
AppState g_state;
Page g_page = PAGE_HOME;
int g_dpi = 96, g_scroll = 0, g_hover = 0;
std::vector<Hit> g_hits;
std::map<int, HFONT> g_fonts;
std::vector<NativeControl> g_controls;
size_t g_controlCount = 0;
std::chrono::steady_clock::time_point g_taskCacheUntil{};
bool g_taskCached = false, g_taskExistsCache = false, g_taskRunningCache = false;

COLORREF ScaleColor(COLORREF color, int numerator, int denominator) {
    return RGB(std::clamp(GetRValue(color) * numerator / denominator, 0, 255),
        std::clamp(GetGValue(color) * numerator / denominator, 0, 255),
        std::clamp(GetBValue(color) * numerator / denominator, 0, 255));
}
bool SystemPrefersDark() {
    HKEY key = nullptr;
    if (RegOpenKeyExW(HKEY_CURRENT_USER, L"Software\\Microsoft\\Windows\\CurrentVersion\\Themes\\Personalize", 0, KEY_QUERY_VALUE, &key) != ERROR_SUCCESS) return false;
    DWORD light = 1, size = sizeof(light), type = 0;
    LONG status = RegQueryValueExW(key, L"AppsUseLightTheme", nullptr, &type, reinterpret_cast<LPBYTE>(&light), &size);
    if (status != ERROR_SUCCESS || type != REG_DWORD) {
        light = 1; size = sizeof(light); type = 0;
        status = RegQueryValueExW(key, L"SystemUsesLightTheme", nullptr, &type, reinterpret_cast<LPBYTE>(&light), &size);
    }
    RegCloseKey(key);
    return status == ERROR_SUCCESS && type == REG_DWORD && light == 0;
}
void ApplyThemePalette() {
    g_darkTheme = g_themeMode == THEME_DARK || (g_themeMode == THEME_SYSTEM && SystemPrefersDark());
    const AccentPalette& accent = kAccents[g_accentIndex];
    C_HEADER_A = accent.headA; C_HEADER_B = accent.headB;
    if (g_darkTheme) {
        C_BG = RGB(13, 15, 20); C_CARD = RGB(23, 26, 33); C_LINE = RGB(38, 43, 53);
        C_TEXT = RGB(241, 242, 245); C_SUB = RGB(142, 149, 163); C_HINT = RGB(112, 120, 134);
        C_GREEN = RGB(34, 197, 94); C_AMBER = RGB(245, 158, 11); C_RED = RGB(239, 68, 68);
        C_PURPLE = accent.a; C_PURPLE2 = accent.b; C_CYAN = ScaleColor(accent.a, 110, 100);
    } else {
        C_BG = RGB(243, 244, 247); C_CARD = RGB(255, 255, 255); C_LINE = RGB(226, 229, 235);
        C_TEXT = RGB(20, 22, 27); C_SUB = RGB(107, 114, 128); C_HINT = RGB(101, 113, 130);
        C_GREEN = RGB(24, 142, 84); C_AMBER = RGB(176, 113, 0); C_RED = RGB(194, 55, 67);
        C_PURPLE = ScaleColor(accent.a, 75, 100); C_PURPLE2 = ScaleColor(accent.b, 75, 100); C_CYAN = C_PURPLE;
    }
}
void LoadThemePreferences() {
    CreateDirectoryW(g_stateDir.c_str(), nullptr);
    g_accentIndex = static_cast<int>(GetPrivateProfileIntW(L"appearance", L"accent", 1, g_themeFile.c_str()));
    g_themeMode = static_cast<int>(GetPrivateProfileIntW(L"appearance", L"mode", THEME_LIGHT, g_themeFile.c_str()));
    if (g_accentIndex < 0 || g_accentIndex >= kAccentCount) g_accentIndex = 1;
    if (g_themeMode < THEME_DARK || g_themeMode > THEME_SYSTEM) g_themeMode = THEME_LIGHT;
    ApplyThemePalette();
}
void SaveThemePreferences() {
    CreateDirectoryW(g_stateDir.c_str(), nullptr);
    const std::wstring accent = std::to_wstring(g_accentIndex), mode = std::to_wstring(g_themeMode);
    WritePrivateProfileStringW(L"appearance", L"accent", accent.c_str(), g_themeFile.c_str());
    WritePrivateProfileStringW(L"appearance", L"mode", mode.c_str(), g_themeFile.c_str());
}
void RefreshTheme() {
    ApplyThemePalette();
    for (auto& control : g_controls) control.dirty = true;
    if (g_hwnd) InvalidateRect(g_hwnd, nullptr, FALSE);
}

int D(int value) { return MulDiv(value, g_dpi, 96); }
RECT R(int x, int y, int w, int h) { return RECT{D(x), D(y), D(x + w), D(y + h)}; }
std::wstring GetEnv(const wchar_t* name) {
    DWORD n = GetEnvironmentVariableW(name, nullptr, 0); if (!n) return L"";
    std::wstring value(n, L'\0'); GetEnvironmentVariableW(name, value.data(), n);
    if (!value.empty() && value.back() == L'\0') value.pop_back();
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
    std::wstring text(chars, L'\0'); MultiByteToWideChar(CP_UTF8, 0, bytes.data(), static_cast<int>(bytes.size()), text.data(), chars); return text;
}
bool ParseJsonFile(const std::wstring& path, Json& root) {
    std::wstring text = ReadText(path); if (text.empty()) return false;
    if (text[0] == 0xFEFF) text.erase(0, 1);
    JsonParser parser(text); return parser.parse(root);
}
std::wstring JsonString(const Json* j, const std::wstring& fallback = L"") { return j && j->kind == Json::String ? j->string : fallback; }
bool JsonBool(const Json* j) { return j && j->kind == Json::Boolean && j->boolean; }
double JsonNumber(const Json* j, double fallback = 0) { return j && j->kind == Json::Number ? j->number : fallback; }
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
    if (days) std::swprintf(buffer, 48, L"%llud %02llu:%02llu:%02llu", days, hours, minutes, secs);
    else std::swprintf(buffer, 48, L"%02llu:%02llu:%02llu", total / 3600, minutes, secs);
    return buffer;
}
double UnixNowSeconds() {
    return std::chrono::duration<double>(std::chrono::system_clock::now().time_since_epoch()).count();
}
std::wstring ProxyLabel(std::wstring proxy) {
    if (proxy.empty() || proxy == L"未同步") return L"未同步";
    if (proxy == L"direct") return L"直连";
    size_t scheme = proxy.find(L"://"); if (scheme != std::wstring::npos) proxy.erase(0, scheme + 3);
    size_t auth = proxy.find_last_of(L'@'); if (auth != std::wstring::npos) proxy.erase(0, auth + 1);
    size_t path = proxy.find_first_of(L"/?#"); if (path != std::wstring::npos) proxy.resize(path);
    if (proxy.size() > 26) proxy = proxy.substr(0, 23) + L"…";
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
bool RunCaptured(const std::wstring& command, std::wstring& output, DWORD& exitCode, DWORD timeoutMs = 2500) {
    SECURITY_ATTRIBUTES sa{sizeof(sa), nullptr, TRUE}; HANDLE readPipe = nullptr, writePipe = nullptr;
    if (!CreatePipe(&readPipe, &writePipe, &sa, 0)) return false;
    SetHandleInformation(readPipe, HANDLE_FLAG_INHERIT, 0);
    STARTUPINFOW si{}; si.cb = sizeof(si); si.dwFlags = STARTF_USESTDHANDLES | STARTF_USESHOWWINDOW; si.wShowWindow = SW_HIDE;
    si.hStdOutput = writePipe; si.hStdError = writePipe; si.hStdInput = GetStdHandle(STD_INPUT_HANDLE);
    PROCESS_INFORMATION pi{}; std::wstring cmd = command;
    BOOL ok = CreateProcessW(nullptr, cmd.data(), nullptr, nullptr, TRUE, CREATE_NO_WINDOW, nullptr, g_appDir.c_str(), &si, &pi);
    CloseHandle(writePipe); if (!ok) { CloseHandle(readPipe); return false; }
    DWORD wait = WaitForSingleObject(pi.hProcess, timeoutMs);
    if (wait == WAIT_TIMEOUT) { TerminateProcess(pi.hProcess, 1); WaitForSingleObject(pi.hProcess, 500); }
    std::string bytes; char buffer[1024]; DWORD n = 0;
    while (ReadFile(readPipe, buffer, sizeof(buffer), &n, nullptr) && n) bytes.append(buffer, n);
    GetExitCodeProcess(pi.hProcess, &exitCode); CloseHandle(pi.hThread); CloseHandle(pi.hProcess); CloseHandle(readPipe);
    if (!bytes.empty()) { int chars = MultiByteToWideChar(CP_OEMCP, 0, bytes.data(), static_cast<int>(bytes.size()), nullptr, 0); if (chars > 0) { output.resize(chars); MultiByteToWideChar(CP_OEMCP, 0, bytes.data(), static_cast<int>(bytes.size()), output.data(), chars); } }
    return wait == WAIT_OBJECT_0;
}
void QueryTaskState(bool& exists, bool& running) {
    auto now = std::chrono::steady_clock::now();
    if (g_taskCached && now < g_taskCacheUntil) { exists = g_taskExistsCache; running = g_taskRunningCache; return; }
    std::wstring out; DWORD code = 1;
    std::wstring cmd = QuoteArg(PowerShellPath()) + L" -NoProfile -Command \"$t=Get-ScheduledTask -TaskName 'MuseGadgetWin' -ErrorAction SilentlyContinue; if($t){Write-Output ('MUSE_TASK:'+$t.State)}\"";
    RunCaptured(cmd, out, code, 3000);
    exists = out.find(L"MUSE_TASK:") != std::wstring::npos;
    running = out.find(L"MUSE_TASK:Running") != std::wstring::npos || out.find(L"MUSE_TASK:运行中") != std::wstring::npos;
    g_taskCached = true; g_taskExistsCache = exists; g_taskRunningCache = running; g_taskCacheUntil = now + std::chrono::seconds(8);
}
std::vector<std::wstring> PairedNames() {
    std::vector<std::wstring> names; if (Exists(g_stateDir + L"\\pairing.json")) names.push_back(L"main");
    WIN32_FIND_DATAW fd{}; std::wstring pattern = g_stateDir + L"\\accounts\\*"; HANDLE h = FindFirstFileW(pattern.c_str(), &fd);
    if (h != INVALID_HANDLE_VALUE) {
        do { if ((fd.dwFileAttributes & FILE_ATTRIBUTE_DIRECTORY) && wcscmp(fd.cFileName, L".") && wcscmp(fd.cFileName, L".."))
            if (Exists(g_stateDir + L"\\accounts\\" + fd.cFileName + L"\\pairing.json")) names.emplace_back(fd.cFileName);
        } while (FindNextFileW(h, &fd)); FindClose(h);
    }
    std::sort(names.begin(), names.end()); return names;
}
AppState ReadState() {
    AppState state; state.version = ReadProjectVersion(); state.hostname = MachineName(); state.proxy = L"未同步";
    Json root; const bool parsed = ParseJsonFile(g_stateDir + L"\\control-status.json", root) && root.kind == Json::Object;
    if (parsed) {
        double updated = JsonNumber(root.get(L"updated_at"), 0);
        auto now = std::chrono::duration_cast<std::chrono::seconds>(std::chrono::system_clock::now().time_since_epoch()).count();
        double age = static_cast<double>(now) - updated; state.snapshotUpdatedAt = updated; state.snapshotFresh = updated > 0 && age >= 0 && age <= 10;
        const Json* control = root.get(L"control"); if (control) { state.controller = JsonString(control->get(L"holder")); state.controlLeft = static_cast<int>(JsonNumber(control->get(L"left_s"))); }
        const Json* accounts = root.get(L"accounts");
        if (accounts && accounts->kind == Json::Array) for (const auto& item : accounts->array) {
            if (item.kind != Json::Object) continue;
            Account a; a.name = JsonString(item.get(L"name"), L"Muse 账号");
            a.connected = JsonBool(item.get(L"connected")); a.primary = JsonBool(item.get(L"primary"));
            const Json* recent = item.get(L"recent_commands"); if (recent && recent->kind == Json::Array && !recent->array.empty()) {
                const Json& last = recent->array.front(); a.command = JsonString(last.get(L"command")); a.lastOk = JsonBool(last.get(L"ok"));
                a.durationMs = static_cast<int>(JsonNumber(last.get(L"duration_ms")));
            }
            state.accounts.push_back(std::move(a));
        }
    }
    Json diagnostics;
    if (ParseJsonFile(g_stateDir + L"\\daemon-status.json", diagnostics) && diagnostics.kind == Json::Object) {
        double updated = JsonNumber(diagnostics.get(L"updated_at"), 0);
        auto now = std::chrono::duration_cast<std::chrono::seconds>(std::chrono::system_clock::now().time_since_epoch()).count();
        double age = static_cast<double>(now) - updated; state.diagnosticsFresh = updated > 0 && age >= 0 && age <= 10;
        if (state.diagnosticsFresh) {
            state.daemonPid = static_cast<int>(JsonNumber(diagnostics.get(L"pid"), 0));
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
    QueryTaskState(state.taskExists, state.taskRunning);
    state.running = state.snapshotFresh || state.taskRunning;
    return state;
}

HFONT Font(int dipSize, bool bold = false) {
    int key = dipSize * 2 + (bold ? 1 : 0); auto it = g_fonts.find(key); if (it != g_fonts.end()) return it->second;
    HFONT f = CreateFontW(-D(dipSize), 0, 0, 0, bold ? FW_SEMIBOLD : FW_NORMAL, FALSE, FALSE, FALSE, DEFAULT_CHARSET,
        OUT_DEFAULT_PRECIS, CLIP_DEFAULT_PRECIS, ANTIALIASED_QUALITY, DEFAULT_PITCH | FF_DONTCARE, L"Microsoft YaHei UI");
    if (!f) f = static_cast<HFONT>(GetStockObject(DEFAULT_GUI_FONT));
    g_fonts[key] = f; return f;
}
void Text(HDC dc, const std::wstring& text, RECT rc, COLORREF color = C_TEXT, int size = 13, bool bold = false,
          UINT flags = DT_LEFT | DT_VCENTER | DT_SINGLELINE | DT_END_ELLIPSIS) {
    COLORREF oldColor = SetTextColor(dc, color); int oldMode = SetBkMode(dc, TRANSPARENT);
    HFONT old = static_cast<HFONT>(SelectObject(dc, Font(size, bold)));
    DrawTextW(dc, text.c_str(), static_cast<int>(text.size()), &rc, flags);
    SelectObject(dc, old); SetBkMode(dc, oldMode); SetTextColor(dc, oldColor);
}
void Fill(HDC dc, RECT rc, COLORREF color) { HBRUSH b = CreateSolidBrush(color); FillRect(dc, &rc, b); DeleteObject(b); }
void RoundCard(HDC dc, RECT rc, COLORREF fill, COLORREF border = C_LINE, int radius = 14) {
    HBRUSH b = CreateSolidBrush(fill); HPEN p = CreatePen(PS_SOLID, D(1), border); HGDIOBJ ob = SelectObject(dc, b), op = SelectObject(dc, p);
    RoundRect(dc, rc.left, rc.top, rc.right, rc.bottom, D(radius), D(radius)); SelectObject(dc, ob); SelectObject(dc, op); DeleteObject(b); DeleteObject(p);
}
void Gradient(HDC dc, RECT rc, COLORREF a, COLORREF b, bool vertical = false) {
    TRIVERTEX v[2]{}; v[0].x = rc.left; v[0].y = rc.top; v[0].Red = GetRValue(a) << 8; v[0].Green = GetGValue(a) << 8; v[0].Blue = GetBValue(a) << 8; v[0].Alpha = 0xFFFF;
    v[1].x = rc.right; v[1].y = rc.bottom; v[1].Red = GetRValue(b) << 8; v[1].Green = GetGValue(b) << 8; v[1].Blue = GetBValue(b) << 8; v[1].Alpha = 0xFFFF;
    GRADIENT_RECT gr{0, 1}; GradientFill(dc, v, 2, &gr, 1, vertical ? GRADIENT_FILL_RECT_V : GRADIENT_FILL_RECT_H);
}
void Dot(HDC dc, int x, int y, int size, COLORREF color) {
    HBRUSH b = CreateSolidBrush(color); HGDIOBJ old = SelectObject(dc, b); Ellipse(dc, x, y, x + size, y + size); SelectObject(dc, old); DeleteObject(b);
}
void Badge(HDC dc, RECT rc, const std::wstring& label, COLORREF fill, COLORREF text) {
    HBRUSH b = CreateSolidBrush(fill); HPEN p = CreatePen(PS_SOLID, 1, fill); HGDIOBJ ob = SelectObject(dc, b), op = SelectObject(dc, p);
    RoundRect(dc, rc.left, rc.top, rc.right, rc.bottom, D(10), D(10)); SelectObject(dc, ob); SelectObject(dc, op); DeleteObject(b); DeleteObject(p);
    Text(dc, label, rc, text, 9, true);
}
void PaintAccentSwatch(HDC dc, RECT rc, int index, UINT state) {
    const bool selected = index == g_accentIndex;
    HBRUSH outer = CreateSolidBrush(selected ? C_TEXT : C_LINE);
    HPEN edge = CreatePen(PS_SOLID, D(selected ? 2 : 1), selected ? C_TEXT : C_LINE);
    HGDIOBJ oldBrush = SelectObject(dc, outer), oldPen = SelectObject(dc, edge);
    Ellipse(dc, rc.left, rc.top, rc.right, rc.bottom);
    SelectObject(dc, oldBrush); SelectObject(dc, oldPen); DeleteObject(outer); DeleteObject(edge);
    RECT inner = rc; InflateRect(&inner, -D(selected ? 4 : 5), -D(selected ? 4 : 5));
    HRGN clip = CreateEllipticRgn(inner.left, inner.top, inner.right, inner.bottom); int saved = SaveDC(dc); SelectClipRgn(dc, clip);
    Gradient(dc, inner, kAccents[index].a, kAccents[index].b); RestoreDC(dc, saved); DeleteObject(clip);
    if (state & ODS_FOCUS) { RECT focus = rc; InflateRect(&focus, D(2), D(2)); DrawFocusRect(dc, &focus); }
}
void PaintButtonSurface(HDC dc, RECT rc, Action action, const std::wstring& label, bool primary, bool small, UINT state = 0) {
    const int code = static_cast<int>(action);
    if (code >= kThemeAccentActionBase && code < kThemeAccentActionBase + kAccentCount) {
        PaintAccentSwatch(dc, rc, code - kThemeAccentActionBase, state); return;
    }
    bool hover = g_hover == static_cast<int>(action) || (state & ODS_HOTLIGHT) != 0;
    bool danger = action == ACT_TOGGLE && g_state.running;
    COLORREF labelColor = danger ? C_RED : (primary ? kAccents[g_accentIndex].headA : C_TEXT);
    COLORREF bg = danger ? (g_darkTheme ? (hover ? RGB(83, 39, 45) : RGB(62, 34, 39)) : (hover ? RGB(255, 232, 234) : RGB(255, 245, 246))) :
        (hover ? (g_darkTheme ? RGB(39, 44, 54) : RGB(235, 243, 252)) : C_CARD);
    if (danger) RoundCard(dc, rc, bg, g_darkTheme ? RGB(132, 64, 73) : RGB(231, 178, 185), 11);
    else if (primary) {
        HRGN clip = CreateRoundRectRgn(rc.left, rc.top, rc.right, rc.bottom, D(11), D(11)); int saved = SaveDC(dc); SelectClipRgn(dc, clip);
        const AccentPalette& accent = kAccents[g_accentIndex];
        Gradient(dc, rc, (state & ODS_SELECTED) ? accent.b : accent.a, (state & ODS_SELECTED) ? accent.a : accent.b); RestoreDC(dc, saved); DeleteObject(clip);
    } else RoundCard(dc, rc, bg, hover ? C_CYAN : C_LINE, 11);
    RECT tx = rc; InflateRect(&tx, -D(7), 0); Text(dc, label, tx, labelColor, small ? 10 : 11, true, DT_CENTER | DT_VCENTER | DT_SINGLELINE | DT_END_ELLIPSIS);
    if (state & ODS_FOCUS) { RECT focus = rc; InflateRect(&focus, -D(4), -D(4)); DrawFocusRect(dc, &focus); }
}
void EnsureNativeControl(RECT rc, Action action, const std::wstring& name, bool nav, bool primary, bool small, Page page = PAGE_HOME) {
    const size_t index = g_controlCount++;
    if (index >= 128 || !g_hwnd) return;
    if (index >= g_controls.size()) g_controls.resize(index + 1);
    NativeControl& c = g_controls[index];
    bool rename = c.name != name; bool reposition = c.rect.left != rc.left || c.rect.top != rc.top || c.rect.right != rc.right || c.rect.bottom != rc.bottom;
    bool appearanceChanged = c.action != action || c.page != page || c.nav != nav || c.primary != primary || c.small != small;
    c.dirty = c.dirty || rename || reposition || appearanceChanged;
    c.rect = rc; c.action = action; c.name = name; c.nav = nav; c.primary = primary; c.small = small; c.page = page; c.visible = true;
    if (!c.hwnd) c.hwnd = CreateWindowExW(0, L"BUTTON", name.c_str(), WS_CHILD | WS_TABSTOP | BS_OWNERDRAW,
        rc.left, rc.top, rc.right - rc.left, rc.bottom - rc.top, g_hwnd,
        reinterpret_cast<HMENU>(static_cast<INT_PTR>(kNativeControlBase + static_cast<int>(index))), GetModuleHandleW(nullptr), nullptr);
    if (!c.hwnd) return;
    if (rename) SetWindowTextW(c.hwnd, name.c_str());
    if (reposition) MoveWindow(c.hwnd, rc.left, rc.top, rc.right - rc.left, rc.bottom - rc.top, TRUE);
}
void SyncNativeControls() {
    bool redrawParent = false;
    for (size_t i = 0; i < g_controls.size(); ++i) {
        NativeControl& c = g_controls[i]; if (!c.hwnd) continue;
        if (i < g_controlCount && c.visible) {
            if (!IsWindowVisible(c.hwnd)) { ShowWindow(c.hwnd, SW_SHOWNA); redrawParent = true; }
            if (c.dirty) { RedrawWindow(c.hwnd, nullptr, nullptr, RDW_INVALIDATE); c.dirty = false; redrawParent = true; }
        } else if (IsWindowVisible(c.hwnd)) { ShowWindow(c.hwnd, SW_HIDE); redrawParent = true; }
    }
    if (redrawParent && g_hwnd) InvalidateRect(g_hwnd, nullptr, FALSE);
}
void AddButton(HDC dc, RECT rc, Action action, const std::wstring& label, bool primary = false, bool small = false) {
    (void)dc;
    bool visible = true;
    if (g_settingsDrawing) {
        rc.top -= D(g_scroll); rc.bottom -= D(g_scroll);
        RECT client{}; GetClientRect(g_hwnd, &client);
        visible = rc.top >= D(154) && rc.bottom <= client.bottom - D(24);
    }
    if (visible) g_hits.push_back(Hit{rc, action, primary, label});
    EnsureNativeControl(rc, action, label, false, primary, small);
    if (g_settingsDrawing && g_controlCount > 0 && g_controlCount <= g_controls.size()) g_controls[g_controlCount - 1].visible = visible;
}
void DrawNavIcon(HDC dc, RECT rc, Page page, COLORREF color) {
    int cx = (rc.left + rc.right) / 2, cy = (rc.top + rc.bottom) / 2;
    HPEN pen = CreatePen(PS_SOLID, D(2), color); HGDIOBJ oldPen = SelectObject(dc, pen); HGDIOBJ oldBrush = SelectObject(dc, GetStockObject(HOLLOW_BRUSH));
    if (page == PAGE_HOME) {
        MoveToEx(dc, cx - D(8), cy, nullptr); LineTo(dc, cx, cy - D(7)); LineTo(dc, cx + D(8), cy);
        RoundRect(dc, cx - D(6), cy - D(1), cx + D(6), cy + D(9), D(2), D(2)); MoveToEx(dc, cx, cy + D(3), nullptr); LineTo(dc, cx, cy + D(9));
    } else if (page == PAGE_ACCOUNTS) {
        Ellipse(dc, cx - D(3), cy - D(8), cx + D(3), cy - D(2));
        Arc(dc, cx - D(9), cy - D(3), cx + D(9), cy + D(11), cx + D(9), cy + D(4), cx - D(9), cy + D(4));
    } else if (page == PAGE_OPERATIONS) {
        RoundRect(dc, cx - D(9), cy - D(8), cx - D(1), cy, D(2), D(2)); RoundRect(dc, cx + D(1), cy - D(8), cx + D(9), cy, D(2), D(2));
        RoundRect(dc, cx - D(9), cy + D(2), cx - D(1), cy + D(10), D(2), D(2)); RoundRect(dc, cx + D(1), cy + D(2), cx + D(9), cy + D(10), D(2), D(2));
    } else {
        Ellipse(dc, cx - D(5), cy - D(5), cx + D(5), cy + D(5)); Ellipse(dc, cx - D(2), cy - D(2), cx + D(2), cy + D(2));
        MoveToEx(dc, cx, cy - D(9), nullptr); LineTo(dc, cx, cy - D(6)); MoveToEx(dc, cx, cy + D(6), nullptr); LineTo(dc, cx, cy + D(9));
        MoveToEx(dc, cx - D(9), cy, nullptr); LineTo(dc, cx - D(6), cy); MoveToEx(dc, cx + D(6), cy, nullptr); LineTo(dc, cx + D(9), cy);
    }
    SelectObject(dc, oldBrush); SelectObject(dc, oldPen); DeleteObject(pen);
}
void PaintNavSurface(HDC dc, RECT rc, Page page, const std::wstring& label, bool hover = false, bool focused = false) {
    Fill(dc, rc, C_BG);
    bool active = g_page == page; COLORREF tint = active ? C_CYAN : C_SUB;
    if (active) { RoundCard(dc, rc, g_darkTheme ? RGB(37, 42, 54) : RGB(232, 239, 250), g_darkTheme ? RGB(68, 74, 90) : RGB(198, 219, 247), 11); Fill(dc, RECT{rc.left + D(1), rc.top + D(9), rc.left + D(4), rc.bottom - D(9)}, C_CYAN); }
    else if (hover) RoundCard(dc, rc, g_darkTheme ? RGB(31, 35, 44) : RGB(244, 247, 251), C_LINE, 11);
    DrawNavIcon(dc, RECT{rc.left + D(13), rc.top + D(14), rc.left + D(39), rc.top + D(40)}, page, tint);
    Text(dc, label, RECT{rc.left + D(48), rc.top + D(5), rc.right - D(10), rc.top + D(29)}, active ? C_TEXT : C_SUB, 11, active);
    const wchar_t* sub = page == PAGE_HOME ? L"LIVE OVERVIEW" : page == PAGE_ACCOUNTS ? L"LINKED DEVICES" : page == PAGE_OPERATIONS ? L"ACTIONS" : L"PREFERENCES";
    Text(dc, sub, RECT{rc.left + D(48), rc.top + D(28), rc.right - D(9), rc.bottom - D(4)}, active ? C_CYAN : C_HINT, 7, true);
    if (focused) { RECT focus = rc; InflateRect(&focus, -D(4), -D(4)); DrawFocusRect(dc, &focus); }
}
void AddNav(HDC dc, RECT rc, Page page, const std::wstring& label, const wchar_t* glyph) {
    (void)dc; (void)glyph;
    Action a = page == PAGE_HOME ? ACT_HOME : page == PAGE_ACCOUNTS ? ACT_ACCOUNTS : page == PAGE_OPERATIONS ? ACT_OPERATIONS : ACT_SETTINGS;
    g_hits.push_back(Hit{rc, a, false, label});
    EnsureNativeControl(rc, a, label, true, false, false, page);
}
void SetAccessibleStatic(HWND& control, int id, RECT rc, const std::wstring& name) {
    if (!control) control = CreateWindowExW(0, L"STATIC", name.c_str(),
        WS_CHILD | WS_VISIBLE | SS_OWNERDRAW, rc.left, rc.top,
        rc.right - rc.left, rc.bottom - rc.top, g_hwnd,
        reinterpret_cast<HMENU>(static_cast<INT_PTR>(id)), GetModuleHandleW(nullptr), nullptr);
    if (!control) return;
    if (GetWindowTextLengthW(control) != static_cast<int>(name.size())) SetWindowTextW(control, name.c_str());
    else { std::wstring current(name.size() + 1, L'\0'); GetWindowTextW(control, current.data(), static_cast<int>(current.size())); current.resize(name.size()); if (current != name) SetWindowTextW(control, name.c_str()); }
    MoveWindow(control, rc.left, rc.top, rc.right - rc.left, rc.bottom - rc.top, TRUE);
}
void DrawCardTitle(HDC dc, int x, int y, int width, const std::wstring& title, const std::wstring& sub = L"") {
    Text(dc, title, R(x, y, width, 24), C_TEXT, 14, true); if (!sub.empty()) Text(dc, sub, R(x, y + 24, width, 20), C_SUB, 10);
}
std::wstring StatusText() {
    if (g_state.snapshotFresh) return L"守护进程在线  /  状态快照实时";
    if (g_state.taskExists && g_state.taskRunning) return L"守护进程已启动  /  等待首个状态快照";
    if (g_state.taskExists) return L"守护进程已停止  /  开机自启已安装";
    return L"守护状态未知  /  可启动进程或检查日志";
}
void OpenPanel(); void RefreshState(); void LaunchPowerShell(const std::wstring& item); void ToggleDaemon(); void OpenLogs(); void OpenCommands();
void Dispatch(Action action); void PaintMain(HDC dc, int width, int height);
LRESULT CALLBACK WindowProc(HWND hwnd, UINT msg, WPARAM wp, LPARAM lp);
}
namespace {
void DrawHeaderAndNav(HDC dc, int width, int height) {
    RECT header{0, 0, width, D(72)}; Gradient(dc, header, C_CARD, C_BG);
    Fill(dc, RECT{0, D(70), width, D(72)}, C_CYAN);
    if (g_icon) DrawIconEx(dc, D(22), D(14), g_icon, D(42), D(42), 0, nullptr, DI_NORMAL);
    Text(dc, L"Muse Gadget Hub", R(76, 9, 260, 30), C_TEXT, 18, true);
    Text(dc, L"DEVICE CONTROL  /  WINDOWS", R(77, 39, 300, 18), C_SUB, 8, true);
    std::wstring machine = g_state.hostname.empty() ? MachineName() : g_state.hostname;
    std::wstring version = g_state.version.empty() ? L"版本未知" : L"v" + g_state.version;
    int dipWidth = width * 96 / g_dpi, menuX = dipWidth - 170;
    Text(dc, machine + L"   ·   " + version, R(350, 22, std::max(160, std::min(460, menuX - 368)), 24), C_SUB, 10, true);
    AddButton(dc, R(menuX, 16, 154, 40), ACT_MENU, L"数字管理菜单", false, true);
    RECT side{0, D(72), D(210), height}; Fill(dc, side, C_BG);
    HPEN pen = CreatePen(PS_SOLID, D(1), C_LINE); HGDIOBJ old = SelectObject(dc, pen); MoveToEx(dc, D(209), D(72), nullptr); LineTo(dc, D(209), height); SelectObject(dc, old); DeleteObject(pen);
    Text(dc, L"WORKSPACE", R(22, 92, 150, 18), C_HINT, 8, true);
    AddNav(dc, R(14, 116, 182, 48), PAGE_HOME, L"设备总览", L"⌂");
    AddNav(dc, R(14, 170, 182, 48), PAGE_ACCOUNTS, L"账号管理", L"◎");
    AddNav(dc, R(14, 224, 182, 48), PAGE_OPERATIONS, L"设备操作", L"▦");
    AddNav(dc, R(14, 278, 182, 48), PAGE_SETTINGS, L"设置与工具", L"⚙");
    RECT statusCard = R(14, 0, 182, 78); statusCard.top = height - D(104); statusCard.bottom = height - D(26); RoundCard(dc, statusCard, C_CARD, C_LINE, 12);
    COLORREF dot = g_state.snapshotFresh ? C_GREEN : (g_state.taskRunning ? C_AMBER : C_HINT); Dot(dc, statusCard.left + D(13), statusCard.top + D(17), D(8), dot);
    std::wstring stateText = g_state.snapshotFresh ? L"状态正常" : (g_state.taskRunning ? L"守护进程运行中" : L"状态待确认");
    SetAccessibleStatic(g_statusControl, kStatusControlId, RECT{statusCard.left + D(28), statusCard.top + D(8), statusCard.right - D(8), statusCard.top + D(30)}, stateText);
    std::wstring updated = g_state.snapshotFresh ? L"更新于 " + LocalClock(g_state.snapshotUpdatedAt) : L"托盘保留快捷入口";
    RECT sub{statusCard.left + D(12), statusCard.top + D(40), statusCard.right - D(8), statusCard.top + D(60)};
    SetAccessibleStatic(g_statusTimeControl, kStatusTimeControlId, sub, updated);
    RECT foot = R(22, 0, 170, 16); foot.top = height - D(20); foot.bottom = height - D(4); Text(dc, L"MUSE  /  LOCAL SESSION", foot, C_HINT, 7, true);
}
void DrawHeading(HDC dc, const std::wstring& title, const std::wstring& subtitle, int width, int rightReserve = 0) {
    Text(dc, L"MUSE  /  CONTROL PLANE", R(242, 82, width - 274 - rightReserve, 15), C_CYAN, 8, true);
    Text(dc, title, R(242, 98, width - 274 - rightReserve, 34), C_TEXT, 22, true); Text(dc, subtitle, R(244, 133, width - 278 - rightReserve, 19), C_SUB, 9);
}
void DrawHome(HDC dc, int width, int height) {
    const int cw = width * 96 / g_dpi; DrawHeading(dc, L"设备总览", L"连接、代理、守护进程与最近操作", cw);
    const int contentW = std::max(560, cw - 274);
    RECT hero = R(242, 160, contentW, 136); RoundCard(dc, hero, C_HEADER_A, C_HEADER_B, 18);
    int saved = SaveDC(dc); HRGN clip = CreateRoundRectRgn(hero.left, hero.top, hero.right, hero.bottom, D(18), D(18)); SelectClipRgn(dc, clip);
    Gradient(dc, hero, C_HEADER_A, C_HEADER_B); RestoreDC(dc, saved); DeleteObject(clip);
    HPEN edge = CreatePen(PS_SOLID, D(1), C_HEADER_B); HBRUSH hollow = static_cast<HBRUSH>(GetStockObject(NULL_BRUSH));
    HGDIOBJ op = SelectObject(dc, edge), ob = SelectObject(dc, hollow); RoundRect(dc, hero.left, hero.top, hero.right, hero.bottom, D(18), D(18)); SelectObject(dc, op); SelectObject(dc, ob); DeleteObject(edge);
    HPEN orbit = CreatePen(PS_SOLID, D(1), ScaleColor(C_HEADER_B, 145, 100)); HGDIOBJ oldOrbit = SelectObject(dc, orbit);
    int ox = hero.right - D(160), oy = hero.top + D(68); for (int i = 0; i < 3; ++i) { int radius = D(34 + i * 18); Ellipse(dc, ox - radius, oy - radius, ox + radius, oy + radius); }
    SelectObject(dc, oldOrbit); DeleteObject(orbit);
    COLORREF dot = g_state.snapshotFresh ? C_GREEN : (g_state.taskRunning ? C_AMBER : C_HINT);
    Dot(dc, hero.left + D(23), hero.top + D(24), D(10), dot);
    Text(dc, L"Muse Gadget  /  CONTROL PLANE", R(263, 170, 430, 24), RGB(255, 255, 255), 15, true);
    Text(dc, StatusText(), R(263, 201, 500, 21), RGB(238, 242, 250), 10, true);
    std::wstring detail = std::to_wstring(g_state.accounts.size()) + L" 个已配对账号";
    if (!g_state.controller.empty()) detail += L"  ·  键鼠控制者 " + g_state.controller;
    int btnX = 242 + contentW - 294;
    Text(dc, detail, R(263, 233, std::max(96, btnX - 279), 20), RGB(220, 228, 241), 9);
    AddButton(dc, R(btnX, 185, 146, 40), ACT_TOGGLE, g_state.running ? L"停止守护进程" : L"启动守护进程", !g_state.running);
    AddButton(dc, R(btnX + 158, 185, 120, 40), ACT_REFRESH, L"刷新状态", false, true);

    const int gap = 12, kpiY = 309, kpiH = 100, kpiW = (contentW - 3 * gap) / 4;
    int online = 0; if (g_state.snapshotFresh) for (const auto& a : g_state.accounts) if (a.connected) ++online;
    RECT metrics[4]; COLORREF accents[4] = {C_GREEN, C_CYAN, C_PURPLE, C_AMBER};
    for (int i = 0; i < 4; ++i) {
        metrics[i] = R(242 + i * (kpiW + gap), kpiY, kpiW, kpiH); RoundCard(dc, metrics[i], C_CARD);
        Fill(dc, RECT{metrics[i].left + D(14), metrics[i].top + D(1), metrics[i].right - D(14), metrics[i].top + D(3)}, accents[i]);
    }
    RECT m = metrics[0];
    Text(dc, L"在线 / 已配对", RECT{m.left + D(16), m.top + D(12), m.right - D(10), m.top + D(30)}, C_SUB, 8, true);
    Text(dc, g_state.snapshotFresh ? std::to_wstring(online) + L" / " + std::to_wstring(g_state.accounts.size()) : L"— / " + std::to_wstring(g_state.accounts.size()), RECT{m.left + D(16), m.top + D(34), m.right - D(10), m.top + D(62)}, g_state.snapshotFresh ? C_GREEN : C_AMBER, 20, true);
    Text(dc, L"Muse 连接状态", RECT{m.left + D(16), m.top + D(73), m.right - D(10), m.bottom - D(7)}, C_HINT, 8);

    m = metrics[1];
    Text(dc, L"当前代理", RECT{m.left + D(16), m.top + D(12), m.right - D(10), m.top + D(30)}, C_SUB, 8, true);
    Text(dc, ProxyLabel(g_state.proxy), RECT{m.left + D(16), m.top + D(34), m.right - D(10), m.top + D(62)}, g_state.diagnosticsFresh ? C_CYAN : C_AMBER, 12, true);
    std::wstring latency = g_state.proxy == L"direct" ? L"无代理 · 直连" : (g_state.proxyLatencyValid ? L"延迟 " + std::to_wstring(g_state.proxyLatencyMs) + L" ms" : L"代理延迟未测速");
    Text(dc, latency, RECT{m.left + D(16), m.top + D(73), m.right - D(10), m.bottom - D(7)}, C_HINT, 8);

    m = metrics[2];
    Text(dc, L"守护进程", RECT{m.left + D(16), m.top + D(12), m.right - D(10), m.top + D(30)}, C_SUB, 8, true);
    Text(dc, g_state.diagnosticsFresh && g_state.daemonPid > 0 ? L"PID " + std::to_wstring(g_state.daemonPid) : (g_state.running ? L"等待诊断" : L"未运行"), RECT{m.left + D(16), m.top + D(34), m.right - D(8), m.top + D(62)}, g_state.diagnosticsFresh ? C_PURPLE2 : C_SUB, 15, true);
    Text(dc, g_state.diagnosticsFresh ? L"运行 " + DurationText(UnixNowSeconds() - g_state.daemonStartedAt) : L"进程状态未同步", RECT{m.left + D(16), m.top + D(73), m.right - D(7), m.bottom - D(7)}, C_HINT, 8);

    m = metrics[3];
    Text(dc, L"最新心跳", RECT{m.left + D(16), m.top + D(12), m.right - D(10), m.top + D(30)}, C_SUB, 8, true);
    Text(dc, g_state.snapshotFresh ? LocalClock(g_state.snapshotUpdatedAt) : L"未同步", RECT{m.left + D(16), m.top + D(34), m.right - D(8), m.top + D(62)}, g_state.snapshotFresh ? C_AMBER : C_SUB, 17, true);
    Text(dc, L"版本 v" + (g_state.version.empty() ? L"—" : g_state.version), RECT{m.left + D(16), m.top + D(73), m.right - D(7), m.bottom - D(7)}, C_HINT, 8);

    int lowerY = 425, lowerH = std::max(160, height * 96 / g_dpi - lowerY - 24), leftW = (contentW - gap) * 56 / 100, rightW = contentW - gap - leftW;
    RECT accCard = R(242, lowerY, leftW, lowerH), recentCard = R(242 + leftW + gap, lowerY, rightW, lowerH); RoundCard(dc, accCard, C_CARD); RoundCard(dc, recentCard, C_CARD);
    DrawCardTitle(dc, 260, lowerY + 13, leftW - 34, L"设备与账号", L"配对角色  /  实时连接");
    DrawCardTitle(dc, 260 + leftW + gap, lowerY + 13, rightW - 32, L"最近命令", L"最近一次执行结果");
    int rowY = lowerY + 69, rowGap = 38, maxRows = std::max(1, (lowerH - 76) / rowGap);
    if (g_state.accounts.empty()) Text(dc, L"暂无配对设备 · 从左侧账号管理开始", R(260, rowY, leftW - 36, 24), C_SUB, 9);
    else for (size_t i = 0; i < g_state.accounts.size() && i < static_cast<size_t>(maxRows); ++i) {
        const auto& a = g_state.accounts[i]; int y = rowY + static_cast<int>(i) * rowGap;
        Dot(dc, D(261), D(y + 6), D(8), g_state.snapshotFresh ? (a.connected ? C_GREEN : C_RED) : C_AMBER);
        Text(dc, a.name, R(278, y, leftW - 145, 18), C_TEXT, 9, true);
        Text(dc, a.primary ? L"主账号" : (a.command.empty() ? L"已配对设备" : L"最近有操作"), R(278, y + 17, leftW - 145, 15), C_HINT, 7);
        Badge(dc, R(242 + leftW - 89, y, 68, 21), !g_state.snapshotFresh ? L"未知" : (a.connected ? L"在线" : L"离线"),
              !g_state.snapshotFresh ? RGB(255, 246, 220) : (a.connected ? RGB(226, 243, 234) : RGB(253, 231, 234)),
              !g_state.snapshotFresh ? C_AMBER : (a.connected ? C_GREEN : C_RED));
    }
    int commandY = rowY;
    bool hasCommand = false;
    for (const auto& a : g_state.accounts) {
        if (a.command.empty()) continue;
        hasCommand = true; std::wstring label = a.name + L"  ·  " + a.command; if (label.size() > 44) label = label.substr(0, 41) + L"…";
        Dot(dc, D(260 + leftW + gap), D(commandY + 5), D(7), a.lastOk ? C_GREEN : C_RED);
        Text(dc, label, R(276 + leftW + gap, commandY, rightW - 54, 17), C_TEXT, 8, true);
        Text(dc, (a.lastOk ? L"成功" : L"失败") + std::wstring(L"  ·  ") + std::to_wstring(a.durationMs) + L" ms", R(276 + leftW + gap, commandY + 17, rightW - 54, 15), a.lastOk ? C_GREEN : C_RED, 7);
        commandY += rowGap; if (commandY > lowerY + lowerH - 24) break;
    }
    if (!hasCommand) Text(dc, L"尚无命令记录", R(260 + leftW + gap, rowY, rightW - 34, 24), C_HINT, 9);
}
void DrawAccounts(HDC dc, int width, int height) {
    const int cw = width * 96 / g_dpi; DrawHeading(dc, L"账号管理", L"查看配对账号、在线状态、主账号和最近命令", cw, 310);
    const int contentW = std::max(560, cw - 274);
    const int clientDip = height * 96 / g_dpi;
    if (g_state.accounts.empty()) g_scroll = 0;
    else if (g_state.accounts.size() == 1) g_scroll = std::clamp(g_scroll, 0, std::max(0, 718 - clientDip));
    else {
        const int cols = contentW >= 780 ? 2 : 1;
        const int rows = (static_cast<int>(g_state.accounts.size()) + cols - 1) / cols;
        g_scroll = std::clamp(g_scroll, 0, std::max(0, rows * 164 + 166 - clientDip));
    }
    AddButton(dc, R(242 + contentW - 310, 96, 142, 38), ACT_PAIR_MAIN, L"配对主账号", false);
    AddButton(dc, R(242 + contentW - 156, 96, 142, 38), ACT_PAIR_EXTRA, L"添加账号", false);
    RECT clip{D(236), D(147), width - D(20), height - D(24)}; int saved = SaveDC(dc); IntersectClipRect(dc, clip.left, clip.top, clip.right, clip.bottom);
    if (g_state.accounts.empty()) {
        RECT empty = R(242, 158, contentW, 230); RoundCard(dc, empty, C_CARD);
        Text(dc, L"先连接一个 Muse 账号", R(270, 202, contentW - 60, 36), C_TEXT, 21, true);
        Text(dc, L"配对后，这里会显示在线状态、账号身份、最近命令和控制权。", R(272, 250, contentW - 80, 24), C_SUB, 12);
        Text(dc, L"使用右上角“配对主账号”开始；需要输入的步骤会打开交互窗口。", R(272, 291, contentW - 80, 24), C_CYAN, 10, true);
    } else if (g_state.accounts.size() == 1) {
        const Account& a = g_state.accounts.front();
        const COLORREF stateColor = !g_state.snapshotFresh ? C_AMBER : (a.connected ? C_GREEN : C_RED);
        const RECT profile = R(242, 158 - g_scroll, contentW, 222); RoundCard(dc, profile, C_CARD, RGB(218, 226, 237), 16);
        Fill(dc, RECT{profile.left + D(1), profile.top + D(16), profile.left + D(5), profile.bottom - D(16)}, stateColor);
        const int splitX = profile.left + D(408);
        Fill(dc, RECT{splitX, profile.top + D(22), splitX + D(1), profile.bottom - D(22)}, C_LINE);
        Text(dc, L"ACCOUNT PROFILE  /  账号概览", RECT{profile.left + D(22), profile.top + D(18), splitX - D(22), profile.top + D(42)}, C_CYAN, 9, true);
        Text(dc, a.name, RECT{profile.left + D(22), profile.top + D(51), splitX - D(136), profile.top + D(88)}, C_TEXT, 23, true);
        Badge(dc, RECT{splitX - D(112), profile.top + D(56), splitX - D(20), profile.top + D(86)},
              !g_state.snapshotFresh ? L"状态未知" : (a.connected ? L"在线" : L"离线"),
              !g_state.snapshotFresh ? RGB(255, 246, 220) : (a.connected ? RGB(226, 243, 234) : RGB(253, 231, 234)), stateColor);
        std::wstring role = a.primary ? L"主账号" : L"已配对账号";
        if (!g_state.controller.empty() && g_state.controller == a.name) role += L"  ·  当前键鼠控制者";
        Text(dc, role, RECT{profile.left + D(22), profile.top + D(103), splitX - D(22), profile.top + D(128)}, C_CYAN, 11, true);
        Text(dc, L"连接状态", RECT{profile.left + D(22), profile.top + D(151), splitX - D(22), profile.top + D(171)}, C_HINT, 9, true);
        const std::wstring connection = !g_state.snapshotFresh ? L"等待状态快照" : (a.connected ? L"Muse 已连接" : L"当前未连接");
        Text(dc, connection, RECT{profile.left + D(22), profile.top + D(174), splitX - D(22), profile.bottom - D(16)}, stateColor, 14, true);

        const int rightX = splitX + D(26);
        Text(dc, L"最近命令", RECT{rightX, profile.top + D(20), profile.right - D(24), profile.top + D(43)}, C_SUB, 10, true);
        Text(dc, a.command.empty() ? L"暂无命令记录" : a.command,
             RECT{rightX, profile.top + D(54), profile.right - D(24), profile.top + D(91)}, a.command.empty() ? C_HINT : C_TEXT, 16, true);
        Text(dc, a.command.empty() ? L"设备上线后，最近命令会显示在这里。" : (a.lastOk ? L"执行成功" : L"执行失败") + std::wstring(L"  ·  ") + std::to_wstring(a.durationMs) + L" ms",
             RECT{rightX, profile.top + D(96), profile.right - D(24), profile.top + D(119)}, a.command.empty() ? C_SUB : (a.lastOk ? C_GREEN : C_RED), 10, true);
        Text(dc, L"键鼠控制权", RECT{rightX, profile.top + D(145), rightX + D(112), profile.bottom - D(16)}, C_HINT, 9, true);
        const std::wstring holder = g_state.controller.empty() ? L"当前无人控制" : g_state.controller;
        Text(dc, holder, RECT{rightX + D(116), profile.top + D(141), profile.right - D(24), profile.bottom - D(16)}, C_TEXT, 11, true);

        const int gap = 12, metricY = 398 - g_scroll, metricH = 116, metricW = (contentW - gap * 2) / 3;
        auto metric = [&](int index, const wchar_t* title, const std::wstring& value, const std::wstring& note, COLORREF valueColor) {
            RECT card = R(242 + index * (metricW + gap), metricY, metricW, metricH); RoundCard(dc, card, C_CARD);
            Text(dc, title, RECT{card.left + D(17), card.top + D(14), card.right - D(16), card.top + D(35)}, C_SUB, 10, true);
            Text(dc, value, RECT{card.left + D(17), card.top + D(42), card.right - D(16), card.top + D(72)}, valueColor, 17, true);
            Text(dc, note, RECT{card.left + D(17), card.top + D(81), card.right - D(16), card.bottom - D(10)}, C_HINT, 9);
        };
        metric(0, L"连接状态", !g_state.snapshotFresh ? L"未同步" : (a.connected ? L"在线" : L"离线"),
               g_state.snapshotFresh ? L"来源：Muse 状态快照" : L"等待下一次状态同步", stateColor);
        metric(1, L"账号身份", a.primary ? L"主账号" : L"辅助账号",
               a.primary ? L"主账号可随时取得控制权" : L"与主账号共用这台电脑", C_CYAN);
        metric(2, L"最近执行", a.command.empty() ? L"暂无记录" : (a.lastOk ? L"成功" : L"失败"),
               a.command.empty() ? L"收到命令后显示结果" : std::to_wstring(a.durationMs) + L" ms", a.command.empty() ? C_SUB : (a.lastOk ? C_GREEN : C_RED));

        const int guideY = 528 - g_scroll, guideH = 166;
        RECT guide = R(242, guideY, contentW, guideH); RoundCard(dc, guide, RGB(246, 248, 251), C_LINE, 14);
        Text(dc, L"账号管理要点", RECT{guide.left + D(18), guide.top + D(14), guide.right - D(18), guide.top + D(38)}, C_TEXT, 13, true);
        const int guideGap = 18, guideW = (contentW - 72) / 3;
        const wchar_t* guideTitles[] = {L"主账号", L"添加账号", L"变更生效"};
        const wchar_t* guideText[] = {L"可随时取得这台电脑的键鼠控制权。", L"多个 Muse 账号可共用同一个守护进程。", L"按提示重启守护进程后，账号变更生效。"};
        for (int i = 0; i < 3; ++i) {
            int x = guide.left + D(18 + i * (guideW + guideGap));
            Text(dc, guideTitles[i], RECT{x, guide.top + D(57), x + D(guideW), guide.top + D(80)}, C_CYAN, 10, true);
            Text(dc, guideText[i], RECT{x, guide.top + D(87), x + D(guideW), guide.bottom - D(16)}, C_SUB, 10, false, DT_LEFT | DT_TOP | DT_WORDBREAK);
        }
    } else {
        int cols = contentW >= 780 ? 2 : 1, gap = 12, cardW = (contentW - gap * (cols - 1)) / cols;
        for (size_t i = 0; i < g_state.accounts.size(); ++i) {
            const Account& a = g_state.accounts[i]; int col = static_cast<int>(i) % cols, row = static_cast<int>(i) / cols;
            int x = 242 + col * (cardW + gap), y = 158 + row * 164 - g_scroll; RECT card = R(x, y, cardW, 148); RoundCard(dc, card, C_CARD);
            COLORREF stateColor = !g_state.snapshotFresh ? C_AMBER : (a.connected ? C_GREEN : C_RED);
            Fill(dc, RECT{card.left + D(1), card.top + D(14), card.left + D(5), card.bottom - D(14)}, stateColor);
            Dot(dc, card.left + D(19), card.top + D(20), D(10), stateColor);
            Text(dc, a.name, RECT{card.left + D(41), card.top + D(10), card.right - D(128), card.top + D(39)}, C_TEXT, 15, true);
            Badge(dc, RECT{card.right - D(108), card.top + D(14), card.right - D(18), card.top + D(42)}, !g_state.snapshotFresh ? L"状态未知" : (a.connected ? L"在线" : L"离线"),
                  !g_state.snapshotFresh ? RGB(255, 246, 220) : (a.connected ? RGB(226, 243, 234) : RGB(253, 231, 234)), stateColor);
            std::wstring role = a.primary ? L"主账号" : L"已配对"; if (!g_state.controller.empty() && g_state.controller == a.name) role += L"  ·  当前键鼠控制者";
            Text(dc, role, RECT{card.left + D(19), card.top + D(55), card.right - D(18), card.top + D(77)}, C_CYAN, 10, true);
            Text(dc, a.command.empty() ? L"最近命令  /  暂无" : L"最近命令  /  " + a.command, RECT{card.left + D(19), card.top + D(89), card.right - D(18), card.top + D(111)}, C_SUB, 11, true);
            Text(dc, a.command.empty() ? L"尚未收到命令记录" : (a.lastOk ? L"执行成功" : L"执行失败") + std::wstring(L"  ·  ") + std::to_wstring(a.durationMs) + L" ms",
                 RECT{card.left + D(19), card.top + D(120), card.right - D(18), card.bottom - D(8)}, a.command.empty() ? C_HINT : (a.lastOk ? C_GREEN : C_RED), 9);
        }
    }
    RestoreDC(dc, saved); Text(dc, L"主账号可随时取得键鼠控制权；账号变更后按提示重启守护进程。", R(244, height * 96 / g_dpi - 24, contentW - 15, 18), C_HINT, 8);
}
void DrawOperationCard(HDC dc, RECT rc, const std::wstring& title, const std::wstring& subtitle, const std::vector<std::pair<Action, std::wstring>>& actions, int cols = 2) {
    RoundCard(dc, rc, C_CARD); Text(dc, title, RECT{rc.left + D(17), rc.top + D(13), rc.right - D(14), rc.top + D(38)}, C_TEXT, 13, true);
    Text(dc, subtitle, RECT{rc.left + D(17), rc.top + D(41), rc.right - D(14), rc.top + D(61)}, C_SUB, 8);
    int innerW = (rc.right - rc.left) * 96 / g_dpi - 34, gap = 9, btnW = (innerW - gap * (cols - 1)) / cols, btnH = 38;
    for (size_t i = 0; i < actions.size(); ++i) {
        int col = static_cast<int>(i) % cols, row = static_cast<int>(i) / cols;
        int x = rc.left + D(17 + col * (btnW + gap)), y = rc.top + D(74 + row * (btnH + 8));
        RECT b{x, y, std::min<LONG>(rc.right - D(17), static_cast<LONG>(x + D(btnW))), y + D(btnH)};
        AddButton(dc, b, actions[i].first, actions[i].second, i == 0, true);
    }
}
void DrawOperations(HDC dc, int width, int) {
    const int cw = width * 96 / g_dpi; DrawHeading(dc, L"设备操作", L"启动方式、开机自启与本机设备配置", cw);
    const int contentW = std::max(560, cw - 274), gap = 16, cardW = (contentW - gap) / 2, x1 = 242, x2 = 242 + cardW + gap;
    DrawOperationCard(dc, R(x1, 158, cardW, 194), L"启动方式", L"前台诊断或管理员权限启动",
        {{ACT_START_FOREGROUND, L"前台启动"}, {ACT_START_ADMIN, L"管理员启动"}});
    DrawOperationCard(dc, R(x2, 158, cardW, 194), L"登录时自动运行", L"登录后启动守护进程",
        {{ACT_AUTOSTART, L"安装普通自启"}, {ACT_AUTOSTART_ADMIN, L"安装管理员自启"}, {ACT_REMOVE_AUTOSTART, L"卸载自启"}});
    DrawOperationCard(dc, R(x1, 369, cardW, 194), L"账号与设备", L"更改主账号或本机显示名称",
        {{ACT_PRIMARY, L"设置主账号"}, {ACT_DEVICE_NAME, L"修改设备名称"}});
    DrawOperationCard(dc, R(x2, 369, cardW, 194), L"Windows 会话", L"切换本机远程桌面控制台",
        {{ACT_RDP, L"切换本机控制台"}});
}
void DrawSettings(HDC dc, int width, int height) {
    const int cw = width * 96 / g_dpi; DrawHeading(dc, L"设置与工具", L"外观、版本信息、连接诊断与本地运维入口", cw);
    const int contentW = std::max(560, cw - 274), clientDip = height * 96 / g_dpi;
    g_scroll = std::clamp(g_scroll, 0, std::max(0, 782 - clientDip));
    const int saved = SaveDC(dc); IntersectClipRect(dc, D(236), D(154), width - D(20), height - D(24));
    SetViewportOrgEx(dc, 0, -D(g_scroll), nullptr); g_settingsDrawing = true;

    RECT appearance = R(242, 158, contentW, 126); RoundCard(dc, appearance, C_CARD);
    Text(dc, L"外观", R(260, 169, 180, 22), C_TEXT, 13, true);
    const int innerW = contentW - 36, swatchW = innerW * 64 / 100, cellW = swatchW / kAccentCount;
    const int modeX = 260 + swatchW + 16, modeW = innerW - swatchW - 16;
    Text(dc, L"主题色", R(260, 196, 100, 16), C_SUB, 9, true);
    Text(dc, L"背景", R(modeX, 196, modeW, 16), C_SUB, 9, true);
    Fill(dc, RECT{D(modeX - 9), D(198), D(modeX - 8), D(267)}, C_LINE);
    const int chipW = std::min(30, cellW - 4);
    for (int i = 0; i < kAccentCount; ++i) {
        const int x = 260 + i * cellW + (cellW - chipW) / 2;
        AddButton(dc, R(x, 217, chipW, chipW), static_cast<Action>(kThemeAccentActionBase + i), kAccents[i].name, false, true);
        Text(dc, kAccents[i].name, R(260 + i * cellW, 250, cellW, 16), C_SUB, 8, false, DT_CENTER | DT_VCENTER | DT_SINGLELINE);
    }
    const wchar_t* modeLabels[] = {L"深色", L"浅色", L"跟随系统"};
    const Action modeActions[] = {ACT_THEME_MODE_DARK, ACT_THEME_MODE_LIGHT, ACT_THEME_MODE_SYSTEM};
    const int modeGap = 4, modeAvail = modeW - modeGap * 2, mode0 = modeAvail * 30 / 100, mode1 = mode0;
    const int modeWidths[] = {mode0, mode1, modeAvail - mode0 - mode1};
    int modeLeft = modeX;
    for (int i = 0; i < 3; ++i) {
        AddButton(dc, R(modeLeft, 217, modeWidths[i], 34), modeActions[i], modeLabels[i], g_themeMode == i, true);
        modeLeft += modeWidths[i] + modeGap;
    }

    const int infoY = 298; RECT info = R(242, infoY, contentW, 224); RoundCard(dc, info, C_CARD);
    Text(dc, L"LOCAL DIAGNOSTICS", R(260, infoY + 13, 250, 16), C_CYAN, 8, true);
    Text(dc, (g_state.hostname.empty() ? MachineName() : g_state.hostname) + L"  ·  Muse Gadget v" + (g_state.version.empty() ? L"—" : g_state.version), R(260, infoY + 33, contentW - 40, 26), C_TEXT, 13, true);
    const int gap = 10, tileY = infoY + 73, tileH = 126, tileW = (contentW - 3 * gap) / 4; COLORREF accent[4] = {C_PURPLE, C_CYAN, C_AMBER, C_GREEN};
    for (int i = 0; i < 4; ++i) { RECT tile = R(260 + i * (tileW + gap), tileY, tileW, tileH); RoundCard(dc, tile, C_BG); Fill(dc, RECT{tile.left + D(11), tile.top + D(1), tile.right - D(11), tile.top + D(3)}, accent[i]); }
    RECT tile = R(260, tileY, tileW, tileH);
    Text(dc, L"DAEMON PROCESS", RECT{tile.left + D(12), tile.top + D(12), tile.right - D(8), tile.top + D(31)}, C_HINT, 7, true);
    Text(dc, g_state.diagnosticsFresh ? L"PID " + std::to_wstring(g_state.daemonPid) : (g_state.running ? L"等待同步" : L"未运行"), RECT{tile.left + D(12), tile.top + D(39), tile.right - D(8), tile.top + D(64)}, C_TEXT, 12, true);
    Text(dc, g_state.diagnosticsFresh ? L"运行 " + DurationText(UnixNowSeconds() - g_state.daemonStartedAt) : L"进程时长未知", RECT{tile.left + D(12), tile.top + D(82), tile.right - D(8), tile.bottom - D(8)}, C_SUB, 8);
    tile = R(260 + tileW + gap, tileY, tileW, tileH);
    Text(dc, L"NETWORK / PROXY", RECT{tile.left + D(12), tile.top + D(12), tile.right - D(8), tile.top + D(31)}, C_HINT, 7, true);
    Text(dc, ProxyLabel(g_state.proxy), RECT{tile.left + D(12), tile.top + D(39), tile.right - D(8), tile.top + D(64)}, C_TEXT, 10, true);
    Text(dc, g_state.proxyLatencyValid ? ((g_state.proxy == L"direct" ? L"直连 RTT " : L"延迟 ") + std::to_wstring(g_state.proxyLatencyMs) + L" ms") :
        (g_state.proxy == L"direct" ? L"无代理 · 直连" : (g_state.proxyProbeFailed ? L"代理探测失败" : L"当前没有 RTT 测值")),
        RECT{tile.left + D(12), tile.top + D(82), tile.right - D(8), tile.bottom - D(8)}, C_SUB, 8);
    tile = R(260 + 2 * (tileW + gap), tileY, tileW, tileH);
    Text(dc, L"CONTROL HEARTBEAT", RECT{tile.left + D(12), tile.top + D(12), tile.right - D(8), tile.top + D(31)}, C_HINT, 7, true);
    Text(dc, g_state.snapshotFresh ? LocalClock(g_state.snapshotUpdatedAt) : L"未同步", RECT{tile.left + D(12), tile.top + D(39), tile.right - D(8), tile.top + D(64)}, C_TEXT, 13, true);
    Text(dc, L"状态快照更新时间", RECT{tile.left + D(12), tile.top + D(82), tile.right - D(8), tile.bottom - D(8)}, C_SUB, 8);
    tile = R(260 + 3 * (tileW + gap), tileY, tileW, tileH);
    Text(dc, L"LOGIN TASK", RECT{tile.left + D(12), tile.top + D(12), tile.right - D(8), tile.top + D(31)}, C_HINT, 7, true);
    Text(dc, g_state.taskExists ? L"已配置" : L"未配置", RECT{tile.left + D(12), tile.top + D(39), tile.right - D(8), tile.top + D(64)}, g_state.taskExists ? C_GREEN : C_AMBER, 12, true);
    Text(dc, g_state.taskRunning ? L"任务正在运行" : L"登录时启动守护进程", RECT{tile.left + D(12), tile.top + D(82), tile.right - D(8), tile.bottom - D(8)}, C_SUB, 8);

    const int pathsY = infoY + 240; RECT paths = R(242, pathsY, contentW, 102); RoundCard(dc, paths, C_CARD);
    Text(dc, L"本地文件位置", R(260, pathsY + 10, 200, 20), C_TEXT, 10, true);
    Text(dc, L"状态目录", R(260, pathsY + 34, 100, 17), C_HINT, 8, true); Text(dc, g_stateDir, R(360, pathsY + 34, contentW - 135, 17), C_SUB, 8);
    Text(dc, L"日志文件", R(260, pathsY + 55, 100, 17), C_HINT, 8, true); Text(dc, g_logFile, R(360, pathsY + 55, contentW - 135, 17), C_SUB, 8);
    Text(dc, L"命令目录", R(260, pathsY + 76, 100, 17), C_HINT, 8, true); Text(dc, g_commandsDir, R(360, pathsY + 76, contentW - 135, 17), C_SUB, 8);

    const int y = infoY + 358, w = (contentW - 14) / 2; RECT c1 = R(242, y, w, 102), c2 = R(242 + w + 14, y, w, 102); RoundCard(dc, c1, C_CARD); RoundCard(dc, c2, C_CARD);
    Text(dc, L"运行日志", R(260, y + 10, w - 34, 22), C_TEXT, 11, true); Text(dc, L"查看守护进程的近期运行记录。", R(260, y + 33, w - 34, 18), C_SUB, 8);
    AddButton(dc, R(260, y + 62, 124, 34), ACT_LOGS, L"打开日志", false, true);
    Text(dc, L"自定义命令", R(260 + w + 14, y + 10, w - 34, 22), C_TEXT, 11, true); Text(dc, L"管理用户自定义命令文件。", R(260 + w + 14, y + 33, w - 34, 18), C_SUB, 8);
    AddButton(dc, R(260 + w + 14, y + 62, 136, 34), ACT_COMMANDS, L"命令文件夹", false, true);

    g_settingsDrawing = false; RestoreDC(dc, saved);
}
void PaintMain(HDC dc, int width, int height) {
    g_hits.clear(); g_controlCount = 0; Fill(dc, RECT{0, 0, width, height}, C_BG); DrawHeaderAndNav(dc, width, height);
    switch (g_page) { case PAGE_HOME: DrawHome(dc, width, height); break; case PAGE_ACCOUNTS: DrawAccounts(dc, width, height); break; case PAGE_OPERATIONS: DrawOperations(dc, width, height); break; case PAGE_SETTINGS: DrawSettings(dc, width, height); break; }
    if (g_hwnd) PostMessageW(g_hwnd, kSyncControlsMessage, 0, 0);
}
}
namespace {
void CopyTip(wchar_t* dst, size_t capacity, const std::wstring& text) {
    if (!capacity) return;
    wcsncpy(dst, text.c_str(), capacity - 1); dst[capacity - 1] = L'\0';
}
void UpdateTray() {
    if (!g_hwnd || !g_icon) return;
    NOTIFYICONDATAW nid{}; nid.cbSize = sizeof(nid); nid.hWnd = g_hwnd; nid.uID = kTrayId; nid.uFlags = NIF_ICON | NIF_TIP; nid.hIcon = g_icon;
    CopyTip(nid.szTip, sizeof(nid.szTip) / sizeof(nid.szTip[0]), L"Muse Gadget · 左键打开，右键查看实时状态"); Shell_NotifyIconW(NIM_MODIFY, &nid);
}
void RefreshState() {
    const bool wasRunning = g_state.running;
    g_state = ReadState();
    if (wasRunning != g_state.running) for (auto& control : g_controls) if (control.action == ACT_TOGGLE) control.dirty = true;
    UpdateTray(); if (g_hwnd) InvalidateRect(g_hwnd, nullptr, FALSE);
}
void LaunchPowerShell(const std::wstring& item) {
    std::wstring cmd = QuoteArg(PowerShellPath()) + L" -NoLogo -NoProfile -ExecutionPolicy Bypass -File " + QuoteArg(g_psScript);
    if (!item.empty()) cmd += L" " + QuoteArg(item);
    bool interactive = item == L"1" || item == L"11" || item == L"12" || item == L"13" || item == L"menu";
    if (interactive) MessageBoxW(g_hwnd,
        L"此操作需要键盘输入，将打开一个临时 PowerShell 窗口供你完成操作。\n\n其他启动、停止和设置操作会在后台隐藏运行。",
        L"需要交互输入", MB_ICONINFORMATION | MB_OK);
    STARTUPINFOW si{}; si.cb = sizeof(si); PROCESS_INFORMATION pi{};
    DWORD flags = interactive ? CREATE_NEW_CONSOLE : CREATE_NO_WINDOW;
    if (!interactive) { si.dwFlags = STARTF_USESHOWWINDOW; si.wShowWindow = SW_HIDE; }
    BOOL ok = CreateProcessW(nullptr, cmd.data(), nullptr, nullptr, FALSE, flags, nullptr, g_appDir.c_str(), &si, &pi);
    if (ok) { CloseHandle(pi.hThread); CloseHandle(pi.hProcess); }
    else MessageBoxW(g_hwnd, L"无法启动 PowerShell。请确认 Windows PowerShell 已安装，且 Muse-Gadget.ps1 与程序位于同一目录。", L"Muse Gadget", MB_ICONERROR | MB_OK);
}
void ToggleDaemon() {
    if (g_state.running && MessageBoxW(g_hwnd,
        L"停止守护进程会中断这台电脑的 Muse 连接和远程控制。\n\n仍要停止吗？",
        L"确认停止 Muse Gadget", MB_ICONWARNING | MB_YESNO | MB_DEFBUTTON2) != IDYES) return;
    LaunchPowerShell(g_state.running ? L"daemon-stop" : L"daemon-start");
}
void OpenLogs() {
    CreateDirectoryW(g_stateDir.c_str(), nullptr);
    HANDLE file = CreateFileW(g_logFile.c_str(), GENERIC_READ | GENERIC_WRITE,
        FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE, nullptr, OPEN_ALWAYS, FILE_ATTRIBUTE_NORMAL, nullptr);
    if (file == INVALID_HANDLE_VALUE) {
        MessageBoxW(g_hwnd, (L"无法创建或读取日志文件。\n\n" + g_logFile).c_str(), L"运行日志", MB_ICONERROR | MB_OK);
        return;
    }
    LARGE_INTEGER size{};
    bool ready = GetFileSizeEx(file, &size) != FALSE;
    if (ready && size.QuadPart == 0) {
        const std::wstring initial = L"尚无守护进程日志记录。启动守护进程后，运行日志会追加到此文件。\r\n";
        int byteCount = WideCharToMultiByte(CP_UTF8, 0, initial.data(), static_cast<int>(initial.size()), nullptr, 0, nullptr, nullptr);
        std::vector<char> utf8(static_cast<size_t>(std::max(0, byteCount)));
        ready = byteCount > 0 && WideCharToMultiByte(CP_UTF8, 0, initial.data(), static_cast<int>(initial.size()), utf8.data(), byteCount, nullptr, nullptr) == byteCount;
        const char bom[] = {static_cast<char>(0xEF), static_cast<char>(0xBB), static_cast<char>(0xBF)};
        DWORD written = 0;
        if (ready) ready = WriteFile(file, bom, sizeof(bom), &written, nullptr) && written == sizeof(bom);
        if (ready && !utf8.empty()) ready = WriteFile(file, utf8.data(), static_cast<DWORD>(utf8.size()), &written, nullptr) && written == utf8.size();
    }
    CloseHandle(file);
    if (!ready) {
        MessageBoxW(g_hwnd, (L"无法初始化日志文件。\n\n" + g_logFile).c_str(), L"运行日志", MB_ICONERROR | MB_OK);
        return;
    }
    std::wstring notepad = GetEnv(L"SystemRoot") + L"\\System32\\notepad.exe";
    if (!Exists(notepad)) notepad = L"notepad.exe";
    HINSTANCE opened = ShellExecuteW(g_hwnd, L"open", notepad.c_str(), QuoteArg(g_logFile).c_str(), g_stateDir.c_str(), SW_SHOWNORMAL);
    INT_PTR result = reinterpret_cast<INT_PTR>(opened);
    if (result <= 32) {
        opened = ShellExecuteW(g_hwnd, L"open", g_logFile.c_str(), nullptr, g_stateDir.c_str(), SW_SHOWNORMAL);
        result = reinterpret_cast<INT_PTR>(opened);
    }
    if (result <= 32) {
        HINSTANCE folder = ShellExecuteW(g_hwnd, L"open", g_stateDir.c_str(), nullptr, g_appDir.c_str(), SW_SHOWNORMAL);
        if (reinterpret_cast<INT_PTR>(folder) > 32)
            MessageBoxW(g_hwnd, L"文本编辑器启动失败，已打开日志目录；可在其中双击 windaemon.log。", L"运行日志", MB_ICONWARNING | MB_OK);
        else MessageBoxW(g_hwnd, (L"日志文件已创建，但无法打开编辑器或目录。错误代码：" + std::to_wstring(result) + L"\n\n" + g_logFile).c_str(), L"运行日志", MB_ICONERROR | MB_OK);
    }
}
void OpenCommands() {
    CreateDirectoryW(g_commandsDir.c_str(), nullptr);
    ShellExecuteW(g_hwnd, L"open", L"explorer.exe", QuoteArg(g_commandsDir).c_str(), g_appDir.c_str(), SW_SHOWNORMAL);
}
void OpenPanel() {
    if (!g_hwnd) return;
    RefreshState();
    if (IsIconic(g_hwnd)) ShowWindow(g_hwnd, SW_RESTORE); else ShowWindow(g_hwnd, SW_SHOW);
    SetForegroundWindow(g_hwnd); BringWindowToTop(g_hwnd);
}
void SelectPage(Page page) {
    g_page = page; g_scroll = 0;
    for (auto& control : g_controls) if (control.nav) control.dirty = true;
    InvalidateRect(g_hwnd, nullptr, FALSE);
}
void Dispatch(Action action) {
    const int code = static_cast<int>(action);
    if (code >= kThemeAccentActionBase && code < kThemeAccentActionBase + kAccentCount) {
        g_accentIndex = code - kThemeAccentActionBase; SaveThemePreferences(); RefreshTheme(); return;
    }
    if (code >= kThemeModeActionBase && code < kThemeModeActionBase + 3) {
        g_themeMode = code - kThemeModeActionBase; SaveThemePreferences(); RefreshTheme(); return;
    }
    switch (action) {
        case ACT_HOME: SelectPage(PAGE_HOME); break;
        case ACT_ACCOUNTS: SelectPage(PAGE_ACCOUNTS); break;
        case ACT_OPERATIONS: SelectPage(PAGE_OPERATIONS); break;
        case ACT_SETTINGS: SelectPage(PAGE_SETTINGS); break;
        case ACT_TOGGLE: ToggleDaemon(); break;
        case ACT_MENU: LaunchPowerShell(L"menu"); break;
        case ACT_LOGS: OpenLogs(); break;
        case ACT_PAIR_MAIN: LaunchPowerShell(L"1"); break;
        case ACT_START_FOREGROUND: LaunchPowerShell(L"2"); break;
        case ACT_START_ADMIN: LaunchPowerShell(L"3"); break;
        case ACT_AUTOSTART: LaunchPowerShell(L"4"); break;
        case ACT_AUTOSTART_ADMIN: LaunchPowerShell(L"5"); break;
        case ACT_REMOVE_AUTOSTART: LaunchPowerShell(L"6"); break;
        case ACT_RDP:
            if (MessageBoxW(g_hwnd, L"切换到本机控制台会断开当前远程桌面窗口，但会保持桌面继续运行。\n\n确定继续吗？",
                            L"确认切换 Windows 会话", MB_ICONWARNING | MB_YESNO | MB_DEFBUTTON2) == IDYES)
                LaunchPowerShell(L"rdp-confirmed");
            break;
        case ACT_COMMANDS: OpenCommands(); break;
        case ACT_PAIR_EXTRA: LaunchPowerShell(L"11"); break;
        case ACT_PRIMARY: LaunchPowerShell(L"12"); break;
        case ACT_DEVICE_NAME: LaunchPowerShell(L"13"); break;
        case ACT_REFRESH: RefreshState(); break;
        case ACT_EXIT: DestroyWindow(g_hwnd); break;
        default: break;
    }
}
void ShowTrayMenu() {
    RefreshState(); HMENU menu = CreatePopupMenu(); if (!menu) return;
    std::wstring status = g_state.snapshotFresh ? L"运行中 · 更新于 " + LocalClock(g_state.snapshotUpdatedAt) :
        (g_state.taskRunning ? L"运行中 · 等待首个状态快照" : L"守护状态待确认");
    std::wstring count = std::to_wstring(g_state.accounts.size()) + L" 个已配对账号";
    AppendMenuW(menu, MF_STRING | MF_GRAYED, 0, status.c_str()); AppendMenuW(menu, MF_STRING | MF_GRAYED, 0, count.c_str());
    for (const auto& account : g_state.accounts) {
        std::wstring row = account.name + L" · " + (!g_state.snapshotFresh ? L"状态未知" : (account.connected ? L"在线" : L"离线"));
        if (account.primary) row += L" · 主账号";
        if (!g_state.controller.empty() && g_state.controller == account.name) row += L" · 控制中";
        AppendMenuW(menu, MF_STRING | MF_GRAYED, 0, row.c_str());
        if (!account.command.empty()) {
            std::wstring recent = L"最近：" + account.command + L" · " + (account.lastOk ? L"成功" : L"失败");
            AppendMenuW(menu, MF_STRING | MF_GRAYED, 0, recent.c_str());
        }
    }
    if (!g_state.controller.empty()) {
        std::wstring holder = L"鼠标键盘控制者：" + g_state.controller + L" · " + std::to_wstring(g_state.controlLeft) + L" 秒";
        AppendMenuW(menu, MF_STRING | MF_GRAYED, 0, holder.c_str());
    }
    AppendMenuW(menu, MF_SEPARATOR, 0, nullptr); AppendMenuW(menu, MF_STRING, 501, L"打开 Muse Gadget 控制中心");
    AppendMenuW(menu, MF_STRING, 502, g_state.running ? L"停止守护进程" : L"启动守护进程");
    AppendMenuW(menu, MF_SEPARATOR, 0, nullptr); AppendMenuW(menu, MF_STRING, 503, L"退出 Muse Gadget");
    POINT p{}; GetCursorPos(&p); SetForegroundWindow(g_hwnd);
    UINT selected = TrackPopupMenu(menu, TPM_RIGHTBUTTON | TPM_RETURNCMD | TPM_NONOTIFY, p.x, p.y, 0, g_hwnd, nullptr); DestroyMenu(menu);
    switch (selected) {
        case 501: OpenPanel(); break; case 502: ToggleDaemon(); break; case 503: Dispatch(ACT_EXIT); break;
    }
}
void AddTrayIcon() {
    if (!g_hwnd || !g_icon) return;
    NOTIFYICONDATAW nid{}; nid.cbSize = sizeof(nid); nid.hWnd = g_hwnd; nid.uID = kTrayId;
    nid.uFlags = NIF_MESSAGE | NIF_ICON | NIF_TIP; nid.uCallbackMessage = kTrayMessage; nid.hIcon = g_icon;
    CopyTip(nid.szTip, sizeof(nid.szTip) / sizeof(nid.szTip[0]), L"Muse Gadget · 左键打开，右键快捷菜单"); Shell_NotifyIconW(NIM_ADD, &nid);
}
LRESULT CALLBACK WindowProc(HWND hwnd, UINT msg, WPARAM wp, LPARAM lp) {
    switch (msg) {
        case WM_CREATE: SetTimer(hwnd, kTimerId, 2500, nullptr); return 0;
        case WM_TIMER: if (wp == kTimerId && IsWindowVisible(hwnd)) RefreshState(); return 0;
        case WM_SETTINGCHANGE:
        case WM_THEMECHANGED:
        case WM_SYSCOLORCHANGE:
            if (g_themeMode == THEME_SYSTEM) { RefreshTheme(); return 0; }
            break;
        case kSyncControlsMessage: SyncNativeControls(); return 0;
        case WM_DRAWITEM: {
            const auto* item = reinterpret_cast<const DRAWITEMSTRUCT*>(lp);
            if (item && item->CtlType == ODT_STATIC && (item->CtlID == kStatusControlId || item->CtlID == kStatusTimeControlId)) {
                Fill(item->hDC, item->rcItem, C_CARD);
                HWND control = GetDlgItem(hwnd, static_cast<int>(item->CtlID));
                int length = GetWindowTextLengthW(control); std::wstring label(static_cast<size_t>(std::max(0, length)) + 1, L'\0');
                if (length > 0) { GetWindowTextW(control, label.data(), length + 1); label.resize(static_cast<size_t>(length)); }
                Text(item->hDC, label, item->rcItem, item->CtlID == kStatusControlId ? C_TEXT : (g_state.snapshotFresh ? C_CYAN : C_SUB), item->CtlID == kStatusControlId ? 9 : 8, true);
                return TRUE;
            }
            if (item && item->CtlType == ODT_BUTTON && item->CtlID >= kNativeControlBase) {
                size_t index = item->CtlID - kNativeControlBase;
                if (index < g_controls.size()) {
                    const NativeControl& control = g_controls[index];
                    if (control.nav) PaintNavSurface(item->hDC, item->rcItem, control.page, control.name,
                        (item->itemState & ODS_HOTLIGHT) != 0, GetFocus() == item->hwndItem);
                    else {
                        UINT state = item->itemState;
                        if (GetFocus() != item->hwndItem) state &= ~ODS_FOCUS;
                        PaintButtonSurface(item->hDC, item->rcItem, control.action, control.name, control.primary, control.small, state);
                    }
                    return TRUE;
                }
            }
            break;
        }
        case WM_COMMAND:
            if (HIWORD(wp) == BN_CLICKED && LOWORD(wp) >= kNativeControlBase) {
                size_t index = LOWORD(wp) - kNativeControlBase;
                if (index < g_controlCount && index < g_controls.size()) { Dispatch(g_controls[index].action); return 0; }
            }
            break;
        case WM_ERASEBKGND: return 1;
        case WM_PAINT: {
            PAINTSTRUCT ps{}; HDC target = BeginPaint(hwnd, &ps); RECT client{}; GetClientRect(hwnd, &client);
            int w = client.right - client.left, h = client.bottom - client.top; HDC mem = CreateCompatibleDC(target);
            HBITMAP bmp = CreateCompatibleBitmap(target, std::max(1, w), std::max(1, h)); HGDIOBJ old = SelectObject(mem, bmp);
            PaintMain(mem, w, h); BitBlt(target, 0, 0, w, h, mem, 0, 0, SRCCOPY); SelectObject(mem, old); DeleteObject(bmp); DeleteDC(mem); EndPaint(hwnd, &ps); return 0;
        }
        case WM_LBUTTONUP: {
            POINT p{GET_X_LPARAM(lp), GET_Y_LPARAM(lp)};
            for (auto it = g_hits.rbegin(); it != g_hits.rend(); ++it) if (PtInRect(&it->rect, p)) { Dispatch(it->action); return 0; }
            return 0;
        }
        case WM_MOUSEMOVE: {
            TRACKMOUSEEVENT tme{sizeof(tme), TME_LEAVE, hwnd, 0}; TrackMouseEvent(&tme); POINT p{GET_X_LPARAM(lp), GET_Y_LPARAM(lp)}; int hover = 0;
            for (auto it = g_hits.rbegin(); it != g_hits.rend(); ++it) if (PtInRect(&it->rect, p)) { hover = static_cast<int>(it->action); break; }
            if (hover != g_hover) { g_hover = hover; InvalidateRect(hwnd, nullptr, FALSE); } return 0;
        }
        case WM_MOUSELEAVE: if (g_hover) { g_hover = 0; InvalidateRect(hwnd, nullptr, FALSE); } return 0;
        case WM_MOUSEWHEEL:
            if (g_page == PAGE_ACCOUNTS) {
                RECT client{}; GetClientRect(hwnd, &client); int clientDip = (client.bottom - client.top) * 96 / g_dpi;
                int contentW = client.right * 96 / g_dpi - 274;
                int maxScroll = 0;
                if (g_state.accounts.size() == 1) maxScroll = std::max(0, 718 - clientDip);
                else if (g_state.accounts.size() > 1) {
                    int cols = contentW >= 780 ? 2 : 1;
                    int rows = (static_cast<int>(g_state.accounts.size()) + cols - 1) / cols;
                    maxScroll = std::max(0, rows * 164 + 166 - clientDip);
                }
                int delta = GET_WHEEL_DELTA_WPARAM(wp); g_scroll = std::clamp(g_scroll - (delta / WHEEL_DELTA) * 74, 0, maxScroll); InvalidateRect(hwnd, nullptr, FALSE);
            } else if (g_page == PAGE_SETTINGS) {
                RECT client{}; GetClientRect(hwnd, &client); int clientDip = (client.bottom - client.top) * 96 / g_dpi;
                const int maxScroll = std::max(0, 782 - clientDip);
                int delta = GET_WHEEL_DELTA_WPARAM(wp); g_scroll = std::clamp(g_scroll - (delta / WHEEL_DELTA) * 74, 0, maxScroll); InvalidateRect(hwnd, nullptr, FALSE);
            }
            return 0;
        case WM_SIZE: if (wp == SIZE_MINIMIZED) ShowWindow(hwnd, SW_HIDE); return 0;
        case WM_GETMINMAXINFO: {
            auto* mmi = reinterpret_cast<MINMAXINFO*>(lp); mmi->ptMinTrackSize.x = D(kWindowMinW); mmi->ptMinTrackSize.y = D(kWindowMinH); return 0;
        }
        case WM_CLOSE: ShowWindow(hwnd, SW_HIDE); return 0;
        case WM_SYSCOMMAND: if ((wp & 0xFFF0) == SC_MINIMIZE) { ShowWindow(hwnd, SW_HIDE); return 0; } break;
        case WM_CONTEXTMENU: ShowTrayMenu(); return 0;
        case kTrayMessage:
            if (lp == WM_LBUTTONUP || lp == WM_LBUTTONDBLCLK) OpenPanel(); else if (lp == WM_RBUTTONUP || lp == WM_CONTEXTMENU) ShowTrayMenu(); return 0;
        case WM_DESTROY: {
            KillTimer(hwnd, kTimerId); NOTIFYICONDATAW nid{}; nid.cbSize = sizeof(nid); nid.hWnd = hwnd; nid.uID = kTrayId; Shell_NotifyIconW(NIM_DELETE, &nid);
            for (auto& pair : g_fonts) if (pair.second && pair.second != GetStockObject(DEFAULT_GUI_FONT)) DeleteObject(pair.second);
            g_fonts.clear(); if (g_icon) { DestroyIcon(g_icon); g_icon = nullptr; } PostQuitMessage(0); return 0;
        }
    }
    return DefWindowProcW(hwnd, msg, wp, lp);
}
}

int WINAPI wWinMain(HINSTANCE instance, HINSTANCE, PWSTR, int showCmd) {
    SetProcessDPIAware(); HDC screen = GetDC(nullptr); if (screen) { g_dpi = GetDeviceCaps(screen, LOGPIXELSX); ReleaseDC(nullptr, screen); }
    if (g_dpi < 72 || g_dpi > 768) g_dpi = 96;
    wchar_t module[MAX_PATH]{}; GetModuleFileNameW(nullptr, module, MAX_PATH); g_appDir = module; size_t slash = g_appDir.find_last_of(L"\\/"); if (slash != std::wstring::npos) g_appDir.resize(slash);
    g_psScript = g_appDir + L"\\Muse-Gadget.ps1"; std::wstring local = GetEnv(L"LOCALAPPDATA"); if (local.empty()) local = g_appDir;
    g_stateDir = local + L"\\MuseGadgetWin"; g_logFile = g_stateDir + L"\\windaemon.log"; g_themeFile = g_stateDir + L"\\ui-theme.ini";
    LoadThemePreferences();
    g_commandsDir = GetEnv(L"MUSEGADGET_COMMANDS_DIR"); if (g_commandsDir.empty()) g_commandsDir = g_stateDir + L"\\commands";
    g_icon = static_cast<HICON>(LoadImageW(nullptr, (g_appDir + L"\\windows\\muse-gadget.ico").c_str(), IMAGE_ICON, 0, 0, LR_LOADFROMFILE | LR_DEFAULTSIZE));
    if (!g_icon) g_icon = LoadIconW(nullptr, IDI_APPLICATION);
    WNDCLASSEXW wc{}; wc.cbSize = sizeof(wc); wc.style = CS_HREDRAW | CS_VREDRAW; wc.lpfnWndProc = WindowProc; wc.hInstance = instance;
    wc.hIcon = g_icon; wc.hIconSm = g_icon; wc.hCursor = LoadCursorW(nullptr, IDC_ARROW); wc.hbrBackground = static_cast<HBRUSH>(GetStockObject(WHITE_BRUSH)); wc.lpszClassName = kClassName;
    if (!RegisterClassExW(&wc)) { MessageBoxW(nullptr, L"无法注册窗口类。", L"Muse Gadget", MB_ICONERROR); return 1; }
    RECT frame{0, 0, D(1120), D(760)}; AdjustWindowRect(&frame, WS_OVERLAPPEDWINDOW, FALSE);
    g_hwnd = CreateWindowExW(WS_EX_CONTROLPARENT, kClassName, L"Muse Gadget Hub", WS_OVERLAPPEDWINDOW | WS_CLIPCHILDREN, CW_USEDEFAULT, CW_USEDEFAULT,
        frame.right - frame.left, frame.bottom - frame.top, nullptr, nullptr, instance, nullptr);
    if (!g_hwnd) { MessageBoxW(nullptr, L"无法创建 Muse Gadget 窗口。", L"Muse Gadget", MB_ICONERROR); return 1; }
    AddTrayIcon(); RefreshState(); ShowWindow(g_hwnd, showCmd == SW_HIDE ? SW_SHOW : showCmd); UpdateWindow(g_hwnd);
    MSG msg{}; while (GetMessageW(&msg, nullptr, 0, 0) > 0) {
        if (!IsDialogMessageW(g_hwnd, &msg)) { TranslateMessage(&msg); DispatchMessageW(&msg); }
    }
    return static_cast<int>(msg.wParam);
}
