// Send 'continue' to chats that hit the limit, and clear OpenCode Desktop's client-side locks.
#include "resume.h"

#include "sqlite.h"

#include <tlhelp32.h>

#include <algorithm>
#include <chrono>
#include <cstdio>
#include <filesystem>
#include <mutex>
#include <thread>

namespace ch {
namespace resume {

namespace fs = std::filesystem;

static void Log(const std::string& message) {
    AppendLog(Config::logFile(), "resume: " + message);
}

static std::string ShortSid(const std::string& sid) {
    return sid.substr(0, std::min<size_t>(14, sid.size()));
}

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
                if (name != "opencode-cli.exe" && name != "opencode.exe") continue;
                HANDLE proc = OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, FALSE, pe.th32ProcessID);
                if (!proc) continue;
                wchar_t path[32768];
                DWORD size = (DWORD)(sizeof(path) / sizeof(path[0]));
                if (QueryFullProcessImageNameW(proc, 0, path, &size)) {
                    std::wstring exe(path, size);
                    std::string low = Lower(WideToUtf8(exe));
                    bool desktopGui = low.find("\\ai.opencode.desktop\\") != std::string::npos &&
                                      low.find("\\resources\\") == std::string::npos;
                    if (!desktopGui && FileExists(exe) && name == "opencode-cli.exe") {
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

static std::vector<std::wstring> DraftsPaths() {
    return {
        JoinPath(JoinPath(RoamingAppData(), L"ai.opencode.desktop"), L"drafts.sqlite"),
        JoinPath(JoinPath(JoinPath(UserProfile(), L".config"), L"ai.opencode.desktop"), L"drafts.sqlite"),
        JoinPath(Config::opencodeDir(), L"drafts.sqlite"),
    };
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

static bool OpenReadOnly(sq::Db& db) {
    std::wstring path = OpencodeDbPath();
    if (!FileExists(path)) return false;
    return db.Open(WideToUtf8(path), true);
}

std::string SessionDirectory(const std::string& sessionId) {
    sq::Db db;
    if (!OpenReadOnly(db)) return "";
    sq::Stmt st(db, "SELECT directory FROM session_v2 WHERE id = ?");
    if (!st.Ok() || !st.BindText(1, sessionId)) return "";
    if (st.Step() != sq::kRow) return "";
    return st.ColumnText(0);
}

std::string LatestSession() {
    sq::Db db;
    if (!OpenReadOnly(db)) return "";
    sq::Stmt st(db, "SELECT id FROM session_v2 WHERE time_archived IS NULL ORDER BY time_updated DESC LIMIT 1");
    if (!st.Ok()) return "";
    if (st.Step() != sq::kRow) return "";
    return st.ColumnText(0);
}

int ContinueArrived(const std::string& sessionId, int64_t sinceMs) {
    sq::Db db;
    if (!OpenReadOnly(db)) return -1;
    {
        sq::Stmt exists(db, "SELECT 1 FROM session_v2 WHERE id = ?");
        if (!exists.Ok() || !exists.BindText(1, sessionId)) return -1;
        int rc = exists.Step();
        if (rc != sq::kRow) return -1;
    }
    sq::Stmt st(db, "SELECT 1 FROM session_message WHERE session_id = ? AND type = 'user' AND time_created >= ? LIMIT 1");
    if (!st.Ok() || !st.BindText(1, sessionId) || !st.BindInt64(2, sinceMs)) return -1;
    int rc = st.Step();
    if (rc == sq::kRow) return 1;
    if (rc == sq::kDone) return 0;
    return -1;
}

// --- environment block and launching 'continue' -------------------------------------

static std::vector<wchar_t> BuildEnvBlock(const std::vector<std::pair<std::wstring, std::wstring>>& overrides) {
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

struct Job {
    std::string sid;
    HANDLE process = nullptr;
    int64_t sinceMs = 0;
    std::wstring logPath;
    bool retried = false;
};

static std::string SanitizeSid(const std::string& sid) {
    std::string out;
    for (char c : sid) {
        if ((c >= 'A' && c <= 'Z') || (c >= 'a' && c <= 'z') || (c >= '0' && c <= '9') || c == '_') out.push_back(c);
        if (out.size() >= 48) break;
    }
    return out;
}

static std::string TailOf(const std::wstring& path) {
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
    std::vector<std::string> last;
    for (size_t i = (nonempty.size() >= 2 ? nonempty.size() - 2 : 0); i < nonempty.size(); i++) last.push_back(nonempty[i]);
    std::string joined = Join(last, " | ");
    if (joined.size() > 300) joined.resize(300);
    return joined;
}

static bool LaunchOne(const std::string& sid, int port, const std::wstring& cli, Job& jobOut) {
    std::string directory = SessionDirectory(sid);
    std::wstring cwd;
    if (!directory.empty() && DirExists(Utf8ToWide(directory))) cwd = Utf8ToWide(directory);
    MakeDirs(Config::continueDir());
    std::wstring logPath = JoinPath(Config::continueDir(), Utf8ToWide(SanitizeSid(sid)) + L".log");

    SECURITY_ATTRIBUTES sa{};
    sa.nLength = sizeof(sa);
    sa.bInheritHandle = TRUE;
    HANDLE hLog = CreateFileW(logPath.c_str(), GENERIC_WRITE, FILE_SHARE_READ, &sa, CREATE_ALWAYS,
                              FILE_ATTRIBUTE_NORMAL, nullptr);
    HANDLE hNul = CreateFileW(L"NUL", GENERIC_READ, FILE_SHARE_READ | FILE_SHARE_WRITE, &sa, OPEN_EXISTING,
                              FILE_ATTRIBUTE_NORMAL, nullptr);
    if (hLog == INVALID_HANDLE_VALUE || hNul == INVALID_HANDLE_VALUE) {
        if (hLog != INVALID_HANDLE_VALUE) CloseHandle(hLog);
        if (hNul != INVALID_HANDLE_VALUE) CloseHandle(hNul);
        Log("could not open continue log for " + ShortSid(sid) + "...");
        return false;
    }

    std::string proxyUrl = "http://127.0.0.1:" + std::to_string(port);
    std::wstring wProxy = Utf8ToWide(proxyUrl);
    std::vector<std::pair<std::wstring, std::wstring>> overrides = {
        {L"HTTPS_PROXY", wProxy}, {L"HTTP_PROXY", wProxy}, {L"https_proxy", wProxy}, {L"http_proxy", wProxy},
        {L"NO_PROXY", L"127.0.0.1,localhost,::1"}, {L"no_proxy", L"127.0.0.1,localhost,::1"},
    };
    auto envBlock = BuildEnvBlock(overrides);

    std::wstring cmd = QuoteArg(cli) + L" run --session " + Utf8ToWide(sid) + L" continue";
    cmd.reserve(cmd.size() + 1);
    STARTUPINFOW si{};
    si.cb = sizeof(si);
    si.dwFlags = STARTF_USESTDHANDLES;
    si.hStdInput = hNul;
    si.hStdOutput = hLog;
    si.hStdError = hLog;
    PROCESS_INFORMATION pi{};
    int64_t sinceMs = NowMs() - 1500;
    DWORD flags = CREATE_NO_WINDOW | DETACHED_PROCESS | CREATE_UNICODE_ENVIRONMENT;
    BOOL ok = CreateProcessW(cli.c_str(), cmd.data(), nullptr, nullptr, TRUE, flags, envBlock.data(),
                             cwd.empty() ? nullptr : cwd.c_str(), &si, &pi);
    CloseHandle(hLog);
    CloseHandle(hNul);
    if (!ok) {
        Log("could not start 'continue' for " + ShortSid(sid) + "...: CreateProcess failed (" +
            std::to_string(GetLastError()) + ")");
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

static void VerifyJobs(std::vector<Job> jobs, int port, std::wstring cli) {
    auto deadline = std::chrono::steady_clock::now() + std::chrono::seconds(45);
    while (!jobs.empty() && std::chrono::steady_clock::now() < deadline) {
        SleepMs(2000);
        for (size_t i = 0; i < jobs.size();) {
            Job& j = jobs[i];
            int got = ContinueArrived(j.sid, j.sinceMs);
            if (got == 1) {
                Log("continue arrived in chat " + ShortSid(j.sid) + "...");
                if (j.process) CloseHandle(j.process);
                jobs.erase(jobs.begin() + (std::ptrdiff_t)i);
                continue;
            }
            if (got == -1) {
                Log("continue sent to chat " + ShortSid(j.sid) + "... (arrival can't be verified)");
                if (j.process) CloseHandle(j.process);
                jobs.erase(jobs.begin() + (std::ptrdiff_t)i);
                continue;
            }
            bool exited = j.process && WaitForSingleObject(j.process, 0) == WAIT_OBJECT_0;
            if (exited && (NowMs() - j.sinceMs) > 6000) {
                SleepMs(1500);
                if (ContinueArrived(j.sid, j.sinceMs) == 1) {
                    Log("continue arrived in chat " + ShortSid(j.sid) + "...");
                    if (j.process) CloseHandle(j.process);
                    jobs.erase(jobs.begin() + (std::ptrdiff_t)i);
                    continue;
                }
                if (!j.retried) {
                    std::wstring oldLog = j.logPath;
                    if (j.process) CloseHandle(j.process);
                    Job again;
                    if (LaunchOne(j.sid, port, cli, again)) {
                        again.retried = true;
                        jobs[i] = again;
                        Log("continue didn't land in chat " + ShortSid(j.sid) + "... - retrying once");
                        i++;
                        continue;
                    }
                    std::string tail = TailOf(oldLog);
                    Log("continue did NOT arrive in chat " + ShortSid(j.sid) + "...: " + (tail.empty() ? "no confirmation" : tail));
                    jobs.erase(jobs.begin() + (std::ptrdiff_t)i);
                    continue;
                }
                std::string tail = TailOf(j.logPath);
                Log("continue did NOT arrive in chat " + ShortSid(j.sid) + "...: " + (tail.empty() ? "no confirmation" : tail));
                jobs.erase(jobs.begin() + (std::ptrdiff_t)i);
                continue;
            }
            i++;
        }
    }
    for (const auto& j : jobs) {
        Log("continue still unconfirmed for chat " + ShortSid(j.sid) + "... after 45s");
        if (j.process) CloseHandle(j.process);
    }
}

int ResumeSessions(const std::vector<std::string>& sessionIds, int port) {
    std::wstring cli = FindOpencodeCli();
    if (cli.empty()) {
        Log("OpenCode CLI not found - cannot send 'continue'");
        return 0;
    }
    int cleared = ClearClientLocks();
    if (cleared > 0) Log("cleared " + std::to_string(cleared) + " client-side free-limit lock(s)");
    std::vector<std::string> unique;
    for (const auto& sid : sessionIds) {
        if (sid.empty()) continue;
        if (std::find(unique.begin(), unique.end(), sid) == unique.end()) unique.push_back(sid);
    }
    std::vector<Job> jobs;
    for (const auto& sid : unique) {
        Job job;
        if (LaunchOne(sid, port, cli, job)) jobs.push_back(job);
    }
    size_t count = jobs.size();
    if (!jobs.empty()) {
        Log("sent 'continue' to " + std::to_string(count) + " chat(s)");
        std::thread([jobList = std::move(jobs), port, cli]() mutable {
            VerifyJobs(std::move(jobList), port, cli);
        }).detach();
    }
    return (int)count;
}

}  // namespace resume
}  // namespace ch
