// Send 'continue' to chats that hit the limit, and clear OpenCode Desktop's client-side locks.
#include "resume.h"

#include "json.h"
#include "sqlite.h"

#include <shellapi.h>
#include <tlhelp32.h>

#include <algorithm>
#include <chrono>
#include <cstdio>
#include <cstring>
#include <filesystem>
#include <mutex>
#include <thread>

namespace ch {
namespace resume {

namespace fs = std::filesystem;

namespace {

constexpr double kVerifySeconds = 45.0;
constexpr double kResultKeepSeconds = 30 * 60.0;
constexpr double kContinueMaxAge = 30 * 60.0;

std::mutex g_resultMutex;
std::mutex g_latestMutex;
std::map<std::string, int64_t> g_latestJob;

void Log(const std::string& message) {
    AppendLog(Config::logFile(), "resume: " + message);
}

std::string ShortSid(const std::string& sid) {
    return sid.substr(0, std::min<size_t>(12, sid.size()));
}

std::vector<std::wstring> DraftsPaths() {
    return {
        JoinPath(JoinPath(RoamingAppData(), L"ai.opencode.desktop"), L"drafts.sqlite"),
        JoinPath(JoinPath(JoinPath(UserProfile(), L".config"), L"ai.opencode.desktop"), L"drafts.sqlite"),
        JoinPath(Config::opencodeDir(), L"drafts.sqlite"),
    };
}

bool OpenReadOnly(sq::Db& db) {
    std::wstring path = OpencodeDbPath();
    if (!FileExists(path)) return false;
    return db.Open(WideToUtf8(path), true);
}

std::string PickField(const Json& obj, std::initializer_list<const char*> keys) {
    for (const char* k : keys) {
        const Json* f = obj.find(k);
        if (!f || f->type == Json::Null) continue;
        std::string s = f->asString("");
        if (!s.empty()) return s;
    }
    return "";
}

std::string ModelFromObject(const Json& obj) {
    if (!obj.isObject()) return "";
    std::string provider = PickField(obj, {"providerID", "providerId", "provider"});
    std::string modelId = PickField(obj, {"id", "modelID", "modelId"});
    if (provider.empty() || modelId.empty()) return "";
    std::string out = provider + "/" + modelId;
    std::string variant = PickField(obj, {"variant"});
    if (!variant.empty() && variant != "default") out += "#" + variant;
    return out;
}

std::string ModelFromJsonValue(const Json& v) {
    if (v.isObject()) return ModelFromObject(v);
    if (v.isString()) return ModelFromJsonText(v.str);
    return "";
}

Json LoadResults() {
    std::string text;
    Json j;
    if (!ReadFileBytes(Config::resumeResultFile(), text) || !JsonParse(text, j) || !j.isObject()) {
        return Json::object();
    }
    return j;
}

std::string SanitizeSid(const std::string& sid) {
    std::string out;
    for (char c : sid) {
        if ((c >= 'A' && c <= 'Z') || (c >= 'a' && c <= 'z') || (c >= '0' && c <= '9') || c == '_') out.push_back(c);
        if (out.size() >= 40) break;
    }
    return out;
}

std::string TailOf(const std::wstring& path) {
    std::string bytes;
    if (!ReadFileBytes(path, bytes) || bytes.empty()) return "";
    if (bytes.size() > 4000) bytes = bytes.substr(bytes.size() - 4000);
    // Strip ANSI escape sequences.
    std::string clean;
    for (size_t i = 0; i < bytes.size(); i++) {
        if (bytes[i] == '\x1b' && i + 1 < bytes.size() && bytes[i + 1] == '[') {
            i += 2;
            while (i < bytes.size() && !(bytes[i] >= '@' && bytes[i] <= '~')) i++;
            continue;
        }
        clean.push_back(bytes[i]);
    }
    auto lines = SplitLines(clean);
    std::vector<std::string> nonempty;
    for (auto& line : lines) {
        std::string t = Trim(line);
        if (!t.empty()) nonempty.push_back(t);
    }
    if (nonempty.empty()) return "";
    size_t from = nonempty.size() >= 3 ? nonempty.size() - 3 : 0;
    std::vector<std::string> last(nonempty.begin() + (std::ptrdiff_t)from, nonempty.end());
    std::string joined = Join(last, " | ");
    if (joined.size() > 300) joined.resize(300);
    return joined;
}

struct Job {
    std::string sid;
    HANDLE process = nullptr;
    int64_t sinceMs = 0;
    std::wstring logPath;
    bool retried = false;
};

// Forward declaration for the retry path.
int ResumeSessionsImpl(const std::vector<std::string>& sessionIds, int port, bool retry);
void VerifyJobs(std::vector<Job> jobs, int port, std::wstring cli);

// --- stale 'continue' cleanup ------------------------------------------------------

using NtQueryInformationProcessFn = LONG(NTAPI*)(HANDLE, ULONG, PVOID, ULONG, PULONG);

NtQueryInformationProcessFn QueryInfoFn() {
    static NtQueryInformationProcessFn fn = []() -> NtQueryInformationProcessFn {
        HMODULE ntdll = GetModuleHandleW(L"ntdll.dll");
        if (!ntdll) ntdll = LoadLibraryW(L"ntdll.dll");
        if (!ntdll) return nullptr;
        return (NtQueryInformationProcessFn)GetProcAddress(ntdll, "NtQueryInformationProcess");
    }();
    return fn;
}

std::wstring ProcessCommandLine(HANDLE proc) {
    NtQueryInformationProcessFn fn = QueryInfoFn();
    if (!fn) return L"";
    std::vector<unsigned char> buf(4096, 0);
    ULONG ret = 0;
    LONG status = fn(proc, 60 /* ProcessCommandLineInformation */, buf.data(), (ULONG)buf.size(), &ret);
    if (status < 0 && ret > buf.size()) {
        buf.assign(ret + 64, 0);
        ret = 0;
        status = fn(proc, 60, buf.data(), (ULONG)buf.size(), &ret);
    }
    if (status < 0) return L"";
    struct Uni {
        unsigned short len;
        unsigned short maxLen;
        void* ptr;
    };
    Uni u{};
    if (buf.size() < sizeof(Uni)) return L"";
    memcpy(&u, buf.data(), sizeof(u));
    if (!u.ptr || u.len == 0 || (u.len & 1) || u.len > 32766) return L"";
    const unsigned char* start = (const unsigned char*)u.ptr;
    const unsigned char* begin = buf.data();
    const unsigned char* end = buf.data() + buf.size();
    if (start >= begin && start + u.len <= end) {
        std::wstring out;
        out.resize(u.len / sizeof(wchar_t));
        memcpy(out.data(), start, u.len);
        return out;
    }
    std::wstring out;
    out.resize(u.len / sizeof(wchar_t));
    SIZE_T got = 0;
    if (ReadProcessMemory(proc, u.ptr, out.data(), u.len, &got) && got >= u.len) return out;
    return L"";
}

double ProcessCreateTime(HANDLE proc) {
    FILETIME created{}, exited{}, kernel{}, user{};
    if (!GetProcessTimes(proc, &created, &exited, &kernel, &user)) return 0.0;
    ULARGE_INTEGER t;
    t.LowPart = created.dwLowDateTime;
    t.HighPart = created.dwHighDateTime;
    const uint64_t epochDiff = 116444736000000000ULL;
    if (t.QuadPart < epochDiff) return 0.0;
    return (double)(t.QuadPart - epochDiff) / 10000000.0;
}

std::wstring ToLowerW(std::wstring s) {
    for (wchar_t& c : s) {
        if (c >= L'A' && c <= L'Z') c = (wchar_t)(c - L'A' + L'a');
    }
    return s;
}

bool IsContinueCommand(const std::vector<std::wstring>& args) {
    if (args.empty()) return false;
    const std::wstring& last = args.back();
    if (last == L"continue") return true;
    if (last.rfind(L"openhop: the previous chat", 0) == 0) return true;
    std::wstring low = ToLowerW(last);
    return low.find(L"the work continues in the chat") != std::wstring::npos;
}

void StopStaleContinue(const std::wstring& cli, const std::string& sessionId) {
    std::wstring exeName = ToLowerW(FileName(cli));
    if (exeName.empty()) return;
    std::wstring wantSid = Utf8ToWide(sessionId);
    double now = NowSeconds();
    DWORD self = GetCurrentProcessId();
    HANDLE snap = CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0);
    if (snap == INVALID_HANDLE_VALUE) return;
    PROCESSENTRY32W pe{};
    pe.dwSize = sizeof(pe);
    if (Process32FirstW(snap, &pe)) {
        do {
            if (pe.th32ProcessID == self) continue;
            if (ToLowerW(pe.szExeFile) != exeName) continue;
            HANDLE proc = OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION | PROCESS_TERMINATE | SYNCHRONIZE, FALSE,
                                      pe.th32ProcessID);
            if (!proc) continue;
            bool kill = false;
            std::wstring cmdW = ProcessCommandLine(proc);
            if (!cmdW.empty()) {
                int argc = 0;
                LPWSTR* argv = CommandLineToArgvW(cmdW.c_str(), &argc);
                if (argv) {
                    std::vector<std::wstring> args;
                    bool hasRun = false;
                    bool same = false;
                    for (int i = 0; i < argc; i++) {
                        std::wstring arg = argv[i];
                        args.push_back(arg);
                        if (arg == L"run") hasRun = true;
                        if (!wantSid.empty() && arg == wantSid) same = true;
                    }
                    LocalFree(argv);
                    if (hasRun && IsContinueCommand(args)) {
                        double created = ProcessCreateTime(proc);
                        bool old = created > 0.0 && (now - created) > kContinueMaxAge;
                        if (old || same) kill = true;
                    }
                }
            }
            if (kill) {
                TerminateProcess(proc, 1);
                WaitForSingleObject(proc, 1000);
            }
            CloseHandle(proc);
        } while (Process32NextW(snap, &pe));
    }
    CloseHandle(snap);
}

// --- launching 'continue' ------------------------------------------------------------

bool LaunchOne(const std::string& sid, int port, const std::wstring& cli, Job& jobOut) {
    std::string directory = SessionDirectory(sid);
    std::wstring cwd;
    if (!directory.empty() && DirExists(Utf8ToWide(directory))) cwd = Utf8ToWide(directory);
    StopStaleContinue(cli, sid);
    MakeDirs(Config::continueDir());
    std::wstring logPath = JoinPath(Config::continueDir(), Utf8ToWide(SanitizeSid(sid)) + L".log");

    auto openNul = [](DWORD access) -> HANDLE {
        SECURITY_ATTRIBUTES sa{};
        sa.nLength = sizeof(sa);
        sa.bInheritHandle = TRUE;
        return CreateFileW(L"NUL", access, FILE_SHARE_READ | FILE_SHARE_WRITE, &sa, OPEN_EXISTING,
                           FILE_ATTRIBUTE_NORMAL, nullptr);
    };
    HANDLE hIn = openNul(GENERIC_READ);
    SECURITY_ATTRIBUTES sa{};
    sa.nLength = sizeof(sa);
    sa.bInheritHandle = TRUE;
    HANDLE hLog = CreateFileW(logPath.c_str(), GENERIC_WRITE, FILE_SHARE_READ, &sa, CREATE_ALWAYS,
                              FILE_ATTRIBUTE_NORMAL, nullptr);
    HANDLE hOut = hLog;
    if (hOut == INVALID_HANDLE_VALUE) hOut = openNul(GENERIC_WRITE);
    if (hIn == INVALID_HANDLE_VALUE || hOut == INVALID_HANDLE_VALUE) {
        if (hIn != INVALID_HANDLE_VALUE) CloseHandle(hIn);
        if (hLog != INVALID_HANDLE_VALUE) CloseHandle(hLog);
        if (hOut != INVALID_HANDLE_VALUE) CloseHandle(hOut);
        Log("could not start 'continue' for " + ShortSid(sid) + "...: could not open stdio");
        SaveResult(sid, 0, "could not open the log file");
        return false;
    }

    std::string proxyUrl = "http://127.0.0.1:" + std::to_string(port);
    std::wstring wProxy = Utf8ToWide(proxyUrl);
    auto envBlock = BuildEnvBlock({
        {L"HTTPS_PROXY", wProxy}, {L"HTTP_PROXY", wProxy}, {L"https_proxy", wProxy}, {L"http_proxy", wProxy},
        {L"NO_PROXY", L"127.0.0.1,localhost,::1"}, {L"no_proxy", L"127.0.0.1,localhost,::1"},
    });

    std::wstring cmd = QuoteArg(cli) + L" run --session " + Utf8ToWide(sid) + L" continue";
    cmd.reserve(cmd.size() + 1);
    STARTUPINFOW si{};
    si.cb = sizeof(si);
    si.dwFlags = STARTF_USESTDHANDLES;
    si.hStdInput = hIn;
    si.hStdOutput = hOut;
    si.hStdError = hOut;
    PROCESS_INFORMATION pi{};
    int64_t sinceMs = NowMs() - 1500;
    DWORD flags = CREATE_NO_WINDOW | DETACHED_PROCESS | CREATE_UNICODE_ENVIRONMENT;
    BOOL ok = CreateProcessW(cli.c_str(), cmd.data(), nullptr, nullptr, TRUE, flags, envBlock.data(),
                             cwd.empty() ? nullptr : cwd.c_str(), &si, &pi);
    DWORD err = ok ? 0 : GetLastError();
    CloseHandle(hIn);
    if (hOut != hIn) CloseHandle(hOut);
    if (hLog != INVALID_HANDLE_VALUE && hLog != hOut) CloseHandle(hLog);
    if (!ok) {
        std::string reason = "CreateProcess failed (" + std::to_string(err) + ")";
        Log("could not start 'continue' for " + ShortSid(sid) + "...: " + reason);
        SaveResult(sid, 0, reason);
        return false;
    }
    CloseHandle(pi.hThread);
    jobOut.sid = sid;
    jobOut.process = pi.hProcess;
    jobOut.sinceMs = sinceMs;
    jobOut.logPath = logPath;
    jobOut.retried = false;
    return true;
}

void FailedJob(const Job& j, int port, bool timedOut) {
    DWORD code = 0;
    bool exited = j.process && WaitForSingleObject(j.process, 0) == WAIT_OBJECT_0;
    if (exited) GetExitCodeProcess(j.process, &code);
    std::string reason = TailOf(j.logPath);
    if (reason.empty()) {
        if (timedOut) reason = "OpenCode didn't take it within 45 s";
        else reason = "the OpenCode CLI stopped (code " + std::to_string((int)code) + ")";
    }
    if (!j.retried && !timedOut) {
        Log("continue didn't land in chat " + ShortSid(j.sid) + "... (" + reason + ") - trying once more");
        ResumeSessionsImpl({j.sid}, port, true);
        return;
    }
    Log("continue did NOT arrive in chat " + ShortSid(j.sid) + "...: " + reason);
    SaveResult(j.sid, 0, reason);
}

void VerifyJobs(std::vector<Job> jobs, int port, std::wstring cli) {
    auto deadline = std::chrono::steady_clock::now() + std::chrono::seconds((int64_t)kVerifySeconds);
    auto superseded = [](const Job& j) {
        std::lock_guard<std::mutex> lock(g_latestMutex);
        auto it = g_latestJob.find(j.sid);
        return it != g_latestJob.end() && it->second > j.sinceMs;
    };
    while (!jobs.empty() && std::chrono::steady_clock::now() < deadline) {
        SleepMs(2000);
        for (size_t i = 0; i < jobs.size();) {
            Job& j = jobs[i];
            if (superseded(j)) {
                if (j.process) CloseHandle(j.process);
                jobs.erase(jobs.begin() + (std::ptrdiff_t)i);
                continue;
            }
            int got = ContinueArrived(j.sid, j.sinceMs);
            if (got == 1) {
                Log("continue arrived in chat " + ShortSid(j.sid) + "...");
                SaveResult(j.sid, 1, "");
                if (j.process) CloseHandle(j.process);
                jobs.erase(jobs.begin() + (std::ptrdiff_t)i);
                continue;
            }
            if (got == -1) {
                Log("couldn't check whether 'continue' arrived in chat " + ShortSid(j.sid) + "...");
                SaveResult(j.sid, -1, "");
                if (j.process) CloseHandle(j.process);
                jobs.erase(jobs.begin() + (std::ptrdiff_t)i);
                continue;
            }
            bool exited = j.process && WaitForSingleObject(j.process, 0) == WAIT_OBJECT_0;
            if (exited && (NowMs() - j.sinceMs) > 6000) {
                SleepMs(2000);
                if (ContinueArrived(j.sid, j.sinceMs) == 1) {
                    Log("continue arrived in chat " + ShortSid(j.sid) + "...");
                    SaveResult(j.sid, 1, "");
                    if (j.process) CloseHandle(j.process);
                    jobs.erase(jobs.begin() + (std::ptrdiff_t)i);
                    continue;
                }
                Job cur = j;
                jobs.erase(jobs.begin() + (std::ptrdiff_t)i);
                FailedJob(cur, port, false);
                if (cur.process) CloseHandle(cur.process);
                continue;
            }
            i++;
        }
    }
    for (const Job& j : jobs) {
        if (superseded(j)) {
            if (j.process) CloseHandle(j.process);
            continue;
        }
        FailedJob(j, port, true);
        if (j.process) CloseHandle(j.process);
    }
}

int ResumeSessionsImpl(const std::vector<std::string>& sessionIds, int port, bool retry) {
    std::vector<std::string> unique;
    for (const auto& sid : sessionIds) {
        if (sid.empty()) continue;
        if (std::find(unique.begin(), unique.end(), sid) == unique.end()) unique.push_back(sid);
    }
    std::wstring cli = FindOpencodeCli();
    if (cli.empty()) {
        Log("OpenCode CLI not found - cannot send 'continue'");
        for (const auto& sid : unique) SaveResult(sid, 0, "OpenCode CLI not found");
        return 0;
    }
    if (!retry) {
        int cleared = ClearClientLocks();
        if (cleared > 0) Log("cleared " + std::to_string(cleared) + " client-side free-limit lock(s)");
    }
    std::vector<Job> jobs;
    for (const auto& sid : unique) {
        Job job;
        if (LaunchOne(sid, port, cli, job)) {
            {
                std::lock_guard<std::mutex> lock(g_latestMutex);
                g_latestJob[sid] = job.sinceMs;
            }
            jobs.push_back(job);
        }
    }
    int sent = (int)jobs.size();
    if (sent > 0) {
        Log("sent 'continue' to " + std::to_string(sent) + " chat(s)");
        std::thread([jobList = std::move(jobs), port, cli]() mutable {
            VerifyJobs(std::move(jobList), port, cli);
        }).detach();
    }
    return sent;
}

bool LaunchGenericContinue(const std::wstring& cli, int port, std::string& error) {
    std::string proxyUrl = "http://127.0.0.1:" + std::to_string(port);
    std::wstring wProxy = Utf8ToWide(proxyUrl);
    auto envBlock = BuildEnvBlock({
        {L"HTTPS_PROXY", wProxy}, {L"HTTP_PROXY", wProxy}, {L"https_proxy", wProxy}, {L"http_proxy", wProxy},
        {L"NO_PROXY", L"127.0.0.1,localhost,::1"}, {L"no_proxy", L"127.0.0.1,localhost,::1"},
    });
    SECURITY_ATTRIBUTES sa{};
    sa.nLength = sizeof(sa);
    sa.bInheritHandle = TRUE;
    HANDLE hNulIn = CreateFileW(L"NUL", GENERIC_READ, FILE_SHARE_READ | FILE_SHARE_WRITE, &sa, OPEN_EXISTING,
                                FILE_ATTRIBUTE_NORMAL, nullptr);
    HANDLE hNulOut = CreateFileW(L"NUL", GENERIC_WRITE, FILE_SHARE_READ | FILE_SHARE_WRITE, &sa, OPEN_EXISTING,
                                 FILE_ATTRIBUTE_NORMAL, nullptr);
    if (hNulIn == INVALID_HANDLE_VALUE || hNulOut == INVALID_HANDLE_VALUE) {
        if (hNulIn != INVALID_HANDLE_VALUE) CloseHandle(hNulIn);
        if (hNulOut != INVALID_HANDLE_VALUE) CloseHandle(hNulOut);
        error = "could not open stdio handles";
        return false;
    }
    std::wstring cmd = QuoteArg(cli) + L" run --continue continue";
    cmd.reserve(cmd.size() + 1);
    STARTUPINFOW si{};
    si.cb = sizeof(si);
    si.dwFlags = STARTF_USESTDHANDLES;
    si.hStdInput = hNulIn;
    si.hStdOutput = hNulOut;
    si.hStdError = hNulOut;
    PROCESS_INFORMATION pi{};
    DWORD flags = CREATE_NO_WINDOW | DETACHED_PROCESS | CREATE_UNICODE_ENVIRONMENT;
    BOOL ok = CreateProcessW(cli.c_str(), cmd.data(), nullptr, nullptr, TRUE, flags, envBlock.data(), nullptr, &si, &pi);
    DWORD err = ok ? 0 : GetLastError();
    CloseHandle(hNulIn);
    CloseHandle(hNulOut);
    if (!ok) {
        error = "CreateProcess failed (" + std::to_string(err) + ")";
        return false;
    }
    CloseHandle(pi.hThread);
    CloseHandle(pi.hProcess);
    return true;
}

}  // namespace

std::wstring FindOpencodeCli() {
    std::wstring env = EnvGetW(L"COUCHHOP_OPENCODE_CLI");
    if (!env.empty() && FileExists(env)) return env;
    std::vector<std::wstring> candidates = {
        JoinPath(LocalAppData(), L"Programs\\ai.opencode.desktop\\resources\\opencode-cli.exe"),
        JoinPath(JoinPath(UserProfile(), L".opencode"), L"bin\\opencode.exe"),
        JoinPath(RoamingAppData(), L"npm\\node_modules\\@opencode\\cli\\bin\\opencode.exe"),
        JoinPath(JoinPath(UserProfile(), L".bun"), L"bin\\opencode.exe"),
    };
    for (const auto& c : candidates) {
        if (FileExists(c)) return c;
    }
    // Look at running processes for a real CLI binary (skip the Electron Desktop GUI executable).
    HANDLE snap = CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0);
    if (snap != INVALID_HANDLE_VALUE) {
        PROCESSENTRY32W pe{};
        pe.dwSize = sizeof(pe);
        if (Process32FirstW(snap, &pe)) {
            do {
                std::string name = Lower(WideToUtf8(pe.szExeFile));
                if (name != "opencode-cli.exe" && name != "opencode.exe" && name != "opencode-cli" &&
                    name != "opencode") {
                    continue;
                }
                HANDLE proc = OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, FALSE, pe.th32ProcessID);
                if (!proc) continue;
                wchar_t path[32768];
                DWORD size = (DWORD)(sizeof(path) / sizeof(path[0]));
                if (QueryFullProcessImageNameW(proc, 0, path, &size)) {
                    std::wstring exe(path, size);
                    std::string low = Lower(WideToUtf8(exe));
                    bool desktopGui = low.find("\\ai.opencode.desktop\\") != std::string::npos &&
                                      low.find("\\resources\\") == std::string::npos;
                    if (!desktopGui && FileExists(exe)) {
                        CloseHandle(proc);
                        CloseHandle(snap);
                        return exe;
                    }
                }
                CloseHandle(proc);
            } while (Process32NextW(snap, &pe));
        }
        CloseHandle(snap);
    }
    std::wstring found;
    if (FindOnPath(L"opencode.exe", found)) return found;
    return L"";
}

int ClearClientLocks() {
    int deleted = 0;
    for (const auto& path : DraftsPaths()) {
        if (!FileExists(path)) continue;
        sq::Db db;
        if (!db.Open(WideToUtf8(path), false)) continue;
        if (db.Exec("DELETE FROM state WHERE key IN ('free-limit', 'go-upsell') "
                    "OR key LIKE '%free%limit%' OR key LIKE '%quota%exceeded%' OR key LIKE '%upsell%'")) {
            int n = db.Changes();
            if (n > 0) deleted += n;
        }
    }
    return deleted;
}

std::wstring OpencodeDbPath() {
    std::wstring dir = Config::opencodeDir();
    std::wstring best = JoinPath(dir, L"opencode.db");
    double bestMtime = -1.0;
    std::error_code ec;
    for (const auto& entry : fs::directory_iterator(fs::path(dir), ec)) {
        if (ec) break;
        if (!entry.is_regular_file(ec)) continue;
        std::wstring name = entry.path().filename().wstring();
        std::string low = Lower(WideToUtf8(name));
        if (!StartsWith(low, "opencode") || !EndsWith(low, ".db")) continue;
        double m = FileMtime(entry.path().wstring());
        double wal = FileMtime(entry.path().wstring() + L"-wal");
        if (wal > m) m = wal;
        if (m > bestMtime) {
            bestMtime = m;
            best = entry.path().wstring();
        }
    }
    return best;
}

std::string SessionDirectory(const std::string& sessionId) {
    sq::Db db;
    if (!OpenReadOnly(db)) return "";
    sq::Stmt st(db, "SELECT directory FROM session_v2 WHERE id = ?");
    if (!st.Ok() || !st.BindText(1, sessionId)) return "";
    if (st.Step() != sq::kRow) return "";
    return st.ColumnText(0);
}

bool LatestSessionInfo(SessionInfo& out) {
    out = SessionInfo{};
    sq::Db db;
    if (!OpenReadOnly(db)) return false;
    sq::Stmt st(db, "SELECT id, directory, title FROM session_v2 WHERE time_archived IS NULL "
                    "ORDER BY time_updated DESC LIMIT 1");
    if (!st.Ok() || st.Step() != sq::kRow) return false;
    out.id = st.ColumnText(0);
    if (out.id.empty()) return false;
    out.directory = st.ColumnText(1);
    out.title = st.ColumnText(2);
    return true;
}

std::string LatestSession() {
    SessionInfo info;
    return LatestSessionInfo(info) ? info.id : "";
}

std::string ModelFromJsonText(const std::string& text) {
    std::string trimmed = Trim(text);
    if (trimmed.empty()) return "";
    Json j;
    if (JsonParse(trimmed, j)) {
        if (j.isObject()) return ModelFromObject(j);
        return "";
    }
    return trimmed;
}

std::string SessionModel(const std::string& sessionId) {
    if (sessionId.empty()) return "";
    sq::Db db;
    if (!OpenReadOnly(db)) return "";
    {
        sq::Stmt st(db, "SELECT model FROM session_v2 WHERE id = ?");
        if (st.Ok() && st.BindText(1, sessionId) && st.Step() == sq::kRow) {
            std::string model = ModelFromJsonText(st.ColumnText(0));
            if (!model.empty()) return model;
        }
    }
    sq::Stmt rows(db, "SELECT data FROM session_message WHERE session_id = ? AND type = 'assistant' "
                      "ORDER BY seq DESC LIMIT 20");
    if (!rows.Ok() || !rows.BindText(1, sessionId)) return "";
    while (rows.Step() == sq::kRow) {
        Json payload;
        if (!JsonParse(rows.ColumnText(0), payload) || !payload.isObject()) continue;
        const Json* model = payload.find("model");
        if (!model || model->type == Json::Null) continue;
        std::string got = ModelFromJsonValue(*model);
        if (!got.empty()) return got;
    }
    return "";
}

std::set<std::string> ArchivedChats(const std::vector<std::string>& sessionIds) {
    std::set<std::string> out;
    if (sessionIds.empty()) return out;
    sq::Db db;
    if (!OpenReadOnly(db)) return out;
    std::string sql = "SELECT id FROM session_v2 WHERE time_archived IS NOT NULL AND id IN (";
    for (size_t i = 0; i < sessionIds.size(); i++) {
        if (i) sql += ",";
        sql += "?";
    }
    sql += ")";
    sq::Stmt st(db, sql.c_str());
    if (!st.Ok()) return out;
    for (size_t i = 0; i < sessionIds.size(); i++) {
        if (!st.BindText((int)i + 1, sessionIds[i])) return out;
    }
    while (st.Step() == sq::kRow) {
        std::string sid = st.ColumnText(0);
        if (!sid.empty()) out.insert(sid);
    }
    return out;
}

std::vector<std::string> StuckSessions(double maxAge, double minAge, double now) {
    std::vector<std::string> out;
    if (now < 0.0) now = NowSeconds();
    sq::Db db;
    if (!OpenReadOnly(db)) return out;
    sq::Stmt st(db,
                "SELECT m.session_id, m.data FROM session_message m JOIN ("
                "  SELECT session_id, MAX(seq) AS s FROM session_message WHERE session_id IN ("
                "    SELECT DISTINCT session_id FROM session_message WHERE type = 'idle' AND time_created >= ?"
                "  ) GROUP BY session_id"
                ") last ON m.session_id = last.session_id AND m.seq = last.s"
                " WHERE m.type = 'idle' AND m.time_created >= ? AND m.time_created <= ?"
                " AND m.session_id NOT IN (SELECT id FROM session_v2 WHERE time_archived IS NOT NULL)");
    if (!st.Ok()) return out;
    int64_t fromMs = (int64_t)((now - maxAge) * 1000.0);
    int64_t toMs = (int64_t)((now - minAge) * 1000.0);
    if (!st.BindInt64(1, fromMs) || !st.BindInt64(2, fromMs) || !st.BindInt64(3, toMs)) return out;
    while (st.Step() == sq::kRow) {
        std::string sid = st.ColumnText(0);
        std::string data = st.ColumnText(1);
        if (!sid.empty() && data.find("provider.free-limit") != std::string::npos) out.push_back(sid);
    }
    return out;
}

int ContinueArrived(const std::string& sessionId, int64_t sinceMs) {
    sq::Db db;
    if (!OpenReadOnly(db)) return -1;
    {
        sq::Stmt exists(db, "SELECT 1 FROM session_v2 WHERE id = ?");
        if (!exists.Ok() || !exists.BindText(1, sessionId)) return -1;
        if (exists.Step() != sq::kRow) return -1;
    }
    sq::Stmt st(db, "SELECT 1 FROM session_message WHERE session_id = ? AND type = 'user' AND time_created >= ? LIMIT 1");
    if (!st.Ok() || !st.BindText(1, sessionId) || !st.BindInt64(2, sinceMs)) return -1;
    int rc = st.Step();
    if (rc == sq::kRow) return 1;
    if (rc == sq::kDone) return 0;
    return -1;
}

void SaveResult(const std::string& sid, int ok, const std::string& reason) {
    if (sid.empty()) return;
    std::lock_guard<std::mutex> lock(g_resultMutex);
    Json old = LoadResults();
    double now = NowSeconds();
    Json out = Json::object();
    for (const auto& kv : old.obj) {
        if (!kv.second.isObject()) continue;
        const Json* at = kv.second.find("at");
        if (!at || !at->isNumber()) continue;
        if (now - at->num >= kResultKeepSeconds) continue;
        out.set(kv.first, kv.second);
    }
    Json entry = Json::object();
    entry.set("at", Json::number(now));
    if (ok < 0) entry.set("ok", Json::makeNull());
    else entry.set("ok", Json::boolean(ok > 0));
    entry.set("reason", Json::string(reason));
    out.set(sid, std::move(entry));
    WriteFileAtomic(Config::resumeResultFile(), JsonDump(out, true));
}

std::map<std::string, std::string> FailedResumes(double maxAge) {
    std::map<std::string, std::string> out;
    Json data;
    {
        std::lock_guard<std::mutex> lock(g_resultMutex);
        data = LoadResults();
    }
    double now = NowSeconds();
    for (const auto& kv : data.obj) {
        if (!kv.second.isObject()) continue;
        const Json* ok = kv.second.find("ok");
        if (!ok || ok->type != Json::Bool || ok->b) continue;
        const Json* at = kv.second.find("at");
        double atVal = at ? at->asNumber(0.0) : 0.0;
        if (now - atVal > maxAge) continue;
        if (ContinueArrived(kv.first, (int64_t)(atVal * 1000.0)) == 1) continue;
        const Json* reason = kv.second.find("reason");
        out[kv.first] = (reason && reason->isString()) ? reason->str : "";
    }
    return out;
}

std::vector<wchar_t> BuildEnvBlock(const std::vector<std::pair<std::wstring, std::wstring>>& overrides) {
    std::vector<std::pair<std::wstring, std::wstring>> vars;
    LPWCH env = GetEnvironmentStringsW();
    if (env) {
        for (LPWCH p = env; *p;) {
            std::wstring s(p);
            p += s.size() + 1;
            size_t eq = s.find(L'=');
            if (eq == std::wstring::npos || eq == 0) continue;  // skip per-drive pseudo variables
            vars.emplace_back(s.substr(0, eq), s.substr(eq + 1));
        }
        FreeEnvironmentStringsW(env);
    }
    for (const auto& ov : overrides) {
        bool replaced = false;
        for (auto& kv : vars) {
            if (CompareStringOrdinal(kv.first.c_str(), -1, ov.first.c_str(), -1, TRUE) == CSTR_EQUAL) {
                kv.second = ov.second;
                replaced = true;
                break;
            }
        }
        if (!replaced) vars.emplace_back(ov.first, ov.second);
    }
    std::sort(vars.begin(), vars.end(), [](const auto& a, const auto& b) {
        return CompareStringOrdinal(a.first.c_str(), -1, b.first.c_str(), -1, TRUE) == CSTR_LESS_THAN;
    });
    std::vector<wchar_t> block;
    for (const auto& kv : vars) {
        std::wstring entry = kv.first + L"=" + kv.second;
        block.insert(block.end(), entry.begin(), entry.end());
        block.push_back(L'\0');
    }
    block.push_back(L'\0');
    return block;
}

int ResumeSessions(const std::vector<std::string>& sessionIds, int port) {
    return ResumeSessionsImpl(sessionIds, port, false);
}

std::pair<bool, std::string> ResumeActiveSession(const std::vector<std::string>& sessionIds, int port) {
    int cleared = ClearClientLocks();
    std::vector<std::string> details;
    if (cleared > 0) details.push_back("cleared " + std::to_string(cleared) + " rate limit entries from database");
    std::vector<std::string> targets;
    for (const auto& sid : sessionIds) {
        if (!sid.empty()) targets.push_back(sid);
    }
    if (!targets.empty()) {
        int sent = ResumeSessions(targets, port);
        std::set<std::string> uniq(targets.begin(), targets.end());
        details.push_back("started 'continue' for " + std::to_string(sent) + " of " + std::to_string(uniq.size()) +
                          " chat(s), awaiting confirmation");
        return {sent > 0, Join(details, " \xC2\xB7 ")};
    }
    std::wstring cli = FindOpencodeCli();
    if (cli.empty()) {
        details.push_back("OpenCode CLI not found");
        return {false, Join(details, " \xC2\xB7 ")};
    }
    SessionInfo info;
    if (LatestSessionInfo(info)) {
        int sent = ResumeSessions({info.id}, port);
        details.push_back("started 'continue' for " + std::to_string(sent) + " of 1 chat(s), awaiting confirmation");
        return {sent > 0, Join(details, " \xC2\xB7 ")};
    }
    std::string error;
    if (LaunchGenericContinue(cli, port, error)) {
        details.push_back("dispatched generic CLI continue");
        return {true, Join(details, " \xC2\xB7 ")};
    }
    details.push_back("CLI resume attempt failed: " + error);
    return {false, Join(details, " \xC2\xB7 ")};
}

}  // namespace resume
}  // namespace ch
