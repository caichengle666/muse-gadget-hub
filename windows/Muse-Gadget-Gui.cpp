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
//   - Painted values (status, proxy, PID, accounts, commands, paths) are mirrored into STATIC
//     controls with an empty window region, so UI Automation reads them as Text elements at the
//     exact place they are drawn, without the controls ever painting.
//   - Configuration (pairing, primary account, device names, proxy) runs in in-window forms;
//     pairing streams winpair.py output into the form and the daemon is (re)started afterwards.
//   - Pairing first checks the Bluetooth adapter's driver (SetupAPI) and, when it is not WinUSB
//     yet, prepares and launches Zadig and waits for the switch; Settings can restore it.
//   - After an in-app update the running exe was renamed to Muse-Gadget-Gui.exe.old and a new
//     Muse-Gadget-Gui.exe written beside it. The state thread notices that (own path ends in
//     .old and the new file exists) and the UI thread relaunches the new exe with
//     --after-update once no form, menu or job is in progress.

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
#include <commctrl.h>
#include <shlobj.h>
#include <shobjidl.h>
#include <winreg.h>
#include <wingdi.h>
#include <gdiplus.h>
#include <setupapi.h>
#include <bcrypt.h>
#include <sddl.h>
#include <urlmon.h>
#include <string>
#include <vector>
#include <map>
#include <set>
#include <memory>
#include <functional>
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
constexpr wchar_t kDialogClassName[] = L"MuseGadgetHub.Dialog";
constexpr wchar_t kMutexName[] = L"Local\\MuseGadgetHub.Gui.SingleInstance";
constexpr UINT kTrayMessage = WM_APP + 1;
constexpr UINT kStateMessage = WM_APP + 2;   // lParam: AppState* (owned by receiver)
constexpr UINT kJobMessage = WM_APP + 3;     // lParam: JobResult* (owned by receiver)
constexpr UINT kShowMessage = WM_APP + 4;    // sent by a second instance
constexpr UINT kUpdatedMessage = WM_APP + 5; // state thread: a newer GUI exe replaced this one
constexpr UINT kDialogOutput = WM_APP + 10;  // lParam: std::wstring* (owned by receiver)
constexpr UINT kDialogFinished = WM_APP + 11; // wParam: exit code, lParam: success
constexpr UINT kDialogEvent = WM_APP + 12;    // dialog-specific background events
constexpr UINT_PTR kDialogTimer = 7;
constexpr UINT_PTR kTickTimer = 1;
constexpr UINT kTrayId = 1;
constexpr int kControlBase = 2000;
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

// Values are kept by --page= across a self-restart: add new pages at the end.
enum Page { PAGE_HOME, PAGE_ACCOUNTS, PAGE_SETTINGS, PAGE_CHAT };
enum Action {
    ACT_NONE = 0,
    ACT_NAV_HOME, ACT_NAV_ACCOUNTS, ACT_NAV_SETTINGS,
    ACT_TOGGLE, ACT_REFRESH, ACT_GOTO_ACCOUNTS,
    ACT_PAIR_MAIN, ACT_PAIR_EXTRA, ACT_PRIMARY, ACT_DEVICE_NAME,
    ACT_AUTOSTART, ACT_AUTOSTART_ADMIN, ACT_REMOVE_AUTOSTART, ACT_START_FOREGROUND, ACT_START_ADMIN,
    ACT_LOGS, ACT_ACTION_LOG, ACT_STATE_DIR, ACT_COMMANDS,
    ACT_RDP, ACT_MENU, ACT_EXIT,
    ACT_RESTART, ACT_EDIT_PROXY, ACT_CLEAR_LOGS, ACT_CLEAR_ACTION_LOG, ACT_ZADIG, ACT_RESTORE_BT, ACT_ADD_TILE, ACT_IMPORT_PAIRING, ACT_PASTE_PAIRING, ACT_EXPORT_PAIRING, ACT_DELETE_ACCOUNT, ACT_ACCOUNT_NOTE, ACT_REPLACE_PAIRING,
    ACT_CLEAR_AI_CHAT, ACT_NAV_CHAT, ACT_OPEN_CHAT, ACT_CHAT_BACK,
    ACT_OPT_INDICATOR, ACT_OPT_SMOOTH_MOUSE, ACT_OPT_FEEDBACK_CHAT, ACT_OPT_CAMERA, ACT_OPT_MICROPHONE,
    ACT_PRIV_CAMERA, ACT_PRIV_MICROPHONE,
    ACT_ACCENT_0 = 100,
    ACT_MODE_DARK = 120, ACT_MODE_LIGHT, ACT_MODE_SYSTEM,
    ACT_DLG_OK = 200, ACT_DLG_CANCEL, ACT_DLG_EXTRA,
    ACT_DLG_CHECK_0 = 210,
    ACT_DLG_TAB_0 = 230,
    ACT_DLG_BUTTON_0 = 250,  // FIELD_BUTTON fields, by field index
    ACT_CHAT_THREAD_0 = 400, // 对话 list rows, by index (at most kChatMaxThreads)
    ACT_CHAT_FILTER_0 = 700, // 对话 全部: 0 = every account, then one per account (at most kChatMaxFilters)
};
enum ButtonStyle { STYLE_NORMAL, STYLE_PRIMARY, STYLE_DANGER, STYLE_ON_HERO, STYLE_ON_HERO_DANGER, STYLE_NAV, STYLE_SWATCH, STYLE_SEGMENT, STYLE_CHECK, STYLE_ADD_TILE, STYLE_CHAT_ROW };
constexpr int kChatMaxThreads = 250, kChatMaxFilters = 40;
enum FieldKind { FIELD_TEXT, FIELD_PASSWORD, FIELD_MULTILINE, FIELD_COMBO, FIELD_CHECK, FIELD_NOTE, FIELD_LOG, FIELD_BUTTON };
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
// Windows' camera / microphone privacy switches (CapabilityAccessManager\ConsentStore\webcam|microphone):
// the device-wide one (HKLM), "let apps access" (HKCU) and "let desktop apps access" (HKCU ...\NonPackaged).
// Value is "Allow" or "Deny"; a missing value is Windows' default (Allow). Windows never asks a desktop
// program, so there is no 请求 here: the state is these switches.
enum PrivacyConsent { CONSENT_UNKNOWN, CONSENT_ALLOW, CONSENT_DENY };
PrivacyConsent ReadConsentValue(HKEY root, const std::wstring& subkey) {
    HKEY key = nullptr;
    if (RegOpenKeyExW(root, subkey.c_str(), 0, KEY_QUERY_VALUE | KEY_WOW64_64KEY, &key) != ERROR_SUCCESS) return CONSENT_UNKNOWN;
    wchar_t value[32] = {}; DWORD size = sizeof(value) - sizeof(wchar_t), type = 0;
    const LONG status = RegQueryValueExW(key, L"Value", nullptr, &type, reinterpret_cast<LPBYTE>(value), &size);
    RegCloseKey(key);
    if (status != ERROR_SUCCESS || type != REG_SZ) return CONSENT_UNKNOWN;
    if (_wcsicmp(value, L"Deny") == 0) return CONSENT_DENY;
    if (_wcsicmp(value, L"Allow") == 0) return CONSENT_ALLOW;
    return CONSENT_UNKNOWN;
}
PrivacyConsent ReadPrivacyConsent(const wchar_t* capability) {
    const std::wstring base = std::wstring(L"Software\\Microsoft\\Windows\\CurrentVersion\\CapabilityAccessManager\\ConsentStore\\") + capability;
    const PrivacyConsent parts[3] = {ReadConsentValue(HKEY_LOCAL_MACHINE, base), ReadConsentValue(HKEY_CURRENT_USER, base),
                                     ReadConsentValue(HKEY_CURRENT_USER, base + L"\\NonPackaged")};
    bool any = false;
    for (PrivacyConsent c : parts) { if (c == CONSENT_DENY) return CONSENT_DENY; if (c == CONSENT_ALLOW) any = true; }
    return any ? CONSENT_ALLOW : CONSENT_UNKNOWN;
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
using TaskDialogIndirectFn = HRESULT(WINAPI*)(const TASKDIALOGCONFIG*, int*, int*, BOOL*);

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
    std::wstring name;   // the account's id: main or its folder under accounts\ (never changes)
    std::wstring note;   // the owner's note from notes.json, shown beside the name; empty: none
    std::wstring muse;   // the Muse's name as its VM last said (muse.json in the account folder)
    std::wstring shown;  // Muse name, else id; 1, 2, 3... after a name shown twice (config.display_names)
    std::wstring Shown() const { return shown.empty() ? name : shown; }
    // For pickers and the tray: the shown name, its id when they differ, and the note.
    std::wstring Choice() const { return (Shown() == name ? name : Shown() + L"（" + name + L"）") + (note.empty() ? L"" : L" · " + note); }
    bool connected = false, primary = false;
    std::wstring command;
    bool lastOk = false;
    int durationMs = 0;
    std::wstring lastError;   // why the last command failed (start of the daemon's error)
    // The latest message this account sent to or got from another account (control-status.json
    // recent_message: who, whom, when, ok; never the text). msgTime empty: none since the daemon started.
    std::wstring msgFrom, msgTo, msgTime;
    bool msgOk = false;
    std::wstring Outcome() const {  // 成功 · 12 ms / 失败 · 0 ms · reason
        return std::wstring(lastOk ? L"成功" : L"失败") + L"  ·  " + std::to_wstring(durationMs) + L" ms"
            + (!lastOk && !lastError.empty() ? L"  ·  " + lastError : L"");
    }
};
// One AI 对话 entry (ai-chat.json in the state dir, written by the daemon; newest first, at most 200).
// from / to are the names as shown now (an account still here: its shown name, note and role from
// the accounts list; one deleted since: what the daemon saved when it was sent; else the id).
struct ChatMsg {
    std::wstring fromId, toId, from, to, fromNote, toNote, fromRole, toRole, time, text, error;
    long long seq = 0;   // only grows (msglog): unread = above the seq last seen
    bool ok = false;
};
struct BtAdapter {
    unsigned vid = 0, pid = 0;
    std::wstring name, instanceId, service, infPath;
    bool winusb = false, known = false;
};
struct AppState {
    bool valid = false;
    bool snapshotFresh = false, diagnosticsFresh = false, proxyLatencyValid = false, proxyProbeFailed = false;
    bool taskKnown = false, taskExists = false, taskRunning = false, taskElevated = false;
    bool daemonAlive = false, running = false;
    int daemonPid = 0, proxyLatencyMs = 0, controlLeft = 0;
    double snapshotUpdatedAt = 0, daemonStartedAt = 0;
    std::wstring version, hostname, proxy, controller, relay;
    std::vector<Account> accounts;
    std::vector<ChatMsg> chat;   // AI 对话, newest first (read even while the daemon is stopped)
    std::vector<BtAdapter> adapters;
    bool adaptersScanned = false;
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
struct PendingOp { Action action = ACT_NONE; bool startTarget = false; ULONGLONG since = 0; double sinceUnix = 0; };
struct Label { HWND hwnd = nullptr, parent = nullptr; RECT rect{}; std::wstring text; bool placed = false; int id = 0; };
struct DialogState;
struct Field {
    FieldKind kind = FIELD_TEXT;
    std::wstring label, value, hint;
    std::vector<std::wstring> options;
    int selected = 0;
    bool checked = false;
    int minHeight = 0;
    int tab = -1;  // with DialogState::tabs: shown only while that tab is selected (-1 = always)
    HWND hwnd = nullptr, labelHwnd = nullptr;
    RECT rect{};
    std::function<void(DialogState&)> onClick;  // FIELD_BUTTON: a button inside the form
};
struct DialogState {
    HWND hwnd = nullptr, introHwnd = nullptr, statusHwnd = nullptr, errorHwnd = nullptr;
    std::wstring title, intro, okLabel = L"确定", cancelLabel = L"取消", extraLabel;
    bool okEnabled = true, extraEnabled = true, keepOpenOnOk = false, done = false, accepted = false;
    std::vector<Field> fields;
    // Optional segmented toggle at the top of the form; fields with a matching Field::tab show
    // only under their tab. tabFilled puts a marker on a tab whose value is filled in.
    std::vector<std::wstring> tabs;
    int tab = 0;
    RECT tabsRect{};
    std::vector<bool> tabMarks;
    std::function<bool(DialogState&, int)> tabFilled;
    std::function<std::wstring(DialogState&)> onOk;
    std::function<void(DialogState&)> onExtra, onShown;
    std::function<bool(DialogState&)> onCancel;
    std::function<void(DialogState&, const std::wstring&)> onOutput;
    std::function<void(DialogState&, DWORD, bool)> onFinished;
    std::function<void(DialogState&)> onTimer;
    std::function<void(DialogState&, WPARAM, LPARAM)> onEvent;
};
struct JobResult { Action action = ACT_NONE; bool launched = false; DWORD exitCode = 0; };
struct Notice { std::wstring text; NoticeKind kind = NOTICE_INFO; ULONGLONG expires = 0; };

HINSTANCE g_instance = nullptr;
HWND g_hwnd = nullptr, g_content = nullptr;
HICON g_iconLarge = nullptr, g_iconSmall = nullptr;
WNDPROC g_buttonProc = nullptr;
UINT g_taskbarCreated = 0;
ULONG_PTR g_gdiplusToken = 0;
std::wstring g_appDir, g_psScript, g_stateDir, g_logFile, g_actionLogFile, g_commandsDir, g_settingsFile;
AppState g_state;
Page g_page = PAGE_HOME;
int g_dpi = 96, g_scrollPx = 0, g_contentHeightDip = 0;
bool g_inLayout = false, g_closeHintShown = false, g_menuOpen = false;
std::map<int, Control> g_controls;
std::map<std::wstring, Label> g_labels;
int g_nextLabelId = 3000;
DialogState* g_dialog = nullptr;
bool g_pairStartPending = false;
std::map<int, HFONT> g_fonts;
std::vector<PendingOp> g_pending;
std::map<int, bool> g_busy;
Notice g_notice;

HANDLE g_workerThread = nullptr, g_quitEvent = nullptr, g_refreshEvent = nullptr;
std::atomic<bool> g_windowVisible{true}, g_taskCacheInvalid{false}, g_fastPoll{false}, g_adapterRescan{false};
// GUI self-restart after an in-app update (see the header comment).
HANDLE g_mutex = nullptr;                      // single-instance mutex, released just before relaunch
std::wstring g_selfPath;                       // this process's own exe, set before the state thread starts
std::atomic<bool> g_updateSeen{false};         // state thread posted kUpdatedMessage (posted once)
bool g_relaunchPending = false, g_relaunchFailed = false, g_afterUpdate = false;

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
// options.json in the state dir: flat on/off options the daemon rereads when the file changes
// (musegadget/options.py): "indicator.enabled" (default on), "mouse.smooth" (default off),
// "feedback.chat" (default off: operation feedback rides on Muse's replies, not the chat),
// "camera.enabled" and "microphone.enabled" (default off: camera.* / audio.record refused).
bool ReadOption(const wchar_t* key, bool fallback) {
    Json root;
    if (!ParseJsonFile(g_stateDir + L"\\options.json", root) || root.kind != Json::Object) return fallback;
    const Json* value = root.get(key);
    return value && value->kind == Json::Boolean ? value->boolean : fallback;
}
// Older daemons (device.feedback before 0.2.17) kept the switch in feedback.json "chat";
// notices.py moves it into options.json on its next read. Until then show that value, so
// the checkbox never reads off while feedback still goes to the chat.
bool LegacyFeedbackChat() {
    Json root;
    if (!ParseJsonFile(g_stateDir + L"\\feedback.json", root) || root.kind != Json::Object) return false;
    const Json* value = root.get(L"chat");
    if (!value) return false;
    if (value->kind == Json::Boolean) return value->boolean;
    if (value->kind == Json::Number) return value->number != 0;
    return false;
}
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
// Child processes inherit only the pipe ends meant for them. The status thread, the pairing
// thread and the UI thread all spawn children with inheritable pipes; with plain
// bInheritHandles=TRUE a child started by one thread could also inherit another thread's pipe
// write end and keep that pipe open (no EOF) for as long as it lives. So every spawn passes
// PROC_THREAD_ATTRIBUTE_HANDLE_LIST naming its own handles, and as a fallback (when the attribute
// list cannot be built) CreatePipe -> CreateProcess -> closing the child's ends runs under one lock.
struct SpawnLock {
    static SRWLOCK& Lock() { static SRWLOCK lock = SRWLOCK_INIT; return lock; }
    SpawnLock() { AcquireSRWLockExclusive(&Lock()); }
    ~SpawnLock() { ReleaseSRWLockExclusive(&Lock()); }
    SpawnLock(const SpawnLock&) = delete; SpawnLock& operator=(const SpawnLock&) = delete;
};
BOOL CreateProcessInheriting(std::wstring& cmd, STARTUPINFOW& si, const std::vector<HANDLE>& inherit, DWORD flags, PROCESS_INFORMATION& pi) {
    std::vector<HANDLE> handles;
    for (HANDLE h : inherit) if (h && h != INVALID_HANDLE_VALUE && std::find(handles.begin(), handles.end(), h) == handles.end()) handles.push_back(h);
    SIZE_T size = 0;
    InitializeProcThreadAttributeList(nullptr, 1, 0, &size);
    if (!handles.empty() && size) {
        std::vector<unsigned char> storage(size);
        auto* list = reinterpret_cast<LPPROC_THREAD_ATTRIBUTE_LIST>(storage.data());
        if (InitializeProcThreadAttributeList(list, 1, 0, &size)) {
            if (UpdateProcThreadAttribute(list, 0, PROC_THREAD_ATTRIBUTE_HANDLE_LIST, handles.data(), handles.size() * sizeof(HANDLE), nullptr, nullptr)) {
                STARTUPINFOEXW six{}; six.StartupInfo = si; six.StartupInfo.cb = sizeof(six); six.lpAttributeList = list;
                const BOOL ok = CreateProcessW(nullptr, cmd.data(), nullptr, nullptr, TRUE, flags | EXTENDED_STARTUPINFO_PRESENT, nullptr, g_appDir.c_str(), &six.StartupInfo, &pi);
                DeleteProcThreadAttributeList(list);
                return ok;
            }
            DeleteProcThreadAttributeList(list);
        }
    }
    return CreateProcessW(nullptr, cmd.data(), nullptr, nullptr, handles.empty() ? FALSE : TRUE, flags, nullptr, g_appDir.c_str(), &si, &pi);
}
// Runs a hidden command and captures stdout. Reads while waiting so a chatty child can never
// fill the pipe and block until the timeout.
bool RunCaptured(const std::wstring& command, std::string& output, DWORD timeoutMs) {
    SECURITY_ATTRIBUTES sa{sizeof(sa), nullptr, TRUE}; HANDLE readPipe = nullptr, writePipe = nullptr;
    PROCESS_INFORMATION pi{}; std::wstring cmd = command; BOOL ok = FALSE;
    {
        SpawnLock spawn;
        if (!CreatePipe(&readPipe, &writePipe, &sa, 0)) return false;
        SetHandleInformation(readPipe, HANDLE_FLAG_INHERIT, 0);
        STARTUPINFOW si{}; si.cb = sizeof(si); si.dwFlags = STARTF_USESTDHANDLES | STARTF_USESHOWWINDOW; si.wShowWindow = SW_HIDE;
        si.hStdOutput = writePipe; si.hStdError = writePipe; si.hStdInput = nullptr;
        ok = CreateProcessInheriting(cmd, si, {writePipe}, CREATE_NO_WINDOW, pi);
        CloseHandle(writePipe);
    }
    if (!ok) { CloseHandle(readPipe); return false; }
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
std::wstring Trim(std::wstring s);
bool AccountExists(const std::wstring& name);
bool UnfinishedAccount(const std::wstring& name);
std::wstring AccountDir(const std::wstring& name);
bool RemoveTree(const std::wstring& dir);
std::vector<Account> ExistingAccounts();
std::wstring SuggestAccountName();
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
            Account a; a.name = JsonString(item.get(L"name"), L"Muse 账号"); a.muse = JsonString(item.get(L"muse_name")); a.note = JsonString(item.get(L"note"));
            a.connected = JsonBool(item.get(L"connected")); a.primary = JsonBool(item.get(L"primary"));
            const Json* recent = item.get(L"recent_commands");
            if (recent && recent->kind == Json::Array && !recent->array.empty()) {
                const Json& last = recent->array.front(); a.command = JsonString(last.get(L"command")); a.lastOk = JsonBool(last.get(L"ok"));
                a.durationMs = static_cast<int>(JsonNumber(last.get(L"duration_ms")));
                a.lastError = JsonString(last.get(L"error"));
            }
            const Json* message = item.get(L"recent_message");
            if (state.snapshotFresh && message && message->kind == Json::Object) {  // a stopped daemon's is gone
                a.msgFrom = JsonString(message->get(L"from_label"), JsonString(message->get(L"from_account")));
                a.msgTo = JsonString(message->get(L"to_label"), JsonString(message->get(L"to_account")));
                a.msgOk = JsonBool(message->get(L"ok"));
                // 2026-12-21T17:30:05+08:00 -> 12-21 17:30 (already local time)
                const std::wstring when = JsonString(message->get(L"time"));
                a.msgTime = when.size() >= 16 ? when.substr(5, 5) + L" " + when.substr(11, 5) : (when.empty() ? L"—" : when);
            }
            state.accounts.push_back(std::move(a));
        }
    }
    Json chat;
    if (ParseJsonFile(g_stateDir + L"\\ai-chat.json", chat) && chat.kind == Json::Object) {
        const Json* messages = chat.get(L"messages");
        if (messages && messages->kind == Json::Array) for (const auto& item : messages->array) {
            if (item.kind != Json::Object) continue;
            ChatMsg m;
            m.fromId = JsonString(item.get(L"from_account")); m.toId = JsonString(item.get(L"to_account"));
            m.from = JsonString(item.get(L"from_label")); m.to = JsonString(item.get(L"to_label"));
            m.fromNote = JsonString(item.get(L"from_note")); m.toNote = JsonString(item.get(L"to_note"));
            m.fromRole = JsonString(item.get(L"from_role")); m.toRole = JsonString(item.get(L"to_role"));
            m.seq = static_cast<long long>(JsonNumber(item.get(L"seq"), 0));
            const std::wstring when = JsonString(item.get(L"time"));   // 2026-12-22T14:30:00+08:00 (local)
            m.time = when.size() >= 16 ? when.substr(5, 5) + L" " + when.substr(11, 5) : when;
            m.text = JsonString(item.get(L"text")); m.error = JsonString(item.get(L"error")); m.ok = JsonBool(item.get(L"ok"));
            std::wstring clean; clean.reserve(m.text.size());   // keep line breaks: the bubbles wrap them
            for (wchar_t ch : m.text) { if (ch == L'\r') continue; clean.push_back(ch == L'\t' ? L' ' : ch); }
            m.text = std::move(clean);
            state.chat.push_back(std::move(m));
            if (state.chat.size() >= 200) break;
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
            state.relay = JsonString(diagnostics.get(L"relay"), L"");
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
    // notes.json is read here too, so a note shows at once and also while the daemon is stopped.
    Json notes;
    if (ParseJsonFile(g_stateDir + L"\\notes.json", notes) && notes.kind == Json::Object)
        for (auto& a : state.accounts) a.note = Trim(JsonString(notes.get(a.name.c_str())));
    // Same rule as config.display_names: the Muse's name, else the id; duplicates get 1, 2, 3...
    std::map<std::wstring, int> counts, seen;
    for (auto& a : state.accounts) {
        Json muse;
        const std::wstring dir = a.name == L"main" ? g_stateDir : g_stateDir + L"\\accounts\\" + a.name;
        if (a.muse.empty() && ParseJsonFile(dir + L"\\muse.json", muse) && muse.kind == Json::Object) a.muse = Trim(JsonString(muse.get(L"muse_name")));
        a.shown = !a.muse.empty() ? a.muse : a.name;
        ++counts[a.shown];
    }
    for (auto& a : state.accounts) if (counts[a.shown] > 1) a.shown += std::to_wstring(++seen[a.shown]);
    // 对话: who sent each message to whom, as the accounts are shown now (same rule as droidapp.chat_names).
    auto resolve = [&](const std::wstring& id, std::wstring& name, std::wstring& note, std::wstring& role) {
        for (const auto& a : state.accounts) {
            if (a.name != id) continue;
            if (a.Shown() != id || name.empty()) name = a.Shown();
            note = a.note; role = a.primary ? L"主账号" : L"辅助账号";
            break;
        }
        if (name.empty()) name = id.empty() ? L"?" : id;
    };
    for (auto& m : state.chat) { resolve(m.fromId, m.from, m.fromNote, m.fromRole); resolve(m.toId, m.to, m.toNote, m.toRole); }
    QueryTaskState(cache);
    state.taskKnown = cache.known; state.taskExists = cache.exists; state.taskRunning = cache.running; state.taskElevated = cache.elevated;
    state.running = state.snapshotFresh || state.taskRunning || state.daemonAlive;
    return state;
}
// --- GUI self-restart after update -----------------------------------------------------------
std::wstring ModulePath() {
    std::wstring buf(MAX_PATH, L'\0');
    for (;;) {
        const DWORD n = GetModuleFileNameW(nullptr, &buf[0], static_cast<DWORD>(buf.size()));
        if (n == 0) return L"";
        if (n < buf.size()) { buf.resize(n); return buf; }
        if (buf.size() >= 32768) return L"";
        buf.resize(buf.size() * 2);
    }
}
bool EndsWithOld(const std::wstring& path) { return path.size() > 4 && _wcsicmp(path.c_str() + path.size() - 4, L".old") == 0; }
// True when both paths name the same file on disk (hard links, 8.3 names, different spelling).
bool SameFile(const std::wstring& a, const std::wstring& b) {
    auto open = [](const std::wstring& p) { return CreateFileW(p.c_str(), FILE_READ_ATTRIBUTES, FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE, nullptr, OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, nullptr); };
    HANDLE ha = open(a), hb = open(b);
    bool same = false;
    if (ha != INVALID_HANDLE_VALUE && hb != INVALID_HANDLE_VALUE) {
        BY_HANDLE_FILE_INFORMATION ia{}, ib{};
        if (GetFileInformationByHandle(ha, &ia) && GetFileInformationByHandle(hb, &ib))
            same = ia.dwVolumeSerialNumber == ib.dwVolumeSerialNumber && ia.nFileIndexHigh == ib.nFileIndexHigh && ia.nFileIndexLow == ib.nFileIndexLow;
    }
    if (ha != INVALID_HANDLE_VALUE) CloseHandle(ha);
    if (hb != INVALID_HANDLE_VALUE) CloseHandle(hb);
    return same;
}
// The exe that replaced this one, or "" when this process is not a renamed-aside .old (never the
// .old itself, so a relaunch can't loop).
std::wstring UpdatedExePath(const std::wstring& self) {
    if (!EndsWithOld(self)) return L"";
    const std::wstring target = self.substr(0, self.size() - 4);
    if (target.empty() || EndsWithOld(target) || _wcsicmp(target.c_str(), self.c_str()) == 0) return L"";
    const DWORD attrs = GetFileAttributesW(target.c_str());
    if (attrs == INVALID_FILE_ATTRIBUTES || (attrs & FILE_ATTRIBUTE_DIRECTORY)) return L"";
    if (SameFile(self, target)) return L"";
    return target;
}
bool LaunchExe(const std::wstring& exe, const std::wstring& args, DWORD* pid = nullptr) {
    std::wstring cmd = L"\"" + exe + L"\"" + (args.empty() ? L"" : L" " + args);
    std::vector<wchar_t> cmdBuf(cmd.begin(), cmd.end()); cmdBuf.push_back(L'\0');
    std::wstring cwd(MAX_PATH, L'\0');
    DWORD n = GetCurrentDirectoryW(static_cast<DWORD>(cwd.size()), &cwd[0]);
    if (n >= cwd.size()) { cwd.resize(n + 1); n = GetCurrentDirectoryW(static_cast<DWORD>(cwd.size()), &cwd[0]); }
    cwd.resize(n < cwd.size() ? n : 0);
    STARTUPINFOW si{}; si.cb = sizeof(si); PROCESS_INFORMATION pi{};
    if (!CreateProcessW(exe.c_str(), cmdBuf.data(), nullptr, nullptr, FALSE, 0, nullptr, cwd.empty() ? nullptr : cwd.c_str(), &si, &pi)) return false;
    if (pid) *pid = pi.dwProcessId;
    CloseHandle(pi.hThread); CloseHandle(pi.hProcess);
    return true;
}
// State thread, every poll: one GetFileAttributes when running as .old, nothing otherwise.
void CheckForUpdatedExe() {
    if (g_updateSeen || g_selfPath.empty() || !EndsWithOld(g_selfPath)) return;
    if (UpdatedExePath(g_selfPath).empty()) return;
    g_updateSeen = true;
    if (!PostMessageW(g_hwnd, kUpdatedMessage, 0, 0)) g_updateSeen = false;  // try again next poll
}

std::vector<BtAdapter> FindBluetoothAdapters();
const BtAdapter* ReadyAdapter(const std::vector<BtAdapter>& list);
std::wstring AdapterLine(const BtAdapter& a);
DWORD WINAPI StateWorker(LPVOID) {
    TaskCache cache;
    std::vector<BtAdapter> adapters; ULONGLONG adaptersAt = 0; bool scanned = false;
    for (;;) {
        auto* state = new AppState(ReadState(cache));
        if (!scanned || GetTickCount64() - adaptersAt > 10000 || g_adapterRescan.exchange(false)) { adapters = FindBluetoothAdapters(); adaptersAt = GetTickCount64(); scanned = true; }
        state->adapters = adapters; state->adaptersScanned = true;
        if (!PostMessageW(g_hwnd, kStateMessage, 0, reinterpret_cast<LPARAM>(state))) delete state;
        CheckForUpdatedExe();
        const DWORD interval = g_fastPoll ? 1000 : (g_windowVisible ? 2000 : 8000);
        HANDLE events[2] = {g_quitEvent, g_refreshEvent};
        if (WaitForMultipleObjects(2, events, FALSE, interval) == WAIT_OBJECT_0) break;
    }
    return 0;
}
void RequestRefresh(bool includeTask = false) {
    if (includeTask) { g_taskCacheInvalid = true; g_adapterRescan = true; }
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
// Fonts an open dialog may still be using (its controls got them by WM_SETFONT): a DPI change
// while it is open retires them here instead of deleting them, and they go when it closes.
std::vector<HFONT> g_retiredFonts;
void FreeRetiredFonts() {
    for (HFONT f : g_retiredFonts) if (f && f != GetStockObject(DEFAULT_GUI_FONT)) DeleteObject(f);
    g_retiredFonts.clear();
}
void ClearFonts(bool deferWhileDialog = false) {
    for (auto& pair : g_fonts) {
        if (!pair.second || pair.second == GetStockObject(DEFAULT_GUI_FONT)) continue;
        if (deferWhileDialog && g_dialog) g_retiredFonts.push_back(pair.second); else DeleteObject(pair.second);
    }
    g_fonts.clear();
    if (!deferWhileDialog || !g_dialog) FreeRetiredFonts();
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
    } else if (page == PAGE_CHAT) {
        Gdiplus::GraphicsPath bubble; RoundPath(bubble, Gdiplus::RectF(cx - 9 * u, cy - 8 * u, 18 * u, 13 * u), 4 * u); gp.g.DrawPath(&pen, &bubble);
        Gdiplus::PointF tail[3] = {{cx - 4 * u, cy + 5 * u}, {cx - 6 * u, cy + 9 * u}, {cx + 1 * u, cy + 5 * u}};
        gp.g.DrawLines(&pen, tail, 3);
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
// Child controls and accessible labels
// ---------------------------------------------------------------------------------------------
HWND g_layoutParent = nullptr;
std::vector<int> g_navOrder, g_contentOrder;
bool RectVisibleIn(HWND parent, const RECT& rc) {
    RECT client{}, overlap{}; GetClientRect(parent, &client);
    return IntersectRect(&overlap, &client, &rc) != FALSE;
}
// Layout pass only (dc == nullptr): record where an action's button goes on this page.
void Place(HDC dc, Action action, RECT rc, const std::wstring& label, ButtonStyle style, COLORREF surface,
           bool enabled = true, bool selected = false, const std::wstring& accessible = L"") {
    if (dc) return;
    Control& c = g_controls[static_cast<int>(action)];
    c.action = action; c.parent = g_layoutParent; c.placed = true; c.rect = rc; c.label = label; c.style = style;
    c.surface = surface; c.enabled = enabled && !g_busy.count(static_cast<int>(action)); c.selected = selected;
    c.accessible = accessible.empty() ? label : accessible;
    if (g_layoutParent == g_content) g_contentOrder.push_back(static_cast<int>(action));
    else if (g_layoutParent == g_hwnd) g_navOrder.push_back(static_cast<int>(action));
}
// Layout pass only: expose painted text to UI Automation. The STATIC gets an empty window
// region, so it never paints or takes clicks, while its rectangle and text stay in the tree
// as a Text element exactly over the painted words.
void PlaceLabel(HDC dc, const std::wstring& key, RECT rc, const std::wstring& text) {
    if (dc || text.empty()) return;
    Label& l = g_labels[key]; l.parent = g_layoutParent; l.rect = rc; l.text = text; l.placed = true;
}
// The mirror STATICs must never draw: a plain STATIC repaints itself synchronously on
// WM_SETTEXT and on its first WM_PAINT, which showed up as white boxes until the parent
// repainted over them. Text storage goes to DefWindowProc so UI Automation still reads it.
WNDPROC g_staticProc = nullptr;
LRESULT CALLBACK LabelSubclassProc(HWND hwnd, UINT msg, WPARAM wp, LPARAM lp) {
    switch (msg) {
        case WM_PAINT: { PAINTSTRUCT ps{}; BeginPaint(hwnd, &ps); EndPaint(hwnd, &ps); return 0; }
        case WM_PRINTCLIENT: case WM_ERASEBKGND: return 1;
        case WM_NCHITTEST: return HTTRANSPARENT;
        case WM_SETTEXT: return DefWindowProcW(hwnd, msg, wp, lp);
        default: break;
    }
    return CallWindowProcW(g_staticProc, hwnd, msg, wp, lp);
}
void ApplyLabels(HWND parent) {
    for (auto& [key, l] : g_labels) {
        if (l.parent != parent) continue;
        const bool show = l.placed && RectVisibleIn(parent, l.rect);
        if (!show) { if (l.hwnd && IsWindowVisible(l.hwnd)) ShowWindow(l.hwnd, SW_HIDE); continue; }
        if (!l.hwnd) {
            l.id = g_nextLabelId++;
            l.hwnd = CreateWindowExW(0, L"STATIC", L"", WS_CHILD | SS_LEFT | SS_NOPREFIX,
                l.rect.left, l.rect.top, l.rect.right - l.rect.left, l.rect.bottom - l.rect.top, parent,
                reinterpret_cast<HMENU>(static_cast<INT_PTR>(l.id)), g_instance, nullptr);
            if (!l.hwnd) continue;
            WNDPROC previous = reinterpret_cast<WNDPROC>(SetWindowLongPtrW(l.hwnd, GWLP_WNDPROC, reinterpret_cast<LONG_PTR>(LabelSubclassProc)));
            if (!g_staticProc) g_staticProc = previous;
            SetWindowRgn(l.hwnd, CreateRectRgn(0, 0, 0, 0), FALSE);
            InvalidateRect(parent, &l.rect, FALSE);
        }
        wchar_t current[512]{}; GetWindowTextW(l.hwnd, current, 512);
        if (l.text != current) SetWindowTextW(l.hwnd, l.text.c_str());
        RECT now{}; GetWindowRect(l.hwnd, &now); MapWindowPoints(nullptr, parent, reinterpret_cast<POINT*>(&now), 2);
        if (!EqualRect(&now, &l.rect)) MoveWindow(l.hwnd, l.rect.left, l.rect.top, l.rect.right - l.rect.left, l.rect.bottom - l.rect.top, FALSE);
        if (!IsWindowVisible(l.hwnd)) { ShowWindow(l.hwnd, SW_SHOWNA); InvalidateRect(parent, &l.rect, FALSE); }
    }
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
            case WM_MOUSEWHEEL: if (c.parent == g_content || c.parent == g_hwnd) return SendMessageW(g_content, msg, wp, lp); break;
            case WM_SETFOCUS: if (c.parent == g_content) EnsureVisible(c.rect); break;
            default: break;
        }
    }
    return CallWindowProcW(g_buttonProc, hwnd, msg, wp, lp);
}
// Creates, moves, shows and hides the buttons of one parent. Content buttons scrolled fully out
// of view are hidden, so UI Automation never reports a clickable button outside the window.
void ApplyControls(HWND parent) {
    HDWP batch = BeginDeferWindowPos(static_cast<int>(g_controls.size()));
    HWND focus = GetFocus(); bool focusLost = false;
    for (auto& [id, c] : g_controls) {
        if (c.parent != parent) continue;
        const bool show = c.placed && (parent != g_content || RectVisibleIn(parent, c.rect));
        if (!show) {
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
    if (focusLost && (parent == g_content || parent == g_hwnd)) {
        const Action nav = g_page == PAGE_HOME ? ACT_NAV_HOME : g_page == PAGE_ACCOUNTS ? ACT_NAV_ACCOUNTS : g_page == PAGE_CHAT ? ACT_NAV_CHAT : ACT_NAV_SETTINGS;
        auto it = g_controls.find(nav); if (it != g_controls.end() && it->second.hwnd) SetFocus(it->second.hwnd);
    }
}
void ForgetControls(HWND parent) {
    for (auto it = g_controls.begin(); it != g_controls.end();) {
        if (it->second.parent == parent) it = g_controls.erase(it); else ++it;
    }
}

// ---------------------------------------------------------------------------------------------
// Page builders: one geometry source for layout (dc == nullptr) and paint (dc != nullptr).
// Coordinates are DIPs relative to the content window; Rc() applies DPI and scroll.
// ---------------------------------------------------------------------------------------------
RECT Rc(int x, int y, int w, int h) { return RECT{D(x), D(y) - g_scrollPx, D(x + w), D(y + h) - g_scrollPx}; }
constexpr int kPad = 28;
// Draws text and exposes it to UI Automation under the same rectangle.
void TextL(HDC dc, const std::wstring& key, const std::wstring& accessible, const std::wstring& text, RECT rc, COLORREF color, int size,
           bool bold = false, UINT flags = kLine) {
    Text(dc, text, rc, color, size, bold, flags);
    PlaceLabel(dc, key, rc, accessible.empty() ? text : accessible);
}
std::wstring FileSizeText(const std::wstring& path) {
    WIN32_FILE_ATTRIBUTE_DATA data{};
    if (!GetFileAttributesExW(path.c_str(), GetFileExInfoStandard, &data)) return L"不存在";
    const unsigned long long size = (static_cast<unsigned long long>(data.nFileSizeHigh) << 32) | data.nFileSizeLow;
    wchar_t buffer[32]{};
    if (size < 1024) std::swprintf(buffer, 32, L"%llu B", size);
    else if (size < 1024 * 1024) std::swprintf(buffer, 32, L"%.1f KB", size / 1024.0);
    else std::swprintf(buffer, 32, L"%.1f MB", size / (1024.0 * 1024.0));
    return buffer;
}
std::vector<std::wstring> ProxyLines() {
    std::vector<std::wstring> lines; std::wstring text = ReadText(g_appDir + L"\\proxy.txt"), line;
    auto flush = [&]() {
        size_t comment = line.find(L" #"); if (comment != std::wstring::npos) line.resize(comment);
        while (!line.empty() && iswspace(line.back())) line.pop_back();
        size_t start = 0; while (start < line.size() && iswspace(line[start])) ++start;
        if (start < line.size() && line[start] != L'#') lines.push_back(line.substr(start));
        line.clear();
    };
    for (wchar_t c : text) { if (c == L'\n') flush(); else if (c != L'\r' && c != 0xFEFF) line.push_back(c); }
    flush();
    return lines;
}
// The owner's own relay (relay.txt beside proxy.txt): its first non-comment line, or "" for the
// official Muse servers. The daemon validates it again (server_hosts.normalize_relay).
std::wstring RelaySetting() {
    std::wstring text = ReadText(g_appDir + L"\\relay.txt"), line;
    for (size_t i = 0; i <= text.size(); ++i) {
        const wchar_t c = i < text.size() ? text[i] : L'\n';
        if (c != L'\n') { if (c != L'\r' && c != 0xFEFF) line.push_back(c); continue; }
        const size_t comment = line.find(L" #"); if (comment != std::wstring::npos) line.resize(comment);
        while (!line.empty() && iswspace(line.back())) line.pop_back();
        size_t start = 0; while (start < line.size() && iswspace(line[start])) ++start;
        if (start < line.size() && line[start] != L'#') return line.substr(start);
        line.clear();
    }
    return L"";
}
// A bare domain (host or host:port), lowercased; "" with an error message when not one.
std::wstring CheckRelay(const std::wstring& raw, std::wstring& error) {
    std::wstring v; for (wchar_t c : raw) v.push_back(static_cast<wchar_t>(towlower(c)));
    size_t a = 0, b = v.size(); while (a < b && iswspace(v[a])) ++a; while (b > a && iswspace(v[b - 1])) --b;
    v = v.substr(a, b - a);
    if (v.empty()) return L"";
    if (v.find(L"://") != std::wstring::npos || v.find_first_of(L"/\\?#@[] %") != std::wstring::npos) {
        error = L"中转只填域名（可带 :端口），不要 https://、路径或用户名。"; return L"";
    }
    const size_t colon = v.find(L':');
    std::wstring host = v.substr(0, colon);
    if (colon != std::wstring::npos) {
        const std::wstring port = v.substr(colon + 1);
        bool digits = !port.empty() && port.size() <= 5;
        for (wchar_t c : port) if (c < L'0' || c > L'9') digits = false;
        if (!digits || std::stol(port) < 1 || std::stol(port) > 65535) { error = L"中转端口应为 1-65535。"; return L""; }
    }
    bool ok = !host.empty() && host.find(L'.') != std::wstring::npos && host.front() != L'.' && host.find(L"..") == std::wstring::npos;
    for (wchar_t c : host) if (!((c >= L'a' && c <= L'z') || (c >= L'0' && c <= L'9') || c == L'.' || c == L'-')) ok = false;
    if (!ok) { error = L"中转域名只能有字母、数字、- 和点，例如 relay.example.com。"; return L""; }
    if (host == L"api.muse.ai" || host == L"hatch-api.meta.ai" || host == L"hatch.metaaivm.com") {
        error = L"这是 Muse 官方地址，不是中转；不用中转就留空。"; return L"";
    }
    return v;
}

int BuildHeading(HDC dc, int width, const std::wstring& title, const std::wstring& subtitle) {
    Text(dc, title, Rc(kPad, 22, width - kPad * 2, 34), C_TEXT, 24, true);
    Text(dc, subtitle, Rc(kPad, 58, width - kPad * 2, 22), C_SUB, 13);
    PlaceLabel(dc, L"page.heading", Rc(kPad, 22, width - kPad * 2, 58), title + L"：" + subtitle);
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

// ---------------------------------------------------------------------------------------------
// 对话: the AI 对话 log (ai-chat.json) as a conversation list and group-chat threads.
// Unread: a message is read once its seq is at or below the seq last seen for 全部 ("*") or
// for its own account pair, kept in ui-theme.ini [chat] (the same rule as the Android app).
// ---------------------------------------------------------------------------------------------
int MeasureWrapped(const std::wstring& text, int widthPx, int size);
void SelectPage(Page page);
void LayoutMain();
const wchar_t* const kChatAll = L"*";
// Avatar colours; an account always gets the same one (same hash and order as Android's Chat.colors).
const COLORREF kChatColors[8] = {RGB(99, 102, 241), RGB(236, 72, 153), RGB(34, 197, 94), RGB(249, 115, 22),
                                 RGB(6, 182, 212), RGB(168, 85, 247), RGB(234, 179, 8), RGB(239, 68, 68)};
COLORREF ChatColor(const std::wstring& account) {
    uint32_t h = 0; for (wchar_t ch : account) h = h * 31u + static_cast<uint32_t>(static_cast<unsigned short>(ch));
    return kChatColors[(h & 0x7FFFFFFFu) % 8u];
}
std::wstring ChatPair(const std::wstring& a, const std::wstring& b) { return a <= b ? a + L"|" + b : b + L"|" + a; }
std::wstring ChatInitial(const std::wstring& name) {
    size_t i = 0; while (i < name.size() && iswspace(name[i])) ++i;
    if (i >= name.size()) return L"?";
    const size_t n = (IS_HIGH_SURROGATE(name[i]) && i + 1 < name.size()) ? 2 : 1;
    std::wstring out = name.substr(i, n); for (auto& c : out) c = static_cast<wchar_t>(towupper(c));
    return out;
}
std::wstring OneLine(std::wstring s) { for (auto& c : s) if (c == L'\n') c = L' '; return s; }
std::map<std::wstring, long long> g_chatSeen;   // cache of [chat] seen:<key>
long long ChatSeen(const std::wstring& key) {
    auto it = g_chatSeen.find(key); if (it != g_chatSeen.end()) return it->second;
    wchar_t buffer[32]{};
    GetPrivateProfileStringW(L"chat", (L"seen:" + key).c_str(), L"0", buffer, 32, g_settingsFile.c_str());
    const long long v = wcstoll(buffer, nullptr, 10);
    g_chatSeen[key] = v; return v;
}
void ChatMarkSeen(const std::wstring& key, long long seq) {
    if (seq <= ChatSeen(key)) return;
    g_chatSeen[key] = seq;
    CreateDirectoryW(g_stateDir.c_str(), nullptr);
    WritePrivateProfileStringW(L"chat", (L"seen:" + key).c_str(), std::to_wstring(seq).c_str(), g_settingsFile.c_str());
}
bool ChatUnread(const ChatMsg& m) {
    return m.seq > 0 && m.seq > std::max(ChatSeen(kChatAll), ChatSeen(ChatPair(m.fromId, m.toId)));
}
int ChatUnreadCount() { int n = 0; for (const auto& m : g_state.chat) if (ChatUnread(m)) ++n; return n; }

struct ChatThreadView { std::wstring key, title, a, b, aName, bName; ChatMsg last; int unread = 0; };
// A row drawn by a STYLE_CHAT_ROW button (the list rows and the home preview), by action.
struct ChatRowView { bool all = false; std::wstring a, b, aName, bName, title, preview, time; int unread = 0; bool bad = false; };
std::map<int, ChatRowView> g_chatRows;
std::vector<ChatThreadView> g_chatThreads;      // the list as last laid out (rows by index)
std::vector<std::wstring> g_chatFilterIds;      // the 全部 filter buttons as last laid out ("" = every account)
std::wstring g_chatOpen;                        // open conversation: kChatAll or a pair key; empty: the list
std::wstring g_chatFilter;                      // 全部 narrowed to one account id; empty: every account
std::map<std::wstring, long long> g_chatSeenAtOpen;  // seen marks when the conversation was opened (新消息 line)

// 全部 first, then one per account pair, newest conversation first (g_state.chat is newest first).
std::vector<ChatThreadView> ChatThreads() {
    std::vector<ChatThreadView> out;
    if (g_state.chat.empty()) return out;
    ChatThreadView all; all.key = kChatAll; all.title = L"全部"; all.last = g_state.chat.front(); all.unread = ChatUnreadCount();
    out.push_back(all);
    std::map<std::wstring, size_t> index;
    std::map<std::wstring, std::wstring> names, roles;
    for (const auto& m : g_state.chat) {
        names.emplace(m.fromId, m.from); names.emplace(m.toId, m.to);
        roles.emplace(m.fromId, m.fromRole); roles.emplace(m.toId, m.toRole);
        const std::wstring key = ChatPair(m.fromId, m.toId);
        auto it = index.find(key);
        if (it == index.end()) {
            ChatThreadView t; t.key = key; t.last = m;
            t.a = std::min(m.fromId, m.toId); t.b = std::max(m.fromId, m.toId);
            index[key] = out.size(); out.push_back(t); it = index.find(key);
        }
        if (ChatUnread(m)) ++out[it->second].unread;
    }
    for (size_t i = 1; i < out.size(); ++i) {
        auto& t = out[i];
        if (roles[t.b] == L"主账号" && roles[t.a] != L"主账号") std::swap(t.a, t.b);   // the 主账号 first
        t.aName = names[t.a].empty() ? t.a : names[t.a]; t.bName = names[t.b].empty() ? t.b : names[t.b];
        t.title = t.aName + L" ⇄ " + t.bName;
    }
    if (out.size() > static_cast<size_t>(kChatMaxThreads)) out.resize(kChatMaxThreads);
    return out;
}
void ChatAvatar(HDC dc, int cx, int cy, int dPx, COLORREF color, const std::wstring& text, int fontSize, COLORREF ring = 0, bool hasRing = false) {
    if (!dc) return;
    if (hasRing) Circle(dc, cx, cy, dPx + D(4), ring);
    Circle(dc, cx, cy, dPx, color);
    Text(dc, text, RECT{cx - dPx / 2, cy - dPx / 2, cx + dPx / 2, cy + dPx / 2}, RGB(255, 255, 255), fontSize, true, DT_CENTER | DT_VCENTER | DT_SINGLELINE);
}
void PaintChatRow(HDC dc, RECT rc, const Control& c, bool hot, bool focused) {
    FillRect(dc, rc, c.surface);
    auto it = g_chatRows.find(static_cast<int>(c.action));
    if (it == g_chatRows.end()) return;
    const ChatRowView& r = it->second;
    RoundRectFill(dc, rc, hot ? Blend(C_ACCENT, C_CARD, 18) : C_CARD, hot ? Blend(C_ACCENT, C_CARD, 150) : C_LINE, 12);
    const int h = rc.bottom - rc.top, cy = rc.top + h / 2, ax = rc.left + D(16);
    if (r.all) {
        const AccentPalette& accent = kAccents[g_accentIndex];
        Gp gp(dc); const float d = static_cast<float>(D(44));
        Gdiplus::RectF e(static_cast<float>(ax), cy - d / 2, d, d);
        Gdiplus::LinearGradientBrush brush(e, GpColor(accent.a), GpColor(accent.b), Gdiplus::LinearGradientModeForwardDiagonal);
        gp.g.FillEllipse(&brush, e);
    }
    if (r.all) Text(dc, L"对", RECT{ax, cy - D(22), ax + D(44), cy + D(22)}, RGB(255, 255, 255), 17, true, DT_CENTER | DT_VCENTER | DT_SINGLELINE);
    else {
        ChatAvatar(dc, ax + D(14), cy - D(7), D(28), ChatColor(r.a), ChatInitial(r.aName), 12);
        ChatAvatar(dc, ax + D(30), cy + D(8), D(28), ChatColor(r.b), ChatInitial(r.bName), 12, hot ? Blend(C_ACCENT, C_CARD, 18) : C_CARD, true);
    }
    const int tx = ax + D(58), right = rc.right - D(16), timeW = D(96);
    Text(dc, r.title, RECT{tx, rc.top + D(10), right - timeW, cy}, C_TEXT, 14, true);
    Text(dc, r.preview, RECT{tx, cy + D(2), right - D(48), rc.bottom - D(10)}, r.bad ? C_RED : C_SUB, 12);
    Text(dc, r.time, RECT{right - timeW, rc.top + D(10), right, cy}, C_HINT, 11, false, kLine | DT_RIGHT);
    if (r.unread > 0) {
        const std::wstring n = r.unread > 99 ? L"99+" : std::to_wstring(r.unread);
        const int bw = std::max(D(20), TextWidthPx(dc, n, 11, true) + D(12));
        RECT b{right - bw, cy + D(4), right, cy + D(24)};
        RoundRectFill(dc, b, C_RED, C_RED, 10, 0);
        Text(dc, n, b, RGB(255, 255, 255), 11, true, DT_CENTER | DT_VCENTER | DT_SINGLELINE);
    }
    if (focused) {
        Gp gp(dc); Gdiplus::Pen pen(GpColor(C_ACCENT), static_cast<float>(D(2))); const float o = static_cast<float>(D(1));
        Gdiplus::GraphicsPath path; RoundPath(path, Gdiplus::RectF(rc.left + o, rc.top + o, rc.right - rc.left - 2 * o, rc.bottom - rc.top - 2 * o), static_cast<float>(D(12)));
        gp.g.DrawPath(&pen, &path);
    }
}
void OpenChatThread(const std::wstring& key) {
    g_chatOpen = key; g_chatFilter.clear();
    for (const auto& m : g_state.chat) ChatSeen(ChatPair(m.fromId, m.toId));   // load the marks, then keep a copy
    ChatSeen(kChatAll);
    g_chatSeenAtOpen = g_chatSeen;
    if (g_page != PAGE_CHAT) SelectPage(PAGE_CHAT);
    g_scrollPx = 1 << 28;   // newest at the bottom: LayoutContent clamps it to the end
    LayoutMain();
}
bool ChatNewSinceOpen(const ChatMsg& m) {
    if (m.seq <= 0) return false;
    auto seen = [](const std::wstring& key) { auto it = g_chatSeenAtOpen.find(key); return it == g_chatSeenAtOpen.end() ? 0LL : it->second; };
    return m.seq > std::max(seen(kChatAll), seen(ChatPair(m.fromId, m.toId)));
}

// Home: one line with the newest message and the unread count; it opens the 对话 page.
int BuildChatPreview(HDC dc, int x, int y, int w) {
    if (!dc) {
        ChatRowView r; r.all = true; r.title = L"对话"; r.unread = ChatUnreadCount();
        if (g_state.chat.empty()) r.preview = L"暂无消息。账号之间用 message.send 或 notify_account 发消息后显示在这里。";
        else {
            const ChatMsg& m = g_state.chat.front();
            r.preview = m.from + L" → " + m.to + L"：" + (m.text.empty() ? L"（无正文）" : OneLine(m.text));
            r.time = m.time; r.bad = !m.ok;
        }
        g_chatRows[ACT_OPEN_CHAT] = r;
        const std::wstring unread = r.unread ? L"，" + std::to_wstring(r.unread) + L" 条未读" : L"";
        Place(dc, ACT_OPEN_CHAT, Rc(x, y, w, 68), L"对话", STYLE_CHAT_ROW, C_BG, true, false,
              L"打开对话：" + r.preview + (r.time.empty() ? L"" : L"，" + r.time) + unread);
    }
    return y + 68;
}

// The 对话 page: the conversation list, or one conversation as a group chat.
int BuildChatList(HDC dc, int width) {
    int y = BuildHeading(dc, width, L"对话", L"本机账号之间互发的消息（message.send / notify_account），最多保留 200 条");
    const int w = width - kPad * 2, x = kPad;
    Place(dc, ACT_CLEAR_AI_CHAT, Rc(x + w - 96, 30, 96, 36), L"清空", STYLE_NORMAL, C_BG, !g_state.chat.empty(), false, L"清空全部对话");
    if (!dc) { g_chatThreads = ChatThreads(); }
    if (g_chatThreads.empty()) {
        Card(dc, Rc(x, y, w, 80));
        TextL(dc, L"chat.empty", L"", L"暂无。账号之间用 message.send 或 notify_account 发消息后显示在这里。", Rc(x + 20, y + 28, w - 40, 24), C_SUB, 13);
        return y + 100;
    }
    for (size_t i = 0; i < g_chatThreads.size(); ++i) {
        const ChatThreadView& t = g_chatThreads[i];
        const Action action = static_cast<Action>(ACT_CHAT_THREAD_0 + static_cast<int>(i));
        if (!dc) {
            ChatRowView r; r.all = t.key == kChatAll; r.a = t.a; r.b = t.b; r.aName = t.aName; r.bName = t.bName;
            r.title = t.title; r.unread = t.unread; r.time = t.last.time; r.bad = !t.last.ok;
            const std::wstring body = t.last.text.empty() ? L"（无正文）" : OneLine(t.last.text);
            r.preview = (r.all ? t.last.from + L" → " + t.last.to : t.last.from) + L"：" + body;
            g_chatRows[static_cast<int>(action)] = r;
            Place(dc, action, Rc(x, y, w, 68), t.title, STYLE_CHAT_ROW, C_BG, true, false,
                  L"对话 " + t.title + L"，最新 " + r.time + L" " + r.preview + (t.unread ? L"，" + std::to_wstring(t.unread) + L" 条未读" : L""));
        }
        y += 76;
    }
    Text(dc, L"保存在本机，最多 200 条，旧的自动删除。", Rc(x, y + 4, w, 20), C_HINT, 12, false, DT_CENTER | DT_VCENTER | DT_SINGLELINE);
    return y + 40;
}
int BuildChatThread(HDC dc, int width) {
    const int w = width - kPad * 2, x = kPad;
    const bool all = g_chatOpen == kChatAll;
    std::wstring title = L"全部";
    if (!all) for (const auto& t : g_chatThreads) if (t.key == g_chatOpen) title = t.title;
    if (!all && title == L"全部") for (const auto& t : ChatThreads()) if (t.key == g_chatOpen) title = t.title;
    Place(dc, ACT_CHAT_BACK, Rc(x, 24, 108, 36), L"‹ 对话列表", STYLE_NORMAL, C_BG, true, false, L"返回对话列表");
    TextL(dc, L"chat.title", L"对话：" + title, title, Rc(x + 122, 24, w - 122 - 110, 36), C_TEXT, 20, true);
    if (all) Place(dc, ACT_CLEAR_AI_CHAT, Rc(x + w - 96, 24, 96, 36), L"清空", STYLE_NORMAL, C_BG, !g_state.chat.empty(), false, L"清空全部对话");
    int y = 76;
    // 全部: narrow to one account (accounts here now, then any still in the log).
    if (all) {
        std::vector<std::pair<std::wstring, std::wstring>> ids;
        auto add = [&](const std::wstring& id, const std::wstring& name) {
            if (id.empty()) return;
            for (const auto& p : ids) if (p.first == id) return;
            ids.emplace_back(id, name.empty() ? id : name);
        };
        for (const auto& a : g_state.accounts) add(a.name, a.Shown());
        for (const auto& m : g_state.chat) { add(m.fromId, m.from); add(m.toId, m.to); }
        if (ids.size() >= 2) {
            if (!dc) { g_chatFilterIds.assign(1, L""); }
            int cx = x;
            auto seg = [&](size_t index, const std::wstring& label, const std::wstring& id) {
                if (index >= static_cast<size_t>(kChatMaxFilters)) return;
                const int bw = std::max(72, ToDip(TextWidthPx(nullptr, label, 13, true)) + 32);
                if (cx > x && cx + bw > x + w) { cx = x; y += 42; }
                if (!dc && index > 0) g_chatFilterIds.push_back(id);
                Place(dc, static_cast<Action>(ACT_CHAT_FILTER_0 + static_cast<int>(index)), Rc(cx, y, bw, 34), label, STYLE_SEGMENT, C_BG, true,
                      g_chatFilter == id, L"只看 " + label);
                cx += bw + 8;
            };
            seg(0, L"全部账号", L"");
            for (size_t i = 0; i < ids.size(); ++i) seg(i + 1, ids[i].second, ids[i].first);
            y += 48;
        } else g_chatFilter.clear();
    }
    std::vector<const ChatMsg*> list;
    for (auto it = g_state.chat.rbegin(); it != g_state.chat.rend(); ++it) {   // oldest first, newest at the bottom
        const ChatMsg& m = *it;
        if (!all && ChatPair(m.fromId, m.toId) != g_chatOpen) continue;
        if (all && !g_chatFilter.empty() && m.fromId != g_chatFilter && m.toId != g_chatFilter) continue;
        list.push_back(&m);
    }
    if (list.empty()) {
        TextL(dc, L"chat.none", L"", g_state.chat.empty() ? L"暂无消息。" : L"这个对话没有消息。", Rc(x, y + 8, w, 24), C_SUB, 13);
        return y + 60;
    }
    const int indent = 52, maxBubble = std::min(640, w - indent - 60);
    const ChatMsg* previous = nullptr; bool marked = false; int index = 0;
    for (const ChatMsg* pm : list) {
        const ChatMsg& m = *pm;
        if (!marked && ChatNewSinceOpen(m)) {
            marked = true; previous = nullptr;
            if (dc) FillRect(dc, Rc(x, y + 14, w, 1), Blend(C_ACCENT, C_BG, 120));
            const int lw = 120;
            if (dc) FillRect(dc, Rc(x + (w - lw) / 2, y + 4, lw, 20), C_BG);
            Text(dc, L"以下为新消息", Rc(x + (w - lw) / 2, y + 4, lw, 20), C_ACCENT, 12, true, DT_CENTER | DT_VCENTER | DT_SINGLELINE);
            y += 30;
        }
        const COLORREF color = ChatColor(m.fromId);
        if (!previous || previous->fromId != m.fromId) {
            y += previous ? 14 : 4;
            if (dc) ChatAvatar(dc, D(x + 18), D(y + 18) - g_scrollPx, D(36), color, ChatInitial(m.from), 14);
            const std::wstring name = (!m.fromNote.empty() && m.fromNote != m.from) ? m.from + L" · " + m.fromNote : m.from;
            const int nameW = std::min(w - indent - 100, ToDip(TextWidthPx(nullptr, name, 14, true)) + 4);
            Text(dc, name, Rc(x + indent, y + 6, nameW, 22), color, 14, true);
            if (!m.fromRole.empty()) Badge(dc, Rc(x + indent + nameW + 8, y + 7, 64, 20), m.fromRole, m.fromRole == L"主账号" ? C_ACCENT : C_SUB);
            PlaceLabel(dc, L"chat.who" + std::to_wstring(index), Rc(x + indent, y + 6, w - indent, 22), L"发送者 " + name + L" " + m.fromRole);
            y += 34;
        }
        const std::wstring body = m.text.empty() ? L"（无正文）" : m.text;
        const int innerPx = D(maxBubble - 24);
        const int textH = std::max(18, ToDip(MeasureWrapped(body, innerPx, 13)) + 2);
        int bubbleW = maxBubble;
        if (body.find(L'\n') == std::wstring::npos) bubbleW = std::min(maxBubble, ToDip(TextWidthPx(nullptr, body, 13, false)) + 28);
        bubbleW = std::max(bubbleW, 48);
        const int bubbleH = textH + 18;
        if (dc) {
            RoundRectFill(dc, Rc(x + indent, y, bubbleW, bubbleH), Blend(color, C_CARD, g_darkTheme ? 40 : 26), C_LINE, 12);
            Text(dc, body, Rc(x + indent + 12, y + 9, bubbleW - 24, textH), m.text.empty() ? C_HINT : C_TEXT, 13, false, DT_LEFT | DT_TOP | DT_WORDBREAK | DT_NOPREFIX);
        }
        y += bubbleH + 4;
        const std::wstring meta = L"→ " + m.to + (m.toRole.empty() ? L"" : L"（" + m.toRole + L"）") + L"  ·  " + m.time + L"  ·  ";
        const int metaW = ToDip(TextWidthPx(nullptr, meta, 11, false)) + 2;
        Text(dc, meta, Rc(x + indent + 4, y, std::min(metaW, w - indent - 90), 18), C_SUB, 11);
        Text(dc, m.ok ? L"✓ 已送达" : L"✗ 未送达", Rc(x + indent + 4 + std::min(metaW, w - indent - 90), y, 80, 18), m.ok ? C_GREEN : C_RED, 11, true);
        PlaceLabel(dc, L"chat.msg" + std::to_wstring(index), Rc(x + indent, y - bubbleH - 4, w - indent, bubbleH + 22),
                   m.from + L" 发给 " + m.to + L"，" + m.time + L"，" + (m.ok ? L"已送达" : L"未送达") + L"：" + body);
        y += 20;
        if (!m.ok && !m.error.empty()) { Text(dc, L"原因：" + m.error, Rc(x + indent + 4, y - 2, w - indent - 8, 18), C_RED, 11); y += 18; }
        previous = &m; ++index;
    }
    // Shown with the window open: read now (per pair, and 全部 when not narrowed).
    if (!dc && IsWindowVisible(g_hwnd) && !IsIconic(g_hwnd)) {
        std::map<std::wstring, long long> newest;
        for (const ChatMsg* m : list) { long long& v = newest[ChatPair(m->fromId, m->toId)]; v = std::max(v, m->seq); }
        for (const auto& [pair, seq] : newest) ChatMarkSeen(pair, seq);
        if (all && g_chatFilter.empty()) ChatMarkSeen(kChatAll, list.back()->seq);
    }
    return y + 24;
}
int BuildChat(HDC dc, int width) { return g_chatOpen.empty() ? BuildChatList(dc, width) : BuildChatThread(dc, width); }

int BuildHome(HDC dc, int width) {
    int y = BuildHeading(dc, width, L"设备总览", L"守护进程、Muse 连接与最近命令");
    const int w = width - kPad * 2, x = kPad;
    const AccentPalette& accent = kAccents[g_accentIndex];
    const StatusInfo status = CurrentStatus();

    // Hero: one place for the daemon's state and the main actions.
    const int heroH = 168;
    RECT hero = Rc(x, y, w, heroH);
    RoundRectGradient(dc, hero, accent.headA, accent.headB, 16);
    if (dc) {
        Ring(dc, hero.right - D(120), hero.top + D(60), D(150), RGB(255, 255, 255), static_cast<float>(D(1)), 26);
        Ring(dc, hero.right - D(120), hero.top + D(60), D(230), RGB(255, 255, 255), static_cast<float>(D(1)), 16);
    }
    const PendingOp* pending = FindPending(ACT_TOGGLE);
    const PendingOp* restarting = FindPending(ACT_RESTART);
    const bool busy = pending || restarting || g_busy.count(ACT_TOGGLE) || g_busy.count(ACT_RESTART);
    const bool hasAccounts = !g_state.accounts.empty();
    std::wstring toggleLabel = pending ? (pending->startTarget ? L"启动中…" : L"停止中…") : (g_state.running ? L"停止守护进程" : L"启动守护进程");
    const int refreshW = 84, restartW = 84, toggleW = 136;
    const bool showRestart = g_state.running || restarting;
    const int buttonsW = toggleW + 10 + refreshW + (showRestart ? restartW + 10 : 0);
    const int buttonsX = x + w - 24 - buttonsW;
    int bx = buttonsX;
    Place(dc, ACT_TOGGLE, Rc(bx, y + 24, toggleW, 40), toggleLabel, g_state.running && !pending ? STYLE_ON_HERO_DANGER : STYLE_ON_HERO,
          accent.headA, !busy && g_state.valid && (g_state.running || hasAccounts));
    bx += toggleW + 10;
    if (showRestart) {
        Place(dc, ACT_RESTART, Rc(bx, y + 24, restartW, 40), restarting ? L"重启中…" : L"重启", STYLE_ON_HERO, accent.headA, !busy,
              restarting ? L"重启中…" : L"重启守护进程");
        bx += restartW + 10;
    }
    Place(dc, ACT_REFRESH, Rc(bx, y + 24, refreshW, 40), L"刷新", STYLE_ON_HERO, accent.headB, true, false, L"刷新状态");
    const COLORREF dot = status.color == C_GREEN ? RGB(74, 222, 128) : status.color == C_AMBER ? RGB(251, 191, 36) : RGB(203, 213, 225);
    if (dc) { Circle(dc, D(x + 30), D(y + 44) - g_scrollPx, D(18), dot, 60); Circle(dc, D(x + 30), D(y + 44) - g_scrollPx, D(10), dot); }
    TextL(dc, L"home.status", L"守护进程状态：" + status.title, status.title, Rc(x + 50, y + 26, buttonsX - x - 62, 34), RGB(255, 255, 255), 20, true);
    std::wstring detail = hasAccounts ? std::to_wstring(g_state.accounts.size()) + L" 个已配对账号" : L"还没有配对的账号";
    if (!g_state.controller.empty()) detail += L"  ·  键鼠控制者 " + g_state.controller + L"（剩余 " + std::to_wstring(g_state.controlLeft) + L" 秒）";
    TextL(dc, L"home.detail", L"", detail, Rc(x + 50, y + 62, buttonsX - x - 62, 22), Blend(RGB(255, 255, 255), accent.headA, 215), 13);
    if (dc) FillRect(dc, Rc(x + 24, y + 100, w - 48, 1), Blend(RGB(255, 255, 255), accent.headA, 50));

    std::wstring proxy = !g_state.diagnosticsFresh ? L"未同步" : ProxyLabel(g_state.proxy);
    if (g_state.diagnosticsFresh) {
        if (g_state.proxyLatencyValid) proxy += L"  ·  " + std::to_wstring(g_state.proxyLatencyMs) + L" ms";
        else if (g_state.proxyProbeFailed) proxy += L"  ·  测速失败";
        if (!g_state.relay.empty()) proxy += L"  ·  中转 " + g_state.relay;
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
        PlaceLabel(dc, L"home.cell" + std::to_wstring(i), Rc(cx, y + 114, colW - 16, 42), labels[i] + L" " + values[i]);
    }
    y += heroH + 16;

    // Accounts and recent commands.
    const int gap = 16, leftW = (w - gap) * 55 / 100, rightW = w - gap - leftW, rowH = 52;
    const int rows = std::max<int>(1, static_cast<int>(g_state.accounts.size()));
    const int cardH = std::max(220, 76 + rows * rowH + 16);
    RECT left = Rc(x, y, leftW, cardH), right = Rc(x + leftW + gap, y, rightW, cardH);
    Card(dc, left); Card(dc, right);
    TextL(dc, L"home.accTitle", L"账号：配对角色与实时连接", L"账号", Rc(x + 20, y + 18, leftW - 40, 24), C_TEXT, 16, true);
    Text(dc, L"配对角色与实时连接", Rc(x + 20, y + 44, leftW - 40, 20), C_SUB, 12);
    TextL(dc, L"home.cmdTitle", L"最近命令：每个账号最近一次执行结果", L"最近命令", Rc(x + leftW + gap + 20, y + 18, rightW - 40, 24), C_TEXT, 16, true);
    Text(dc, L"每个账号最近一次执行结果", Rc(x + leftW + gap + 20, y + 44, rightW - 40, 20), C_SUB, 12);
    int rowY = y + 80;
    if (!hasAccounts) {
        TextL(dc, L"home.accEmpty", L"", L"配对后，这里会显示每个账号的在线状态。", Rc(x + 20, rowY, leftW - 40, 22), C_SUB, 13);
        Place(dc, ACT_GOTO_ACCOUNTS, Rc(x + 20, rowY + 34, 128, 38), L"去配对账号", STYLE_PRIMARY, C_CARD);
    } else {
        for (size_t i = 0; i < g_state.accounts.size(); ++i) {
            const Account& a = g_state.accounts[i]; const int ry = rowY + static_cast<int>(i) * rowH;
            const COLORREF c = !g_state.snapshotFresh ? C_HINT : (a.connected ? C_GREEN : C_RED);
            const std::wstring state = !g_state.snapshotFresh ? L"未知" : (a.connected ? L"在线" : L"离线");
            if (i > 0 && dc) FillRect(dc, Rc(x + 20, ry - 8, leftW - 40, 1), C_LINE);
            if (dc) Circle(dc, D(x + 26), D(ry + 18) - g_scrollPx, D(10), c);
            Text(dc, a.Shown(), Rc(x + 42, ry, leftW - 150, 22), C_TEXT, 14, true);
            std::wstring role = a.primary ? L"主账号" : L"辅助账号";
            if (!g_state.controller.empty() && g_state.controller == a.name) role += L"  ·  正在控制键鼠";
            if (!a.note.empty()) role += L"  ·  " + a.note;
            Text(dc, role, Rc(x + 42, ry + 22, leftW - 150, 18), C_SUB, 12);
            Badge(dc, Rc(x + leftW - 20 - 72, ry + 6, 72, 26), state, c);
            PlaceLabel(dc, L"home.acc" + std::to_wstring(i), Rc(x + 20, ry, leftW - 40, 40), L"账号 " + a.Choice() + L"，" + role + L"，" + state);
        }
    }
    bool anyCommand = false; int cy = rowY, cmdIndex = 0;
    for (const auto& a : g_state.accounts) {
        if (a.command.empty()) continue;
        if (anyCommand && dc) FillRect(dc, Rc(x + leftW + gap + 20, cy - 8, rightW - 40, 1), C_LINE);
        anyCommand = true;
        const COLORREF c = a.lastOk ? C_GREEN : C_RED;
        const std::wstring result = a.Outcome();
        if (dc) Circle(dc, D(x + leftW + gap + 26), D(cy + 11) - g_scrollPx, D(8), c);
        Text(dc, a.command, Rc(x + leftW + gap + 40, cy, rightW - 60, 22), C_TEXT, 14, true);
        Text(dc, a.Shown() + L"  ·  " + result, Rc(x + leftW + gap + 40, cy + 22, rightW - 60, 18), C_SUB, 12);
        PlaceLabel(dc, L"home.cmd" + std::to_wstring(cmdIndex++), Rc(x + leftW + gap + 20, cy, rightW - 40, 40),
                   L"最近命令 " + a.command + L"，账号 " + a.Shown() + L"，" + (a.lastOk ? L"成功" : L"失败") + L"，" + std::to_wstring(a.durationMs) + L" 毫秒"
                   + (!a.lastOk && !a.lastError.empty() ? L"，原因 " + a.lastError : L""));
        cy += rowH; if (cy > y + cardH - 40) break;
    }
    if (!anyCommand) TextL(dc, L"home.cmdEmpty", L"", L"暂无命令记录", Rc(x + leftW + gap + 20, rowY, rightW - 40, 22), C_SUB, 13);
    y += cardH + 16;
    return BuildChatPreview(dc, x, y, w) + 12;
}

int BuildAccounts(HDC dc, int width) {
    int y = BuildHeading(dc, width, L"账号管理", L"添加（导入或蓝牙配对）、导出、备注或删除 Muse 账号，设置主账号与设备名称");
    const int w = width - kPad * 2, x = kPad;
    const size_t count = g_state.accounts.size();
    std::vector<FlowItem> tools;
    if (!g_state.HasMain()) tools.push_back({ACT_PAIR_MAIN, L"配对主账号", STYLE_PRIMARY, true});
    else tools.push_back({ACT_PAIR_EXTRA, L"添加账号", STYLE_PRIMARY, true});
    if (count >= 2) tools.push_back({ACT_PRIMARY, L"设置主账号", STYLE_NORMAL, true});
    if (count > 0) tools.push_back({ACT_ACCOUNT_NOTE, L"账号备注", STYLE_NORMAL, true});
    tools.push_back({ACT_DEVICE_NAME, L"修改设备名称", STYLE_NORMAL, true});
    // Importing is a way of adding an account (inside "添加账号"); an account already here is
    // only maintained: its pairing is replaced after a confirmation, never imported over.
    if (count > 0) tools.push_back({ACT_REPLACE_PAIRING, L"替换配对", STYLE_NORMAL, true});
    if (count > 0) tools.push_back({ACT_EXPORT_PAIRING, L"导出配对", STYLE_NORMAL, true});
    if (count > 0) tools.push_back({ACT_DELETE_ACCOUNT, L"删除账号", STYLE_NORMAL, true});
    y += FlowButtons(dc, x, y, w, tools, C_BG) + 18;

    if (count == 0) {
        const int h = 176; Card(dc, Rc(x, y, w, h));
        TextL(dc, L"acc.emptyTitle", L"", L"先配对一个 Muse 账号", Rc(x + 24, y + 26, w - 48, 32), C_TEXT, 20, true);
        TextL(dc, L"acc.emptyText", L"", L"点“配对主账号”开始：控制中心会先检查蓝牙适配器，需要时引导你用 Zadig 切换为 WinUSB，然后填入 SDK token，在手机 Muse App 里添加设备。",
              Rc(x + 24, y + 70, w - 48, 48), C_SUB, 13, false, DT_LEFT | DT_TOP | DT_WORDBREAK | DT_NOPREFIX);
        TextL(dc, L"acc.emptyHint", L"", L"配对完成后会自动在后台启动守护进程。", Rc(x + 24, y + 128, w - 48, 22), C_ACCENT, 13, true);
        y += h + 16;
    } else {
        const int cols = w >= 720 ? 2 : 1, gap = 16, cardW = (w - gap * (cols - 1)) / cols, cardH = 172;
        for (size_t i = 0; i < count; ++i) {
            const Account& a = g_state.accounts[i];
            const int cx = x + static_cast<int>(i % cols) * (cardW + gap), cy = y + static_cast<int>(i / cols) * (cardH + gap);
            const COLORREF c = !g_state.snapshotFresh ? C_HINT : (a.connected ? C_GREEN : C_RED);
            const std::wstring state = !g_state.snapshotFresh ? L"状态未知" : (a.connected ? L"在线" : L"离线");
            Card(dc, Rc(cx, cy, cardW, cardH));
            if (dc) RoundRectFill(dc, Rc(cx, cy + 18, 4, cardH - 36), c, c, 2, 0);
            Text(dc, a.Shown(), Rc(cx + 22, cy + 18, cardW - 130, 28), C_TEXT, 18, true);
            Badge(dc, Rc(cx + cardW - 20 - 84, cy + 20, 84, 26), state, c);
            const std::wstring kind = a.primary ? L"主账号" : L"辅助账号";  // the id stays out of sight; pickers show it
            std::wstring role = a.primary ? kind + L" · 可随时取得键鼠控制权" : kind;
            if (!g_state.controller.empty() && g_state.controller == a.name) role = kind + L" · 正在控制键鼠";
            Text(dc, role, Rc(cx + 22, cy + (a.note.empty() ? 54 : 48), cardW - 44, 20), C_ACCENT, 13, true);
            if (!a.note.empty()) Text(dc, L"备注：" + a.note, Rc(cx + 22, cy + 68, cardW - 44, 17), C_SUB, 12);
            if (dc) FillRect(dc, Rc(cx + 22, cy + 86, cardW - 44, 1), C_LINE);
            Text(dc, L"最近命令", Rc(cx + 22, cy + 96, 80, 20), C_HINT, 12);
            Text(dc, a.command.empty() ? L"暂无" : a.command, Rc(cx + 100, cy + 96, cardW - 122, 20), C_TEXT, 13, true);
            const std::wstring result = a.command.empty() ? L"收到命令后显示执行结果"
                : (a.lastOk ? L"执行成功" : L"执行失败") + std::wstring(L" · ") + std::to_wstring(a.durationMs) + L" ms"
                  + (!a.lastOk && !a.lastError.empty() ? L" · " + a.lastError : L"");
            Text(dc, result, Rc(cx + 100, cy + 118, cardW - 122, 18), a.command.empty() ? C_HINT : (a.lastOk ? C_GREEN : C_RED), 12);
            Text(dc, L"最近消息", Rc(cx + 22, cy + 142, 80, 20), C_HINT, 12);
            const std::wstring message = a.msgTime.empty() ? L"暂无（发出或收到跨账号消息后显示）"
                : a.msgFrom + L" → " + a.msgTo + L" · " + a.msgTime + L" · " + (a.msgOk ? L"成功" : L"失败");
            Text(dc, message, Rc(cx + 100, cy + 142, cardW - 122, 20), a.msgTime.empty() ? C_HINT : (a.msgOk ? C_GREEN : C_RED), 12);
            PlaceLabel(dc, L"acc.card" + std::to_wstring(i), Rc(cx + 16, cy + 14, cardW - 32, cardH - 28),
                       L"账号 " + a.Shown() + (a.note.empty() ? L"" : L"，备注 " + a.note) + L"，" + state + L"，" + role + L"，最近命令 " + (a.command.empty() ? L"暂无" : a.command + L"，" + result)
                       + L"，最近消息 " + (a.msgTime.empty() ? L"暂无" : a.msgFrom + L" 发给 " + a.msgTo + L"，" + a.msgTime + L"，" + (a.msgOk ? L"成功" : L"失败")));
        }
        // A dedicated tile for adding another account, right after the existing ones.
        if (g_state.HasMain()) {
            const size_t i = count;
            const int cx = x + static_cast<int>(i % cols) * (cardW + gap), cy = y + static_cast<int>(i / cols) * (cardH + gap);
            Place(dc, ACT_ADD_TILE, Rc(cx, cy, cardW, cardH), L"添加 Muse 账号", STYLE_ADD_TILE, C_BG, true, false,
                  L"添加 Muse 账号：用另一个 Muse 账号控制这台电脑");
            y += static_cast<int>((count + 1 + cols - 1) / cols) * (cardH + gap);
        } else {
            y += static_cast<int>((count + cols - 1) / cols) * (cardH + gap);
        }
    }
    TextL(dc, L"acc.hint", L"", L"主账号修改后几秒内生效；添加账号后控制中心会自动重启守护进程让它上线。导出的配对可以在另一台电脑、安卓或 iPhone 上「添加账号 › 导入」，换设备不用重新配对。", Rc(x, y + 2, w, 40), C_HINT, 12, false,
          DT_LEFT | DT_TOP | DT_WORDBREAK | DT_NOPREFIX);
    return y + 48;
}

int BuildSettings(HDC dc, int width) {
    int y = BuildHeading(dc, width, L"设置", L"外观、启动方式、网络代理、日志与高级选项");
    const int w = width - kPad * 2, x = kPad, gap = 16;

    // Appearance
    {
        const int h = 150; Card(dc, Rc(x, y, w, h));
        static const wchar_t* modeNames[3] = {L"深色", L"浅色", L"跟随系统"};
        TextL(dc, L"set.appearance", std::wstring(L"外观：主题色 ") + kAccents[g_accentIndex].name + L"，背景 " + modeNames[g_themeMode],
              L"外观", Rc(x + 22, y + 18, w - 44, 24), C_TEXT, 16, true);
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
        const int modeW = std::max(64, (x + w - 22 - modeX - 12) / 3);
        for (int i = 0; i < 3; ++i) {
            const bool selected = g_themeMode == i;
            Place(dc, static_cast<Action>(ACT_MODE_DARK + i), Rc(modeX + i * (modeW + 6), y + 78, modeW, 34), modeNames[i], STYLE_SEGMENT, C_CARD, true, selected,
                  std::wstring(L"背景 ") + modeNames[i] + (selected ? L"（已选）" : L""));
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
        TextL(dc, L"set.startTitle", L"", L"启动方式", Rc(x + 22, top + 18, w - 44, 24), C_TEXT, 16, true);
        TextL(dc, L"set.task", L"", taskLine, Rc(x + 22, top + 50, w - 44, 20), g_state.taskExists ? C_GREEN : C_SUB, 13, true);
        if (dc) FillRect(dc, Rc(x + 22, sepY, w - 44, 1), C_LINE);
        Text(dc, L"前台诊断", Rc(x + 22, sepY + 14, w - 44, 20), C_TEXT, 14, true);
        Text(dc, L"在命令行窗口里运行守护进程，便于查看实时输出；关闭窗口即停止。已在运行时需先停止。", Rc(x + 22, sepY + 38, w - 44, 20), C_SUB, 12);
        PlaceLabel(dc, L"set.foreground", Rc(x + 22, sepY + 14, w - 44, 44), L"前台诊断：在命令行窗口里运行守护进程，便于查看实时输出；关闭窗口即停止。已在运行时需先停止。");
        y = bottom + gap;
    }
    // Bluetooth adapter (pairing only)
    {
        const BtAdapter* ready = ReadyAdapter(g_state.adapters);
        std::wstring line = !g_state.adaptersScanned ? L"正在检测…" : (g_state.adapters.empty() ? L"未检测到 USB 蓝牙适配器" : AdapterLine(ready ? *ready : g_state.adapters.front()));
        const int top = y;
        const int bh = FlowButtons(dc, x + 22, top + 104, w - 44, {
            {ACT_ZADIG, L"切换为 WinUSB（配对用）", STYLE_NORMAL, ready == nullptr},
            {ACT_RESTORE_BT, g_busy.count(ACT_RESTORE_BT) ? L"恢复中…" : L"恢复 Windows 蓝牙驱动", STYLE_NORMAL, ready != nullptr},
        }, C_CARD);
        const int bottom = top + 104 + bh + 20;
        Card(dc, Rc(x, top, w, bottom - top));
        TextL(dc, L"set.btTitle", L"", L"蓝牙适配器", Rc(x + 22, top + 18, w - 44, 24), C_TEXT, 16, true);
        TextL(dc, L"set.bt", L"蓝牙适配器：" + line, line, Rc(x + 22, top + 50, w - 44, 20), ready ? C_GREEN : C_SUB, 13, true);
        TextL(dc, L"set.btHint", L"", L"只有配对时需要 WinUSB。守护进程不用蓝牙，配对完成后可以恢复系统驱动，让蓝牙键盘、耳机继续使用。",
              Rc(x + 22, top + 74, w - 44, 20), C_HINT, 12);
        y = bottom + gap;
    }
    // Proxy
    {
        const std::vector<std::wstring> lines = ProxyLines();
        std::wstring summary = lines.empty() ? L"未设置：直连，或使用系统环境变量里的代理" : ProxyLabel(lines.front());
        if (lines.size() > 1) summary += L" 等 " + std::to_wstring(lines.size()) + L" 条（自动选最快）";
        const std::wstring relay = RelaySetting();
        const std::wstring relayText = relay.empty() ? L"未设置：直连官方服务器" : relay;
        // Which one the daemon uses: relay (through the proxy when both are set), proxy, or direct.
        const std::wstring inUse = !relay.empty() ? (lines.empty() ? L"中转" : L"中转（经代理连接）")
                                 : (lines.empty() ? L"直连（未设代理和中转）" : L"代理");
        const int h = 180; Card(dc, Rc(x, y, w, h));
        TextL(dc, L"set.proxyTitle", L"", L"网络代理与中转", Rc(x + 22, y + 18, w - 44, 24), C_TEXT, 16, true);
        TextL(dc, L"set.netUse", L"当前使用：" + inUse, L"当前使用：" + inUse, Rc(x + 22, y + 50, w - 44, 20), (relay.empty() && lines.empty()) ? C_SUB : C_ACCENT, 13, true);
        TextL(dc, L"set.proxy", L"代理 proxy.txt：" + summary, L"代理：" + summary, Rc(x + 22, y + 74, w - 44, 20), lines.empty() ? C_SUB : C_TEXT, 13, true);
        TextL(dc, L"set.relay", L"中转 relay.txt：" + relayText, L"中转：" + relayText, Rc(x + 22, y + 98, w - 44, 20), relay.empty() ? C_SUB : C_TEXT, 13, true);
        Place(dc, ACT_EDIT_PROXY, Rc(x + 22, y + 128, 150, 36), L"编辑代理和中转", STYLE_NORMAL, C_CARD);
        y += h + gap;
    }
    // Operation hints: the on-screen indicator and smooth mouse moves (options.json)
    {
        const bool indicatorOn = ReadOption(L"indicator.enabled", true), smoothOn = ReadOption(L"mouse.smooth", false);
        const bool feedbackOn = ReadOption(L"feedback.chat", LegacyFeedbackChat());
        const std::wstring indicatorLabel = L"Muse 操作时在屏幕底部显示提示浮层（截图里不会出现）";
        const std::wstring smoothLabel = L"平滑移动鼠标（约 0.2 秒移到目标，不再瞬间跳过去）";
        const std::wstring feedbackLabel = L"操作反馈发到发起操作的那个聊天（关闭时只随 Muse 下一条回复）";
        const int h = 194; Card(dc, Rc(x, y, w, h));
        TextL(dc, L"set.optTitle", L"", L"操作提示", Rc(x + 22, y + 18, w - 44, 24), C_TEXT, 16, true);
        Place(dc, ACT_OPT_INDICATOR, Rc(x + 22, y + 52, w - 44, 30), indicatorLabel, STYLE_CHECK, C_CARD, true, indicatorOn,
              indicatorLabel + (indicatorOn ? L"（已开启）" : L"（已关闭）"));
        Place(dc, ACT_OPT_SMOOTH_MOUSE, Rc(x + 22, y + 88, w - 44, 30), smoothLabel, STYLE_CHECK, C_CARD, true, smoothOn,
              smoothLabel + (smoothOn ? L"（已开启）" : L"（已关闭）"));
        Place(dc, ACT_OPT_FEEDBACK_CHAT, Rc(x + 22, y + 124, w - 44, 30), feedbackLabel, STYLE_CHECK, C_CARD, true, feedbackOn,
              feedbackLabel + (feedbackOn ? L"（已开启）" : L"（已关闭）"));
        TextL(dc, L"set.optHint", L"", L"改动立即生效，不用重启守护进程。", Rc(x + 22, y + 162, w - 44, 20), C_HINT, 12);
        y += h + gap;
    }
    // 权限: Windows' camera / microphone privacy switches, each with 「允许 Muse 使用」 (options.json
    // camera.enabled / microphone.enabled, musegadget/media.py; off until the owner turns them on).
    {
        struct MediaRow { const wchar_t* key; const wchar_t* title; const wchar_t* what; const wchar_t* option; const wchar_t* capability; Action toggle, open; };
        const MediaRow rows[2] = {
            {L"camera", L"摄像头", L"拍照、录像", L"camera.enabled", L"webcam", ACT_OPT_CAMERA, ACT_PRIV_CAMERA},
            {L"microphone", L"麦克风", L"录音、录像的声音", L"microphone.enabled", L"microphone", ACT_OPT_MICROPHONE, ACT_PRIV_MICROPHONE},
        };
        const int rowH = 88, noteH = 40;
        const int h = 50 + 2 * rowH + 12 + noteH + 18;
        Card(dc, Rc(x, y, w, h));
        TextL(dc, L"set.permTitle", L"", L"权限", Rc(x + 22, y + 18, w - 44, 24), C_TEXT, 16, true);
        int missing = 0;
        for (int i = 0; i < 2; ++i) {
            const MediaRow& r = rows[i];
            const bool on = ReadOption(r.option, false);
            const PrivacyConsent consent = ReadPrivacyConsent(r.capability);
            const std::wstring state = consent == CONSENT_ALLOW ? L"已允许" : consent == CONSENT_DENY ? L"未允许" : L"未知";
            const COLORREF c = consent == CONSENT_ALLOW ? C_GREEN : consent == CONSENT_DENY ? C_RED : C_HINT;
            if (on && consent == CONSENT_DENY) ++missing;
            const int ry = y + 50 + i * rowH;
            const std::wstring id = std::wstring(L"set.perm.") + r.key;
            if (dc) {
                FillRect(dc, Rc(x + 22, ry, w - 44, 1), C_LINE);
                Circle(dc, D(x + 30), D(ry + 28) - g_scrollPx, D(10), c);
            }
            TextL(dc, id + L".title", L"", r.title, Rc(x + 44, ry + 10, 220, 20), C_TEXT, 14, true);
            TextL(dc, id + L".what", L"", std::wstring(r.what) + L"（Windows 不会弹窗询问桌面程序，在系统设置里开关）",
                  Rc(x + 44, ry + 31, w - 44 - 22 - 96 - 10 - 72 - 30, 18), C_SUB, 12);
            Badge(dc, Rc(x + w - 22 - 96 - 10 - 72, ry + 15, 72, 26), state, c);
            TextL(dc, id + L".state", std::wstring(r.title) + L"权限：" + state, L"", Rc(x + w - 22 - 96 - 10 - 72, ry + 15, 72, 26), c, 12);
            Place(dc, r.open, Rc(x + w - 22 - 96, ry + 12, 96, 32), L"打开设置", STYLE_NORMAL, C_CARD, true, false,
                  std::wstring(L"打开系统设置：") + r.title);
            Place(dc, r.toggle, Rc(x + 44, ry + 54, 220, 26), L"允许 Muse 使用", STYLE_CHECK, C_CARD, true, on,
                  std::wstring(L"允许 Muse 使用") + r.title + (on ? L"（已开启）" : L"（已关闭）"));
        }
        const std::wstring summary = missing ? std::to_wstring(missing) + L" 项需要处理" : L"";
        if (!summary.empty()) TextL(dc, L"set.permSummary", L"", summary, Rc(x + 80, y + 21, w - 300, 20), C_AMBER, 13, true);
        TextL(dc, L"set.permHint", L"",
              L"摄像头和麦克风默认关闭：打开「允许 Muse 使用」后 Muse 才能拍照、录像、录音；使用时提示浮层显示「正在拍照 / 正在录像 / 正在录音」。"
              L"还要在 Windows 设置 › 隐私和安全性 › 摄像头 / 麦克风 里打开访问权限和「允许桌面应用访问」。",
              Rc(x + 22, y + 50 + 2 * rowH + 12, w - 44, noteH), C_HINT, 12, false, DT_LEFT | DT_TOP | DT_WORDBREAK | DT_NOPREFIX);
        y += h + gap;
    }
    // Logs and files
    {
        const int top = y;
        const std::pair<const wchar_t*, std::wstring> paths[3] = {{L"运行日志", g_logFile}, {L"操作日志", g_actionLogFile}, {L"命令目录", g_commandsDir}};
        const int buttonsY = top + 50 + 3 * 24 + 12;
        const int bh = FlowButtons(dc, x + 22, buttonsY, w - 44, {
            {ACT_LOGS, L"打开运行日志", STYLE_NORMAL, true}, {ACT_CLEAR_LOGS, L"清除运行日志", STYLE_NORMAL, true},
            {ACT_ACTION_LOG, L"打开操作日志", STYLE_NORMAL, true}, {ACT_CLEAR_ACTION_LOG, L"清除操作日志", STYLE_NORMAL, true},
            {ACT_STATE_DIR, L"打开状态目录", STYLE_NORMAL, true}, {ACT_COMMANDS, L"自定义命令文件夹", STYLE_NORMAL, true},
        }, C_CARD);
        const int bottom = buttonsY + bh + 20;
        Card(dc, Rc(x, top, w, bottom - top));
        TextL(dc, L"set.logsTitle", L"", L"日志与文件", Rc(x + 22, top + 18, w - 44, 24), C_TEXT, 16, true);
        for (int i = 0; i < 3; ++i) {
            const std::wstring size = i < 2 ? L"  （" + FileSizeText(paths[i].second) + L"）" : L"";
            Text(dc, paths[i].first, Rc(x + 22, top + 50 + i * 24, 80, 20), C_HINT, 12);
            Text(dc, paths[i].second + size, Rc(x + 104, top + 50 + i * 24, w - 126, 20), C_SUB, 12, false, DT_LEFT | DT_VCENTER | DT_SINGLELINE | DT_PATH_ELLIPSIS | DT_NOPREFIX);
            PlaceLabel(dc, L"set.path" + std::to_wstring(i), Rc(x + 22, top + 50 + i * 24, w - 44, 20), std::wstring(paths[i].first) + L" " + paths[i].second + size);
        }
        y = bottom + gap;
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
        TextL(dc, L"set.advTitle", L"", L"高级", Rc(x + 22, y + 18, w - 44, 24), C_TEXT, 16, true);
        for (int i = 0; i < 3; ++i) {
            const int ry = y + 50 + i * rowH;
            if (dc) FillRect(dc, Rc(x + 22, ry, w - 44, 1), C_LINE);
            Text(dc, rows[i].title, Rc(x + 22, ry + 12, w - 200, 22), C_TEXT, 14, true);
            Text(dc, rows[i].desc, Rc(x + 22, ry + 34, w - 200, 20), C_SUB, 12);
            PlaceLabel(dc, L"set.adv" + std::to_wstring(i), Rc(x + 22, ry + 12, w - 200, 42), std::wstring(rows[i].title) + L"：" + rows[i].desc);
            Place(dc, rows[i].action, Rc(x + w - 22 - 112, ry + 14, 112, 36), rows[i].button, STYLE_NORMAL, C_CARD, true, false,
                  std::wstring(rows[i].button) + L"（" + rows[i].title + L"）");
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
        case PAGE_CHAT: return BuildChat(dc, widthDip);
    }
    return 0;
}

// ---------------------------------------------------------------------------------------------
// Layout
// ---------------------------------------------------------------------------------------------
RECT SidebarStatusCard(int clientH) { return RECT{D(14), clientH - D(14 + 84), D(kSidebarW - 14), clientH - D(14)}; }
RECT StatusBarRect() { RECT client{}; GetClientRect(g_hwnd, &client); return RECT{D(kSidebarW), client.bottom - D(kStatusBarH), client.right, client.bottom}; }
void LayoutContent() {
    if (!g_content || g_inLayout) return;
    g_inLayout = true;
    for (int pass = 0; pass < 3; ++pass) {
        RECT client{}; GetClientRect(g_content, &client);
        const int widthDip = std::max(560, ToDip(client.right)), viewPx = client.bottom;
        for (auto& [id, c] : g_controls) if (c.parent == g_content) c.placed = false;
        for (auto& [key, l] : g_labels) if (l.parent == g_content) l.placed = false;
        g_contentOrder.clear();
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
    ApplyLabels(g_content);
    g_inLayout = false;
    InvalidateRect(g_content, nullptr, FALSE);
}
// Labels of the main window: header, sidebar status and status bar.
void UpdateMainLabels() {
    if (!g_hwnd) return;
    RECT client{}; GetClientRect(g_hwnd, &client);
    HWND saved = g_layoutParent; g_layoutParent = g_hwnd;
    const std::wstring machine = g_state.hostname.empty() ? MachineName() : g_state.hostname;
    PlaceLabel(nullptr, L"main.header", RECT{D(400), 0, client.right - D(24), D(kHeaderH)},
               L"电脑 " + machine + (g_state.version.empty() ? L"" : L"，版本 v" + g_state.version));
    const RECT card = SidebarStatusCard(client.bottom);
    PlaceLabel(nullptr, L"main.status", RECT{card.left + D(34), card.top + D(14), card.right - D(12), card.top + D(40)}, CurrentStatus().title);
    PlaceLabel(nullptr, L"main.time", RECT{card.left + D(16), card.top + D(46), card.right - D(12), card.top + D(70)}, StatusTimeText());
    const RECT bar = StatusBarRect();
    g_labels[L"main.notice"].placed = false;
    if (!g_notice.text.empty()) PlaceLabel(nullptr, L"main.notice", RECT{bar.left + D(32), bar.top, bar.right - D(200), bar.bottom}, L"提示：" + g_notice.text);
    g_labels[L"main.notice"].parent = g_hwnd;
    g_layoutParent = saved;
    ApplyLabels(g_hwnd);
}
void LayoutMain() {
    if (!g_hwnd) return;
    RECT client{}; GetClientRect(g_hwnd, &client);
    for (auto& [id, c] : g_controls) if (c.parent == g_hwnd) c.placed = false;
    g_navOrder.clear();
    g_layoutParent = g_hwnd;
    const struct { Action action; Page page; const wchar_t* label; } nav[4] = {
        {ACT_NAV_HOME, PAGE_HOME, L"设备总览"}, {ACT_NAV_CHAT, PAGE_CHAT, L"对话"},
        {ACT_NAV_ACCOUNTS, PAGE_ACCOUNTS, L"账号管理"}, {ACT_NAV_SETTINGS, PAGE_SETTINGS, L"设置"}};
    const int unread = ChatUnreadCount();
    for (int i = 0; i < 4; ++i) {
        RECT rc{D(12), D(kHeaderH + 16 + i * 52), D(kSidebarW - 12), D(kHeaderH + 16 + i * 52 + 46)};
        // The 对话 label carries its unread count, so the button repaints when it changes.
        std::wstring label = nav[i].label;
        if (nav[i].page == PAGE_CHAT && unread > 0) label += L"\t" + std::to_wstring(unread);
        Place(nullptr, nav[i].action, rc, label, STYLE_NAV, C_BG, true, g_page == nav[i].page,
              std::wstring(nav[i].label) + (nav[i].page == PAGE_CHAT && unread > 0 ? L"，" + std::to_wstring(unread) + L" 条未读" : L"")
              + (g_page == nav[i].page ? L"（当前页）" : L""));
    }
    ApplyControls(g_hwnd);
    UpdateMainLabels();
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
// Tab order over every button of the window, including content buttons scrolled out of view
// (they are hidden, so the dialog manager would skip them).
bool MoveFocus(bool backwards) {
    std::vector<int> order = g_navOrder; order.insert(order.end(), g_contentOrder.begin(), g_contentOrder.end());
    if (order.empty()) return false;
    const HWND focus = GetFocus(); int current = -1;
    for (size_t i = 0; i < order.size(); ++i) { auto it = g_controls.find(order[i]); if (it != g_controls.end() && it->second.hwnd == focus) current = static_cast<int>(i); }
    const int n = static_cast<int>(order.size());
    for (int step = 1; step <= n; ++step) {
        const int index = current < 0 ? (backwards ? n - step : step - 1) : ((current + (backwards ? -step : step)) % n + n) % n;
        auto it = g_controls.find(order[index]);
        if (it == g_controls.end() || !it->second.enabled || !it->second.placed) continue;
        if (it->second.parent == g_content) EnsureVisible(it->second.rect);
        if (it->second.hwnd && IsWindowVisible(it->second.hwnd)) { SetFocus(it->second.hwnd); return true; }
    }
    return true;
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
    Text(dc, CurrentStatus().title, RECT{card.left + D(34), card.top + D(14), card.right - D(12), card.top + D(40)}, C_TEXT, 13, true);
    Text(dc, StatusTimeText(), RECT{card.left + D(16), card.top + D(46), card.right - D(12), card.top + D(70)}, C_SUB, 12);
    // Status bar
    RECT bar{D(kSidebarW), height - D(kStatusBarH), width, height};
    FillRect(dc, bar, C_CARD); FillRect(dc, RECT{bar.left, bar.top, bar.right, bar.top + D(1)}, C_LINE);
    if (!g_notice.text.empty()) {
        const COLORREF c = g_notice.kind == NOTICE_SUCCESS ? C_GREEN : g_notice.kind == NOTICE_WARNING ? C_AMBER : g_notice.kind == NOTICE_ERROR ? C_RED : C_ACCENT;
        Circle(dc, bar.left + D(20), (bar.top + bar.bottom) / 2, D(8), c);
        Text(dc, g_notice.text, RECT{bar.left + D(32), bar.top, bar.right - D(200), bar.bottom}, c, 12, true);
    } else {
        Text(dc, L"Ctrl+1/2/3/4 切换页面  ·  F5 刷新", RECT{bar.left + D(16), bar.top, bar.right - D(200), bar.bottom}, C_HINT, 12);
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
            const Page page = c.action == ACT_NAV_HOME ? PAGE_HOME : c.action == ACT_NAV_ACCOUNTS ? PAGE_ACCOUNTS
                : c.action == ACT_NAV_CHAT ? PAGE_CHAT : PAGE_SETTINGS;
            const bool active = g_page == page;
            // "对话\t3": the name, then the unread count drawn as a red pill on the right.
            const size_t tab = c.label.find(L'\t');
            const std::wstring name = tab == std::wstring::npos ? c.label : c.label.substr(0, tab);
            const std::wstring count = tab == std::wstring::npos ? L"" : c.label.substr(tab + 1);
            if (active) RoundRectFill(dc, rc, Blend(C_ACCENT, C_BG, g_darkTheme ? 40 : 28), C_LINE, 10, 0);
            else if (hot) RoundRectFill(dc, rc, Blend(C_TEXT, C_BG, 14), C_LINE, 10, 0);
            if (active) RoundRectFill(dc, RECT{rc.left, rc.top + D(12), rc.left + D(3), rc.bottom - D(12)}, C_ACCENT, C_ACCENT, 2, 0);
            const COLORREF tint = active ? C_ACCENT : C_SUB;
            DrawNavIcon(dc, RECT{rc.left + D(12), rc.top, rc.left + D(40), rc.bottom}, page, tint);
            Text(dc, name, RECT{rc.left + D(48), rc.top, rc.right - D(8), rc.bottom}, active ? C_TEXT : C_SUB, 14, active);
            if (!count.empty()) {
                const std::wstring n = count.size() > 2 ? L"99+" : count;
                const int bw = std::max(D(22), TextWidthPx(dc, n, 11, true) + D(12)), cy = (rc.top + rc.bottom) / 2;
                RECT b{rc.right - D(12) - bw, cy - D(10), rc.right - D(12), cy + D(10)};
                RoundRectFill(dc, b, C_RED, C_RED, 10, 0);
                Text(dc, n, b, RGB(255, 255, 255), 11, true, DT_CENTER | DT_VCENTER | DT_SINGLELINE);
            }
            if (focused) {
                Gp gp(dc); Gdiplus::Pen pen(GpColor(C_ACCENT), static_cast<float>(D(2))); const float o = static_cast<float>(D(1));
                Gdiplus::GraphicsPath path; RoundPath(path, Gdiplus::RectF(rc.left + o, rc.top + o, rc.right - rc.left - 2 * o, rc.bottom - rc.top - 2 * o), static_cast<float>(D(10)));
                gp.g.DrawPath(&pen, &path);
            }
            return;
        }
        case STYLE_CHECK: {
            const int box = D(20), top = (rc.top + rc.bottom - box) / 2;
            RECT b{rc.left + D(1), top, rc.left + D(1) + box, top + box};
            if (c.selected) RoundRectFill(dc, b, C_PRIMARY, C_PRIMARY, 5, 0);
            else RoundRectFill(dc, b, C_CARD, hot ? C_ACCENT : C_HINT, 5);
            if (c.selected) {
                Gp gp(dc); Gdiplus::Pen pen(Gdiplus::Color(255, 255, 255, 255), static_cast<float>(D(2)));
                pen.SetStartCap(Gdiplus::LineCapRound); pen.SetEndCap(Gdiplus::LineCapRound); pen.SetLineJoin(Gdiplus::LineJoinRound);
                const float u = box / 20.0f;
                Gdiplus::PointF pts[3] = {{b.left + 5 * u, b.top + 10.5f * u}, {b.left + 8.5f * u, b.top + 14 * u}, {b.left + 15 * u, b.top + 6.5f * u}};
                gp.g.DrawLines(&pen, pts, 3);
            }
            Text(dc, c.label, RECT{rc.left + box + D(12), rc.top, rc.right, rc.bottom}, C_TEXT, 13);
            if (focused) {
                Gp gp(dc); Gdiplus::Pen pen(GpColor(C_ACCENT), static_cast<float>(D(2)));
                Gdiplus::GraphicsPath path; RoundPath(path, Gdiplus::RectF(b.left - 2.0f * D(1), b.top - 2.0f * D(1), box + 4.0f * D(1), box + 4.0f * D(1)), static_cast<float>(D(6)));
                gp.g.DrawPath(&pen, &path);
            }
            return;
        }
        case STYLE_CHAT_ROW:
            PaintChatRow(dc, rc, c, hot, focused);
            return;
        case STYLE_ADD_TILE: {
            const COLORREF tint = hot ? C_ACCENT : C_SUB;
            {
                Gp gp(dc);
                const float o = static_cast<float>(D(1));
                Gdiplus::GraphicsPath path; RoundPath(path, Gdiplus::RectF(rc.left + o, rc.top + o, rc.right - rc.left - 2 * o, rc.bottom - rc.top - 2 * o), static_cast<float>(D(12)));
                Gdiplus::SolidBrush brush(GpColor(hot ? Blend(C_ACCENT, C_BG, 18) : C_BG)); gp.g.FillPath(&brush, &path);
                Gdiplus::Pen pen(GpColor(hot ? C_ACCENT : C_HINT), static_cast<float>(D(1)) * 1.5f); pen.SetDashStyle(Gdiplus::DashStyleDash);
                gp.g.DrawPath(&pen, &path);
            }
            const int cx = (rc.left + rc.right) / 2, cy = (rc.top + rc.bottom) / 2 - D(16);
            Ring(dc, cx, cy, D(36), tint, static_cast<float>(D(2)));
            {
                Gp gp(dc); Gdiplus::Pen pen(GpColor(tint), static_cast<float>(D(2))); pen.SetStartCap(Gdiplus::LineCapRound); pen.SetEndCap(Gdiplus::LineCapRound);
                gp.g.DrawLine(&pen, static_cast<float>(cx - D(8)), static_cast<float>(cy), static_cast<float>(cx + D(8)), static_cast<float>(cy));
                gp.g.DrawLine(&pen, static_cast<float>(cx), static_cast<float>(cy - D(8)), static_cast<float>(cx), static_cast<float>(cy + D(8)));
            }
            Text(dc, c.label, RECT{rc.left, cy + D(24), rc.right, cy + D(48)}, hot ? C_ACCENT : C_TEXT, 14, true, DT_CENTER | DT_VCENTER | DT_SINGLELINE);
            Text(dc, L"用另一个 Muse 账号控制这台电脑", RECT{rc.left, cy + D(48), rc.right, cy + D(68)}, C_HINT, 12, false, DT_CENTER | DT_VCENTER | DT_SINGLELINE);
            if (focused) {
                Gp gp(dc); Gdiplus::Pen pen(GpColor(C_ACCENT), static_cast<float>(D(2))); const float o = static_cast<float>(D(2));
                Gdiplus::GraphicsPath path; RoundPath(path, Gdiplus::RectF(rc.left + o, rc.top + o, rc.right - rc.left - 2 * o, rc.bottom - rc.top - 2 * o), static_cast<float>(D(11)));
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
    if (g_hwnd) { RECT bar = StatusBarRect(); InvalidateRect(g_hwnd, &bar, FALSE); UpdateMainLabels(); }
}
// Reads the daemon pid from its diagnostics file; used between "stop" and "start" of a restart.
bool DaemonLooksStopped() {
    Json diagnostics;
    if (!ParseJsonFile(g_stateDir + L"\\daemon-status.json", diagnostics) || diagnostics.kind != Json::Object) return true;
    return !PidIsPython(static_cast<int>(JsonNumber(diagnostics.get(L"pid"), 0)));
}
struct JobStart { Action action; std::vector<std::wstring> commands; DWORD flags; bool hidden; };
DWORD WINAPI JobThread(LPVOID param) {
    std::unique_ptr<JobStart> job(static_cast<JobStart*>(param));
    auto* result = new JobResult{job->action, false, 0};
    for (size_t i = 0; i < job->commands.size(); ++i) {
        if (i > 0 && job->action == ACT_RESTART) {
            // Wait for the old daemon to exit (an elevated stop may still be waiting on UAC).
            for (int t = 0; t < 50 && !DaemonLooksStopped(); ++t) Sleep(400);
        }
        STARTUPINFOW si{}; si.cb = sizeof(si); PROCESS_INFORMATION pi{};
        if (job->hidden) { si.dwFlags = STARTF_USESHOWWINDOW; si.wShowWindow = SW_HIDE; }
        std::wstring cmd = job->commands[i];
        if (!CreateProcessW(nullptr, cmd.data(), nullptr, nullptr, FALSE, job->flags, nullptr, g_appDir.c_str(), &si, &pi)) { result->launched = false; break; }
        result->launched = true;
        WaitForSingleObject(pi.hProcess, INFINITE);
        GetExitCodeProcess(pi.hProcess, &result->exitCode);
        CloseHandle(pi.hThread); CloseHandle(pi.hProcess);
        if (result->exitCode == ERROR_CANCELLED) break;   // UAC cancelled: do not prompt again for the next step
    }
    if (!PostMessageW(g_hwnd, kJobMessage, 0, reinterpret_cast<LPARAM>(result))) delete result;
    return 0;
}
std::wstring ScriptCommand(const std::wstring& item, bool keepOpen) {
    std::wstring cmd = QuoteArg(PowerShellPath()) + L" -NoLogo -NoProfile -ExecutionPolicy Bypass" + (keepOpen ? L" -NoExit" : L"") + L" -File " + QuoteArg(g_psScript);
    if (!item.empty()) cmd += L" " + QuoteArg(item);
    return cmd;
}
// items: Muse-Gadget.ps1 arguments (named actions, not menu numbers) run one after another. console: show a console window.
bool RunScript(Action action, const std::vector<std::wstring>& items, bool console, bool keepOpen = false) {
    if (!Exists(g_psScript)) { SetNotice(L"找不到 Muse-Gadget.ps1，请确认它和本程序在同一目录。", NOTICE_ERROR); return false; }
    auto* job = new JobStart{action, {}, static_cast<DWORD>(console ? CREATE_NEW_CONSOLE : CREATE_NO_WINDOW), !console};
    for (const auto& item : items) job->commands.push_back(ScriptCommand(item, keepOpen));
    g_busy[static_cast<int>(action)] = true;
    HANDLE thread = CreateThread(nullptr, 0, JobThread, job, 0, nullptr);
    if (!thread) { delete job; g_busy.erase(static_cast<int>(action)); SetNotice(L"无法启动后台任务。", NOTICE_ERROR); return false; }
    CloseHandle(thread);
    LayoutContent();
    return true;
}
void AddPending(Action action, bool startTarget) {
    g_pending.erase(std::remove_if(g_pending.begin(), g_pending.end(), [action](const PendingOp& p) { return p.action == action; }), g_pending.end());
    g_pending.push_back(PendingOp{action, startTarget, GetTickCount64(), UnixNowSeconds()});
    g_fastPoll = true;
}
const wchar_t* ActionName(Action action) {
    switch (action) {
        case ACT_TOGGLE: return L"启停守护进程";
        case ACT_RESTART: return L"重启守护进程";
        case ACT_AUTOSTART: return L"安装登录自启";
        case ACT_AUTOSTART_ADMIN: return L"以管理员安装登录自启";
        case ACT_REMOVE_AUTOSTART: return L"卸载登录自启";
        case ACT_RDP: return L"切换本机控制台";
        default: return L"操作";
    }
}
bool DaemonBusy() { return FindPending(ACT_TOGGLE) || FindPending(ACT_RESTART) || g_busy.count(ACT_TOGGLE) || g_busy.count(ACT_RESTART); }
void StartDaemon() {
    if (DaemonBusy()) return;
    if (g_state.accounts.empty()) { SetNotice(L"还没有配对的账号，请先在账号管理里配对。", NOTICE_WARNING); return; }
    if (RunScript(ACT_TOGGLE, {L"daemon-start"}, false)) AddPending(ACT_TOGGLE, true);
    LayoutMain();
}
// Applies a configuration change: restart when running, start when stopped (if asked).
void RestartDaemon(bool startIfStopped = true) {
    if (DaemonBusy()) return;
    if (!g_state.running) { if (startIfStopped) StartDaemon(); return; }
    if (RunScript(ACT_RESTART, {L"daemon-stop", L"daemon-start"}, false)) AddPending(ACT_RESTART, true);
    LayoutMain();
}
void ToggleDaemon() {
    if (DaemonBusy()) return;
    if (g_state.running) {
        if (MessageBoxW(g_hwnd, L"停止守护进程会中断这台电脑与 Muse 的连接和远程控制。\n\n仍要停止吗？",
                        L"确认停止守护进程", MB_ICONWARNING | MB_YESNO | MB_DEFBUTTON2) != IDYES) return;
        if (RunScript(ACT_TOGGLE, {L"daemon-stop"}, false)) AddPending(ACT_TOGGLE, false);
        LayoutMain();
    } else {
        StartDaemon();
    }
}
bool WriteUtf8File(const std::wstring& path, const std::wstring& text) {
    const int bytes = WideCharToMultiByte(CP_UTF8, 0, text.data(), static_cast<int>(text.size()), nullptr, 0, nullptr, nullptr);
    std::string utf8(static_cast<size_t>(std::max(0, bytes)), '\0');
    if (bytes > 0) WideCharToMultiByte(CP_UTF8, 0, text.data(), static_cast<int>(text.size()), utf8.data(), bytes, nullptr, nullptr);
    const std::wstring temporary = path + L".tmp";
    HANDLE file = CreateFileW(temporary.c_str(), GENERIC_WRITE, 0, nullptr, CREATE_ALWAYS, FILE_ATTRIBUTE_NORMAL, nullptr);
    if (file == INVALID_HANDLE_VALUE) return false;
    DWORD written = 0; const bool ok = WriteFile(file, utf8.data(), static_cast<DWORD>(utf8.size()), &written, nullptr) && written == utf8.size();
    CloseHandle(file);
    if (!ok) { DeleteFileW(temporary.c_str()); return false; }
    return MoveFileExW(temporary.c_str(), path.c_str(), MOVEFILE_REPLACE_EXISTING | MOVEFILE_WRITE_THROUGH) != FALSE;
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
// Empties a log in place. The daemon keeps windaemon.log open in append mode, so truncating
// (instead of deleting) lets it keep writing to the same file. Rotated copies are removed.
void ClearLog(const std::wstring& path, const std::vector<std::wstring>& rotated, const wchar_t* name) {
    std::wstring question = std::wstring(L"清空") + name + L"？\n\n" + path + L"\n\n已有的记录会被删除，之后的新记录照常写入。";
    if (MessageBoxW(g_hwnd, question.c_str(), (std::wstring(L"清除") + name).c_str(), MB_ICONQUESTION | MB_YESNO | MB_DEFBUTTON2) != IDYES) return;
    bool ok = true;
    HANDLE file = CreateFileW(path.c_str(), GENERIC_WRITE, FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE, nullptr, OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, nullptr);
    if (file != INVALID_HANDLE_VALUE) {
        LARGE_INTEGER zero{}; ok = SetFilePointerEx(file, zero, nullptr, FILE_BEGIN) && SetEndOfFile(file);
        CloseHandle(file);
    } else if (GetLastError() != ERROR_FILE_NOT_FOUND) ok = false;
    for (const auto& extra : rotated) if (Exists(extra) && !DeleteFileW(extra.c_str())) ok = false;
    SetNotice(ok ? std::wstring(name) + L"已清除。" : std::wstring(name) + L"没有完全清除：文件可能被其他程序占用。", ok ? NOTICE_SUCCESS : NOTICE_WARNING);
    LayoutContent();
}
// AI 对话: delete ai-chat.json; the daemon starts a new one with the next message.
void ClearAiChat() {
    const std::wstring path = g_stateDir + L"\\ai-chat.json";
    const std::wstring question = L"清空 AI 对话？\n\n本机保存的 " + std::to_wstring(g_state.chat.size()) + L" 条账号间消息会被删除，不影响账号和配对。";
    if (MessageBoxW(g_hwnd, question.c_str(), L"清空 AI 对话", MB_ICONQUESTION | MB_YESNO | MB_DEFBUTTON2) != IDYES) return;
    const bool ok = DeleteFileW(path.c_str()) || GetLastError() == ERROR_FILE_NOT_FOUND;
    if (ok) { g_state.chat.clear(); g_chatOpen.clear(); g_chatFilter.clear(); g_scrollPx = 0; }
    SetNotice(ok ? L"AI 对话已清空。" : L"没有清空：文件可能被占用，稍后再试。", ok ? NOTICE_SUCCESS : NOTICE_WARNING);
    LayoutMain(); RequestRefresh();
}
void OpenFolder(const std::wstring& path) {
    CreateDirectoryW(path.c_str(), nullptr);
    if (reinterpret_cast<INT_PTR>(ShellExecuteW(g_hwnd, L"open", L"explorer.exe", QuoteArg(path).c_str(), g_appDir.c_str(), SW_SHOWNORMAL)) <= 32)
        SetNotice(L"无法打开文件夹：" + path, NOTICE_ERROR);
}
void ShowPanel() {
    if (!g_hwnd) return;
    if (g_dialog && g_dialog->hwnd) { SetForegroundWindow(g_dialog->hwnd); return; }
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

// ---------------------------------------------------------------------------------------------
// In-window forms: configuration that used to need a console window
// ---------------------------------------------------------------------------------------------
constexpr int kDialogW = 540, kDialogPad = 24;
constexpr int kDialogIntroId = 3990, kDialogErrorId = 3991, kDialogLogId = 3992, kDialogStatusId = 3993, kDialogLabelBase = 4000, kDialogFieldBase = 4100;
HBRUSH g_dialogBgBrush = nullptr, g_dialogCardBrush = nullptr;

int MeasureWrapped(const std::wstring& text, int widthPx, int size) {
    if (text.empty()) return 0;
    HDC dc = GetDC(nullptr); HGDIOBJ old = SelectObject(dc, Font(size));
    RECT rc{0, 0, widthPx, 0}; DrawTextW(dc, text.c_str(), static_cast<int>(text.size()), &rc, DT_CALCRECT | DT_WORDBREAK | DT_NOPREFIX);
    SelectObject(dc, old); ReleaseDC(nullptr, dc);
    return rc.bottom;
}
int FieldControlHeight(const Field& f) {
    switch (f.kind) {
        case FIELD_MULTILINE: return 120;
        case FIELD_LOG: return 260;
        case FIELD_CHECK: return 30;
        case FIELD_NOTE: return 0;
        default: return 36;
    }
}
void SetCue(HWND edit, const std::wstring& cue) { if (!cue.empty()) SendMessageW(edit, 0x1501 /* EM_SETCUEBANNER */, TRUE, reinterpret_cast<LPARAM>(cue.c_str())); }
std::wstring WindowText(HWND hwnd) {
    const int length = GetWindowTextLengthW(hwnd); std::wstring text(static_cast<size_t>(std::max(0, length)) + 1, L'\0');
    GetWindowTextW(hwnd, text.data(), length + 1); text.resize(static_cast<size_t>(std::max(0, length))); return text;
}
bool FieldHidden(const DialogState& ds, const Field& f);
void PlaceDialogButtons(DialogState& ds) {
    RECT client{}; GetClientRect(ds.hwnd, &client);
    HWND saved = g_layoutParent; g_layoutParent = ds.hwnd;
    for (auto& [id, c] : g_controls) if (c.parent == ds.hwnd) c.placed = false;
    const int by = ToDip(client.bottom) - kDialogPad - 38;
    int right = kDialogW - kDialogPad;
    const int cancelW = std::max(96, ToDip(TextWidthPx(nullptr, ds.cancelLabel, 13, true)) + 36);
    Place(nullptr, ACT_DLG_CANCEL, RECT{D(right - cancelW), D(by), D(right), D(by + 38)}, ds.cancelLabel, STYLE_NORMAL, C_BG);
    right -= cancelW + 10;
    if (!ds.okLabel.empty()) {
        const int okW = std::max(96, ToDip(TextWidthPx(nullptr, ds.okLabel, 13, true)) + 36);
        Place(nullptr, ACT_DLG_OK, RECT{D(right - okW), D(by), D(right), D(by + 38)}, ds.okLabel, STYLE_PRIMARY, C_BG, ds.okEnabled);
    }
    if (!ds.extraLabel.empty()) {
        const int w = std::max(96, ToDip(TextWidthPx(nullptr, ds.extraLabel, 13, true)) + 36);
        Place(nullptr, ACT_DLG_EXTRA, RECT{D(kDialogPad), D(by), D(kDialogPad + w), D(by + 38)}, ds.extraLabel, STYLE_PRIMARY, C_BG, ds.extraEnabled);
    }
    const int tabCount = static_cast<int>(ds.tabs.size());
    ds.tabMarks.assign(ds.tabs.size(), false);
    for (int i = 0; i < tabCount; ++i) {
        const int gapPx = D(8), span = ds.tabsRect.right - ds.tabsRect.left;
        const int tw = (span - gapPx * (tabCount - 1)) / tabCount;
        const RECT rc{ds.tabsRect.left + i * (tw + gapPx), ds.tabsRect.top, ds.tabsRect.left + i * (tw + gapPx) + tw, ds.tabsRect.bottom};
        const bool filled = ds.tabFilled && ds.tabFilled(ds, i);
        ds.tabMarks[static_cast<size_t>(i)] = filled;
        const std::wstring& name = ds.tabs[static_cast<size_t>(i)];
        Place(nullptr, static_cast<Action>(ACT_DLG_TAB_0 + i), rc, filled ? name + L"  \u25CF" : name, STYLE_SEGMENT, C_BG, true, ds.tab == i,
              name + (filled ? L"（已设置）" : L"（未设置）") + (ds.tab == i ? L"，已选" : L""));
    }
    for (size_t i = 0; i < ds.fields.size() && i < 16; ++i) {
        Field& f = ds.fields[i]; if (f.kind != FIELD_BUTTON || FieldHidden(ds, f)) continue;
        Place(nullptr, static_cast<Action>(ACT_DLG_BUTTON_0 + static_cast<int>(i)), f.rect, f.label, STYLE_NORMAL, C_BG);
    }
    for (size_t i = 0; i < ds.fields.size(); ++i) {
        Field& f = ds.fields[i]; if (f.kind != FIELD_CHECK) continue;
        Place(nullptr, static_cast<Action>(ACT_DLG_CHECK_0 + static_cast<int>(i)), f.rect, f.label, STYLE_CHECK, C_BG, true, f.checked,
              f.label + (f.checked ? L"（已勾选）" : L"（未勾选）"));
    }
    g_layoutParent = saved;
    ApplyControls(ds.hwnd);
}
// Lays out (and on the first call creates) the dialog's controls. Returns the client height in DIPs.
int LayoutDialog(DialogState& ds, bool create) {
    const int innerW = kDialogW - kDialogPad * 2;
    int y = kDialogPad;
    auto make = [&](const wchar_t* cls, const std::wstring& text, DWORD style, int id, RECT rc) {
        HWND h = CreateWindowExW(0, cls, text.c_str(), WS_CHILD | WS_VISIBLE | style, rc.left, rc.top, rc.right - rc.left, rc.bottom - rc.top,
                                 ds.hwnd, reinterpret_cast<HMENU>(static_cast<INT_PTR>(id)), g_instance, nullptr);
        if (h) SendMessageW(h, WM_SETFONT, reinterpret_cast<WPARAM>(Font(13)), FALSE);
        return h;
    };
    if (!ds.intro.empty()) {
        const int h = ToDip(MeasureWrapped(ds.intro, D(innerW), 13)) + 4;
        if (create) ds.introHwnd = make(L"STATIC", ds.intro, SS_LEFT | SS_NOPREFIX, kDialogIntroId, RECT{D(kDialogPad), D(y), D(kDialogPad + innerW), D(y + h)});
        y += h + 16;
    }
    if (!ds.tabs.empty()) {
        ds.tabsRect = RECT{D(kDialogPad), D(y), D(kDialogPad + innerW), D(y + 36)};
        y += 36 + 18;
    }
    // Tabbed fields (contiguous, grouped by Field::tab) share one area: each tab's group starts at
    // the same y, and the form is as tall as its tallest group.
    int groupTop = -1, groupBottom = 0, groupTab = -1;
    for (size_t i = 0; i < ds.fields.size(); ++i) {
        Field& f = ds.fields[i];
        groupBottom = std::max(groupBottom, y);
        if (f.tab >= 0) {
            if (groupTop < 0) groupTop = y;
            if (f.tab != groupTab) { groupTab = f.tab; y = groupTop; }
        } else if (groupTop >= 0) {
            y = groupBottom; groupTop = -1; groupTab = -1;
        }
        if (f.kind == FIELD_NOTE) {
            const int h = std::max(f.minHeight, ToDip(MeasureWrapped(f.label, D(innerW), 12)) + 4);
            if (create) f.labelHwnd = make(L"STATIC", f.label, SS_LEFT | SS_NOPREFIX, kDialogLabelBase + static_cast<int>(i), RECT{D(kDialogPad), D(y), D(kDialogPad + innerW), D(y + h)});
            y += h + 14; continue;
        }
        if (f.kind == FIELD_CHECK) {
            f.rect = RECT{D(kDialogPad), D(y), D(kDialogPad + innerW), D(y + 30)};
            y += 30 + 14; continue;
        }
        if (f.kind == FIELD_BUTTON) {  // left-aligned, as wide as its label
            const int w = std::min(innerW, std::max(96, ToDip(TextWidthPx(nullptr, f.label, 13, true)) + 36));
            f.rect = RECT{D(kDialogPad), D(y), D(kDialogPad + w), D(y + 36)};
            y += 36 + 14; continue;
        }
        if (!f.label.empty()) {
            if (create) f.labelHwnd = make(L"STATIC", f.label, SS_LEFT | SS_NOPREFIX, kDialogLabelBase + static_cast<int>(i), RECT{D(kDialogPad), D(y), D(kDialogPad + innerW), D(y + 20)});
            y += 24;
        }
        const int h = FieldControlHeight(f);
        f.rect = RECT{D(kDialogPad), D(y), D(kDialogPad + innerW), D(y + h)};
        if (create) {
            const int id = kDialogFieldBase + static_cast<int>(i);
            if (f.kind == FIELD_COMBO) {
                f.hwnd = make(L"COMBOBOX", L"", WS_TABSTOP | WS_VSCROLL | CBS_DROPDOWNLIST, id, RECT{f.rect.left, f.rect.top, f.rect.right, f.rect.top + D(240)});
                for (const auto& option : f.options) SendMessageW(f.hwnd, CB_ADDSTRING, 0, reinterpret_cast<LPARAM>(option.c_str()));
                SendMessageW(f.hwnd, CB_SETCURSEL, static_cast<WPARAM>(f.selected), 0);
                SendMessageW(f.hwnd, CB_SETITEMHEIGHT, static_cast<WPARAM>(-1), D(28));
            } else {
                DWORD style = WS_TABSTOP;
                if (f.kind == FIELD_PASSWORD) style |= ES_PASSWORD | ES_AUTOHSCROLL;
                else if (f.kind == FIELD_TEXT) style |= ES_AUTOHSCROLL;
                else style |= ES_MULTILINE | ES_WANTRETURN | ES_AUTOVSCROLL | WS_VSCROLL | (f.kind == FIELD_LOG ? ES_READONLY : 0);
                const int inset = D(10), textH = D(20);
                RECT er = f.kind == FIELD_MULTILINE || f.kind == FIELD_LOG
                    ? RECT{f.rect.left + D(8), f.rect.top + D(6), f.rect.right - D(4), f.rect.bottom - D(6)}
                    : RECT{f.rect.left + inset, f.rect.top + (D(h) - textH) / 2, f.rect.right - inset, f.rect.top + (D(h) - textH) / 2 + textH};
                f.hwnd = make(L"EDIT", f.value, style, f.kind == FIELD_LOG ? kDialogLogId : id, er);
                if (f.kind == FIELD_LOG) SendMessageW(f.hwnd, EM_SETLIMITTEXT, 0, 0);
                SetCue(f.hwnd, f.hint);
            }
            static auto setTheme = LoadProc<SetWindowThemeFn>(L"uxtheme.dll", "SetWindowTheme");
            if (setTheme && f.hwnd) setTheme(f.hwnd, g_darkTheme ? (f.kind == FIELD_COMBO ? L"DarkMode_CFD" : L"DarkMode_Explorer") : L"Explorer", nullptr);
        }
        y += h + 14;
    }
    y = std::max(y, groupBottom);
    if (create) ds.statusHwnd = make(L"STATIC", L"", SS_LEFT | SS_NOPREFIX, kDialogStatusId, RECT{D(kDialogPad), D(y), D(kDialogPad + innerW), D(y + 22)});
    if (create) ds.errorHwnd = make(L"STATIC", L"", SS_LEFT | SS_NOPREFIX, kDialogErrorId, RECT{D(kDialogPad), D(y + 22), D(kDialogPad + innerW), D(y + 88)});
    y += 88 + 8;
    return y + 38 + kDialogPad;
}
void SetDialogError(DialogState& ds, const std::wstring& text) { if (ds.errorHwnd) { SetWindowTextW(ds.errorHwnd, text.c_str()); InvalidateRect(ds.errorHwnd, nullptr, TRUE); } }
void SetDialogStatus(DialogState& ds, const std::wstring& text) { if (ds.statusHwnd) { SetWindowTextW(ds.statusHwnd, text.c_str()); InvalidateRect(ds.statusHwnd, nullptr, TRUE); } }
bool FieldHidden(const DialogState& ds, const Field& f) { return !ds.tabs.empty() && f.tab >= 0 && f.tab != ds.tab; }
// Shows the selected tab's fields and hides the others' (hidden edits keep their text and are saved).
void ShowDialogTab(DialogState& ds) {
    for (auto& f : ds.fields) {
        if (f.tab < 0) continue;
        const int show = FieldHidden(ds, f) ? SW_HIDE : SW_SHOW;
        if (f.hwnd) ShowWindow(f.hwnd, show);
        if (f.labelHwnd) ShowWindow(f.labelHwnd, show);
    }
    if (ds.hwnd) InvalidateRect(ds.hwnd, nullptr, FALSE);
}
void ReadDialogValues(DialogState& ds) {
    for (auto& f : ds.fields) {
        if (!f.hwnd) continue;
        if (f.kind == FIELD_COMBO) f.selected = static_cast<int>(SendMessageW(f.hwnd, CB_GETCURSEL, 0, 0));
        else if (f.kind != FIELD_LOG) f.value = WindowText(f.hwnd);
    }
}
void AppendLog(DialogState& ds, const std::wstring& text) {
    HWND log = nullptr; for (auto& f : ds.fields) if (f.kind == FIELD_LOG) log = f.hwnd;
    if (!log) return;
    std::wstring normalized; normalized.reserve(text.size() + 16);
    for (wchar_t c : text) { if (c == L'\r') continue; if (c == L'\n') normalized += L"\r\n"; else normalized.push_back(c); }
    const int length = GetWindowTextLengthW(log);
    SendMessageW(log, EM_SETSEL, static_cast<WPARAM>(length), static_cast<LPARAM>(length));
    SendMessageW(log, EM_REPLACESEL, FALSE, reinterpret_cast<LPARAM>(normalized.c_str()));
    SendMessageW(log, EM_SCROLLCARET, 0, 0);
}
void DialogCommand(DialogState& ds, Action action) {
    const int code = static_cast<int>(action);
    if (code >= ACT_DLG_CHECK_0 && code < ACT_DLG_CHECK_0 + 16) {
        const size_t i = static_cast<size_t>(code - ACT_DLG_CHECK_0);
        if (i < ds.fields.size()) { ds.fields[i].checked = !ds.fields[i].checked; PlaceDialogButtons(ds); }
        return;
    }
    if (code >= ACT_DLG_BUTTON_0 && code < ACT_DLG_BUTTON_0 + 16) {
        const size_t i = static_cast<size_t>(code - ACT_DLG_BUTTON_0);
        if (i < ds.fields.size() && ds.fields[i].onClick) ds.fields[i].onClick(ds);
        return;
    }
    if (code >= ACT_DLG_TAB_0 && code < ACT_DLG_TAB_0 + static_cast<int>(ds.tabs.size())) {
        ds.tab = code - ACT_DLG_TAB_0;
        ShowDialogTab(ds);
        PlaceDialogButtons(ds);
        return;
    }
    if (action == ACT_DLG_OK) {
        ReadDialogValues(ds);
        const std::wstring error = ds.onOk ? ds.onOk(ds) : L"";
        if (!error.empty()) { SetDialogError(ds, error); MessageBeep(MB_ICONWARNING); return; }
        if (!ds.keepOpenOnOk) { ds.accepted = true; ds.done = true; }
        return;
    }
    if (action == ACT_DLG_EXTRA) { if (ds.onExtra) ds.onExtra(ds); return; }
    if (action == ACT_DLG_CANCEL) {
        if (ds.onCancel && !ds.onCancel(ds)) return;
        ds.done = true;
    }
}
LRESULT CALLBACK DialogProc(HWND hwnd, UINT msg, WPARAM wp, LPARAM lp) {
    DialogState* ds = g_dialog && g_dialog->hwnd == hwnd ? g_dialog : nullptr;
    switch (msg) {
        case WM_ERASEBKGND: return 1;
        case WM_PAINT:
            Buffered(hwnd, [ds](HDC dc, int w, int h) {
                FillRect(dc, RECT{0, 0, w, h}, C_BG);
                if (!ds) return;
                const HWND focus = GetFocus();
                for (const auto& f : ds->fields) {
                    if (f.kind != FIELD_TEXT && f.kind != FIELD_PASSWORD && f.kind != FIELD_MULTILINE && f.kind != FIELD_LOG) continue;
                    if (FieldHidden(*ds, f)) continue;
                    const bool focused = f.hwnd && focus == f.hwnd;
                    RoundRectFill(dc, f.rect, C_CARD, focused ? C_ACCENT : C_LINE, 8);
                    if (focused) RoundRectFill(dc, RECT{f.rect.left + D(8), f.rect.bottom - D(2), f.rect.right - D(8), f.rect.bottom}, C_ACCENT, C_ACCENT, 1, 0);
                }
            });
            return 0;
        case WM_CTLCOLORSTATIC: case WM_CTLCOLOREDIT: case WM_CTLCOLORLISTBOX: {
            HDC dc = reinterpret_cast<HDC>(wp); const int id = GetDlgCtrlID(reinterpret_cast<HWND>(lp));
            const bool onCard = msg != WM_CTLCOLORSTATIC || id == kDialogLogId || (id >= kDialogFieldBase && id < kDialogFieldBase + 64);
            COLORREF text = C_TEXT;
            if (id == kDialogErrorId) text = C_RED;
            else if (id == kDialogStatusId) text = C_ACCENT;
            else if (id >= kDialogLabelBase && id < kDialogFieldBase) text = C_SUB;
            SetTextColor(dc, text); SetBkColor(dc, onCard ? C_CARD : C_BG);
            return reinterpret_cast<LRESULT>(onCard ? g_dialogCardBrush : g_dialogBgBrush);
        }
        case WM_DRAWITEM: if (HandleDrawItem(reinterpret_cast<const DRAWITEMSTRUCT*>(lp))) return TRUE; break;
        case WM_COMMAND:
            if (!ds) break;
            if (HIWORD(wp) == BN_CLICKED && LOWORD(wp) >= kControlBase && LOWORD(wp) < kDialogIntroId) { DialogCommand(*ds, static_cast<Action>(LOWORD(wp) - kControlBase)); return 0; }
            if (LOWORD(wp) == IDOK && HIWORD(wp) == 0) {
                // Enter: the dialog's default action, unless typing in a multi-line box.
                if (!ds->okLabel.empty() && ds->okEnabled) DialogCommand(*ds, ACT_DLG_OK);
                return 0;
            }
            if (LOWORD(wp) == IDCANCEL) { DialogCommand(*ds, ACT_DLG_CANCEL); return 0; }
            if (HIWORD(wp) == EN_SETFOCUS || HIWORD(wp) == EN_KILLFOCUS) InvalidateRect(hwnd, nullptr, FALSE);
            if (HIWORD(wp) == EN_CHANGE && ds->tabFilled && !ds->tabs.empty()) {
                // Re-place the tabs only when a marker flips, not on every keystroke.
                for (size_t i = 0; i < ds->tabs.size(); ++i)
                    if (i >= ds->tabMarks.size() || ds->tabFilled(*ds, static_cast<int>(i)) != ds->tabMarks[i]) { PlaceDialogButtons(*ds); break; }
            }
            break;
        case WM_CLOSE: if (ds) DialogCommand(*ds, ACT_DLG_CANCEL); return 0;
        case kDialogOutput: {
            std::unique_ptr<std::wstring> text(reinterpret_cast<std::wstring*>(lp));
            if (ds) { AppendLog(*ds, *text); if (ds->onOutput) ds->onOutput(*ds, *text); }
            return 0;
        }
        case kDialogFinished: if (ds && ds->onFinished) ds->onFinished(*ds, static_cast<DWORD>(wp), lp != 0); return 0;
        case kDialogEvent: if (ds && ds->onEvent) ds->onEvent(*ds, wp, lp); return 0;
        case WM_TIMER: if (wp == kDialogTimer && ds && ds->onTimer && !ds->done) ds->onTimer(*ds); return 0;
        default: break;
    }
    return DefWindowProcW(hwnd, msg, wp, lp);
}
// Runs a modal form over the main window. Returns true when the user confirmed it.
bool RunDialog(DialogState& ds) {
    if (g_dialog) return false;
    g_dialogBgBrush = CreateSolidBrush(C_BG); g_dialogCardBrush = CreateSolidBrush(C_CARD);
    const DWORD style = WS_POPUP | WS_CAPTION | WS_SYSMENU | WS_CLIPCHILDREN, exStyle = WS_EX_DLGMODALFRAME | WS_EX_CONTROLPARENT;
    g_dialog = &ds;
    ds.hwnd = CreateWindowExW(exStyle, kDialogClassName, ds.title.c_str(), style, 0, 0, 100, 100, g_hwnd, nullptr, g_instance, nullptr);
    if (!ds.hwnd) { g_dialog = nullptr; DeleteObject(g_dialogBgBrush); DeleteObject(g_dialogCardBrush); return false; }
    static auto dwmSet = LoadProc<DwmSetAttributeFn>(L"dwmapi.dll", "DwmSetWindowAttribute");
    if (dwmSet) { BOOL dark = g_darkTheme ? TRUE : FALSE; if (FAILED(dwmSet(ds.hwnd, 20, &dark, sizeof(dark)))) dwmSet(ds.hwnd, 19, &dark, sizeof(dark)); }
    const int heightDip = LayoutDialog(ds, false);
    RECT frame{0, 0, D(kDialogW), D(heightDip)};
    if (auto adjust = LoadProc<AdjustRectForDpiFn>(L"user32.dll", "AdjustWindowRectExForDpi")) adjust(&frame, style, FALSE, exStyle, static_cast<UINT>(g_dpi));
    else AdjustWindowRectEx(&frame, style, FALSE, exStyle);
    RECT owner{}; GetWindowRect(g_hwnd, &owner);
    if (!IsWindowVisible(g_hwnd) || IsIconic(g_hwnd)) { MONITORINFO mi{}; mi.cbSize = sizeof(mi); GetMonitorInfoW(MonitorFromWindow(g_hwnd, MONITOR_DEFAULTTOPRIMARY), &mi); owner = mi.rcWork; }
    const int fw = frame.right - frame.left, fh = frame.bottom - frame.top;
    SetWindowPos(ds.hwnd, nullptr, owner.left + (owner.right - owner.left - fw) / 2, owner.top + (owner.bottom - owner.top - fh) / 2, fw, fh, SWP_NOZORDER | SWP_NOACTIVATE);
    LayoutDialog(ds, true);
    ShowDialogTab(ds);
    PlaceDialogButtons(ds);
    EnableWindow(g_hwnd, FALSE);
    ShowWindow(ds.hwnd, SW_SHOW); SetForegroundWindow(ds.hwnd);
    for (auto& f : ds.fields) if (f.hwnd && f.kind != FIELD_LOG && !FieldHidden(ds, f)) { SetFocus(f.hwnd); if (f.kind != FIELD_COMBO) SendMessageW(f.hwnd, EM_SETSEL, 0, -1); break; }
    if (ds.onShown) ds.onShown(ds);
    if (ds.onTimer) SetTimer(ds.hwnd, kDialogTimer, 1500, nullptr);
    MSG msg{}; bool quit = false;
    while (!ds.done) {
        const BOOL got = GetMessageW(&msg, nullptr, 0, 0);
        if (got <= 0) { quit = true; break; }
        if (!IsDialogMessageW(ds.hwnd, &msg)) { TranslateMessage(&msg); DispatchMessageW(&msg); }
    }
    if (ds.onTimer) KillTimer(ds.hwnd, kDialogTimer);
    EnableWindow(g_hwnd, TRUE);
    ForgetControls(ds.hwnd);
    DestroyWindow(ds.hwnd); ds.hwnd = nullptr; g_dialog = nullptr;
    DeleteObject(g_dialogBgBrush); DeleteObject(g_dialogCardBrush); g_dialogBgBrush = g_dialogCardBrush = nullptr;
    FreeRetiredFonts();  // fonts retired by a DPI change while the dialog was open
    if (IsWindowVisible(g_hwnd)) SetForegroundWindow(g_hwnd);
    if (quit) PostQuitMessage(static_cast<int>(msg.wParam));
    return ds.accepted;
}

// --- Validation helpers ---------------------------------------------------------------------
bool ValidAccountName(const std::wstring& s) {
    if (s.empty() || s.size() > 32 || s == L"main") return false;
    for (wchar_t c : s) if (!(iswalnum(c) && c < 128) && c != L'-' && c != L'_') return false;
    return true;
}
bool ValidToken(const std::wstring& s) {
    if (s.size() != 48 || s.compare(0, 5, L"mgst_") != 0) return false;
    for (size_t i = 5; i < s.size(); ++i) { wchar_t c = s[i]; if (!((c < 128 && iswalnum(c)) || c == L'_' || c == L'-')) return false; }
    return true;
}
std::wstring Trim(std::wstring s) {
    while (!s.empty() && iswspace(s.back())) s.pop_back();
    size_t start = 0; while (start < s.size() && iswspace(s[start])) ++start;
    return s.substr(start);
}
std::wstring JsonEscape(const std::wstring& s) {
    std::wstring out;
    for (wchar_t c : s) {
        if (c == L'"' || c == L'\\') { out.push_back(L'\\'); out.push_back(c); }
        else if (c < 0x20) { wchar_t buffer[8]; std::swprintf(buffer, 8, L"\\u%04x", static_cast<unsigned>(c)); out += buffer; }
        else out.push_back(c);
    }
    return out;
}

// --- Primary account ------------------------------------------------------------------------
void EditPrimaryAccount() {
    if (g_state.accounts.size() < 2) { SetNotice(L"只有一个账号时不需要设置主账号。", NOTICE_INFO); return; }
    DialogState ds; ds.title = L"设置主账号"; ds.okLabel = L"保存";
    ds.intro = L"主账号可以随时取得这台电脑的键鼠控制权。保存后几秒内生效，不需要重启守护进程。";
    Field combo; combo.kind = FIELD_COMBO; combo.label = L"主账号";
    std::vector<std::wstring> ids;  // primary.txt takes the id; the picker shows the label
    for (size_t i = 0; i < g_state.accounts.size(); ++i) { combo.options.push_back(g_state.accounts[i].Choice()); ids.push_back(g_state.accounts[i].name); if (g_state.accounts[i].primary) combo.selected = static_cast<int>(i); }
    ds.fields.push_back(combo);
    ds.onOk = [&ids](DialogState& d) -> std::wstring {
        const Field& f = d.fields[0];
        if (f.selected < 0 || f.selected >= static_cast<int>(ids.size())) return L"请选择一个账号。";
        CreateDirectoryW(g_stateDir.c_str(), nullptr);
        if (!WriteUtf8File(g_stateDir + L"\\primary.txt", ids[static_cast<size_t>(f.selected)] + L"\n")) return L"无法写入 primary.txt。";
        return L"";
    };
    if (RunDialog(ds)) { SetNotice(L"主账号已改为 " + ds.fields[0].options[static_cast<size_t>(ds.fields[0].selected)] + L"，几秒内生效。", NOTICE_SUCCESS); RequestRefresh(); }
}

// --- Account notes --------------------------------------------------------------------------
// notes.json in the state dir maps an account id to the owner's note ({"main": "书房那台"}), shown
// beside the account's name. The name itself is the Muse's (config.display_names) and the id never
// changes. The daemon rereads the file every 2 s, so no restart.
constexpr size_t kMaxNote = 32;
std::wstring SaveAccountNote(const std::wstring& id, const std::wstring& note) {
    Json current; std::map<std::wstring, std::wstring> notes;
    if (ParseJsonFile(g_stateDir + L"\\notes.json", current) && current.kind == Json::Object)
        for (const auto& item : current.object) if (item.second.kind == Json::String && !item.second.string.empty()) notes[item.first] = item.second.string;
    if (note.empty()) notes.erase(id); else notes[id] = note;
    std::wstring json = L"{"; bool first = true;
    for (const auto& item : notes) { json += (first ? L"" : L",") + std::wstring(L"\"") + JsonEscape(item.first) + L"\":\"" + JsonEscape(item.second) + L"\""; first = false; }
    json += L"}\n";
    CreateDirectoryW(g_stateDir.c_str(), nullptr);
    return WriteUtf8File(g_stateDir + L"\\notes.json", json) ? L"" : L"无法写入 notes.json。";
}
// Saves one option in options.json, keeping the others; the daemon picks it up without a restart.
std::wstring SaveOption(const std::wstring& key, bool on) {
    Json current; std::map<std::wstring, bool> values;
    if (ParseJsonFile(g_stateDir + L"\\options.json", current) && current.kind == Json::Object)
        for (const auto& item : current.object) if (item.second.kind == Json::Boolean) values[item.first] = item.second.boolean;
    values[key] = on;
    std::wstring json = L"{"; bool first = true;
    for (const auto& item : values) { json += (first ? L"" : L",") + std::wstring(L"\"") + JsonEscape(item.first) + L"\":" + (item.second ? L"true" : L"false"); first = false; }
    json += L"}\n";
    CreateDirectoryW(g_stateDir.c_str(), nullptr);
    return WriteUtf8File(g_stateDir + L"\\options.json", json) ? L"" : L"无法写入 options.json。";
}
void ToggleOption(const wchar_t* key, bool fallback, const wchar_t* name) {
    const bool on = !ReadOption(key, fallback);
    const std::wstring error = SaveOption(key, on);
    if (!error.empty()) { SetNotice(error, NOTICE_ERROR); return; }
    SetNotice(std::wstring(name) + (on ? L"：已开启" : L"：已关闭") + L"，立即生效。", NOTICE_SUCCESS, 4000);
    LayoutMain();
}
// 「允许 Muse 使用」 in the 权限 card's 摄像头 / 麦克风 rows. Windows has no prompt for a desktop
// program: when its privacy switch is off, the notice points to 打开设置.
void ToggleMedia(const wchar_t* key, const wchar_t* capability, const wchar_t* name) {
    const bool on = !ReadOption(key, false);
    const std::wstring error = SaveOption(key, on);
    if (!error.empty()) { SetNotice(error, NOTICE_ERROR); return; }
    if (on && ReadPrivacyConsent(capability) == CONSENT_DENY)
        SetNotice(std::wstring(name) + L"：已开启，但 Windows 隐私设置还没允许：点“打开设置”打开访问权限和「允许桌面应用访问」。", NOTICE_WARNING, 12000);
    else
        SetNotice(std::wstring(name) + (on ? L"：已开启" : L"：已关闭") + L"，立即生效。", NOTICE_SUCCESS, 4000);
    LayoutMain();
}
void OpenPrivacySettings(const wchar_t* uri) {
    if (reinterpret_cast<INT_PTR>(ShellExecuteW(g_hwnd, L"open", uri, nullptr, nullptr, SW_SHOWNORMAL)) <= 32)
        SetNotice(L"无法打开 Windows 设置，请手动打开 设置 › 隐私和安全性。", NOTICE_WARNING);
}
void EditAccountNote() {
    if (g_state.accounts.empty()) { SetNotice(L"还没有可以备注的账号。", NOTICE_INFO); return; }
    std::vector<Account> accounts = g_state.accounts;  // a refresh during the dialogs must not shift the choice
    size_t index = 0;
    if (accounts.size() > 1) {
        DialogState pick; pick.title = L"账号备注"; pick.okLabel = L"下一步";
        pick.intro = L"选择要备注的账号。";
        Field combo; combo.kind = FIELD_COMBO; combo.label = L"账号";
        for (size_t i = 0; i < accounts.size(); ++i) { combo.options.push_back(accounts[i].Choice()); if (accounts[i].primary) combo.selected = static_cast<int>(i); }
        pick.fields.push_back(combo);
        pick.onOk = [&accounts](DialogState& d) -> std::wstring {
            return d.fields[0].selected < 0 || d.fields[0].selected >= static_cast<int>(accounts.size()) ? L"请选择一个账号。" : L"";
        };
        if (!RunDialog(pick)) return;
        index = static_cast<size_t>(pick.fields[0].selected);
    }
    const Account& a = accounts[index];
    DialogState ds; ds.title = L"账号备注 · " + a.Shown(); ds.okLabel = L"保存";
    ds.intro = L"账号名字跟随它的 Muse（重名时自动加 1、2、3），备注显示在名字旁边，控制中心、托盘、Linux 菜单和安卓 App 都能看到。不影响配对，也不用重启守护进程。";
    Field note; note.kind = FIELD_TEXT; note.label = L"备注（中文可以，最多 32 字，留空删除）"; note.value = a.note; note.hint = L"例如 书房那台、公司号";
    ds.fields.push_back(note);
    std::wstring saved;
    ds.onOk = [&a, &saved](DialogState& d) -> std::wstring {
        const std::wstring text = Trim(d.fields[0].value);
        if (text.size() > kMaxNote) return L"备注最多 32 个字符。";
        for (wchar_t c : text) if (c < 0x20 || c == 0x7F) return L"备注不能包含控制字符。";
        saved = text;
        return SaveAccountNote(a.name, text);
    };
    if (!RunDialog(ds)) return;
    SetNotice(saved.empty() ? L"已删除 " + a.Shown() + L" 的备注。" : L"已给 " + a.Shown() + L" 备注：" + saved + L"。", NOTICE_SUCCESS);
    RequestRefresh(true);
}

// --- Device names ---------------------------------------------------------------------------
void EditDeviceNames() {
    Json current; const bool parsed = ParseJsonFile(g_stateDir + L"\\device.json", current) && current.kind == Json::Object;
    auto value = [&](const wchar_t* key) { return parsed ? JsonString(current.get(key)) : std::wstring(); };
    DialogState ds; ds.title = L"修改设备名称"; ds.okLabel = L"保存";
    ds.intro = L"只改 Muse 里显示的名字，不改电脑系统的名字。留空表示使用默认值。";
    Field name; name.kind = FIELD_TEXT; name.label = L"显示名称（中文可以，最多 64 字）"; name.value = value(L"display_name"); name.hint = L"默认：" + MachineName();
    Field modelId; modelId.kind = FIELD_TEXT; modelId.label = L"型号 ID（小写字母、数字和 -）"; modelId.value = value(L"model_id"); modelId.hint = L"默认：muse-gadget-windows";
    Field modelName; modelName.kind = FIELD_TEXT; modelName.label = L"型号名称（仅英文，不能含引号和反斜杠）"; modelName.value = value(L"model_name"); modelName.hint = L"默认：Windows PC";
    Field restart; restart.kind = FIELD_CHECK; restart.checked = true;
    restart.label = g_state.running ? L"保存后在后台重启守护进程，让新名字立即生效" : L"保存后在后台启动守护进程";
    ds.fields = {name, modelId, modelName};
    if (!g_state.accounts.empty()) ds.fields.push_back(restart);
    ds.onOk = [](DialogState& d) -> std::wstring {
        const std::wstring display = Trim(d.fields[0].value), id = Trim(d.fields[1].value), model = Trim(d.fields[2].value);
        if (display.size() > 64) return L"显示名称最多 64 个字符。";
        for (wchar_t c : display) if (c < 0x20) return L"显示名称不能包含控制字符。";
        if (id.size() > 64) return L"型号 ID 最多 64 个字符。";
        for (wchar_t c : id) if (!((c >= L'a' && c <= L'z') || (c >= L'0' && c <= L'9') || c == L'-')) return L"型号 ID 只能包含小写字母、数字和 -。";
        if (model.size() > 128) return L"型号名称最多 128 个字符。";
        for (wchar_t c : model) if (c < 0x20 || c > 0x7E || c == L'"' || c == L'\\') return L"型号名称只能用英文字符，且不能包含引号和反斜杠。";
        std::wstring json = L"{"; bool first = true;
        auto add = [&](const wchar_t* key, const std::wstring& v) { if (v.empty()) return; json += (first ? L"" : L",") + std::wstring(L"\"") + key + L"\":\"" + JsonEscape(v) + L"\""; first = false; };
        add(L"display_name", display); add(L"model_id", id); add(L"model_name", model); json += L"}";
        CreateDirectoryW(g_stateDir.c_str(), nullptr);
        if (!WriteUtf8File(g_stateDir + L"\\device.json", json)) return L"无法写入 device.json。";
        return L"";
    };
    if (!RunDialog(ds)) return;
    const bool apply = ds.fields.size() > 3 && ds.fields[3].checked;
    SetNotice(apply ? L"设备名称已保存，正在应用。" : L"设备名称已保存，下次启动守护进程时生效。", NOTICE_SUCCESS);
    if (apply) RestartDaemon();
}

// --- Relay Worker guide -----------------------------------------------------------------------
// 部署说明与代码 (中转 tab of the proxy form): short deploy steps for the user's own Cloudflare
// Worker relay, a copy-to-clipboard of its code and a link to the Cloudflare dashboard. The code
// is relay-worker/worker.js, embedded at build time as RCDATA 101 (Muse-Gadget-Gui.rc), so the
// repo file stays the single source.
constexpr int kRelayWorkerResource = 101;
constexpr const wchar_t* kCloudflareDash = L"https://dash.cloudflare.com/";
std::wstring RelayWorkerSource() {
    HRSRC res = FindResourceW(nullptr, MAKEINTRESOURCEW(kRelayWorkerResource), RT_RCDATA);
    if (!res) return L"";
    HGLOBAL loaded = LoadResource(nullptr, res);
    const DWORD size = SizeofResource(nullptr, res);
    const char* bytes = loaded ? static_cast<const char*>(LockResource(loaded)) : nullptr;
    if (!bytes || size == 0) return L"";
    std::string utf8(bytes, size);
    if (utf8.size() >= 3 && static_cast<unsigned char>(utf8[0]) == 0xEF && static_cast<unsigned char>(utf8[1]) == 0xBB && static_cast<unsigned char>(utf8[2]) == 0xBF) utf8.erase(0, 3);
    while (!utf8.empty() && utf8.back() == '\0') utf8.pop_back();  // some resource compilers pad
    if (utf8.empty()) return L"";
    const int chars = MultiByteToWideChar(CP_UTF8, 0, utf8.data(), static_cast<int>(utf8.size()), nullptr, 0); if (chars <= 0) return L"";
    std::wstring wide(static_cast<size_t>(chars), L'\0'); MultiByteToWideChar(CP_UTF8, 0, utf8.data(), static_cast<int>(utf8.size()), wide.data(), chars);
    std::wstring text; text.reserve(wide.size() + 256);  // CRLF for Windows editors
    for (wchar_t c : wide) { if (c == L'\r') continue; if (c == L'\n') text += L"\r\n"; else text.push_back(c); }
    return text;
}
bool CopyToClipboard(HWND owner, const std::wstring& text) {
    bool opened = false;
    for (int i = 0; i < 10 && !(opened = OpenClipboard(owner) != FALSE); ++i) Sleep(30);  // another app may hold it briefly
    if (!opened) return false;
    bool ok = false;
    const size_t bytes = (text.size() + 1) * sizeof(wchar_t);
    if (EmptyClipboard()) {
        if (HGLOBAL mem = GlobalAlloc(GMEM_MOVEABLE, bytes)) {
            if (void* p = GlobalLock(mem)) {
                memcpy(p, text.c_str(), bytes); GlobalUnlock(mem);
                ok = SetClipboardData(CF_UNICODETEXT, mem) != nullptr;
            }
            if (!ok) GlobalFree(mem);  // on success the clipboard owns it
        }
    }
    CloseClipboard();
    return ok;
}
std::wstring ClipboardText(HWND owner) {
    std::wstring text;
    bool opened = false;
    for (int i = 0; i < 10 && !(opened = OpenClipboard(owner) != FALSE); ++i) Sleep(30);
    if (!opened) return text;
    if (HANDLE data = GetClipboardData(CF_UNICODETEXT)) {
        if (const wchar_t* p = static_cast<const wchar_t*>(GlobalLock(data))) {
            // Never read past the block: text another program put there may lack its NUL.
            const size_t room = GlobalSize(data) / sizeof(wchar_t);
            text.assign(p, wcsnlen(p, std::min<size_t>(room, 1 << 20)));
            GlobalUnlock(data);
        }
    }
    CloseClipboard();
    return text;
}
// Whether two texts hold the same credential: whitespace and line endings do not count
// (musegadget.transfer.same_credential_text).
bool SameCredentialText(const std::wstring& a, const std::wstring& b) {
    auto squeeze = [](const std::wstring& t) { std::wstring out; out.reserve(t.size()); for (wchar_t c : t) if (!iswspace(c) && c != 0xFEFF) out.push_back(c); return out; };
    std::wstring x = squeeze(a), y = squeeze(b);
    const bool same = !x.empty() && x == y;
    SecureZeroMemory(x.data(), x.size() * sizeof(wchar_t)); SecureZeroMemory(y.data(), y.size() * sizeof(wchar_t));
    return same;
}
// A pasted credential, once imported, does not stay on the clipboard: empty it when it still
// holds that text. This empties the current clipboard only; a copy already in Windows
// clipboard history (Win+V) or synced to other devices stays there until the owner removes it.
void ClearClipboardIfHolds(HWND owner, const std::wstring& text) {
    std::wstring held = ClipboardText(owner);
    const bool same = SameCredentialText(held, text);
    SecureZeroMemory(held.data(), held.size() * sizeof(wchar_t));
    if (!same) return;
    bool opened = false;
    for (int i = 0; i < 10 && !(opened = OpenClipboard(owner) != FALSE); ++i) Sleep(30);
    if (!opened) return;
    EmptyClipboard();
    CloseClipboard();
}
// What a pasted text looks like: a pairing.json, an SDK token, or neither (the full check is
// musegadget.transfer's).
bool LooksLikeCredential(const std::wstring& text) {  // no copy of the text is made
    return (text.find(L'{') != std::wstring::npos && text.find(L"node_id") != std::wstring::npos) || text.find(L"mgst_") != std::wstring::npos;
}
constexpr int kGuideCopy = 101, kGuideOpen = 102, kGuideClose = 103;
const wchar_t* const kRelayGuideSteps =
    L"1. 登录 Cloudflare 控制台 → Workers & Pages → 创建 Worker（名字随意）→ 部署。\n"
    L"2. 点「编辑代码」，把本代码（下面「复制 Worker 代码」）粘贴进去全部替换，再点部署。\n"
    L"3. Worker 的「设置 → 域和路由」→ 添加自定义域，例如 relay.你的域名（域名需托管在 Cloudflare；*.workers.dev 国内常连不上）。\n"
    L"4. 把这个域名填到「中转域名」并保存。\n"
    L"5. 状态显示「经中转」且账号在线，就成功了。\n\n"
    L"注意：Worker 不记日志，别开日志（实时日志 / Logpush）查看请求头——API 那段含设备令牌。";
struct RelayGuideState { std::wstring code; };
HRESULT CALLBACK RelayGuideProc(HWND hwnd, UINT note, WPARAM wp, LPARAM, LONG_PTR data) {
    if (note != TDN_BUTTON_CLICKED) return S_OK;
    RelayGuideState* st = reinterpret_cast<RelayGuideState*>(data);
    const int id = static_cast<int>(wp);
    auto footer = [hwnd](const std::wstring& t) { SendMessageW(hwnd, TDM_SET_ELEMENT_TEXT, TDE_FOOTER, reinterpret_cast<LPARAM>(t.c_str())); };
    if (id == kGuideCopy) {
        if (st->code.empty()) { footer(L"程序里没有 Worker 代码（构建时缺 relay-worker/worker.js）。"); MessageBeep(MB_ICONWARNING); }
        else if (CopyToClipboard(hwnd, st->code)) footer(L"已复制 Worker 代码（" + std::to_wstring(st->code.size()) + L" 字符），到 Cloudflare 编辑器里全选后粘贴替换。");
        else { footer(L"复制失败：剪贴板被别的程序占用，请再点一次。"); MessageBeep(MB_ICONWARNING); }
        return S_FALSE;  // keep the guide open
    }
    if (id == kGuideOpen) {
        if (reinterpret_cast<INT_PTR>(ShellExecuteW(hwnd, L"open", kCloudflareDash, nullptr, nullptr, SW_SHOWNORMAL)) <= 32)
            footer(std::wstring(L"打不开浏览器，请手动打开 ") + kCloudflareDash);
        else footer(L"已在浏览器打开 Cloudflare 控制台。");
        return S_FALSE;
    }
    return S_OK;  // 关闭 / Esc
}
void ShowRelayGuide(HWND owner) {
    RelayGuideState st; st.code = RelayWorkerSource();
    static auto taskDialog = LoadProc<TaskDialogIndirectFn>(L"comctl32.dll", "TaskDialogIndirect");
    if (!taskDialog) {  // no Common Controls 6: the steps in a message box, OK copies the code
        const std::wstring text = std::wstring(kRelayGuideSteps) + L"\n\n按「确定」复制 Worker 代码到剪贴板。控制台：" + kCloudflareDash;
        if (MessageBoxW(owner, text.c_str(), L"部署说明与代码", MB_OKCANCEL | MB_ICONINFORMATION) == IDOK)
            SetNotice(!st.code.empty() && CopyToClipboard(owner, st.code) ? L"已复制 Worker 代码。" : L"没能复制 Worker 代码。", NOTICE_INFO);
        return;
    }
    const TASKDIALOG_BUTTON buttons[] = {{kGuideCopy, L"复制 Worker 代码"}, {kGuideOpen, L"打开 Cloudflare"}, {kGuideClose, L"关闭"}};
    const std::wstring footer = st.code.empty() ? L"程序里没有 Worker 代码（构建时缺 relay-worker/worker.js）。"
                                                : L"代码来自 relay-worker/worker.js，" + std::to_wstring(st.code.size()) + L" 字符。";
    TASKDIALOGCONFIG cfg{};
    cfg.cbSize = sizeof(cfg);
    cfg.hwndParent = owner;
    cfg.hInstance = g_instance;
    cfg.dwFlags = TDF_ALLOW_DIALOG_CANCELLATION | TDF_POSITION_RELATIVE_TO_WINDOW | TDF_SIZE_TO_CONTENT;
    cfg.pszWindowTitle = L"部署说明与代码";
    cfg.pszMainInstruction = L"部署自己的中转（Cloudflare Worker）";
    cfg.pszContent = kRelayGuideSteps;
    cfg.cButtons = static_cast<UINT>(sizeof(buttons) / sizeof(buttons[0]));
    cfg.pButtons = buttons;
    cfg.nDefaultButton = kGuideCopy;
    cfg.pszFooter = footer.c_str();
    cfg.pfCallback = RelayGuideProc;
    cfg.lpCallbackData = reinterpret_cast<LONG_PTR>(&st);
    int pressed = 0;
    taskDialog(&cfg, &pressed, nullptr, nullptr);
}

// --- Proxy ----------------------------------------------------------------------------------
void EditProxy() {
    const std::wstring path = g_appDir + L"\\proxy.txt";
    std::wstring text = ReadText(path); if (!text.empty() && text[0] == 0xFEFF) text.erase(0, 1);
    std::wstring normalized; for (wchar_t c : text) { if (c == L'\r') continue; if (c == L'\n') normalized += L"\r\n"; else normalized.push_back(c); }
    DialogState ds; ds.title = L"编辑网络代理与中转"; ds.okLabel = L"保存";
    // Two toggles at the top: 代理 shows proxy.txt, 中转 shows the relay domain. Both are kept
    // and saved together by the one 保存 button; with both set the relay is reached through the proxy.
    const std::wstring relaySaved = RelaySetting();
    ds.tabs = {L"代理", L"中转"};
    ds.tab = relaySaved.empty() ? 0 : 1;
    Field box; box.kind = FIELD_MULTILINE; box.label = L"代理（可选）proxy.txt"; box.value = normalized; box.hint = L"http://192.168.1.10:7890"; box.tab = 0;
    Field note; note.kind = FIELD_NOTE; note.tab = 0;
    note.label = L"每行一个代理，写多行会自动选最快的并在失败时切换。留空表示直连（或使用系统环境变量里的代理）。以 # 开头的行是注释。"
                 L"格式：http://地址:端口、socks5://地址:端口，或 socks5://用户名:密码@地址:端口";
    Field restart; restart.kind = FIELD_CHECK; restart.checked = true;
    restart.label = g_state.running ? L"保存后在后台重启守护进程，让代理立即生效" : L"保存后在后台启动守护进程";
    Field relay; relay.kind = FIELD_TEXT; relay.label = L"中转域名（可选，自备）"; relay.value = relaySaved; relay.hint = L"relay.example.com（留空走官方）"; relay.tab = 1;
    Field relayNote; relayNote.kind = FIELD_NOTE; relayNote.tab = 1;
    relayNote.label = L"填你自己部署的中转域名，只写域名（可带 :端口），留空直连官方。中转转发 API 和 Noise（Noise 端到端加密）；配对仍按官方地址校验；设了代理时经代理连中转。";
    Field relayGuide; relayGuide.kind = FIELD_BUTTON; relayGuide.label = L"部署说明与代码"; relayGuide.tab = 1;
    relayGuide.onClick = [](DialogState& d) { ShowRelayGuide(d.hwnd); };
    ds.fields = {box, note, relay, relayNote, relayGuide};
    ds.tabFilled = [](DialogState& d, int tab) -> bool {
        const Field& f = d.fields[tab == 0 ? 0 : 2];
        const std::wstring text = f.hwnd ? WindowText(f.hwnd) : f.value;
        if (tab != 0) return !Trim(text).empty();
        size_t start = 0;  // proxy: any line that is not blank or a # comment
        while (start <= text.size()) {
            size_t end = text.find(L'\n', start); if (end == std::wstring::npos) end = text.size();
            const std::wstring line = Trim(text.substr(start, end - start));
            if (!line.empty() && line[0] != L'#') return true;
            start = end + 1;
        }
        return false;
    };
    if (!g_state.accounts.empty()) ds.fields.push_back(restart);
    ds.onOk = [path](DialogState& d) -> std::wstring {
        std::wstring relayError;
        const std::wstring relayValue = CheckRelay(d.fields[2].value, relayError);
        if (!relayError.empty()) return relayError;
        std::wstring content; for (wchar_t c : d.fields[0].value) if (c != L'\r') content.push_back(c);
        size_t start = 0;
        while (start < content.size()) {
            size_t end = content.find(L'\n', start); if (end == std::wstring::npos) end = content.size();
            std::wstring line = Trim(content.substr(start, end - start));
            const size_t comment = line.find(L" #"); if (comment != std::wstring::npos) line = Trim(line.substr(0, comment));
            if (!line.empty() && line[0] != L'#') {
                const size_t scheme = line.find(L"://");
                if (scheme != std::wstring::npos) {
                    const std::wstring s = Lower(line.substr(0, scheme));
                    if (s != L"http" && s != L"https" && s != L"socks5" && s != L"socks5h" && s != L"socks4") return L"不支持的代理类型：" + line;
                }
                if (line.find(L':', scheme == std::wstring::npos ? 0 : scheme + 3) == std::wstring::npos) return L"缺少端口：" + line;
            }
            start = end + 1;
        }
        if (!content.empty() && content.back() != L'\n') content.push_back(L'\n');
        if (!WriteUtf8File(path, content)) return L"无法写入 proxy.txt。";
        const std::wstring relayPath = g_appDir + L"\\relay.txt";
        if (relayValue.empty()) {
            if (GetFileAttributesW(relayPath.c_str()) != INVALID_FILE_ATTRIBUTES && !DeleteFileW(relayPath.c_str())) return L"无法删除 relay.txt。";
        } else if (!WriteUtf8File(relayPath, relayValue + L"\n")) return L"无法写入 relay.txt。";
        return L"";
    };
    if (!RunDialog(ds)) return;
    const bool apply = ds.fields.size() > 5 && ds.fields[5].checked;
    SetNotice(apply ? L"代理和中转已保存，正在应用。" : L"代理和中转已保存，下次启动守护进程时生效。", NOTICE_SUCCESS);
    LayoutContent();
    if (apply) RestartDaemon();
}

// ---------------------------------------------------------------------------------------------
// Bluetooth adapter driver (WinUSB via Zadig)
// ---------------------------------------------------------------------------------------------
// Pairing drives the Bluetooth chip directly over WinUSB, so the adapter's driver has to be
// switched from Windows' own (BTHUSB) to WinUSB once. Zadig (libwdi) does that switch; the
// control center finds the adapter, prepares Zadig, waits for the switch and can undo it.
constexpr wchar_t kZadigUrl[] = L"https://github.com/pbatard/libwdi/releases/download/v1.5.1/zadig-2.9.exe";
constexpr char kZadigSha256[] = "4ecaa95df3da3621486a043aef8b3050b8bafe7c901402871e816229ef82039b";
constexpr wchar_t kZadigPage[] = L"https://zadig.akeo.ie/";
struct KnownAdapter { unsigned vid, pid; const wchar_t* name; };
const KnownAdapter kKnownAdapters[] = {  // keep in sync with hci_transport.KNOWN_ADAPTERS
    {0x8087, 0x0032, L"Intel Wireless Bluetooth（内置）"},
    {0x0A12, 0x0001, L"CSR8510 蓝牙适配器"},
    {0x2357, 0x0604, L"TP-Link UB500 (RTL8761B)"},
    {0x05AC, 0x828D, L"Apple Broadcom BCM20702（Mac 内置）"},
    {0x0BDA, 0x8771, L"Realtek RTL8761B 蓝牙适配器"},
};

bool ParseVidPid(const std::wstring& id, unsigned& vid, unsigned& pid, bool& isInterface) {
    const std::wstring up = [&] { std::wstring u = id; for (auto& c : u) c = static_cast<wchar_t>(towupper(c)); return u; }();
    const size_t v = up.find(L"VID_"), p = up.find(L"PID_");
    if (v == std::wstring::npos || p == std::wstring::npos || v + 8 > up.size() || p + 8 > up.size()) return false;
    vid = static_cast<unsigned>(wcstoul(up.substr(v + 4, 4).c_str(), nullptr, 16));
    pid = static_cast<unsigned>(wcstoul(up.substr(p + 4, 4).c_str(), nullptr, 16));
    isInterface = up.find(L"&MI_") != std::wstring::npos;
    return true;
}
std::wstring DeviceProperty(HDEVINFO set, SP_DEVINFO_DATA& data, DWORD property) {
    wchar_t buffer[1024]{}; DWORD type = 0;
    if (!SetupDiGetDeviceRegistryPropertyW(set, &data, property, &type, reinterpret_cast<BYTE*>(buffer), sizeof(buffer) - sizeof(wchar_t), nullptr)) return L"";
    return buffer;  // for REG_MULTI_SZ this is the first string
}
std::wstring HexId(unsigned value);
// Every string of a REG_MULTI_SZ device property (compatible ids list several).
std::vector<std::wstring> DeviceStrings(HDEVINFO set, SP_DEVINFO_DATA& data, DWORD property) {
    std::vector<wchar_t> buffer(4096, L'\0'); DWORD type = 0;
    std::vector<std::wstring> out;
    if (!SetupDiGetDeviceRegistryPropertyW(set, &data, property, &type, reinterpret_cast<BYTE*>(buffer.data()),
                                           static_cast<DWORD>((buffer.size() - 2) * sizeof(wchar_t)), nullptr)) return out;
    for (const wchar_t* p = buffer.data(); *p; p += wcslen(p) + 1) out.emplace_back(p);
    return out;
}
// A USB Bluetooth controller by its class codes (E0/01/01), whatever driver it has now: after Zadig
// its setup class is USBDevice and its service WinUSB, so only the compatible ids still say Bluetooth.
// Broadcom and Apple chips (05ac:828d) report vendor class FF/01/01 instead, as Linux btusb matches them.
bool HasBluetoothClassCodes(HDEVINFO set, SP_DEVINFO_DATA& data) {
    for (const auto& id : DeviceStrings(set, data, SPDRP_COMPATIBLEIDS)) {
        const std::wstring low = Lower(id);
        if (low.find(L"class_e0&subclass_01&prot_01") != std::wstring::npos) return true;
        if (low.find(L"class_ff&subclass_01&prot_01") != std::wstring::npos) {
            unsigned vid = 0, pid = 0; bool isInterface = false;
            wchar_t instance[512]{};
            if (SetupDiGetDeviceInstanceIdW(set, &data, instance, 512, nullptr) && ParseVidPid(instance, vid, pid, isInterface)
                && (vid == 0x05AC || vid == 0x0A5C)) return true;
        }
    }
    return false;
}
// Adapters once seen on Windows' Bluetooth driver (bt-adapters.txt in the state dir, one vid:pid per
// line): after Zadig nothing on the device may say Bluetooth any more, so remember what it was.
std::set<std::wstring> SeenBluetoothIds() {
    std::set<std::wstring> ids; std::wstring line;
    for (wchar_t c : ReadText(g_stateDir + L"\\bt-adapters.txt") + L"\n") {
        if (c == L'\n' || c == L'\r') { line = Trim(line); if (!line.empty()) ids.insert(Lower(line)); line.clear(); }
        else line += c;
    }
    return ids;
}
void SaveSeenBluetoothIds(const std::set<std::wstring>& ids) {
    std::wstring text; for (const auto& id : ids) text += id + L"\n";
    CreateDirectoryW(g_stateDir.c_str(), nullptr);
    WriteUtf8File(g_stateDir + L"\\bt-adapters.txt", text);
}
std::vector<BtAdapter> FindBluetoothAdapters() {
    std::vector<BtAdapter> found;
    HDEVINFO set = SetupDiGetClassDevsW(nullptr, L"USB", nullptr, DIGCF_PRESENT | DIGCF_ALLCLASSES);
    if (set == INVALID_HANDLE_VALUE) return found;
    SP_DEVINFO_DATA data{}; data.cbSize = sizeof(data);
    // First pass: which vid:pid carry Bluetooth class codes, on the device or on one of its
    // interfaces (a composite chip's MI_xx child).
    std::set<std::pair<unsigned, unsigned>> bluetoothIds;
    for (DWORD i = 0; SetupDiEnumDeviceInfo(set, i, &data); ++i) {
        wchar_t instance[512]{};
        if (!SetupDiGetDeviceInstanceIdW(set, &data, instance, 512, nullptr)) continue;
        unsigned vid = 0, pid = 0; bool isInterface = false;
        if (ParseVidPid(instance, vid, pid, isInterface) && HasBluetoothClassCodes(set, data)) bluetoothIds.insert({vid, pid});
    }
    std::set<std::wstring> seen = SeenBluetoothIds(); bool seenChanged = false;
    for (DWORD i = 0; SetupDiEnumDeviceInfo(set, i, &data); ++i) {
        wchar_t instance[512]{};
        if (!SetupDiGetDeviceInstanceIdW(set, &data, instance, 512, nullptr)) continue;
        unsigned vid = 0, pid = 0; bool isInterface = false;
        if (!ParseVidPid(instance, vid, pid, isInterface) || isInterface) continue;
        const std::wstring idKey = Lower(HexId(vid) + L":" + HexId(pid));
        const std::wstring service = DeviceProperty(set, data, SPDRP_SERVICE);
        const std::wstring cls = DeviceProperty(set, data, SPDRP_CLASS);
        const KnownAdapter* known = nullptr;
        for (const auto& k : kKnownAdapters) if (k.vid == vid && k.pid == pid) known = &k;
        const bool onWindowsBluetooth = Lower(cls) == L"bluetooth" || Lower(service) == L"bthusb";
        if (onWindowsBluetooth && seen.insert(idKey).second) seenChanged = true;
        const bool bluetooth = onWindowsBluetooth || bluetoothIds.count({vid, pid}) > 0 || seen.count(idKey) > 0;
        if (!known && !bluetooth) continue;
        BtAdapter a; a.vid = vid; a.pid = pid; a.instanceId = instance; a.service = service; a.known = known != nullptr;
        a.name = DeviceProperty(set, data, SPDRP_FRIENDLYNAME);
        if (a.name.empty()) a.name = DeviceProperty(set, data, SPDRP_DEVICEDESC);
        if (a.name.empty() && known) a.name = known->name;
        if (a.name.empty()) a.name = L"USB 蓝牙适配器";
        a.winusb = Lower(service) == L"winusb";
        if (HKEY key = SetupDiOpenDevRegKey(set, &data, DICS_FLAG_GLOBAL, 0, DIREG_DRV, KEY_READ); key != INVALID_HANDLE_VALUE) {
            wchar_t inf[MAX_PATH]{}; DWORD size = sizeof(inf) - sizeof(wchar_t), type = 0;
            if (RegQueryValueExW(key, L"InfPath", nullptr, &type, reinterpret_cast<BYTE*>(inf), &size) == ERROR_SUCCESS && type == REG_SZ) a.infPath = inf;
            RegCloseKey(key);
        }
        found.push_back(std::move(a));
    }
    SetupDiDestroyDeviceInfoList(set);
    if (seenChanged) SaveSeenBluetoothIds(seen);
    // Ready adapters first, then the ones winpair knows, then the rest.
    std::stable_sort(found.begin(), found.end(), [](const BtAdapter& l, const BtAdapter& r) {
        return std::make_pair(!l.winusb, !l.known) < std::make_pair(!r.winusb, !r.known);
    });
    return found;
}
std::wstring HexId(unsigned value) { wchar_t buffer[8]{}; std::swprintf(buffer, 8, L"%04x", value); return buffer; }
std::wstring AdapterLine(const BtAdapter& a) {
    std::wstring driver = a.winusb ? L"WinUSB（可配对）" : (Lower(a.service) == L"bthusb" ? L"Windows 蓝牙驱动" : (a.service.empty() ? L"无驱动" : a.service));
    return a.name + L"  ·  " + HexId(a.vid) + L":" + HexId(a.pid) + L"  ·  " + driver;
}
const BtAdapter* ReadyAdapter(const std::vector<BtAdapter>& list) {
    for (const auto& a : list) if (a.winusb) return &a;
    return nullptr;
}
std::wstring FindZadig() {
    const std::wstring dirs[] = {g_appDir, g_appDir + L"\\windows", g_appDir + L"\\tools", g_stateDir + L"\\zadig"};
    for (const auto& dir : dirs) {
        WIN32_FIND_DATAW fd{}; HANDLE h = FindFirstFileW((dir + L"\\zadig*.exe").c_str(), &fd);
        if (h == INVALID_HANDLE_VALUE) continue;
        std::wstring name = fd.cFileName; FindClose(h);
        return dir + L"\\" + name;
    }
    return L"";
}
bool Sha256File(const std::wstring& path, std::string& hex) {
    HANDLE file = CreateFileW(path.c_str(), GENERIC_READ, FILE_SHARE_READ, nullptr, OPEN_EXISTING, FILE_FLAG_SEQUENTIAL_SCAN, nullptr);
    if (file == INVALID_HANDLE_VALUE) return false;
    BCRYPT_ALG_HANDLE alg = nullptr; BCRYPT_HASH_HANDLE hash = nullptr; bool ok = false;
    if (BCryptOpenAlgorithmProvider(&alg, BCRYPT_SHA256_ALGORITHM, nullptr, 0) == 0 && BCryptCreateHash(alg, &hash, nullptr, 0, nullptr, 0, 0) == 0) {
        std::vector<unsigned char> buffer(1 << 16); DWORD n = 0; ok = true;
        while (ReadFile(file, buffer.data(), static_cast<DWORD>(buffer.size()), &n, nullptr) && n)
            if (BCryptHashData(hash, buffer.data(), n, 0) != 0) { ok = false; break; }
        unsigned char digest[32]{};
        if (ok && BCryptFinishHash(hash, digest, sizeof(digest), 0) == 0) {
            static const char* digits = "0123456789abcdef"; hex.clear();
            for (unsigned char b : digest) { hex.push_back(digits[b >> 4]); hex.push_back(digits[b & 15]); }
        } else ok = false;
    }
    if (hash) BCryptDestroyHash(hash);
    if (alg) BCryptCloseAlgorithmProvider(alg, 0);
    CloseHandle(file);
    return ok;
}
// Zadig goes next to Muse-Gadget-Gui.exe, where the release zip puts it. When that folder is
// read-only (e.g. under Program Files) it falls back to the state directory.
bool DirectoryWritable(const std::wstring& dir) {
    const std::wstring probe = dir + L"\\.muse-write-test";
    HANDLE file = CreateFileW(probe.c_str(), GENERIC_WRITE, 0, nullptr, CREATE_ALWAYS, FILE_ATTRIBUTE_TEMPORARY | FILE_FLAG_DELETE_ON_CLOSE, nullptr);
    if (file == INVALID_HANDLE_VALUE) return false;
    CloseHandle(file); return true;
}
std::wstring ZadigDownloadTarget() {
    if (DirectoryWritable(g_appDir)) return g_appDir + L"\\zadig.exe";
    const std::wstring dir = g_stateDir + L"\\zadig"; CreateDirectoryW(g_stateDir.c_str(), nullptr); CreateDirectoryW(dir.c_str(), nullptr);
    return dir + L"\\zadig.exe";
}
struct DownloadJob { HWND dialog; std::wstring target; };
DWORD WINAPI DownloadZadigThread(LPVOID param) {
    std::unique_ptr<DownloadJob> job(static_cast<DownloadJob*>(param));
    const std::wstring part = job->target + L".part";
    DeleteFileW(part.c_str());
    bool ok = SUCCEEDED(URLDownloadToFileW(nullptr, kZadigUrl, part.c_str(), 0, nullptr));
    std::string hex;
    if (ok) ok = Sha256File(part, hex) && hex == kZadigSha256;
    if (ok) ok = MoveFileExW(part.c_str(), job->target.c_str(), MOVEFILE_REPLACE_EXISTING) != FALSE;
    if (!ok) DeleteFileW(part.c_str());
    PostMessageW(job->dialog, kDialogEvent, 1, ok ? 1 : 0);
    return 0;
}
// Launches Zadig with an ini that lists every device and preselects WinUSB. Zadig reads
// zadig.ini from its working directory and elevates itself (UAC).
bool LaunchZadig(const std::wstring& exe) {
    const std::wstring dir = g_stateDir + L"\\zadig";
    CreateDirectoryW(g_stateDir.c_str(), nullptr); CreateDirectoryW(dir.c_str(), nullptr);
    WriteUtf8File(dir + L"\\zadig.ini",
        L"[general]\n  advanced_mode = false\n  exit_on_success = true\n  log_level = 1\n"
        L"[device]\n  list_all = true\n  include_hubs = false\n  trim_whitespaces = true\n"
        L"[driver]\n  default_driver = 0\n  extract_only = false\n");
    SHELLEXECUTEINFOW info{}; info.cbSize = sizeof(info); info.fMask = SEE_MASK_NOASYNC; info.hwnd = g_dialog ? g_dialog->hwnd : g_hwnd;
    info.lpVerb = L"runas"; info.lpFile = exe.c_str(); info.lpDirectory = dir.c_str(); info.nShow = SW_SHOWNORMAL;
    return ShellExecuteExW(&info) != FALSE;
}
// Driver step of pairing. Returns the adapter to pair with, or nothing when the user left.
bool PrepareAdapter(BtAdapter& chosen, const std::wstring& title = L"准备蓝牙适配器") {
    std::vector<BtAdapter> adapters = FindBluetoothAdapters();
    if (const BtAdapter* ready = ReadyAdapter(adapters)) { chosen = *ready; return true; }

    DialogState ds; ds.title = title; ds.okLabel = L"继续配对"; ds.okEnabled = false;
    ds.intro = L"配对需要直接控制蓝牙芯片，要先把蓝牙适配器的驱动切换为 WinUSB（首次配对，或恢复过系统驱动后再添加账号时需要）。切换期间这台电脑的蓝牙键盘、耳机会断开；配对完成后可以在“设置 › 蓝牙适配器”一键恢复。";
    Field list; list.kind = FIELD_NOTE; list.label = L"正在检测蓝牙适配器…"; list.minHeight = 96;
    Field steps; steps.kind = FIELD_NOTE; steps.minHeight = 66;
    ds.fields = {list, steps};
    std::wstring zadig = FindZadig();
    bool downloading = false, zadigStarted = false;
    auto refresh = [&](DialogState& d) {
        adapters = FindBluetoothAdapters();
        std::wstring text;
        if (adapters.empty()) text = L"没有检测到 USB 蓝牙适配器。请插上蓝牙适配器（或确认主板蓝牙已在 BIOS 中开启），这里会自动刷新。";
        else { text = L"检测到的蓝牙适配器："; for (const auto& a : adapters) text += L"\n•  " + AdapterLine(a); }
        SetWindowTextW(d.fields[0].labelHwnd, text.c_str());
        const BtAdapter* ready = ReadyAdapter(adapters);
        d.okEnabled = ready != nullptr;
        if (ready) {
            chosen = *ready;
            SetDialogStatus(d, L"已切换为 WinUSB，可以开始配对。若配对时找不到适配器，请重启电脑后再试。");
            d.extraLabel = L"";
        } else if (downloading) {
            d.extraLabel = L"正在下载 Zadig…"; d.extraEnabled = false;
        } else if (zadig.empty()) {
            d.extraLabel = L"下载 Zadig"; d.extraEnabled = true;
            SetDialogStatus(d, L"程序目录里没有 zadig.exe，可以自动下载官方 Zadig 2.9（约 5 MB，校验 SHA-256）。");
        } else {
            d.extraLabel = zadigStarted ? L"重新打开 Zadig" : L"打开 Zadig 切换驱动"; d.extraEnabled = true;
            const std::wstring target = adapters.empty() ? std::wstring(L"你的蓝牙适配器") : L"“" + adapters.front().name + L"”（USB ID " + HexId(adapters.front().vid) + L" " + HexId(adapters.front().pid) + L"）";
            SetWindowTextW(d.fields[1].labelHwnd, (L"在 Zadig 里：①下拉框选择 " + target + L"；②确认箭头右侧是 WinUSB；③点 Replace Driver 并等待完成。Zadig 会请求管理员权限。").c_str());
            SetDialogStatus(d, zadigStarted ? L"等待驱动切换完成，这里会自动检测…" : L"");
        }
        PlaceDialogButtons(d);
    };
    ds.onShown = [&](DialogState& d) { refresh(d); };
    ds.onTimer = [&](DialogState& d) { refresh(d); };
    ds.onExtra = [&](DialogState& d) {
        SetDialogError(d, L"");
        if (zadig.empty()) {
            auto* job = new DownloadJob{d.hwnd, ZadigDownloadTarget()};
            HANDLE thread = CreateThread(nullptr, 0, DownloadZadigThread, job, 0, nullptr);
            if (!thread) { delete job; SetDialogError(d, L"无法开始下载。"); return; }
            CloseHandle(thread); downloading = true;
            SetDialogStatus(d, L"正在从 GitHub 下载 Zadig…");
            refresh(d); return;
        }
        if (LaunchZadig(zadig)) { zadigStarted = true; refresh(d); }
        else SetDialogError(d, L"Zadig 没有启动（可能取消了管理员确认）。");
    };
    ds.onEvent = [&](DialogState& d, WPARAM code, LPARAM ok) {
        if (code != 1) return;
        downloading = false;
        if (ok) { zadig = FindZadig(); SetDialogStatus(d, L"Zadig 已下载到 " + zadig); }
        else {
            SetDialogError(d, L"下载失败或校验不通过。可以手动从 zadig.akeo.ie 下载 zadig.exe，放到 " + g_appDir + L"。");
            ShellExecuteW(d.hwnd, L"open", kZadigPage, nullptr, nullptr, SW_SHOWNORMAL);
        }
        refresh(d);
    };
    return RunDialog(ds);
}
// Gives the adapter back to Windows' Bluetooth stack: removes the WinUSB driver package that
// Zadig installed and rescans, so Windows binds its own driver again.
void RestoreBluetoothDriver() {
    std::vector<BtAdapter> adapters = FindBluetoothAdapters();
    const BtAdapter* ready = ReadyAdapter(adapters);
    if (!ready) { SetNotice(L"没有使用 WinUSB 的蓝牙适配器，不需要恢复。", NOTICE_INFO); return; }
    const std::wstring inf = ready->infPath;
    if (Lower(inf).rfind(L"oem", 0) != 0) {
        SetNotice(L"无法确定 Zadig 安装的驱动包，请在设备管理器里卸载该设备并勾选删除驱动。", NOTICE_WARNING, 20000); return;
    }
    const std::wstring question = L"把“" + ready->name + L"”恢复为 Windows 蓝牙驱动？\n\n恢复后蓝牙键盘、耳机可以重新使用；守护进程不受影响。以后再配对新账号时需要重新切换为 WinUSB。\n\n需要管理员权限。";
    if (MessageBoxW(g_hwnd, question.c_str(), L"恢复蓝牙驱动", MB_ICONQUESTION | MB_YESNO | MB_DEFBUTTON2) != IDYES) return;
    const std::wstring script = L"pnputil /delete-driver " + inf + L" /uninstall /force; pnputil /scan-devices";
    std::wstring args = L"-NoLogo -NoProfile -NonInteractive -WindowStyle Hidden -Command \"" + script + L"\"";
    SHELLEXECUTEINFOW info{}; info.cbSize = sizeof(info); info.fMask = SEE_MASK_NOCLOSEPROCESS | SEE_MASK_NOASYNC; info.hwnd = g_hwnd;
    info.lpVerb = L"runas"; const std::wstring ps = PowerShellPath(); info.lpFile = ps.c_str(); info.lpParameters = args.c_str(); info.nShow = SW_HIDE;
    if (!ShellExecuteExW(&info) || !info.hProcess) { SetNotice(L"没有执行恢复（可能取消了管理员确认）。", NOTICE_WARNING); return; }
    g_busy[ACT_RESTORE_BT] = true; LayoutContent();
    SetNotice(L"正在恢复蓝牙驱动…", NOTICE_INFO, 60000);
    struct Wait { HANDLE process; };
    auto* wait = new Wait{info.hProcess};
    HANDLE thread = CreateThread(nullptr, 0, [](LPVOID p) -> DWORD {
        std::unique_ptr<Wait> w(static_cast<Wait*>(p));
        WaitForSingleObject(w->process, 120000); DWORD code = 1; GetExitCodeProcess(w->process, &code); CloseHandle(w->process);
        auto* result = new JobResult{ACT_RESTORE_BT, true, code};
        if (!PostMessageW(g_hwnd, kJobMessage, 0, reinterpret_cast<LPARAM>(result))) delete result;
        return 0;
    }, wait, 0, nullptr);
    if (thread) CloseHandle(thread); else { CloseHandle(info.hProcess); delete wait; g_busy.erase(ACT_RESTORE_BT); }
}

// --- Pairing --------------------------------------------------------------------------------
struct PairJob {
    std::wstring account, tokenFile, resetFlag;  // resetFlag: L"", L"--no-reset" or L"--reset"
    unsigned vid = 0, pid = 0;
    HWND dialog = nullptr;
    // The running step's process and stdin. The pairing thread closes them when the step ends
    // while the UI thread's confirm / cancel use them: both sides hold handleLock, so the UI
    // never writes to or terminates a handle that was just closed (or reused).
    HANDLE process = nullptr, stdinWrite = nullptr;
    SRWLOCK handleLock = SRWLOCK_INIT;
    std::atomic<bool> cancelled{false};
};
struct SrwExclusive {
    explicit SrwExclusive(SRWLOCK& lock) : lock_(lock) { AcquireSRWLockExclusive(&lock_); }
    ~SrwExclusive() { ReleaseSRWLockExclusive(&lock_); }
    SrwExclusive(const SrwExclusive&) = delete; SrwExclusive& operator=(const SrwExclusive&) = delete;
private:
    SRWLOCK& lock_;
};
void PostDialogText(HWND dialog, const std::wstring& text) {
    auto* copy = new std::wstring(text);
    if (!PostMessageW(dialog, kDialogOutput, 0, reinterpret_cast<LPARAM>(copy))) delete copy;
}
// Runs one step with its output streamed to the dialog. Returns false when it could not start.
bool RunStreamed(PairJob& job, const std::wstring& command, DWORD& exitCode, bool withStdin) {
    SECURITY_ATTRIBUTES sa{sizeof(sa), nullptr, TRUE};
    HANDLE outRead = nullptr, outWrite = nullptr, inRead = nullptr, inWrite = nullptr;
    PROCESS_INFORMATION pi{}; std::wstring cmd = command; BOOL ok = FALSE;
    {
        SpawnLock spawn;
        if (!CreatePipe(&outRead, &outWrite, &sa, 0)) return false;
        SetHandleInformation(outRead, HANDLE_FLAG_INHERIT, 0);
        if (withStdin) { if (!CreatePipe(&inRead, &inWrite, &sa, 0)) { CloseHandle(outRead); CloseHandle(outWrite); return false; } SetHandleInformation(inWrite, HANDLE_FLAG_INHERIT, 0); }
        STARTUPINFOW si{}; si.cb = sizeof(si); si.dwFlags = STARTF_USESTDHANDLES | STARTF_USESHOWWINDOW; si.wShowWindow = SW_HIDE;
        si.hStdOutput = outWrite; si.hStdError = outWrite; si.hStdInput = inRead;
        ok = CreateProcessInheriting(cmd, si, {outWrite, inRead}, CREATE_NO_WINDOW, pi);
        CloseHandle(outWrite); if (inRead) CloseHandle(inRead);
    }
    if (!ok) { CloseHandle(outRead); if (inWrite) CloseHandle(inWrite); return false; }
    {
        SrwExclusive guard(job.handleLock); job.process = pi.hProcess; job.stdinWrite = inWrite;
        // Cancel came after PairThread's cancelled check but before this process was published:
        // onCancel had nothing to terminate, so end it here (it would run on unseen).
        if (job.cancelled) TerminateProcess(pi.hProcess, 1);
    }
    std::string pending; char buffer[2048]; DWORD n = 0;
    while (ReadFile(outRead, buffer, sizeof(buffer), &n, nullptr) && n) {
        pending.append(buffer, n);
        const size_t cut = pending.find_last_of('\n');
        if (cut == std::string::npos && pending.size() < 4096) continue;
        const size_t take = cut == std::string::npos ? pending.size() : cut + 1;
        const int chars = MultiByteToWideChar(CP_UTF8, 0, pending.data(), static_cast<int>(take), nullptr, 0);
        std::wstring text(static_cast<size_t>(std::max(0, chars)), L'\0');
        if (chars > 0) MultiByteToWideChar(CP_UTF8, 0, pending.data(), static_cast<int>(take), text.data(), chars);
        pending.erase(0, take);
        PostDialogText(job.dialog, text);
    }
    if (!pending.empty()) {
        const int chars = MultiByteToWideChar(CP_UTF8, 0, pending.data(), static_cast<int>(pending.size()), nullptr, 0);
        std::wstring text(static_cast<size_t>(std::max(0, chars)), L'\0');
        if (chars > 0) MultiByteToWideChar(CP_UTF8, 0, pending.data(), static_cast<int>(pending.size()), text.data(), chars);
        PostDialogText(job.dialog, text + L"\n");
    }
    WaitForSingleObject(pi.hProcess, INFINITE);
    GetExitCodeProcess(pi.hProcess, &exitCode);
    {
        SrwExclusive guard(job.handleLock);  // the UI's confirm / cancel are done with them
        job.stdinWrite = nullptr; job.process = nullptr;
        if (inWrite) CloseHandle(inWrite);
        CloseHandle(pi.hProcess);
    }
    CloseHandle(pi.hThread); CloseHandle(outRead);
    return true;
}
DWORD WINAPI PairThread(LPVOID param) {
    PairJob& job = *static_cast<PairJob*>(param);
    DWORD code = 1; bool success = false;
    const std::wstring python = L"python.exe";
    do {
        PostDialogText(job.dialog, L"检查 Python 依赖…\n");
        if (!RunStreamed(job, python + L" -c \"import usb, libusb_package, cryptography, websockets\"", code, false)) {
            PostDialogText(job.dialog, L"没找到 Python。请到 python.org 安装 3.10 以上版本，安装时勾选 Add python.exe to PATH。\n");
            code = 9009; break;
        }
        if (job.cancelled) break;
        if (code != 0) {
            PostDialogText(job.dialog, L"正在安装依赖（只需一次）…\n");
            if (!RunStreamed(job, python + L" -m pip install --no-warn-script-location --disable-pip-version-check -r requirements.txt", code, false) || code != 0) {
                PostDialogText(job.dialog, L"依赖安装失败，请查看上面的输出。\n"); break;
            }
        }
        if (job.cancelled) break;
        PostDialogText(job.dialog, L"\n开始配对：请在手机 Muse App 里选择“添加设备”，点 MuseGadget-XXXXXX。Wi-Fi 步骤随便填即可（电脑本身有网）。\n\n");
        std::wstring cmd = python + L" -u winpair.py --random-addr";
        if (job.vid) cmd += L" --vid " + HexId(job.vid) + L" --pid " + HexId(job.pid);
        if (!job.account.empty()) cmd += L" --account " + QuoteArg(job.account);
        if (!job.tokenFile.empty()) cmd += L" --token-file " + QuoteArg(job.tokenFile);
        if (!job.resetFlag.empty()) cmd += L" " + job.resetFlag;
        if (!RunStreamed(job, cmd, code, true)) { PostDialogText(job.dialog, L"无法启动 winpair.py。\n"); break; }
        success = code == 0 && !job.cancelled;
    } while (false);
    if (!job.tokenFile.empty()) DeleteFileW(job.tokenFile.c_str());
    PostMessageW(job.dialog, kDialogFinished, code, success ? 1 : 0);
    return 0;
}
// The HCI Reset choice per adapter (pair-options.json in the state dir, {"05ac:828d": "no-reset"}),
// so pairing another account on the same chip starts from what worked.
const wchar_t* const kResetModes[3] = {L"auto", L"no-reset", L"reset"};
int SavedResetMode(const std::wstring& key) {
    Json saved;
    if (!ParseJsonFile(g_stateDir + L"\\pair-options.json", saved) || saved.kind != Json::Object) return 0;
    const std::wstring mode = JsonString(saved.get(key.c_str()));
    for (int i = 0; i < 3; ++i) if (mode == kResetModes[i]) return i;
    return 0;
}
void SaveResetMode(const std::wstring& key, int mode) {
    Json saved; std::map<std::wstring, std::wstring> modes;
    if (ParseJsonFile(g_stateDir + L"\\pair-options.json", saved) && saved.kind == Json::Object)
        for (const auto& item : saved.object) if (item.second.kind == Json::String) modes[item.first] = item.second.string;
    if (mode <= 0 || mode > 2) modes.erase(key); else modes[key] = kResetModes[mode];
    std::wstring json = L"{"; bool first = true;
    for (const auto& item : modes) { json += (first ? L"" : L",") + std::wstring(L"\"") + JsonEscape(item.first) + L"\":\"" + JsonEscape(item.second) + L"\""; first = false; }
    CreateDirectoryW(g_stateDir.c_str(), nullptr);
    WriteUtf8File(g_stateDir + L"\\pair-options.json", json + L"}\n");
}

void PairAccount(bool extra, const std::wstring& presetName = L"") {
    // Step 0: the adapter must be on WinUSB.
    // Adding an account goes through the same driver step: if the Windows driver was restored
    // after the first pairing, the adapter is switched to WinUSB again here.
    BtAdapter adapter;
    if (!PrepareAdapter(adapter, extra ? L"添加账号：准备蓝牙适配器" : L"配对主账号：准备蓝牙适配器")) return;
    // Step 1: the form.
    DialogState form; form.title = extra ? L"添加 Muse 账号" : L"配对主账号"; form.okLabel = L"开始配对";
    form.intro = extra ? L"用另一个 Muse 账号控制这台电脑。蓝牙适配器已就绪；需要该账号的 SDK token，并用那个账号的手机 Muse App 添加设备。"
                       : L"把这台电脑配对到你的 Muse 账号。蓝牙适配器已就绪；请确认 Muse App 已打开开发者模式（设置 › 设备 › 开发者模式 › 允许社群设备）。";
    const bool mainHasToken = !extra && Exists(g_stateDir + L"\\sdk_token");
    // A token saved by "添加账号 › 导入" a moment ago pairs this account now.
    const bool presetHasToken = extra && !presetName.empty() && Exists(g_stateDir + L"\\accounts\\" + presetName + L"\\sdk_token");
    if (extra) {
        Field name; name.kind = FIELD_TEXT; name.label = L"账号名称（字母、数字、- 或 _）"; name.hint = L"例如 work";
        name.value = presetName.empty() ? SuggestAccountName() : presetName;
        form.fields.push_back(name);
    }
    Field token; token.kind = FIELD_PASSWORD; token.label = L"SDK token（Muse App › 设置 › 设备 › 开发者模式）";
    token.hint = mainHasToken || presetHasToken ? L"留空则使用已保存的 token" : L"mgst_ 开头，共 48 位";
    form.fields.push_back(token);
    const std::wstring adapterKey = HexId(adapter.vid) + L":" + HexId(adapter.pid);
    Field reset; reset.kind = FIELD_COMBO; reset.label = L"HCI Reset（" + adapterKey + L"）";
    reset.options = {L"自动：按芯片厂商决定（推荐）", L"不发送：固件靠 Windows 驱动加载、一 Reset 就失效的芯片",
                     L"强制发送：自动模式下广播或连接异常时试试"};
    reset.selected = SavedResetMode(adapterKey);
    form.fields.push_back(reset);
    Field start; start.kind = FIELD_CHECK; start.checked = true;
    start.label = g_state.running ? L"配对成功后在后台重启守护进程，让账号立即上线" : L"配对成功后在后台启动守护进程";
    form.fields.push_back(start);
    form.onOk = [extra, mainHasToken, presetHasToken, presetName](DialogState& d) -> std::wstring {
        size_t i = 0;
        if (extra) {
            const std::wstring name = Trim(d.fields[0].value);
            if (!ValidAccountName(name)) return L"账号名称只能用 1–32 个字母、数字、- 或 _，且不能叫 main。";
            for (const auto& a : g_state.accounts) if (a.name == name) return L"已经有叫 " + name + L" 的账号了。";
            // A token saved by an earlier attempt whose pairing never completed: pair it now.
            if (name != presetName && AccountExists(name) && !UnfinishedAccount(name))
                return L"已经有叫 " + name + L" 的账号了。要换它的配对请用“替换配对”。";
            i = 1;
        }
        const std::wstring t = Trim(d.fields[i].value);
        const bool saved = mainHasToken || (presetHasToken && extra && Trim(d.fields[0].value) == presetName)
                           || (extra && UnfinishedAccount(Trim(d.fields[0].value)));
        if (t.empty() && !saved) return L"请填写 SDK token。";
        if (!t.empty() && !ValidToken(t)) return L"SDK token 格式不对：应以 mgst_ 开头，共 48 位。";
        return L"";
    };
    if (!RunDialog(form)) return;
    const size_t tokenIndex = extra ? 1 : 0;
    const std::wstring account = extra ? Trim(form.fields[0].value) : L"";
    const std::wstring tokenValue = Trim(form.fields[tokenIndex].value);
    const int resetMode = form.fields[tokenIndex + 1].selected;
    const bool startAfter = form.fields[tokenIndex + 2].checked;
    SaveResetMode(adapterKey, resetMode);
    // A new account's folder made by this attempt (winpair saves the token first) goes again
    // when the pairing fails or is cancelled, so the same name can simply be tried again.
    const bool madeHere = extra && !Exists(AccountDir(account));

    // Step 2: progress with the live output of winpair.py.
    auto job = std::make_unique<PairJob>(); job->account = account; job->vid = adapter.vid; job->pid = adapter.pid;
    job->resetFlag = resetMode == 1 ? L"--no-reset" : (resetMode == 2 ? L"--reset" : L"");
    if (!tokenValue.empty()) {
        CreateDirectoryW(g_stateDir.c_str(), nullptr);
        job->tokenFile = g_stateDir + L"\\.sdk_token.pairing";
        if (!WriteUtf8File(job->tokenFile, tokenValue + L"\n")) { SetNotice(L"无法写入临时 token 文件。", NOTICE_ERROR); return; }
    }
    DialogState progress; progress.title = extra ? L"添加账号：配对中" : L"配对中"; progress.cancelLabel = L"取消"; progress.okLabel = L"";
    progress.extraLabel = L"确认配对"; progress.extraEnabled = false;
    progress.intro = L"手机 Muse App › 添加设备 › 点 MuseGadget-XXXXXX。App 要求确认时，点下面的“确认配对”（相当于在电脑上按一下）。";
    Field log; log.kind = FIELD_LOG; progress.fields.push_back(log);
    bool finished = false, succeeded = false;
    // The owner's confirm went out ("已发送确认…" / "已确认…"): ordinary link lines must not
    // replace that status. A disconnect ends the attempt and clears it.
    bool confirmSent = false;
    progress.onShown = [&job](DialogState& d) {
        job->dialog = d.hwnd;
        SetDialogStatus(d, L"正在准备…");
        HANDLE thread = CreateThread(nullptr, 0, PairThread, job.get(), 0, nullptr);
        if (thread) CloseHandle(thread); else PostMessageW(d.hwnd, kDialogFinished, 1, 0);
    };
    // One output line: a chunk can hold several (confirm required, then *** DISCONNECTED), so
    // onOutput below feeds them in order and the last one decides the status.
    auto onLine = [&confirmSent](DialogState& d, const std::wstring& text) {
        if (text.find(L"confirm required") != std::wstring::npos) {
            confirmSent = false;
            d.extraEnabled = true; PlaceDialogButtons(d);
            SetDialogError(d, L"");
            SetDialogStatus(d, L"手机已请求确认：点“确认配对”。");
            FlashWindow(d.hwnd, TRUE);
        } else if (text.find(L"press confirmed") != std::wstring::npos) {
            confirmSent = true;
            d.extraEnabled = false; PlaceDialogButtons(d); SetDialogStatus(d, L"已确认，正在完成配对…");
        } else {
            // Link progress from winpair / hci_transport log lines; the newest one in this line wins.
            static const std::pair<const wchar_t*, const wchar_t*> linkSteps[] = {
                {L"开始配对", L"等待手机连接…"},
                {L"*** ADVERTISING as", L"蓝牙广播中，等待手机连接…"},
                {L"*** LE CONNECTED", L"手机已连接，正在交换配对信息…"},
                {L"*** LE connection failed", L"连接没建立，继续广播等待手机…"},
                {L"*** DISCONNECTED", L"手机已断开，继续广播等待重连…"},
            };
            size_t newest = std::wstring::npos, step = 0; const wchar_t* linkStatus = nullptr;
            for (size_t i = 0; i < sizeof(linkSteps) / sizeof(linkSteps[0]); ++i) {
                const size_t at = text.rfind(linkSteps[i].first);
                if (at != std::wstring::npos && (newest == std::wstring::npos || at > newest)) { newest = at; linkStatus = linkSteps[i].second; step = i; }
            }
            if (!linkStatus) return;
            const bool linkLost = step >= 3;  // connection failed / disconnected
            if (linkLost) {
                // The phone is gone: nothing is waiting for a confirm any more.
                confirmSent = false;
                if (d.extraEnabled) { d.extraEnabled = false; PlaceDialogButtons(d); }
                SetDialogStatus(d, linkStatus);
            } else if (!confirmSent && !d.extraEnabled) {
                // Not over "已发送确认…/已确认…" nor over the request to press 确认配对.
                SetDialogStatus(d, linkStatus);
            }
        }
    };
    progress.onOutput = [onLine](DialogState& d, const std::wstring& text) {
        size_t start = 0;
        while (start < text.size()) {
            size_t end = text.find(L'\n', start);
            if (end == std::wstring::npos) end = text.size();
            if (end > start) onLine(d, text.substr(start, end - start));
            start = end + 1;
        }
    };
    progress.onExtra = [&job, &confirmSent](DialogState& d) {
        bool sent = false;
        {
            SrwExclusive guard(job->handleLock);
            DWORD written = 0;
            sent = job->stdinWrite && WriteFile(job->stdinWrite, "\r\n", 2, &written, nullptr);
        }
        if (sent) { confirmSent = true; SetDialogError(d, L""); SetDialogStatus(d, L"已发送确认…"); }
        else SetDialogError(d, L"配对程序没有在等待确认。");
    };
    progress.onCancel = [&job, &finished](DialogState& d) -> bool {
        if (finished) return true;
        if (MessageBoxW(d.hwnd, L"配对还没完成，确定取消吗？", L"取消配对", MB_ICONQUESTION | MB_YESNO | MB_DEFBUTTON2) != IDYES) return false;
        job->cancelled = true;
        { SrwExclusive guard(job->handleLock); if (job->process) TerminateProcess(job->process, 1); }
        SetDialogStatus(d, L"正在取消…");
        return false;  // closes when the worker reports back
    };
    progress.onFinished = [&finished, &succeeded, &job](DialogState& d, DWORD code, bool success) {
        finished = true; succeeded = success;
        d.extraLabel.clear(); d.cancelLabel = L"关闭";
        if (job->cancelled) { d.done = true; return; }
        if (success) SetDialogStatus(d, L"配对成功。");
        else SetDialogError(d, L"配对失败（退出码 " + std::to_wstring(code) + L"）。刚切换过驱动的话先重启电脑再试；手机搜不到设备或连上就断，可以在配对表单里换一种 HCI Reset 选项再试。详情见上面的输出或 winpair.log。");
        PlaceDialogButtons(d);
    };
    RunDialog(progress);
    if (!finished) { job.release(); return; }  // worker still running after a forced quit; let it finish on its own
    RequestRefresh();
    if ((job->cancelled || !succeeded) && madeHere && !Exists(AccountDir(account) + L"\\pairing.json")) RemoveTree(AccountDir(account));
    if (job->cancelled) { SetNotice(L"已取消配对。", NOTICE_INFO); return; }
    if (!succeeded) { SetNotice(L"配对没有完成。", NOTICE_WARNING, 15000); return; }
    if (startAfter) { SetNotice(extra ? L"账号已添加，正在后台启动守护进程。" : L"配对成功，正在后台启动守护进程。", NOTICE_SUCCESS); g_pairStartPending = true; }
    else SetNotice(L"配对成功。启动守护进程后账号即可上线。", NOTICE_SUCCESS, 15000);
}

// --- Import / export pairing ----------------------------------------------------------------
// The same files as the Android app (pairing.json and sdk_token), through
// musegadget/transfer.py so both sides apply one set of rules (validation, owner check,
// ACL-restricted state files).
bool RunPythonJson(const std::wstring& args, Json& result, std::wstring& raw) {
    SECURITY_ATTRIBUTES sa{sizeof(sa), nullptr, TRUE};
    HANDLE outRead = nullptr, outWrite = nullptr;
    PROCESS_INFORMATION pi{}; std::wstring cmd = L"python.exe -m musegadget.transfer " + args; BOOL ok = FALSE;
    HCURSOR previous = SetCursor(LoadCursorW(nullptr, IDC_WAIT));
    {
        SpawnLock spawn;
        if (!CreatePipe(&outRead, &outWrite, &sa, 0)) { SetCursor(previous); return false; }
        SetHandleInformation(outRead, HANDLE_FLAG_INHERIT, 0);
        STARTUPINFOW si{}; si.cb = sizeof(si); si.dwFlags = STARTF_USESTDHANDLES | STARTF_USESHOWWINDOW; si.wShowWindow = SW_HIDE;
        si.hStdOutput = outWrite; si.hStdError = outWrite;
        ok = CreateProcessInheriting(cmd, si, {outWrite}, CREATE_NO_WINDOW, pi);
        CloseHandle(outWrite);
    }
    if (!ok) { CloseHandle(outRead); SetCursor(previous); return false; }
    // Runs on the UI thread: one overall deadline. Read only what is there (PeekNamedPipe), so a
    // child that hangs, or a grandchild holding the pipe open, cannot block the window forever.
    constexpr DWORD kTransferTimeoutMs = 60000;
    const ULONGLONG deadline = GetTickCount64() + kTransferTimeoutMs;
    std::string bytes; char buffer[4096]; DWORD n = 0; bool exited = false, timedOut = false;
    for (;;) {
        DWORD available = 0;
        while (PeekNamedPipe(outRead, nullptr, 0, nullptr, &available, nullptr) && available) {
            n = 0; if (!ReadFile(outRead, buffer, std::min<DWORD>(available, sizeof(buffer)), &n, nullptr) || !n) break;
            bytes.append(buffer, n);
        }
        if (exited) break;  // one last drain after the exit
        if (WaitForSingleObject(pi.hProcess, 0) == WAIT_OBJECT_0) { exited = true; continue; }
        if (GetTickCount64() >= deadline) { timedOut = true; break; }
        // Keep the window painted while waiting; input stays blocked (wait cursor, as before).
        MSG paint{}; while (PeekMessageW(&paint, nullptr, WM_PAINT, WM_PAINT, PM_REMOVE)) DispatchMessageW(&paint);
        WaitForSingleObject(pi.hProcess, 50);
    }
    if (timedOut) { TerminateProcess(pi.hProcess, 1); WaitForSingleObject(pi.hProcess, 1000); }
    CloseHandle(pi.hThread); CloseHandle(pi.hProcess); CloseHandle(outRead);
    SetCursor(previous);
    if (timedOut) {
        const int chars = MultiByteToWideChar(CP_UTF8, 0, bytes.data(), static_cast<int>(bytes.size()), nullptr, 0);
        raw.assign(static_cast<size_t>(std::max(0, chars)), L'\0');
        if (chars > 0) MultiByteToWideChar(CP_UTF8, 0, bytes.data(), static_cast<int>(bytes.size()), raw.data(), chars);
        raw += L"\n（超过 60 秒没有完成，已停止）";
        return false;
    }
    const int chars = MultiByteToWideChar(CP_UTF8, 0, bytes.data(), static_cast<int>(bytes.size()), nullptr, 0);
    raw.assign(static_cast<size_t>(std::max(0, chars)), L'\0');
    if (chars > 0) MultiByteToWideChar(CP_UTF8, 0, bytes.data(), static_cast<int>(bytes.size()), raw.data(), chars);
    // The result is the last line that is a JSON object (warnings may come before it).
    size_t end = raw.find_last_not_of(L" \r\n\t");
    if (end == std::wstring::npos) return false;
    size_t start = raw.rfind(L'\n', end); start = start == std::wstring::npos ? 0 : start + 1;
    JsonParser parser(raw.substr(start, end - start + 1));
    return parser.parse(result) && result.kind == Json::Object;
}
std::wstring TransferError(const std::wstring& error) {
    if (error.find(L"already exists") != std::wstring::npos) return L"已经有这个名字的账号了。添加不会覆盖已有账号；要换它的配对请用“替换配对”。";
    if (error.find(L"already paired") != std::wstring::npos) return L"这个账号已经配对了另一台 Muse 设备记录。确实要换，请用“替换配对”。";
    if (error.find(L"not an SDK token") != std::wstring::npos) return L"这是配对文件，不是 SDK token。";
    if (error.find(L"not a pairing file") != std::wstring::npos) return L"这是 SDK token，不是配对文件。请粘贴 pairing.json 的全部内容。";
    if (error.find(L"not a pairing.json or SDK token") != std::wstring::npos) return L"不是 pairing.json 或 SDK token 文件。";
    if (error.find(L"newer tokens for this pairing") != std::wstring::npos) return L"这台设备上这份配对的令牌比要导入的文件更新（令牌会轮换），没有用旧文件覆盖。";
    if (error.find(L"no valid pairing") != std::wstring::npos) return L"这个账号还没有有效的配对。";
    if (error.find(L"no saved SDK token") != std::wstring::npos) return L"这个账号没有保存 SDK token。";
    return error;
}
// Why "python -m musegadget.transfer" gave no result: no Python, or program files older
// than this control center (an exe copied over a 0.2.4 install has no transfer.py).
std::wstring PythonMissingText(const std::wstring& raw = L"") {
    if (!Exists(g_appDir + L"\\musegadget\\transfer.py") || raw.find(L"No module named") != std::wstring::npos)
        return L"程序目录里的文件比控制中心旧（缺少 musegadget\\transfer.py）。请用最新 Release 的 muse-gadget-windows.zip 整个覆盖程序目录。";
    if (raw.empty()) return L"没找到 Python。请安装 Python 3.10 以上，安装时勾选 Add python.exe to PATH。";
    std::wstring tail = raw.size() > 300 ? raw.substr(raw.size() - 300) : raw;
    return L"Python 运行出错：" + tail;
}
std::wstring AccountDir(const std::wstring& name) { return name == L"main" ? g_stateDir : g_stateDir + L"\\accounts\\" + name; }

// "粘贴导入": the pasted text becomes the same two files "导入配对" takes (pairing.json and
// sdk_token) in a folder only this user can open, and they are deleted right after the
// import. The content is never logged.
struct PastedFiles {
    std::wstring dir; std::vector<std::wstring> paths;
    PastedFiles() = default;
    PastedFiles(const PastedFiles&) = delete;
    PastedFiles& operator=(const PastedFiles&) = delete;
    ~PastedFiles() { Clear(); }
    void Clear() {
        for (const auto& p : paths) { DeleteFileW(p.c_str()); DeleteFileW((p + L".tmp").c_str()); }
        paths.clear();
        if (!dir.empty()) RemoveDirectoryW(dir.c_str());
    }
};
// The first { … } in the text is pairing.json; an mgst_ token outside it is the SDK token.
std::wstring WritePastedPairing(const std::wstring& text, PastedFiles& out) {
    std::wstring json, token; bool sawToken = false, manyTokens = false;
    const size_t open = text.find(L'{'), close = text.rfind(L'}');
    const bool hasJson = open != std::wstring::npos && close != std::wstring::npos && close > open;
    if (hasJson) json = text.substr(open, close - open + 1);
    auto tokenChar = [](wchar_t c) { return (c < 128 && iswalnum(c)) || c == L'_' || c == L'-'; };
    for (size_t at = text.find(L"mgst_"); at != std::wstring::npos; at = text.find(L"mgst_", at + 1)) {
        if (hasJson && at > open && at < close) continue;
        if (at > 0 && tokenChar(text[at - 1])) continue;
        size_t end = at + 5; while (end < text.size() && tokenChar(text[end])) ++end;
        sawToken = true;
        const std::wstring candidate = text.substr(at, end - at);
        if (!ValidToken(candidate)) continue;
        if (token.empty()) token = candidate; else if (candidate != token) manyTokens = true;
    }
    if (manyTokens) return L"粘贴了不止一个 SDK token。一次只导入一个账号，请只保留要导入的那个。";
    if (sawToken && token.empty()) return L"SDK token 格式不对：应以 mgst_ 开头，共 48 位，请检查是否复制完整。";
    if (json.empty() && token.empty()) return L"没有找到可以导入的内容。请粘贴 pairing.json 的全部内容（从 { 到 }），或 SDK token（mgst_ 开头）。";
    CreateDirectoryW(g_stateDir.c_str(), nullptr);
    out.dir = g_stateDir + L"\\.paste-import";
    // Owner and SYSTEM only, inherited by the files inside.
    PSECURITY_DESCRIPTOR sd = nullptr;
    SECURITY_ATTRIBUTES sa{sizeof(sa), nullptr, FALSE};
    if (ConvertStringSecurityDescriptorToSecurityDescriptorW(L"D:P(A;OICI;FA;;;OW)(A;OICI;FA;;;SY)", SDDL_REVISION_1, &sd, nullptr)) sa.lpSecurityDescriptor = sd;
    const bool made = CreateDirectoryW(out.dir.c_str(), sa.lpSecurityDescriptor ? &sa : nullptr) || GetLastError() == ERROR_ALREADY_EXISTS;
    if (sd) LocalFree(sd);
    if (!made) { out.dir.clear(); return L"无法创建临时文件夹，没有导入。"; }
    for (const wchar_t* stale : {L"pairing.json", L"sdk_token"}) {  // left over by an earlier run that was cut off
        const std::wstring path = out.dir + L"\\" + stale; DeleteFileW(path.c_str()); DeleteFileW((path + L".tmp").c_str());
    }
    auto write = [&out](const wchar_t* fileName, const std::wstring& content) {
        const std::wstring path = out.dir + L"\\" + fileName;
        out.paths.push_back(path);
        return WriteUtf8File(path, content + L"\n");
    };
    if (!json.empty() && !write(L"pairing.json", json)) return L"无法写入临时文件，没有导入。";
    if (!token.empty() && !write(L"sdk_token", token)) return L"无法写入临时文件，没有导入。";
    SecureZeroMemory(json.data(), json.size() * sizeof(wchar_t));
    SecureZeroMemory(token.data(), token.size() * sizeof(wchar_t));
    return L"";
}

void ExportPairing() {
    const std::vector<Account> accounts = ExistingAccounts();
    if (accounts.empty()) { SetNotice(L"还没有可以导出的账号。", NOTICE_INFO); return; }
    DialogState ds; ds.title = L"导出配对"; ds.okLabel = L"选择保存位置…";
    ds.intro = L"导出的文件可以在另一台电脑或安卓手机上“导入配对”，不用重新配对。文件里有这个账号的登录凭据，请像密码一样保管，不要发给别人。";
    Field combo; combo.kind = FIELD_COMBO; combo.label = L"账号";
    std::vector<std::wstring> ids;  // the picker shows labels; files and --account take the id
    for (size_t i = 0; i < accounts.size(); ++i) { combo.options.push_back(accounts[i].Choice()); ids.push_back(accounts[i].name); if (accounts[i].primary) combo.selected = static_cast<int>(i); }
    Field pairing; pairing.kind = FIELD_CHECK; pairing.checked = true; pairing.label = L"配对文件 pairing.json";
    Field token; token.kind = FIELD_CHECK; token.checked = true; token.label = L"SDK token（新设备以后添加账号、重新配对时用）";
    Field stop; stop.kind = FIELD_CHECK; stop.checked = false; stop.label = L"导出后让这台电脑停用这个账号（同一份配对不能两台设备同时在线）";
    ds.fields = {combo, pairing, token, stop};
    ds.onOk = [&ids](DialogState& d) -> std::wstring {
        if (d.fields[0].selected < 0 || d.fields[0].selected >= static_cast<int>(ids.size())) return L"请选择一个账号。";
        if (!d.fields[1].checked && !d.fields[2].checked) return L"至少选择一个要导出的文件。";
        const std::wstring dir = AccountDir(ids[static_cast<size_t>(d.fields[0].selected)]);
        if (d.fields[1].checked && !Exists(dir + L"\\pairing.json")) return L"这个账号还没有配对文件。";
        if (d.fields[2].checked && !Exists(dir + L"\\sdk_token")) return L"这个账号没有保存 SDK token，请取消勾选。";
        return L"";
    };
    if (!RunDialog(ds)) return;
    const std::wstring account = ids[static_cast<size_t>(ds.fields[0].selected)];
    const std::wstring shown = ds.fields[0].options[static_cast<size_t>(ds.fields[0].selected)];
    const bool wantPairing = ds.fields[1].checked, wantToken = ds.fields[2].checked, stopHere = ds.fields[3].checked;

    std::wstring folder;
    {
        IFileOpenDialog* picker = nullptr;
        if (FAILED(CoCreateInstance(CLSID_FileOpenDialog, nullptr, CLSCTX_INPROC_SERVER, IID_PPV_ARGS(&picker)))) { SetNotice(L"无法打开文件夹选择窗口。", NOTICE_ERROR); return; }
        DWORD options = 0; picker->GetOptions(&options); picker->SetOptions(options | FOS_PICKFOLDERS | FOS_FORCEFILESYSTEM);
        picker->SetTitle(L"选择导出到哪个文件夹（建议 U 盘或私密位置）");
        if (SUCCEEDED(picker->Show(g_hwnd))) {
            IShellItem* item = nullptr;
            if (SUCCEEDED(picker->GetResult(&item))) {
                PWSTR path = nullptr;
                if (SUCCEEDED(item->GetDisplayName(SIGDN_FILESYSPATH, &path))) { folder = path; CoTaskMemFree(path); }
                item->Release();
            }
        }
        picker->Release();
    }
    if (folder.empty()) return;
    const std::wstring suffix = account == L"main" ? L"" : L"-" + account;
    std::vector<std::pair<std::wstring, std::wstring>> jobs;  // kind, path
    if (wantPairing) jobs.push_back({L"pairing", folder + L"\\pairing" + suffix + L".json"});
    if (wantToken) jobs.push_back({L"token", folder + L"\\sdk_token" + suffix + L".txt"});
    for (const auto& job : jobs) {
        if (Exists(job.second) && MessageBoxW(g_hwnd, (L"已存在：\n" + job.second + L"\n\n覆盖它吗？").c_str(), L"导出配对", MB_ICONQUESTION | MB_YESNO | MB_DEFBUTTON2) != IDYES) return;
    }
    std::wstring written;
    for (const auto& job : jobs) {
        Json result; std::wstring raw;
        if (!RunPythonJson(L"--account " + QuoteArg(account) + L" export --kind " + job.first + L" --out " + QuoteArg(job.second), result, raw)) {
            MessageBoxW(g_hwnd, PythonMissingText(raw).c_str(), L"导出配对", MB_ICONERROR | MB_OK); return;
        }
        if (const Json* error = result.get(L"error")) { MessageBoxW(g_hwnd, (L"导出失败：" + TransferError(JsonString(error))).c_str(), L"导出配对", MB_ICONERROR | MB_OK); return; }
        written += L"\n" + job.second;
    }
    if (stopHere) {
        Json result; std::wstring raw;
        if (!RunPythonJson(L"--account " + QuoteArg(account) + L" forget", result, raw) || result.get(L"error")) {
            MessageBoxW(g_hwnd, (L"文件已导出，但没能在本机停用这个账号：" + TransferError(JsonString(result.get(L"error"), raw.substr(0, 300)))).c_str(), L"导出配对", MB_ICONWARNING | MB_OK);
        } else {
            SetNotice(L"已导出并在本机停用账号 " + shown + L"，正在重启守护进程。", NOTICE_SUCCESS, 15000);
            RestartDaemon(false); RequestRefresh(); return;
        }
    }
    SetNotice(L"已导出账号 " + shown + L"。在新设备导入后，记得在这台电脑停用它。", NOTICE_SUCCESS, 15000);
    ShellExecuteW(g_hwnd, L"open", L"explorer.exe", QuoteArg(folder).c_str(), nullptr, SW_SHOWNORMAL);
    (void)written;
}

// Same rules as musegadget.transfer.delete, done here so deleting needs no Python: the main
// account (the state dir itself) loses pairing, identity and token; another account's folder
// under accounts\ goes entirely; primary.txt naming the account is cleared. "" or the error.
bool RemoveTree(const std::wstring& dir) {
    WIN32_FIND_DATAW fd{}; HANDLE h = FindFirstFileW((dir + L"\\*").c_str(), &fd);
    if (h != INVALID_HANDLE_VALUE) {
        do {
            if (!wcscmp(fd.cFileName, L".") || !wcscmp(fd.cFileName, L"..")) continue;
            const std::wstring path = dir + L"\\" + fd.cFileName;
            if ((fd.dwFileAttributes & FILE_ATTRIBUTE_DIRECTORY) && !(fd.dwFileAttributes & FILE_ATTRIBUTE_REPARSE_POINT)) {
                if (!RemoveTree(path)) { FindClose(h); return false; }
            } else {
                if (fd.dwFileAttributes & FILE_ATTRIBUTE_READONLY) SetFileAttributesW(path.c_str(), FILE_ATTRIBUTE_NORMAL);
                if (!((fd.dwFileAttributes & FILE_ATTRIBUTE_DIRECTORY) ? RemoveDirectoryW(path.c_str()) : DeleteFileW(path.c_str()))) { FindClose(h); return false; }
            }
        } while (FindNextFileW(h, &fd));
        FindClose(h);
    }
    return RemoveDirectoryW(dir.c_str()) != FALSE;
}
std::wstring RemoveAccountFiles(const std::wstring& account) {
    if (account == L"main") {
        for (const wchar_t* name : {L"pairing.json", L"identity.json", L"sdk_token"}) {
            const std::wstring path = g_stateDir + L"\\" + name;
            if (!DeleteFileW(path.c_str()) && GetLastError() != ERROR_FILE_NOT_FOUND) return std::wstring(name) + L" 无法删除（错误 " + std::to_wstring(GetLastError()) + L"）";
        }
    } else {
        if (!ValidAccountName(account)) return L"账号名称无效";
        const std::wstring dir = g_stateDir + L"\\accounts\\" + account;
        if (!Exists(dir)) return L"找不到这个账号的文件夹";
        if (!RemoveTree(dir)) return L"文件夹无法完全删除（错误 " + std::to_wstring(GetLastError()) + L"）";
    }
    std::wstring primary = Trim(ReadText(g_stateDir + L"\\primary.txt"));
    if (!primary.empty() && primary[0] == 0xFEFF) primary.erase(0, 1);
    if (primary == account) DeleteFileW((g_stateDir + L"\\primary.txt").c_str());
    return L"";
}
// The account after `removed` in `order` that is still in `remaining`, wrapping round (config.next_account).
std::wstring NextAccount(const std::vector<std::wstring>& order, const std::wstring& removed, const std::vector<std::wstring>& remaining) {
    auto left = [&](const std::wstring& n) { return n != removed && std::find(remaining.begin(), remaining.end(), n) != remaining.end(); };
    const auto at = std::find(order.begin(), order.end(), removed);
    if (at != order.end()) {
        const size_t start = static_cast<size_t>(at - order.begin());
        for (size_t k = 1; k < order.size(); ++k) { const std::wstring& n = order[(start + k) % order.size()]; if (left(n)) return n; }
    }
    for (const auto& n : order) if (left(n)) return n;
    return L"";
}
void DeleteAccount() {
    const std::vector<Account> accounts = ExistingAccounts();
    if (accounts.empty()) { SetNotice(L"没有可以删除的账号。", NOTICE_INFO); return; }
    DialogState ds; ds.title = L"删除账号"; ds.okLabel = L"删除";
    ds.intro = L"从这台电脑移除一个 Muse 账号：删除它的配对和 SDK token，这台电脑不再为它上线。Muse App 里的设备记录不会自动消失，需要在该账号的 App 里手动移除设备。以后想恢复，可以重新配对或导入之前导出的配对。";
    Field combo; combo.kind = FIELD_COMBO; combo.label = L"要删除的账号";
    std::vector<std::wstring> ids, shownNames; std::wstring primaryId;
    for (const auto& a : accounts) {
        combo.options.push_back(a.Choice()); ids.push_back(a.name); shownNames.push_back(a.Shown());
        if (a.primary && primaryId.empty()) primaryId = a.name;
    }
    if (primaryId.empty() && !ids.empty()) primaryId = ids.front();
    combo.selected = static_cast<int>(combo.options.size()) - 1;
    Field note; note.kind = FIELD_NOTE; note.label = L"删除主账号时，主账号会自动交给列表里的下一个账号，不用重新设置。设备名称、日志、备注和其他账号都保留。想换设备用，可以先“导出配对”。";
    // A running daemon restarts right after the delete (the other accounts come back online
    // with it); with no account left it stops: a start would only fail with "not paired" again
    // and again. macOS, Linux and the menus do the same (musegadget.transfer.delete).
    if (g_state.running) note.label += L"\n\n守护进程在运行：删除后会自动重启，其他账号随后重新上线；没有账号了就停止。";
    ds.fields = {combo, note};
    std::wstring account, shown, heir;
    ds.onOk = [&account, &shown, &ids, &primaryId, &heir](DialogState& d) -> std::wstring {
        const Field& f = d.fields[0];
        if (f.selected < 0 || f.selected >= static_cast<int>(ids.size())) return L"请选择一个账号。";
        account = ids[static_cast<size_t>(f.selected)]; shown = f.options[static_cast<size_t>(f.selected)];
        const std::wstring question = L"确定从这台电脑删除账号 " + shown + L" 吗？\n\n它的配对和 SDK token 会被删除，无法撤销（除非之前导出过配对）。";
        if (MessageBoxW(d.hwnd, question.c_str(), L"删除账号", MB_ICONWARNING | MB_YESNO | MB_DEFBUTTON2) != IDYES) return L"已取消。";
        const std::wstring error = RemoveAccountFiles(account);
        if (error.empty()) {
            SaveAccountNote(account, L"");  // a later account by this id starts without one
            if (account == primaryId) {     // the primary role moves on; a running daemon follows within seconds
                heir = NextAccount(ids, account, PairedNames());
                if (!heir.empty()) WriteUtf8File(g_stateDir + L"\\primary.txt", heir + L"\n");
            }
            return L"";
        }
        return g_state.running ? L"删除失败（" + error + L"）：文件可能正被守护进程占用，请先在设备总览停止守护进程再删除。"
                               : L"删除失败：" + error;
    };
    if (!RunDialog(ds)) return;
    const bool wasLast = PairedNames().empty();  // no paired account left to run
    RequestRefresh(true);
    const bool apply = g_state.running;
    if (apply && wasLast) {  // nothing left to run: stop instead of restarting
        SetNotice(L"已删除账号 " + shown + L"，没有账号了，正在停止守护进程。", NOTICE_SUCCESS, 15000);
        if (!DaemonBusy() && RunScript(ACT_TOGGLE, {L"daemon-stop"}, false)) AddPending(ACT_TOGGLE, false);
        LayoutMain();
        return;
    }
    std::wstring heirShown = heir;
    for (size_t i = 0; i < ids.size(); ++i) if (ids[i] == heir) heirShown = shownNames[i];
    const std::wstring handover = heir.empty() ? L"" : L"，主账号已切换到 " + heirShown;
    SetNotice(L"已删除账号 " + shown + handover + (apply ? L"，正在重启守护进程。" : L"。别忘了在 Muse App 里移除这台设备。"), NOTICE_SUCCESS, 15000);
    if (apply) RestartDaemon(false);
}

void RunImportDialog(const std::vector<std::wstring>& picked);
std::wstring AccountShown(const std::wstring& name) {
    for (const auto& a : g_state.accounts) if (a.name == name) return a.Shown();
    return name;
}
void ImportPairing() {
    std::vector<std::wstring> files;
    {
        IFileOpenDialog* picker = nullptr;
        if (FAILED(CoCreateInstance(CLSID_FileOpenDialog, nullptr, CLSCTX_INPROC_SERVER, IID_PPV_ARGS(&picker)))) { SetNotice(L"无法打开文件选择窗口。", NOTICE_ERROR); return; }
        DWORD options = 0; picker->GetOptions(&options); picker->SetOptions(options | FOS_ALLOWMULTISELECT | FOS_FILEMUSTEXIST | FOS_FORCEFILESYSTEM);
        const COMDLG_FILTERSPEC filters[] = {{L"配对文件 (pairing.json、sdk_token)", L"*.json;sdk_token*;*.txt"}, {L"所有文件", L"*.*"}};
        picker->SetFileTypes(2, filters);
        picker->SetTitle(L"选择要导入的 pairing.json 和 sdk_token（可多选）");
        if (SUCCEEDED(picker->Show(g_hwnd))) {
            IShellItemArray* items = nullptr;
            if (SUCCEEDED(picker->GetResults(&items))) {
                DWORD count = 0; items->GetCount(&count);
                for (DWORD i = 0; i < count; ++i) {
                    IShellItem* item = nullptr;
                    if (FAILED(items->GetItemAt(i, &item))) continue;
                    PWSTR path = nullptr;
                    if (SUCCEEDED(item->GetDisplayName(SIGDN_FILESYSPATH, &path))) { files.emplace_back(path); CoTaskMemFree(path); }
                    item->Release();
                }
                items->Release();
            }
        }
        picker->Release();
    }
    if (files.empty()) return;
    RunImportDialog(files);
}

void PastePairing() { RunImportDialog({}); }

// "添加账号" / "配对主账号": first how the account comes here. Importing lives only here, so
// it always makes a new account and never lands on one already here.
void AddAccount(bool extra) {
    DialogState ds; ds.title = extra ? L"添加 Muse 账号" : L"添加第一个 Muse 账号"; ds.okLabel = L"下一步";
    ds.intro = L"另一台电脑、安卓或 iPhone 导出过这个账号的配对，就直接导入，不用重新配对；否则用蓝牙配对（需要这个账号的 SDK token）。";
    Field how; how.kind = FIELD_COMBO; how.label = L"怎么添加";
    how.options = {L"粘贴或读取剪贴板（pairing.json 和 / 或 SDK token）", L"选择文件（pairing.json、sdk_token）", L"蓝牙配对"};
    {
        std::wstring clip = ClipboardText(g_hwnd);
        how.selected = LooksLikeCredential(clip) ? 0 : (extra ? 2 : 0);
        SecureZeroMemory(clip.data(), clip.size() * sizeof(wchar_t));
    }
    ds.fields = {how};
    if (!RunDialog(ds)) return;
    switch (ds.fields[0].selected) {
        case 0: PastePairing(); break;
        case 1: ImportPairing(); break;
        default: PairAccount(extra); break;
    }
}

// Files picked by "导入配对", or none: "粘贴导入" (a box for the pasted content instead).
void RunImportDialog(const std::vector<std::wstring>& picked) {
    const bool paste = picked.empty();
    // main is offered only while no account by that name is here (no pairing and no token),
    // the same test "添加账号" applies to every name.
    const bool hasMain = AccountExists(L"main");
    DialogState ds; ds.title = paste ? L"粘贴导入配对" : L"导入配对"; ds.okLabel = L"导入";
    std::wstring list; for (const auto& f : picked) list += L"\n•  " + f.substr(f.find_last_of(L"\\/") + 1);
    ds.intro = paste ? L"把另一台电脑或安卓手机导出的 pairing.json 全部内容和 SDK token 粘贴到下面（可以一起粘贴，也可以只粘其中一样），不用重新配对。导入后请在原设备上停用这个账号。"
                     : L"把从另一台电脑或安卓手机导出的配对导入到这台电脑，不用重新配对。导入后请在原设备上停用这个账号。" + list;
    // Always a new account: an account already here is changed with "替换配对" (confirmed).
    Field target; target.kind = FIELD_COMBO; target.label = L"添加为";
    std::vector<std::wstring> ids;  // parallel to the options; empty: a new account
    if (!hasMain) { target.options.push_back(L"main（主账号）"); ids.push_back(L"main"); }
    target.options.push_back(L"新账号（在下面起名字）"); ids.push_back(L"");
    target.selected = 0;
    Field name; name.kind = FIELD_TEXT; name.label = L"新账号名称（字母、数字、- 或 _）"; name.hint = L"例如 work";
    if (hasMain) name.value = SuggestAccountName();
    Field start; start.kind = FIELD_CHECK; start.checked = true;
    start.label = g_state.running ? L"导入后在后台重启守护进程，让账号立即上线" : L"导入后在后台启动守护进程";
    Field box; box.kind = FIELD_MULTILINE; box.label = L"粘贴 pairing.json 内容和 / 或 SDK token（mgst_ 开头）";
    if (paste) { std::wstring clip = ClipboardText(g_hwnd); if (LooksLikeCredential(clip)) box.value = clip; SecureZeroMemory(clip.data(), clip.size() * sizeof(wchar_t)); }
    ds.fields = {target, name};
    if (paste) ds.fields.push_back(box);
    ds.fields.push_back(start);
    const size_t startIndex = ds.fields.size() - 1;
    std::wstring account; bool importedPairing = false, importedToken = false;
    ds.onOk = [&picked, paste, &account, &importedPairing, &importedToken, &ids](DialogState& d) -> std::wstring {
        const Field& t = d.fields[0];
        if (t.selected < 0 || t.selected >= static_cast<int>(ids.size())) return L"请选择导入到哪个账号。";
        const std::wstring choice = ids[static_cast<size_t>(t.selected)];
        if (choice.empty()) {
            account = Trim(d.fields[1].value);
            if (!ValidAccountName(account)) return L"账号名称只能用 1–32 个字母、数字、- 或 _，且不能叫 main。";
        } else {
            account = choice;
        }
        // Only a paired account (pairing.json) is refused; an unfinished one takes the files.
        if (Exists(AccountDir(account) + L"\\pairing.json")) return L"已经有叫 " + account + L" 的账号了。添加不会覆盖已有账号；要换它的配对请用“替换配对”。";
        std::vector<std::wstring> files = picked;
        PastedFiles pasted;  // deleted when this attempt returns
        if (paste) {
            if (std::wstring error = WritePastedPairing(d.fields[2].value, pasted); !error.empty()) return error;
            files = pasted.paths;
        }
        // "transfer add" (add_many for several files): refuses a name already here, removes a
        // folder it made when nothing could be imported, and makes a first paired account primary.
        std::wstring problems;
        {
            std::wstring args = L"--account " + QuoteArg(account) + L" add";
            for (const auto& f : files) args += L" --file " + QuoteArg(f);
            Json result; std::wstring raw;
            if (!RunPythonJson(args, result, raw)) return PythonMissingText(raw);
            std::vector<Json> rows;
            if (const Json* results = result.get(L"results"); results && results->kind == Json::Array) rows = results->array;
            else rows.push_back(result);  // one file: its result is the whole answer
            for (size_t i = 0; i < rows.size(); ++i) {
                const Json& r = rows[i];
                const std::wstring kind = JsonString(r.get(L"imported"));
                std::wstring file = JsonString(r.get(L"file"));
                if (file.empty() && i < files.size()) file = files[i];
                if (kind == L"pairing") importedPairing = true;
                if (kind == L"token") importedToken = true;
                if (const Json* error = r.get(L"error"))
                    problems += L"\n" + file.substr(file.find_last_of(L"\\/") + 1) + L"：" + TransferError(JsonString(error));
            }
        }
        if (!problems.empty()) {
            if (!importedPairing && !importedToken) return L"没有导入：" + problems;
            // The account is here now; another try would only be refused as a name in use.
            const std::wstring done = std::wstring(L"已导入：") + (importedPairing ? L"配对 " : L"") + (importedToken ? L"token" : L"") + L"\n没有导入：" + problems;
            MessageBoxW(d.hwnd, done.c_str(), L"导入配对", MB_ICONWARNING | MB_OK);
        }
        return L"";
    };
    const bool accepted = RunDialog(ds);
    if (paste && (importedPairing || importedToken)) ClearClipboardIfHolds(g_hwnd, ds.fields[2].value);
    if (paste) SecureZeroMemory(ds.fields[2].value.data(), ds.fields[2].value.size() * sizeof(wchar_t));
    if (!accepted && !importedPairing && !importedToken) return;
    RequestRefresh(true);
    if (importedPairing) {
        if (ds.fields[startIndex].checked) {
            SetNotice(L"已导入账号 " + account + L"，正在后台启动守护进程。", NOTICE_SUCCESS);
            if (g_state.running) RestartDaemon(); else g_pairStartPending = true;  // starts once the new account shows up
        }
        else SetNotice(L"已导入账号 " + account + L"。启动守护进程后即可上线。", NOTICE_SUCCESS, 15000);
    } else if (importedToken) {
        SetNotice(L"已保存账号 " + account + L" 的 SDK token。", NOTICE_INFO, 15000);
        const std::wstring ask = L"已为 " + account + L" 保存 SDK token。现在用蓝牙配对它吗？";
        if (MessageBoxW(g_hwnd, ask.c_str(), L"添加账号", MB_ICONQUESTION | MB_YESNO) == IDYES) PairAccount(account != L"main", account);
    }
}

// The free name "添加账号" offers: dev1, dev2, …
bool AccountExists(const std::wstring& name) {
    const std::wstring dir = name == L"main" ? g_stateDir : g_stateDir + L"\\accounts\\" + name;
    return Exists(dir + L"\\pairing.json") || Exists(dir + L"\\sdk_token");
}
// Added with its SDK token, but the Bluetooth pairing never completed (musegadget.transfer.unfinished).
bool UnfinishedAccount(const std::wstring& name) {
    if (!ValidAccountName(name)) return false;
    const std::wstring dir = g_stateDir + L"\\accounts\\" + name;
    return Exists(dir + L"\\sdk_token") && !Exists(dir + L"\\pairing.json");
}
// Every account here by AccountExists (a pairing or a saved SDK token), the same test
// "添加账号" uses to refuse a name (musegadget.transfer.existing_names): the paired ones as
// the status shows them, then ones with only a token. Pickers of existing accounts list
// these, so an account added with only its token can be re-paired, exported or deleted.
std::vector<Account> ExistingAccounts() {
    std::vector<Account> list;
    for (const auto& a : g_state.accounts) if (AccountExists(a.name)) list.push_back(a);
    auto listed = [&list](const std::wstring& n) { return std::any_of(list.begin(), list.end(), [&n](const Account& a) { return a.name == n; }); };
    std::vector<std::wstring> extra;
    WIN32_FIND_DATAW fd{}; const std::wstring pattern = g_stateDir + L"\\accounts\\*"; HANDLE h = FindFirstFileW(pattern.c_str(), &fd);
    if (h != INVALID_HANDLE_VALUE) {
        do {
            const std::wstring n = fd.cFileName;
            if ((fd.dwFileAttributes & FILE_ATTRIBUTE_DIRECTORY) && ValidAccountName(n) && AccountExists(n) && !listed(n)) extra.push_back(n);
        } while (FindNextFileW(h, &fd));
        FindClose(h);
    }
    std::sort(extra.begin(), extra.end());
    if (AccountExists(L"main") && !listed(L"main")) extra.insert(extra.begin(), L"main");
    for (const auto& n : extra) { Account a; a.name = n; a.note = L"只有 SDK token，还没配对"; list.push_back(std::move(a)); }
    std::stable_partition(list.begin(), list.end(), [](const Account& a) { return a.name == L"main"; });  // main first
    return list;
}
std::wstring SuggestAccountName() {
    for (int n = 1; n < 1000; ++n) {
        const std::wstring name = L"dev" + std::to_wstring(n);
        if (!AccountExists(name) && !Exists(g_stateDir + L"\\accounts\\" + name)) return name;
    }
    return L"";
}

// "替换配对": an account already here takes another device's pairing.json in place of its
// own, after the owner confirms (it disconnects). Only a pairing file is taken here.
void ReplacePairing() {
    const std::vector<Account> accounts = ExistingAccounts();
    if (accounts.empty()) { SetNotice(L"还没有账号。先“添加账号”。", NOTICE_INFO); return; }
    DialogState ds; ds.title = L"替换配对"; ds.okLabel = L"替换";
    ds.intro = L"用另一台设备导出的 pairing.json 替换这个账号现在的配对。这个账号会先断开，原来的配对被覆盖（SDK token 保留）。只想加一个新账号，请用“添加账号”。";
    Field target; target.kind = FIELD_COMBO; target.label = L"替换哪个账号的配对";
    std::vector<std::wstring> ids;
    for (const auto& a : accounts) { target.options.push_back(a.Choice()); ids.push_back(a.name); }
    Field box; box.kind = FIELD_MULTILINE; box.label = L"粘贴 pairing.json 的全部内容";
    { std::wstring clip = ClipboardText(g_hwnd); if (clip.find(L"node_id") != std::wstring::npos) box.value = clip; SecureZeroMemory(clip.data(), clip.size() * sizeof(wchar_t)); }
    Field pick; pick.kind = FIELD_BUTTON; pick.label = L"从文件读取…";
    pick.onClick = [](DialogState& d) {
        IFileOpenDialog* picker = nullptr;
        if (FAILED(CoCreateInstance(CLSID_FileOpenDialog, nullptr, CLSCTX_INPROC_SERVER, IID_PPV_ARGS(&picker)))) return;
        const COMDLG_FILTERSPEC filters[] = {{L"配对文件 (pairing.json)", L"*.json"}, {L"所有文件", L"*.*"}};
        picker->SetFileTypes(2, filters); picker->SetTitle(L"选择 pairing.json");
        IShellItem* item = nullptr; PWSTR path = nullptr;
        if (SUCCEEDED(picker->Show(d.hwnd)) && SUCCEEDED(picker->GetResult(&item))) {
            if (SUCCEEDED(item->GetDisplayName(SIGDN_FILESYSPATH, &path))) {
                std::wstring text = ReadText(path);
                d.fields[1].value = text;
                if (d.fields[1].hwnd) SetWindowTextW(d.fields[1].hwnd, text.c_str());
                SecureZeroMemory(text.data(), text.size() * sizeof(wchar_t));
                CoTaskMemFree(path);
            }
            item->Release();
        }
        picker->Release();
    };
    ds.fields = {target, box, pick};
    std::wstring account; bool replaced = false;
    ds.onOk = [&ids, &account, &replaced](DialogState& d) -> std::wstring {
        const int sel = d.fields[0].selected;
        if (sel < 0 || sel >= static_cast<int>(ids.size())) return L"请选择账号。";
        account = ids[static_cast<size_t>(sel)];
        std::wstring text = d.fields[1].hwnd ? WindowText(d.fields[1].hwnd) : d.fields[1].value;
        PastedFiles pasted;
        std::wstring written = WritePastedPairing(text, pasted);
        SecureZeroMemory(text.data(), text.size() * sizeof(wchar_t));
        if (!written.empty()) return written;
        std::wstring file;
        for (const auto& f : pasted.paths) if (f.size() >= 12 && f.compare(f.size() - 12, 12, L"pairing.json") == 0) file = f;
        if (file.empty()) return L"没有找到 pairing.json 的内容。换 SDK token 请重新蓝牙配对。";
        const std::wstring shown = AccountShown(account);
        const std::wstring ask = L"确定替换 " + shown + L" 的配对吗？\n\n它会断开，原来的配对被覆盖，无法撤销（除非之前导出过）。";
        if (MessageBoxW(d.hwnd, ask.c_str(), L"替换配对", MB_ICONWARNING | MB_YESNO | MB_DEFBUTTON2) != IDYES) return L"已取消。";
        auto run = [&](bool force) -> std::wstring {
            Json result; std::wstring raw;
            std::wstring args = L"--account " + QuoteArg(account) + L" import --expect pairing --replace";
            if (force) args += L" --force";
            args += L" " + QuoteArg(file);
            if (!RunPythonJson(args, result, raw)) return PythonMissingText(raw);
            if (const Json* results = result.get(L"results"); results && results->kind == Json::Array && !results->array.empty()) {
                const Json& r = results->array[0];
                if (JsonString(r.get(L"imported")) == L"pairing") { replaced = true; return L""; }
                if (const Json* error = r.get(L"error")) return JsonString(error);
            }
            return L"导入没有给出结果。";
        };
        std::wstring error = run(false);
        if (error.find(L"newer tokens for this pairing") != std::wstring::npos &&
            MessageBoxW(d.hwnd, L"这台电脑上这份配对的令牌比文件里的更新（令牌会轮换，旧令牌可能已经作废）。仍用文件覆盖吗？",
                        L"替换配对", MB_ICONWARNING | MB_YESNO | MB_DEFBUTTON2) == IDYES) error = run(true);
        return error.empty() ? L"" : TransferError(error);
    };
    const bool accepted = RunDialog(ds);
    if (replaced) ClearClipboardIfHolds(g_hwnd, ds.fields[1].value);
    SecureZeroMemory(ds.fields[1].value.data(), ds.fields[1].value.size() * sizeof(wchar_t));
    if (!accepted || !replaced) return;
    RequestRefresh(true);
    SetNotice(L"已替换账号 " + AccountShown(account) + L" 的配对，正在重启守护进程。", NOTICE_SUCCESS, 15000);
    if (g_state.running) RestartDaemon();
}

// ---------------------------------------------------------------------------------------------
// Dispatch and state handling
// ---------------------------------------------------------------------------------------------
void Dispatch(Action action) {
    const int code = static_cast<int>(action);
    if (code >= ACT_ACCENT_0 && code < ACT_ACCENT_0 + kAccentCount) {
        g_accentIndex = code - ACT_ACCENT_0; SaveSetting(L"appearance", L"accent", g_accentIndex); RefreshTheme(); return;
    }
    if (code >= ACT_MODE_DARK && code <= ACT_MODE_SYSTEM) {
        g_themeMode = code - ACT_MODE_DARK; SaveSetting(L"appearance", L"mode", g_themeMode); RefreshTheme(); return;
    }
    if (code >= ACT_CHAT_THREAD_0 && code < ACT_CHAT_THREAD_0 + kChatMaxThreads) {
        const size_t i = static_cast<size_t>(code - ACT_CHAT_THREAD_0);
        if (i < g_chatThreads.size()) OpenChatThread(g_chatThreads[i].key);
        return;
    }
    if (code >= ACT_CHAT_FILTER_0 && code < ACT_CHAT_FILTER_0 + kChatMaxFilters) {
        const size_t i = static_cast<size_t>(code - ACT_CHAT_FILTER_0);
        if (i < g_chatFilterIds.size()) { g_chatFilter = g_chatFilterIds[i]; g_scrollPx = 1 << 28; LayoutMain(); }
        return;
    }
    switch (action) {
        case ACT_NAV_HOME: SelectPage(PAGE_HOME); break;
        case ACT_NAV_CHAT: if (g_page == PAGE_CHAT && !g_chatOpen.empty()) { g_chatOpen.clear(); g_scrollPx = 0; LayoutMain(); } else SelectPage(PAGE_CHAT); break;
        case ACT_OPEN_CHAT: g_chatOpen.clear(); SelectPage(PAGE_CHAT); break;
        case ACT_CHAT_BACK: g_chatOpen.clear(); g_chatFilter.clear(); g_scrollPx = 0; LayoutMain(); break;
        case ACT_NAV_ACCOUNTS: case ACT_GOTO_ACCOUNTS: SelectPage(PAGE_ACCOUNTS); break;
        case ACT_NAV_SETTINGS: SelectPage(PAGE_SETTINGS); break;
        case ACT_TOGGLE: ToggleDaemon(); break;
        case ACT_RESTART: RestartDaemon(false); break;
        case ACT_REFRESH: RequestRefresh(true); SetNotice(L"正在刷新状态…", NOTICE_INFO, 2500); break;
        case ACT_PAIR_MAIN: AddAccount(false); break;
        case ACT_PAIR_EXTRA: case ACT_ADD_TILE: AddAccount(true); break;
        case ACT_REPLACE_PAIRING: ReplacePairing(); break;
        case ACT_PRIMARY: EditPrimaryAccount(); break;
        case ACT_DEVICE_NAME: EditDeviceNames(); break;
        case ACT_EDIT_PROXY: EditProxy(); break;
        case ACT_OPT_INDICATOR: ToggleOption(L"indicator.enabled", true, L"操作提示浮层"); break;
        case ACT_OPT_SMOOTH_MOUSE: ToggleOption(L"mouse.smooth", false, L"平滑移动鼠标"); break;
        case ACT_OPT_FEEDBACK_CHAT: ToggleOption(L"feedback.chat", LegacyFeedbackChat(), L"操作反馈发到聊天"); break;
        case ACT_OPT_CAMERA: ToggleMedia(L"camera.enabled", L"webcam", L"允许 Muse 使用摄像头"); break;
        case ACT_OPT_MICROPHONE: ToggleMedia(L"microphone.enabled", L"microphone", L"允许 Muse 使用麦克风"); break;
        case ACT_PRIV_CAMERA: OpenPrivacySettings(L"ms-settings:privacy-webcam"); break;
        case ACT_PRIV_MICROPHONE: OpenPrivacySettings(L"ms-settings:privacy-microphone"); break;
        case ACT_ZADIG: {
            BtAdapter adapter;
            if (PrepareAdapter(adapter)) SetNotice(L"“" + adapter.name + L"”已是 WinUSB，可以配对。", NOTICE_SUCCESS);
            RequestRefresh(true);
            break;
        }
        case ACT_RESTORE_BT: RestoreBluetoothDriver(); break;
        case ACT_IMPORT_PAIRING: ImportPairing(); break;
        case ACT_PASTE_PAIRING: PastePairing(); break;
        case ACT_EXPORT_PAIRING: ExportPairing(); break;
        case ACT_DELETE_ACCOUNT: DeleteAccount(); break;
        case ACT_ACCOUNT_NOTE: EditAccountNote(); break;
        case ACT_AUTOSTART: if (RunScript(action, {L"autostart"}, false)) AddPending(action, true); LayoutContent(); break;
        case ACT_AUTOSTART_ADMIN: if (RunScript(action, {L"autostart-admin"}, false)) AddPending(action, true); LayoutContent(); break;
        case ACT_REMOVE_AUTOSTART:
            if (MessageBoxW(g_hwnd, L"卸载后，登录 Windows 时不再自动启动守护进程。\n\n确定卸载吗？", L"确认卸载登录自启", MB_ICONQUESTION | MB_YESNO | MB_DEFBUTTON2) == IDYES)
                if (RunScript(action, {L"autostart-remove"}, false)) { AddPending(action, false); LayoutContent(); }
            break;
        case ACT_START_FOREGROUND:
        case ACT_START_ADMIN:
            if (g_state.running) { SetNotice(L"守护进程已在运行。前台启动前请先停止它，避免两个实例争用同一身份。", NOTICE_WARNING); break; }
            RunScript(action, {action == ACT_START_ADMIN ? L"start-admin" : L"start"}, true, true);
            break;
        case ACT_LOGS: OpenTextFile(g_logFile, L"尚无守护进程日志。启动守护进程后，运行日志会追加到此文件。\r\n", L"运行日志"); break;
        case ACT_ACTION_LOG: OpenTextFile(g_actionLogFile, L"尚无操作记录。控制中心在后台执行的操作会记录到此文件。\r\n", L"操作日志"); break;
        case ACT_CLEAR_LOGS: ClearLog(g_logFile, {g_logFile + L".1", g_logFile + L".2", g_stateDir + L"\\winpair.log", g_appDir + L"\\winpair.log"}, L"运行日志"); break;
        case ACT_CLEAR_ACTION_LOG: ClearLog(g_actionLogFile, {g_actionLogFile + L".old"}, L"操作日志"); break;
        case ACT_CLEAR_AI_CHAT: ClearAiChat(); break;
        case ACT_STATE_DIR: OpenFolder(g_stateDir); break;
        case ACT_COMMANDS: OpenFolder(g_commandsDir); break;
        case ACT_RDP:
            if (MessageBoxW(g_hwnd, L"切换到本机控制台会断开当前远程桌面窗口，但桌面会继续运行。\n\n确定继续吗？",
                            L"确认切换 Windows 会话", MB_ICONWARNING | MB_YESNO | MB_DEFBUTTON2) == IDYES)
                RunScript(action, {L"rdp-confirmed"}, false);
            break;
        case ACT_MENU: RunScript(action, {L"menu"}, true, true); break;
        case ACT_EXIT: DestroyWindow(g_hwnd); break;
        default: break;
    }
}
void OnJobDone(std::unique_ptr<JobResult> result) {
    g_busy.erase(static_cast<int>(result->action));
    auto dropPending = [&]() {
        g_pending.erase(std::remove_if(g_pending.begin(), g_pending.end(), [&](const PendingOp& p) { return p.action == result->action; }), g_pending.end());
    };
    if (!result->launched) {
        dropPending(); SetNotice(L"无法启动 Windows PowerShell，操作未执行。", NOTICE_ERROR, 15000);
    } else if (result->exitCode == ERROR_CANCELLED && (result->action == ACT_TOGGLE || result->action == ACT_RESTART ||
                                                        result->action == ACT_AUTOSTART_ADMIN || result->action == ACT_REMOVE_AUTOSTART || result->action == ACT_RDP)) {
        // Muse-Gadget.ps1 exits 1223 when the UAC prompt was cancelled: nothing ran.
        dropPending();
        SetNotice(std::wstring(ActionName(result->action)) + L"已取消：没有获得管理员权限（UAC 被取消）。", NOTICE_WARNING, 15000);
    } else if (result->exitCode != 0 && (result->action == ACT_TOGGLE || result->action == ACT_RESTART || result->action == ACT_AUTOSTART ||
                                          result->action == ACT_AUTOSTART_ADMIN || result->action == ACT_REMOVE_AUTOSTART || result->action == ACT_RDP)) {
        dropPending();
        SetNotice(std::wstring(ActionName(result->action)) + L"失败（退出码 " + std::to_wstring(result->exitCode) + L"），详情见设置 › 操作日志。", NOTICE_ERROR, 20000);
    } else if (result->action == ACT_RDP) {
        SetNotice(L"已提交切换本机控制台。", NOTICE_SUCCESS);
    } else if (result->action == ACT_RESTORE_BT) {
        SetNotice(result->exitCode == 0 ? L"已恢复 Windows 蓝牙驱动。若蓝牙仍不可用，请重新插拔适配器或重启电脑。"
                                        : L"恢复蓝牙驱动没有完全成功，请在设备管理器里卸载该设备并勾选删除驱动。", result->exitCode == 0 ? NOTICE_SUCCESS : NOTICE_WARNING, 20000);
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
            case ACT_RESTART: done = !g_busy.count(ACT_RESTART) && g_state.running && g_state.diagnosticsFresh && g_state.daemonStartedAt >= it->sinceUnix - 1; break;
            case ACT_AUTOSTART: done = g_state.taskKnown && g_state.taskExists && !g_state.taskElevated; break;
            case ACT_AUTOSTART_ADMIN: done = g_state.taskKnown && g_state.taskExists && g_state.taskElevated; break;
            case ACT_REMOVE_AUTOSTART: done = g_state.taskKnown && !g_state.taskExists; break;
            default: done = true; break;
        }
        if (done) {
            if (it->action == ACT_TOGGLE) SetNotice(it->startTarget ? L"守护进程已在后台启动。" : L"守护进程已停止。", NOTICE_SUCCESS);
            else if (it->action == ACT_RESTART) SetNotice(L"守护进程已重启，新配置已生效。", NOTICE_SUCCESS);
            else if (it->action == ACT_REMOVE_AUTOSTART) SetNotice(L"登录自启已卸载。", NOTICE_SUCCESS);
            else SetNotice(L"登录自启已安装。", NOTICE_SUCCESS);
            it = g_pending.erase(it); continue;
        }
        const ULONGLONG timeout = it->action == ACT_RESTART ? kPendingTimeoutMs * 2 : kPendingTimeoutMs;
        if (now - it->since > timeout && !g_busy.count(it->action)) {
            SetNotice(std::wstring(ActionName(it->action)) + L"没有按时生效。若弹出了管理员确认请先处理，详情见设置 › 操作日志。", NOTICE_WARNING, 20000);
            it = g_pending.erase(it); continue;
        }
        ++it;
    }
    bool needTask = false;
    for (const auto& p : g_pending) if (p.action != ACT_TOGGLE && p.action != ACT_RESTART) needTask = true;
    if (needTask) g_taskCacheInvalid = true;
    g_fastPoll = !g_pending.empty();
}
void OnState(std::unique_ptr<AppState> state) {
    // An open conversation scrolled to the end follows new messages, like a chat app.
    if (g_page == PAGE_CHAT && !g_chatOpen.empty() && g_content) {
        const long long before = g_state.chat.empty() ? 0 : g_state.chat.front().seq;
        const long long after = state->chat.empty() ? 0 : state->chat.front().seq;
        RECT client{}; GetClientRect(g_content, &client);
        if (after != before && g_scrollPx >= D(g_contentHeightDip) - client.bottom - D(60)) g_scrollPx = 1 << 28;
    }
    g_state = std::move(*state);
    if (g_pairStartPending && !g_busy.count(ACT_TOGGLE) && !g_busy.count(ACT_RESTART)) {
        g_pairStartPending = false;
        if (g_state.running) RestartDaemon(false); else StartDaemon();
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
        std::wstring row = account.Shown() + (account.note.empty() ? L"" : L" · " + account.note) + L" · " + (!g_state.snapshotFresh ? L"状态未知" : (account.connected ? L"在线" : L"离线"));
        if (account.primary) row += L" · 主账号";
        if (!g_state.controller.empty() && g_state.controller == account.name) row += L" · 控制中";
        AppendMenuW(menu, MF_STRING | MF_GRAYED, 0, row.c_str());
    }
    AppendMenuW(menu, MF_SEPARATOR, 0, nullptr);
    AppendMenuW(menu, MF_STRING, 501, L"打开控制中心");
    const bool busy = DaemonBusy() || g_dialog != nullptr;
    const bool canToggle = !busy && (g_state.running || !g_state.accounts.empty());
    AppendMenuW(menu, MF_STRING | (canToggle ? 0 : MF_GRAYED), 502, busy ? L"处理中…" : (g_state.running ? L"停止守护进程" : L"启动守护进程"));
    if (g_state.running) AppendMenuW(menu, MF_STRING | (busy ? MF_GRAYED : 0), 504, L"重启守护进程");
    AppendMenuW(menu, MF_SEPARATOR, 0, nullptr);
    AppendMenuW(menu, MF_STRING | (g_dialog ? MF_GRAYED : 0), 503, L"退出 Muse Gadget Hub");
    SetMenuDefaultItem(menu, 501, FALSE);
    POINT p{}; GetCursorPos(&p); SetForegroundWindow(g_hwnd);
    g_menuOpen = true;
    UINT selected = TrackPopupMenu(menu, TPM_RIGHTBUTTON | TPM_RETURNCMD | TPM_NONOTIFY, p.x, p.y, 0, g_hwnd, nullptr);
    g_menuOpen = false;
    DestroyMenu(menu); PostMessageW(g_hwnd, WM_NULL, 0, 0);
    switch (selected) {
        case 501: ShowPanel(); break;
        case 502: ToggleDaemon(); break;
        case 503: Dispatch(ACT_EXIT); break;
        case 504: RestartDaemon(false); break;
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
// The relaunch never interrupts the user: not while a form, a message box or picker (main window
// disabled), the tray menu or a background job is open. It runs from the outermost message loop
// only, so no nested modal loop is ever left with a destroyed owner.
bool RelaunchBlocked() { return g_dialog != nullptr || g_menuOpen || !IsWindowEnabled(g_hwnd) || !g_busy.empty() || DaemonBusy(); }
void OnUpdatedExe() {
    if (g_relaunchPending || g_relaunchFailed) return;
    g_relaunchPending = true;
    if (RelaunchBlocked()) SetNotice(g_dialog ? L"界面已更新，关闭表单后自动重启界面" : L"界面已更新，当前操作完成后自动重启界面", NOTICE_INFO, 24ULL * 3600 * 1000);
}
void RelaunchAfterUpdate() {
    g_relaunchPending = false;
    const std::wstring target = UpdatedExePath(g_selfPath);
    if (target.empty()) { g_notice = Notice{}; InvalidateRect(g_hwnd, nullptr, FALSE); return; }
    std::wstring args = L"--after-update --page=" + std::to_wstring(static_cast<int>(g_page));
    if (!IsWindowVisible(g_hwnd)) args += L" --hidden";  // stays in the tray as it was
    NOTIFYICONDATAW nid{}; nid.cbSize = sizeof(nid); nid.hWnd = g_hwnd; nid.uID = kTrayId; Shell_NotifyIconW(NIM_DELETE, &nid);
    if (g_mutex) { ReleaseMutex(g_mutex); CloseHandle(g_mutex); g_mutex = nullptr; }
    DWORD pid = 0;
    if (!LaunchExe(target, args, &pid)) {
        const DWORD err = GetLastError();
        g_relaunchFailed = true;  // keep running the old UI; no retry loop
        g_mutex = CreateMutexW(nullptr, TRUE, kMutexName);
        AddTrayIcon();
        SetNotice(L"界面已更新，但无法启动新版界面（错误 " + std::to_wstring(err) + L"），请手动重新打开。", NOTICE_WARNING, 60000);
        return;
    }
    AllowSetForegroundWindow(pid ? pid : ASFW_ANY);
    DestroyWindow(g_hwnd);
}
// Called by the outermost message loop after each message.
void MaybeRelaunchAfterUpdate() {
    if (!g_relaunchPending || !g_hwnd || RelaunchBlocked()) return;
    RelaunchAfterUpdate();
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
        case kUpdatedMessage: OnUpdatedExe(); return 0;
        case WM_SETTINGCHANGE:
            if (g_themeMode == THEME_SYSTEM && lp && wcscmp(reinterpret_cast<const wchar_t*>(lp), L"ImmersiveColorSet") == 0) RefreshTheme();
            break;
        case WM_THEMECHANGED: case WM_SYSCOLORCHANGE: if (g_themeMode == THEME_SYSTEM) RefreshTheme(); break;
        case WM_DPICHANGED: {
            g_dpi = HIWORD(wp); ClearFonts(true);  // an open dialog's controls keep theirs until it closes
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
    if (msg.message != WM_KEYDOWN || g_dialog) return false;
    if (msg.hwnd != g_hwnd && !IsChild(g_hwnd, msg.hwnd)) return false;
    const bool ctrl = (GetKeyState(VK_CONTROL) & 0x8000) != 0;
    if (ctrl && msg.wParam >= '1' && msg.wParam <= '4') {   // in sidebar order
        static const Page order[4] = {PAGE_HOME, PAGE_CHAT, PAGE_ACCOUNTS, PAGE_SETTINGS};
        SelectPage(order[msg.wParam - '1']); return true;
    }
    if (msg.wParam == VK_F5) { Dispatch(ACT_REFRESH); return true; }
    if (msg.wParam == VK_TAB && !ctrl && (GetKeyState(VK_MENU) & 0x8000) == 0) return MoveFocus((GetKeyState(VK_SHIFT) & 0x8000) != 0);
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

    // Command line: --after-update (relaunched by the old GUI), --page=N, --hidden.
    bool startHidden = false; int startPage = -1;
    {
        int argc = 0;
        if (LPWSTR* argv = CommandLineToArgvW(GetCommandLineW(), &argc)) {
            for (int i = 1; i < argc; ++i) {
                const std::wstring a = argv[i];
                if (a == L"--after-update") g_afterUpdate = true;
                else if (a == L"--hidden") startHidden = true;
                else if (a.rfind(L"--page=", 0) == 0) startPage = _wtoi(a.c_str() + 7);
            }
            LocalFree(argv);
        }
    }
    g_selfPath = ModulePath();
    // Started as the renamed-aside .old while the updated exe is already there: hand over and exit.
    {
        const std::wstring target = UpdatedExePath(g_selfPath);
        if (!target.empty() && LaunchExe(target, L"--after-update")) return 0;
    }

    HANDLE mutex = CreateMutexW(nullptr, TRUE, kMutexName);
    // The old GUI releases the mutex just before launching us; allow it a moment to exit.
    for (int tries = 0; g_afterUpdate && mutex && GetLastError() == ERROR_ALREADY_EXISTS && tries < 50; ++tries) {
        CloseHandle(mutex); Sleep(100);
        mutex = CreateMutexW(nullptr, TRUE, kMutexName);
    }
    if (mutex && GetLastError() == ERROR_ALREADY_EXISTS) {
        if (HWND existing = FindWindowW(kClassName, nullptr)) {
            DWORD owner = 0; GetWindowThreadProcessId(existing, &owner);
            AllowSetForegroundWindow(owner ? owner : ASFW_ANY);
            PostMessageW(existing, kShowMessage, 0, 0);
        }
        CloseHandle(mutex); return 0;
    }
    g_mutex = mutex;

    Gdiplus::GdiplusStartupInput gdiplusInput; Gdiplus::GdiplusStartup(&g_gdiplusToken, &gdiplusInput, nullptr);
    wchar_t module[MAX_PATH]{}; GetModuleFileNameW(nullptr, module, MAX_PATH); g_appDir = module;
    size_t slash = g_appDir.find_last_of(L"\\/"); if (slash != std::wstring::npos) g_appDir.resize(slash);
    g_psScript = g_appDir + L"\\Muse-Gadget.ps1";
    std::wstring local = GetEnv(L"LOCALAPPDATA"); if (local.empty()) local = g_appDir;
    g_stateDir = local + L"\\MuseGadgetWin"; g_logFile = g_stateDir + L"\\windaemon.log"; g_actionLogFile = g_stateDir + L"\\gui-actions.log";
    g_settingsFile = g_stateDir + L"\\ui-theme.ini";
    g_commandsDir = GetEnv(L"MUSEGADGET_COMMANDS_DIR"); if (g_commandsDir.empty()) g_commandsDir = g_stateDir + L"\\commands";
    LoadSettings();
    if (g_afterUpdate) g_closeHintShown = true;  // the tray hint was already given by the previous UI
    if (startPage >= PAGE_HOME && startPage <= PAGE_CHAT) g_page = static_cast<Page>(startPage);
    CoInitializeEx(nullptr, COINIT_APARTMENTTHREADED | COINIT_DISABLE_OLE1DDE);  // file/folder pickers
    // Child Python processes stream UTF-8 output without buffering (pairing progress).
    SetEnvironmentVariableW(L"PYTHONIOENCODING", L"utf-8");
    SetEnvironmentVariableW(L"PYTHONUNBUFFERED", L"1");
    g_taskbarCreated = RegisterWindowMessageW(L"TaskbarCreated");

    HDC screen = GetDC(nullptr); g_dpi = screen ? GetDeviceCaps(screen, LOGPIXELSX) : 96; if (screen) ReleaseDC(nullptr, screen);
    g_iconLarge = LoadAppIcon(GetSystemMetrics(SM_CXICON) * 2);
    g_iconSmall = LoadAppIcon(GetSystemMetrics(SM_CXSMICON));

    WNDCLASSEXW wc{}; wc.cbSize = sizeof(wc); wc.lpfnWndProc = WindowProc; wc.hInstance = instance;
    wc.hIcon = LoadAppIcon(GetSystemMetrics(SM_CXICON)); wc.hIconSm = g_iconSmall; wc.hCursor = LoadCursorW(nullptr, IDC_ARROW);
    wc.hbrBackground = nullptr; wc.lpszClassName = kClassName;
    WNDCLASSEXW content{}; content.cbSize = sizeof(content); content.lpfnWndProc = ContentProc; content.hInstance = instance;
    content.hCursor = LoadCursorW(nullptr, IDC_ARROW); content.lpszClassName = kContentClassName;
    WNDCLASSEXW dialog{}; dialog.cbSize = sizeof(dialog); dialog.lpfnWndProc = DialogProc; dialog.hInstance = instance;
    dialog.hCursor = LoadCursorW(nullptr, IDC_ARROW); dialog.hIcon = wc.hIcon; dialog.hIconSm = g_iconSmall; dialog.lpszClassName = kDialogClassName;
    if (!RegisterClassExW(&wc) || !RegisterClassExW(&content) || !RegisterClassExW(&dialog)) { MessageBoxW(nullptr, L"无法注册窗口类。", L"Muse Gadget Hub", MB_ICONERROR); return 1; }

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

    if (startHidden) g_windowVisible = false;
    else if (g_afterUpdate) { ShowWindow(g_hwnd, SW_SHOWNORMAL); SetForegroundWindow(g_hwnd); }
    else ShowWindow(g_hwnd, showCmd == SW_HIDE || showCmd == SW_MINIMIZE || showCmd == SW_SHOWMINNOACTIVE ? SW_SHOWNORMAL : showCmd);
    if (!startHidden) UpdateWindow(g_hwnd);
    MSG msg{};
    while (GetMessageW(&msg, nullptr, 0, 0) > 0) {
        if (HandleShortcut(msg)) { MaybeRelaunchAfterUpdate(); continue; }
        if (!IsDialogMessageW(g_hwnd, &msg)) { TranslateMessage(&msg); DispatchMessageW(&msg); }
        MaybeRelaunchAfterUpdate();  // the 1 s tick timer wakes this loop even when idle
    }
    if (g_iconLarge) DestroyIcon(g_iconLarge);
    if (g_iconSmall) DestroyIcon(g_iconSmall);
    Gdiplus::GdiplusShutdown(g_gdiplusToken);
    if (g_mutex) CloseHandle(g_mutex);
    return static_cast<int>(msg.wParam);
}
