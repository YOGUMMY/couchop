// Shared Windows helpers for couchhop (C++ port).
#include "common.h"
#include "json.h"

#include <shellapi.h>

#include <algorithm>
#include <chrono>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <mutex>
#include <thread>

namespace ch {

int Config::g_proxyPort = 41987;
std::atomic<bool> g_consoleMode{true};
static HANDLE g_instanceMutex = nullptr;

void ConsoleOut(const std::string& line) {
    if (!g_consoleMode.load()) return;
    std::string text = line + "\n";
    fwrite(text.data(), 1, text.size(), stdout);
    fflush(stdout);
}

static std::wstring EnvOr(const wchar_t* name, const std::wstring& fallback) {
    std::wstring value = EnvGetW(name);
    return value.empty() ? fallback : value;
}

std::wstring EnvGetW(const wchar_t* name) {
    DWORD need = GetEnvironmentVariableW(name, nullptr, 0);
    if (need == 0) return L"";
    std::wstring buf(need, L'\0');
    DWORD got = GetEnvironmentVariableW(name, buf.data(), need);
    if (got == 0) return L"";
    buf.resize(got);
    return buf;
}

std::string EnvGetA(const char* name) {
    std::wstring w = EnvGetW(Utf8ToWide(name).c_str());
    return WideToUtf8(w);
}

void Config::initFromEnv() {
    std::string raw = Trim(EnvGetA("COUCHHOP_PORT"));
    if (!raw.empty()) {
        try {
            int port = std::stoi(raw);
            if (port >= 1 && port <= 65535) g_proxyPort = port;
        } catch (...) {
        }
    }
}

std::string WideToUtf8(const std::wstring& w) {
    if (w.empty()) return "";
    int need = WideCharToMultiByte(CP_UTF8, 0, w.data(), (int)w.size(), nullptr, 0, nullptr, nullptr);
    if (need <= 0) return "";
    std::string out((size_t)need, '\0');
    WideCharToMultiByte(CP_UTF8, 0, w.data(), (int)w.size(), out.data(), need, nullptr, nullptr);
    return out;
}

std::wstring Utf8ToWide(const std::string& s) {
    if (s.empty()) return L"";
    int need = MultiByteToWideChar(CP_UTF8, 0, s.data(), (int)s.size(), nullptr, 0);
    if (need <= 0) return L"";
    std::wstring out((size_t)need, L'\0');
    MultiByteToWideChar(CP_UTF8, 0, s.data(), (int)s.size(), out.data(), need);
    return out;
}

std::string Trim(const std::string& s) {
    size_t a = 0, b = s.size();
    while (a < b && (unsigned char)s[a] <= ' ') a++;
    while (b > a && (unsigned char)s[b - 1] <= ' ') b--;
    return s.substr(a, b - a);
}

std::string Lower(std::string s) {
    for (char& c : s) {
        if (c >= 'A' && c <= 'Z') c = (char)(c - 'A' + 'a');
    }
    return s;
}

bool StartsWith(const std::string& s, const std::string& prefix) {
    return s.size() >= prefix.size() && s.compare(0, prefix.size(), prefix) == 0;
}

bool EndsWith(const std::string& s, const std::string& suffix) {
    return s.size() >= suffix.size() && s.compare(s.size() - suffix.size(), suffix.size(), suffix) == 0;
}

std::vector<std::string> Split(const std::string& s, char delim) {
    std::vector<std::string> out;
    size_t start = 0;
    while (true) {
        size_t pos = s.find(delim, start);
        if (pos == std::string::npos) {
            out.push_back(s.substr(start));
            break;
        }
        out.push_back(s.substr(start, pos - start));
        start = pos + 1;
    }
    return out;
}

std::string Join(const std::vector<std::string>& parts, const std::string& sep) {
    std::string out;
    for (size_t i = 0; i < parts.size(); i++) {
        if (i) out += sep;
        out += parts[i];
    }
    return out;
}

std::string ReplaceAll(std::string s, const std::string& from, const std::string& to) {
    if (from.empty()) return s;
    size_t pos = 0;
    while ((pos = s.find(from, pos)) != std::string::npos) {
        s.replace(pos, from.size(), to);
        pos += to.size();
    }
    return s;
}

std::vector<std::string> SplitLines(const std::string& text) {
    std::vector<std::string> lines;
    std::string cur;
    for (char c : text) {
        if (c == '\n') {
            if (!cur.empty() && cur.back() == '\r') cur.pop_back();
            lines.push_back(cur);
            cur.clear();
        } else {
            cur.push_back(c);
        }
    }
    if (!cur.empty()) {
        if (cur.back() == '\r') cur.pop_back();
        lines.push_back(cur);
    }
    return lines;
}

std::wstring JoinPath(const std::wstring& a, const std::wstring& b) {
    if (a.empty()) return b;
    if (b.empty()) return a;
    wchar_t last = a.back();
    if (last == L'\\' || last == L'/') return a + b;
    return a + L"\\" + b;
}

std::wstring ParentDir(const std::wstring& path) {
    size_t pos = path.find_last_of(L"\\/");
    if (pos == std::wstring::npos) return L"";
    return path.substr(0, pos);
}

std::wstring FileName(const std::wstring& path) {
    size_t pos = path.find_last_of(L"\\/");
    if (pos == std::wstring::npos) return path;
    return path.substr(pos + 1);
}

std::wstring Config::homeDir() {
    return EnvOr(L"COUCHHOP_HOME", JoinPath(LocalAppData(), L"couchhop"));
}
std::wstring Config::stateDir() { return JoinPath(homeDir(), L"state"); }
std::wstring Config::guardDir() { return JoinPath(stateDir(), L"guard"); }
std::wstring Config::logDir() { return JoinPath(homeDir(), L"logs"); }
std::wstring Config::continueDir() { return JoinPath(guardDir(), L"continue"); }
std::wstring Config::logFile() { return JoinPath(logDir(), L"couchhop.log"); }
std::wstring Config::heartbeatFile() { return JoinPath(stateDir(), L"heartbeat.json"); }
std::wstring Config::guardStateFile() { return JoinPath(stateDir(), L"guard.json"); }
std::wstring Config::epochFile() { return JoinPath(stateDir(), L"epoch"); }
std::wstring Config::pauseFile() { return JoinPath(stateDir(), L"pause.json"); }
std::wstring Config::quitFile() { return JoinPath(stateDir(), L"quit"); }
std::wstring Config::warpLeakFile() { return JoinPath(stateDir(), L"warp_leak.json"); }
std::wstring Config::probeStateFile() { return JoinPath(guardDir(), L"ip_probe.json"); }
std::wstring Config::probeDir() { return JoinPath(guardDir(), L"ip-test"); }
std::wstring Config::probeLogFile() { return JoinPath(guardDir(), L"ip_probe.log"); }
std::wstring Config::resumeResultFile() { return JoinPath(guardDir(), L"resume_result.json"); }
std::wstring Config::kickFile() { return JoinPath(guardDir(), L"kick"); }
std::wstring Config::rescueFile() { return JoinPath(guardDir(), L"rescue"); }
std::wstring Config::opencodeDir() {
    return EnvOr(L"COUCHHOP_OPENCODE_DIR", JoinPath(JoinPath(UserProfile(), L".local"), L"share\\opencode"));
}
std::wstring Config::opencodeLog() {
    return EnvOr(L"COUCHHOP_OPENCODE_LOG", JoinPath(JoinPath(opencodeDir(), L"log"), L"opencode.log"));
}
std::wstring Config::opencodeConfigDir() {
    return EnvOr(L"COUCHHOP_OPENCODE_CONFIG", JoinPath(JoinPath(UserProfile(), L".config"), L"opencode"));
}
std::wstring Config::exeDir() {
    std::wstring buf(32768, L'\0');
    DWORD n = GetModuleFileNameW(nullptr, buf.data(), (DWORD)buf.size());
    if (n == 0) return L"";
    buf.resize(n);
    return ParentDir(buf);
}

std::wstring UserProfile() { return EnvOr(L"USERPROFILE", L""); }
std::wstring LocalAppData() {
    std::wstring v = EnvGetW(L"LOCALAPPDATA");
    if (!v.empty()) return v;
    return JoinPath(UserProfile(), L"AppData\\Local");
}
std::wstring RoamingAppData() {
    std::wstring v = EnvGetW(L"APPDATA");
    if (!v.empty()) return v;
    return JoinPath(UserProfile(), L"AppData\\Roaming");
}

bool FileExists(const std::wstring& path) {
    if (path.empty()) return false;
    DWORD attr = GetFileAttributesW(path.c_str());
    return attr != INVALID_FILE_ATTRIBUTES && !(attr & FILE_ATTRIBUTE_DIRECTORY);
}

bool DirExists(const std::wstring& path) {
    if (path.empty()) return false;
    DWORD attr = GetFileAttributesW(path.c_str());
    return attr != INVALID_FILE_ATTRIBUTES && (attr & FILE_ATTRIBUTE_DIRECTORY);
}

bool MakeDirs(const std::wstring& path) {
    if (path.empty()) return true;
    if (DirExists(path)) return true;
    std::wstring parent = ParentDir(path);
    if (!parent.empty() && parent != path) MakeDirs(parent);
    if (CreateDirectoryW(path.c_str(), nullptr)) return true;
    return GetLastError() == ERROR_ALREADY_EXISTS;
}

void EnsureDirs() {
    MakeDirs(Config::homeDir());
    MakeDirs(Config::stateDir());
    MakeDirs(Config::guardDir());
    MakeDirs(Config::logDir());
    MakeDirs(Config::continueDir());
}

bool ReadFileBytes(const std::wstring& path, std::string& out) {
    HANDLE h = CreateFileW(path.c_str(), GENERIC_READ,
                           FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE,
                           nullptr, OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, nullptr);
    if (h == INVALID_HANDLE_VALUE) return false;
    LARGE_INTEGER size{};
    if (!GetFileSizeEx(h, &size) || size.QuadPart < 0) {
        CloseHandle(h);
        return false;
    }
    out.clear();
    out.reserve((size_t)size.QuadPart);
    char buf[65536];
    DWORD got = 0;
    while (ReadFile(h, buf, sizeof(buf), &got, nullptr) && got > 0) out.append(buf, got);
    CloseHandle(h);
    return true;
}

bool WriteFileBytes(const std::wstring& path, const std::string& data) {
    HANDLE h = CreateFileW(path.c_str(), GENERIC_WRITE, FILE_SHARE_READ, nullptr,
                           CREATE_ALWAYS, FILE_ATTRIBUTE_NORMAL, nullptr);
    if (h == INVALID_HANDLE_VALUE) return false;
    size_t off = 0;
    bool ok = true;
    while (off < data.size()) {
        DWORD chunk = (DWORD)std::min<size_t>(data.size() - off, 1u << 20);
        DWORD wrote = 0;
        if (!WriteFile(h, data.data() + off, chunk, &wrote, nullptr) || wrote == 0) {
            ok = false;
            break;
        }
        off += wrote;
    }
    CloseHandle(h);
    return ok;
}

bool WriteFileAtomic(const std::wstring& path, const std::string& data) {
    MakeDirs(ParentDir(path));
    std::wstring tmp = path + L"." + std::to_wstring(GetCurrentProcessId()) + L".tmp";
    if (!WriteFileBytes(tmp, data)) {
        RemoveFileQuiet(tmp);
        return false;
    }
    if (!MoveFileExW(tmp.c_str(), path.c_str(), MOVEFILE_REPLACE_EXISTING | MOVEFILE_WRITE_THROUGH)) {
        RemoveFileQuiet(tmp);
        return false;
    }
    return true;
}

bool RemoveFile(const std::wstring& path) {
    return DeleteFileW(path.c_str()) != 0;
}

void RemoveFileQuiet(const std::wstring& path) {
    DeleteFileW(path.c_str());
}

int64_t FileSize(const std::wstring& path) {
    WIN32_FILE_ATTRIBUTE_DATA info{};
    if (!GetFileAttributesExW(path.c_str(), GetFileExInfoStandard, &info)) return -1;
    if (info.dwFileAttributes & FILE_ATTRIBUTE_DIRECTORY) return -1;
    uint64_t hi = (uint64_t)info.nFileSizeHigh;
    uint64_t lo = (uint64_t)info.nFileSizeLow;
    return (int64_t)((hi << 32) | lo);
}

double FileMtime(const std::wstring& path) {
    WIN32_FILE_ATTRIBUTE_DATA info{};
    if (!GetFileAttributesExW(path.c_str(), GetFileExInfoStandard, &info)) return -1.0;
    ULARGE_INTEGER t;
    t.LowPart = info.ftLastWriteTime.dwLowDateTime;
    t.HighPart = info.ftLastWriteTime.dwHighDateTime;
    const uint64_t epochDiff = 116444736000000000ULL;
    if (t.QuadPart < epochDiff) return 0.0;
    return (double)(t.QuadPart - epochDiff) / 10000000.0;
}

void AppendLog(const std::wstring& path, const std::string& message, size_t maxBytes) {
    MakeDirs(ParentDir(path));
    int64_t size = FileSize(path);
    if (size > (int64_t)maxBytes) {
        std::wstring backup = path + L".1";
        RemoveFileQuiet(backup);
        MoveFileExW(path.c_str(), backup.c_str(), MOVEFILE_REPLACE_EXISTING);
    }
    SYSTEMTIME st{};
    GetLocalTime(&st);
    char stamp[32];
    snprintf(stamp, sizeof(stamp), "%02d-%02d %02d:%02d:%02d ", st.wMonth, st.wDay, st.wHour, st.wMinute, st.wSecond);
    std::string line = std::string(stamp) + message + "\n";
    HANDLE h = CreateFileW(path.c_str(), FILE_APPEND_DATA, FILE_SHARE_READ | FILE_SHARE_WRITE,
                           nullptr, OPEN_ALWAYS, FILE_ATTRIBUTE_NORMAL, nullptr);
    if (h == INVALID_HANDLE_VALUE) return;
    DWORD wrote = 0;
    WriteFile(h, line.data(), (DWORD)line.size(), &wrote, nullptr);
    CloseHandle(h);
}

std::wstring QuoteArg(const std::wstring& arg) {
    if (arg.empty()) return L"\"\"";
    if (arg.find_first_of(L" \t\n\v\"") == std::wstring::npos) return arg;
    std::wstring out = L"\"";
    size_t backslashes = 0;
    for (wchar_t c : arg) {
        if (c == L'\\') {
            backslashes++;
            continue;
        }
        if (c == L'"') {
            out.append(backslashes * 2 + 1, L'\\');
            out.push_back(L'"');
            backslashes = 0;
            continue;
        }
        if (backslashes) {
            out.append(backslashes, L'\\');
            backslashes = 0;
        }
        out.push_back(c);
    }
    if (backslashes) out.append(backslashes * 2, L'\\');
    out.push_back(L'"');
    return out;
}

std::wstring BuildCommandLine(const std::vector<std::wstring>& args) {
    std::wstring line;
    for (size_t i = 0; i < args.size(); i++) {
        if (i) line.push_back(L' ');
        line += QuoteArg(args[i]);
    }
    return line;
}

static bool RunHiddenImpl(const std::wstring& commandLine, int timeoutMs, std::string* output, DWORD* exitCode) {
    SECURITY_ATTRIBUTES sa{};
    sa.nLength = sizeof(sa);
    sa.bInheritHandle = TRUE;
    HANDLE hRead = nullptr, hWrite = nullptr;
    if (!CreatePipe(&hRead, &hWrite, &sa, 0)) return false;
    SetHandleInformation(hRead, HANDLE_FLAG_INHERIT, 0);
    HANDLE hNul = CreateFileW(L"NUL", GENERIC_READ, FILE_SHARE_READ | FILE_SHARE_WRITE, &sa,
                              OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, nullptr);
    STARTUPINFOW si{};
    si.cb = sizeof(si);
    si.dwFlags = STARTF_USESTDHANDLES;
    si.hStdInput = hNul;
    si.hStdOutput = hWrite;
    si.hStdError = hWrite;
    PROCESS_INFORMATION pi{};
    std::wstring cmd = commandLine;
    cmd.reserve(cmd.size() + 1);
    BOOL ok = CreateProcessW(nullptr, cmd.data(), nullptr, nullptr, TRUE,
                             CREATE_NO_WINDOW | CREATE_UNICODE_ENVIRONMENT, nullptr, nullptr, &si, &pi);
    CloseHandle(hWrite);
    if (hNul != INVALID_HANDLE_VALUE) CloseHandle(hNul);
    if (!ok) {
        CloseHandle(hRead);
        return false;
    }
    ULONGLONG start = GetTickCount64();
    std::string out;
    bool timedOut = false;
    while (true) {
        DWORD avail = 0;
        if (PeekNamedPipe(hRead, nullptr, 0, nullptr, &avail, nullptr) && avail > 0) {
            char buf[4096];
            DWORD want = std::min<DWORD>(avail, (DWORD)sizeof(buf));
            DWORD got = 0;
            if (ReadFile(hRead, buf, want, &got, nullptr) && got > 0) {
                out.append(buf, got);
                continue;
            }
        }
        DWORD w = WaitForSingleObject(pi.hProcess, 15);
        if (w == WAIT_OBJECT_0) {
            while (PeekNamedPipe(hRead, nullptr, 0, nullptr, &avail, nullptr) && avail > 0) {
                char buf[4096];
                DWORD want = std::min<DWORD>(avail, (DWORD)sizeof(buf));
                DWORD got = 0;
                if (!ReadFile(hRead, buf, want, &got, nullptr) || got == 0) break;
                out.append(buf, got);
            }
            break;
        }
        if (timeoutMs >= 0 && (int64_t)(GetTickCount64() - start) > timeoutMs) {
            timedOut = true;
            TerminateProcess(pi.hProcess, 1);
            WaitForSingleObject(pi.hProcess, 1500);
            break;
        }
    }
    DWORD code = 1;
    GetExitCodeProcess(pi.hProcess, &code);
    CloseHandle(pi.hThread);
    CloseHandle(pi.hProcess);
    CloseHandle(hRead);
    if (output) *output = out;
    if (exitCode) *exitCode = code;
    return !timedOut;
}

bool RunHiddenArgs(const std::vector<std::wstring>& args, int timeoutMs, std::string* output, DWORD* exitCode) {
    return RunHiddenImpl(BuildCommandLine(args), timeoutMs, output, exitCode);
}

bool SpawnDetached(const std::vector<std::wstring>& args, const std::wstring& cwd) {
    std::wstring cmd = BuildCommandLine(args);
    cmd.reserve(cmd.size() + 1);
    STARTUPINFOW si{};
    si.cb = sizeof(si);
    PROCESS_INFORMATION pi{};
    const wchar_t* cwdPtr = cwd.empty() ? nullptr : cwd.c_str();
    BOOL ok = CreateProcessW(nullptr, cmd.data(), nullptr, nullptr, FALSE,
                             CREATE_NO_WINDOW | DETACHED_PROCESS | CREATE_UNICODE_ENVIRONMENT,
                             nullptr, cwdPtr, &si, &pi);
    if (!ok) return false;
    CloseHandle(pi.hThread);
    CloseHandle(pi.hProcess);
    return true;
}

bool ConnectWithTimeout(SOCKET s, const sockaddr* addr, int addrLen, int timeoutMs) {
    u_long nonblocking = 1;
    ioctlsocket(s, FIONBIO, &nonblocking);
    int rc = connect(s, addr, addrLen);
    bool ok = false;
    if (rc == 0) {
        ok = true;
    } else {
        int err = WSAGetLastError();
        if (err == WSAEWOULDBLOCK || err == WSAEINPROGRESS || err == WSAEINVAL) {
            fd_set wfds;
            FD_ZERO(&wfds);
            FD_SET(s, &wfds);
            timeval tv{};
            tv.tv_sec = timeoutMs / 1000;
            tv.tv_usec = (timeoutMs % 1000) * 1000;
            if (select(0, nullptr, &wfds, nullptr, &tv) > 0) {
                int soerr = 0;
                int len = sizeof(soerr);
                if (getsockopt(s, SOL_SOCKET, SO_ERROR, (char*)&soerr, &len) == 0 && soerr == 0) ok = true;
            }
        }
    }
    u_long blocking = 0;
    ioctlsocket(s, FIONBIO, &blocking);
    return ok;
}

bool SendAll(SOCKET s, const char* data, size_t len) {
    size_t off = 0;
    while (off < len) {
        int chunk = (int)std::min<size_t>(len - off, 1u << 20);
        int sent = send(s, data + off, chunk, 0);
        if (sent <= 0) return false;
        off += (size_t)sent;
    }
    return true;
}

bool RecvExact(SOCKET s, char* data, size_t len) {
    size_t off = 0;
    while (off < len) {
        int got = recv(s, data + off, (int)(len - off), 0);
        if (got <= 0) return false;
        off += (size_t)got;
    }
    return true;
}

void CloseSocket(SOCKET s) {
    if (s != INVALID_SOCKET) closesocket(s);
}

bool PortOpen(int port, int timeoutMs) {
    SOCKET s = socket(AF_INET, SOCK_STREAM, IPPROTO_TCP);
    if (s == INVALID_SOCKET) return false;
    sockaddr_in addr{};
    addr.sin_family = AF_INET;
    addr.sin_port = htons((u_short)port);
    addr.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
    bool ok = ConnectWithTimeout(s, (sockaddr*)&addr, sizeof(addr), timeoutMs);
    closesocket(s);
    return ok;
}

bool AcquireSingleInstance() {
    HANDLE h = CreateMutexW(nullptr, FALSE, L"Local\\couchhop-run");
    if (!h) return false;
    if (GetLastError() == ERROR_ALREADY_EXISTS) {
        CloseHandle(h);
        return false;
    }
    g_instanceMutex = h;
    return true;
}

bool IsRunning() {
    HANDLE h = OpenMutexW(SYNCHRONIZE, FALSE, L"Local\\couchhop-run");
    if (!h) return false;
    CloseHandle(h);
    return true;
}

void WriteHeartbeat(bool proxyUp, int port, const std::string& proxyError) {
    Json j = Json::object();
    j.set("pid", Json::number((double)GetCurrentProcessId()));
    j.set("at", Json::number(NowSeconds()));
    if (port > 0) {
        j.set("proxy_up", Json::boolean(proxyUp));
        j.set("port", Json::number((double)port));
        j.set("proxy_error", Json::string(proxyError));
    }
    WriteFileAtomic(Config::heartbeatFile(), JsonDump(j));
}

double HeartbeatAge(bool* known) {
    std::string text;
    if (!ReadFileBytes(Config::heartbeatFile(), text)) {
        if (known) *known = false;
        return 0.0;
    }
    Json j;
    if (!JsonParse(text, j) || !j.isObject()) {
        if (known) *known = false;
        return 0.0;
    }
    const Json* at = j.find("at");
    if (!at || at->type != Json::Number) {
        if (known) *known = false;
        return 0.0;
    }
    if (known) *known = true;
    double age = NowSeconds() - at->num;
    return age < 0.0 ? 0.0 : age;
}

void WritePause(double seconds, const std::string& reason) {
    EnsureDirs();
    Json j = Json::object();
    j.set("until", Json::number(NowSeconds() + seconds));
    j.set("reason", Json::string(reason));
    j.set("pid", Json::number((double)GetCurrentProcessId()));
    WriteFileAtomic(Config::pauseFile(), JsonDump(j));
}

void ClearPause() {
    RemoveFileQuiet(Config::pauseFile());
}

double PauseRemaining() {
    std::string text;
    if (!ReadFileBytes(Config::pauseFile(), text)) return 0.0;
    Json j;
    if (!JsonParse(text, j) || !j.isObject()) return 0.0;
    const Json* until = j.find("until");
    if (!until || until->type != Json::Number) return 0.0;
    double left = until->num - NowSeconds();
    return left > 0.0 ? left : 0.0;
}

bool IsPaused() {
    return PauseRemaining() > 0.0;
}

int64_t UnixNanos() {
    auto now = std::chrono::system_clock::now().time_since_epoch();
    return (int64_t)std::chrono::duration_cast<std::chrono::nanoseconds>(now).count();
}

void BumpEpoch() {
    EnsureDirs();
    int64_t value = UnixNanos();
    int64_t old = ReadEpoch();
    if (value <= old) value = old + 1;
    WriteFileAtomic(Config::epochFile(), std::to_string(value));
}

int64_t ReadEpoch() {
    std::string text;
    if (!ReadFileBytes(Config::epochFile(), text)) return 0;
    try {
        return std::stoll(Trim(text));
    } catch (...) {
        return 0;
    }
}

double NowSeconds() {
    auto now = std::chrono::system_clock::now().time_since_epoch();
    return (double)std::chrono::duration_cast<std::chrono::microseconds>(now).count() / 1000000.0;
}

int64_t NowMs() {
    auto now = std::chrono::system_clock::now().time_since_epoch();
    return (int64_t)std::chrono::duration_cast<std::chrono::milliseconds>(now).count();
}

void SleepMs(int ms) {
    if (ms > 0) Sleep((DWORD)ms);
}

void SleepSeconds(double seconds) {
    if (seconds > 0.0) SleepMs((int)(seconds * 1000.0 + 0.5));
}

double NextFreeReset(double nowSec) {
    return (double)((int64_t)(nowSec / 86400.0) + 1) * 86400.0 + 3900.0;
}

std::string FormatAge(double seconds, bool known) {
    if (!known) return "never";
    if (seconds < 0) seconds = 0;
    if (seconds < 90) return std::to_string((int)seconds) + "s ago";
    if (seconds < 5400) return std::to_string((int)(seconds / 60)) + "m ago";
    if (seconds < 172800) return std::to_string((int)(seconds / 3600)) + "h ago";
    return std::to_string((int)(seconds / 86400)) + "d ago";
}

std::string TodayKey() {
    time_t t = time(nullptr);
    tm g{};
    gmtime_s(&g, &t);
    char buf[32];
    strftime(buf, sizeof(buf), "%Y-%m-%d", &g);
    return buf;
}

std::string UtcDayKey() { return TodayKey(); }

std::string UtcNowStamp() {
    SYSTEMTIME st{};
    GetLocalTime(&st);
    char buf[40];
    snprintf(buf, sizeof(buf), "%04d-%02d-%02dT%02d:%02d:%02d", st.wYear, st.wMonth, st.wDay, st.wHour, st.wMinute, st.wSecond);
    return buf;
}

bool FindOnPath(const std::wstring& exeName, std::wstring& outPath) {
    if (exeName.find(L"\\") != std::wstring::npos || exeName.find(L'/') != std::wstring::npos) {
        if (FileExists(exeName)) {
            outPath = exeName;
            return true;
        }
        return false;
    }
    std::wstring path = EnvGetW(L"PATH");
    size_t start = 0;
    while (start <= path.size()) {
        size_t pos = path.find(L';', start);
        std::wstring dir = path.substr(start, pos == std::wstring::npos ? std::wstring::npos : pos - start);
        while (!dir.empty() && (dir.front() == L' ' || dir.front() == L'"')) dir.erase(dir.begin());
        while (!dir.empty() && (dir.back() == L' ' || dir.back() == L'"')) dir.pop_back();
        if (!dir.empty()) {
            std::wstring candidate = JoinPath(dir, exeName);
            if (FileExists(candidate)) {
                outPath = candidate;
                return true;
            }
        }
        if (pos == std::wstring::npos) break;
        start = pos + 1;
    }
    return false;
}

std::vector<std::string> GetArgsUtf8() {
    std::vector<std::string> out;
    int argc = 0;
    LPWSTR* argv = CommandLineToArgvW(GetCommandLineW(), &argc);
    if (!argv) return out;
    for (int i = 0; i < argc; i++) out.push_back(WideToUtf8(argv[i]));
    LocalFree(argv);
    return out;
}

}  // namespace ch
