// Test a new IP in couchhop's own hidden chat before sending 'continue' to your chats.
#include "probe.h"

#include "json.h"
#include "resume.h"
#include "sqlite.h"

#include <algorithm>
#include <cctype>
#include <cmath>
#include <cstdio>
#include <ctime>

namespace ch {
namespace probe {

const char* const kWorks = "works";
const char* const kSpent = "spent";
const char* const kUnknown = "unknown";

namespace {

constexpr const char* kTitle = "couchhop \xC2\xB7 IP test";
constexpr const char* kMessage = "hola (couchhop IP test: reply only with ok)";

struct ProbeState {
    std::string sid;
    std::string model;
    std::string day;
    int count = 0;
    bool drop = false;
    std::vector<std::string> recent;
    bool hasLastSpent = false;
    std::string lastSpentIp;
    double lastSpentBackAt = 0.0;
};

ProbeState LoadState() {
    ProbeState st;
    std::string text;
    if (!ReadFileBytes(Config::probeStateFile(), text)) return st;
    Json j;
    if (!JsonParse(text, j) || !j.isObject()) return st;
    if (const Json* v = j.find("sid"); v && v->isString()) st.sid = v->str;
    if (const Json* v = j.find("model"); v && v->isString()) st.model = v->str;
    if (const Json* v = j.find("day"); v && v->isString()) st.day = v->str;
    if (const Json* v = j.find("count")) st.count = (int)v->asInt(0);
    if (const Json* v = j.find("drop")) st.drop = (v->type == Json::Bool) ? v->b : (v->asInt(0) != 0);
    if (const Json* v = j.find("recent"); v && v->isArray()) {
        for (const auto& item : v->arr) {
            if (item.isString() && !item.str.empty()) st.recent.push_back(item.str);
        }
    }
    if (const Json* v = j.find("last_spent"); v && v->isObject()) {
        st.hasLastSpent = true;
        if (const Json* ip = v->find("ip"); ip && ip->isString()) st.lastSpentIp = ip->str;
        if (const Json* at = v->find("back_at")) st.lastSpentBackAt = at->asNumber(0.0);
    }
    return st;
}

void SaveState(const ProbeState& st) {
    Json j = Json::object();
    j.set("sid", Json::string(st.sid));
    j.set("model", Json::string(st.model));
    j.set("day", Json::string(st.day));
    j.set("count", Json::number((double)st.count));
    j.set("drop", Json::boolean(st.drop));
    Json recent = Json::array();
    for (const auto& sid : st.recent) recent.push(Json::string(sid));
    j.set("recent", std::move(recent));
    if (st.hasLastSpent) {
        Json last = Json::object();
        last.set("ip", Json::string(st.lastSpentIp));
        last.set("back_at", Json::number(st.lastSpentBackAt));
        j.set("last_spent", std::move(last));
    }
    WriteFileAtomic(Config::probeStateFile(), JsonDump(j, true));
}

bool OpenDb(sq::Db& db) {
    std::wstring path = resume::OpencodeDbPath();
    if (!FileExists(path)) return false;
    return db.Open(WideToUtf8(path), true);
}

std::string ExtractSessionId(const std::string& text) {
    const std::string key = "\"sessionID\"";
    size_t pos = 0;
    while ((pos = text.find(key, pos)) != std::string::npos) {
        size_t i = pos + key.size();
        while (i < text.size() && (unsigned char)text[i] <= ' ') i++;
        if (i >= text.size() || text[i] != ':') {
            pos += key.size();
            continue;
        }
        i++;
        while (i < text.size() && (unsigned char)text[i] <= ' ') i++;
        if (i >= text.size() || text[i] != '"') {
            pos += key.size();
            continue;
        }
        i++;
        if (text.compare(i, 4, "ses_") == 0) {
            size_t start = i;
            i += 4;
            size_t j = i;
            while (j < text.size() && (std::isalnum((unsigned char)text[j]) != 0)) j++;
            if (j > i) return text.substr(start, j - start);
        }
        pos += key.size();
    }
    return "";
}

int LastSeq(const std::string& sid) {
    if (sid.empty()) return -1;
    sq::Db db;
    if (!OpenDb(db)) return -1;
    sq::Stmt st(db, "SELECT COALESCE(MAX(seq), -1) FROM session_message WHERE session_id = ?");
    if (!st.Ok() || !st.BindText(1, sid)) return -1;
    if (st.Step() != sq::kRow) return -1;
    return (int)st.ColumnInt64(0);
}

struct AnswerResult {
    bool found = false;
    std::string verdict;
    double backAt = 0.0;
    std::string note;
};

AnswerResult Answer(const std::string& sid, double sinceMs, int afterSeq) {
    AnswerResult out;
    if (sid.empty()) return out;
    sq::Db db;
    if (!OpenDb(db)) return out;
    sq::Stmt st(db,
                "SELECT time_created, data FROM session_message WHERE session_id = ? AND type = 'assistant' "
                "AND time_created >= ? AND seq > ? ORDER BY seq");
    if (!st.Ok() || !st.BindText(1, sid) || !st.BindInt64(2, (int64_t)sinceMs) || !st.BindInt64(3, afterSeq)) {
        return out;
    }
    while (st.Step() == sq::kRow) {
        int64_t created = st.ColumnInt64(0);
        std::string data = st.ColumnText(1);
        Json d;
        if (!JsonParse(data.empty() ? "{}" : data, d) || !d.isObject()) continue;
        const Json* err = d.find("error");
        bool hasErr = err && err->type != Json::Null && !(err->isObject() && err->obj.empty());
        if (hasErr) {
            if (err->isObject()) {
                const Json* type = err->find("type");
                std::string typeStr = (type && type->isString()) ? type->str : "";
                if (typeStr == "provider.free-limit") {
                    double ms = 0.0;
                    const Json* retry = err->find("retryAfterMs");
                    if (!retry) retry = d.find("retryAfterMs");
                    if (retry) ms = retry->asNumber(0.0);
                    out.found = true;
                    out.verdict = kSpent;
                    out.backAt = ms > 0.0 ? ((double)created + ms) / 1000.0 : 0.0;
                    return out;
                }
                std::string note;
                if (const Json* t = err->find("type"); t && !t->asString().empty()) note = t->asString();
                if (note.empty()) {
                    if (const Json* m = err->find("message"); m && !m->asString().empty()) note = m->asString();
                }
                if (note.empty()) note = "another error";
                if (note.size() > 120) note.resize(120);
                out.found = true;
                out.verdict = kUnknown;
                out.note = note;
                return out;
            }
            out.found = true;
            out.verdict = kUnknown;
            out.note = "another error";
            return out;
        }
        bool contentTruthy = false;
        if (const Json* c = d.find("content")) {
            if (c->type == Json::String) contentTruthy = !c->str.empty();
            else if (c->type == Json::Array) contentTruthy = !c->arr.empty();
            else if (c->type == Json::Object) contentTruthy = !c->obj.empty();
            else if (c->type == Json::Number) contentTruthy = c->num != 0.0;
            else if (c->type == Json::Bool) contentTruthy = c->b;
        }
        double outTokens = 0.0;
        if (const Json* tokens = d.find("tokens"); tokens && tokens->isObject()) {
            if (const Json* output = tokens->find("output")) outTokens = output->asNumber(0.0);
        }
        if (contentTruthy || outTokens > 0.0) {
            out.found = true;
            out.verdict = kWorks;
            return out;
        }
    }
    return out;
}

std::string LocalClock(double epoch) {
    if (epoch <= 0.0) return "?";
    time_t t = (time_t)epoch;
    tm local{};
    localtime_s(&local, &t);
    char buf[16];
    strftime(buf, sizeof(buf), "%H:%M", &local);
    return buf;
}

std::string LastLogLine() {
    std::string text;
    if (!ReadFileBytes(Config::probeLogFile(), text)) return "";
    auto lines = SplitLines(text);
    for (auto it = lines.rbegin(); it != lines.rend(); ++it) {
        std::string t = Trim(*it);
        if (!t.empty()) {
            if (t.size() > 160) t.resize(160);
            return t;
        }
    }
    return "";
}

}  // namespace

std::vector<std::string> TestChats() {
    return LoadState().recent;
}

double LastBackAt() {
    ProbeState st = LoadState();
    return st.hasLastSpent ? st.lastSpentBackAt : 0.0;
}

std::pair<std::string, std::string> CheckIp(const std::string& model, const std::string& ip, double wait, int port) {
    if (model.empty()) return {kUnknown, "no model to test with"};
    std::wstring oc = resume::FindOpencodeCli();
    if (oc.empty()) return {kUnknown, "OpenCode CLI not found"};
    ProbeState st = LoadState();
    const std::string day = TodayKey();
    std::string sid = st.sid;
    if (sid.empty() || st.model != model || st.day != day || st.count >= kMaxMessages || st.drop) sid.clear();
    if (!MakeDirs(Config::probeDir())) return {kUnknown, "can't make the test chat's folder"};

    std::vector<std::wstring> args = {
        oc, L"run", L"--format", L"json", L"--model", Utf8ToWide(model),
    };
    if (!sid.empty()) {
        args.push_back(L"--session");
        args.push_back(Utf8ToWide(sid));
    } else {
        args.push_back(L"--archived");
        args.push_back(L"--title");
        args.push_back(Utf8ToWide(kTitle));
    }
    args.push_back(Utf8ToWide(kMessage));
    std::wstring cmdLine = BuildCommandLine(args);

    std::string proxyUrl = "http://127.0.0.1:" + std::to_string(port);
    std::wstring wProxy = Utf8ToWide(proxyUrl);
    auto envBlock = resume::BuildEnvBlock({
        {L"HTTPS_PROXY", wProxy}, {L"HTTP_PROXY", wProxy}, {L"https_proxy", wProxy}, {L"http_proxy", wProxy},
        {L"NO_PROXY", L"127.0.0.1,localhost,::1"}, {L"no_proxy", L"127.0.0.1,localhost,::1"},
        {L"PWD", Config::probeDir()},
    });

    int afterSeq = LastSeq(sid);
    int64_t sinceMs = NowMs() - 1500;

    SECURITY_ATTRIBUTES sa{};
    sa.nLength = sizeof(sa);
    sa.bInheritHandle = TRUE;
    HANDLE hLog = CreateFileW(Config::probeLogFile().c_str(), GENERIC_WRITE, FILE_SHARE_READ, &sa, CREATE_ALWAYS,
                              FILE_ATTRIBUTE_NORMAL, nullptr);
    bool logOk = hLog != INVALID_HANDLE_VALUE;
    HANDLE hOut = logOk ? hLog
                        : CreateFileW(L"NUL", GENERIC_WRITE, FILE_SHARE_READ | FILE_SHARE_WRITE, &sa, OPEN_EXISTING,
                                      FILE_ATTRIBUTE_NORMAL, nullptr);
    HANDLE hNul = CreateFileW(L"NUL", GENERIC_READ, FILE_SHARE_READ | FILE_SHARE_WRITE, &sa, OPEN_EXISTING,
                              FILE_ATTRIBUTE_NORMAL, nullptr);
    if (hOut == INVALID_HANDLE_VALUE || hNul == INVALID_HANDLE_VALUE) {
        if (logOk) CloseHandle(hLog);
        if (hOut != INVALID_HANDLE_VALUE) CloseHandle(hOut);
        if (hNul != INVALID_HANDLE_VALUE) CloseHandle(hNul);
        return {kUnknown, "couldn't start OpenCode: could not open stdio"};
    }
    STARTUPINFOW si{};
    si.cb = sizeof(si);
    si.dwFlags = STARTF_USESTDHANDLES;
    si.hStdInput = hNul;
    si.hStdOutput = hOut;
    si.hStdError = hOut;
    PROCESS_INFORMATION pi{};
    cmdLine.reserve(cmdLine.size() + 1);
    DWORD flags = CREATE_NO_WINDOW | DETACHED_PROCESS | CREATE_UNICODE_ENVIRONMENT;
    BOOL ok = CreateProcessW(oc.c_str(), cmdLine.data(), nullptr, nullptr, TRUE, flags, envBlock.data(),
                             Config::probeDir().c_str(), &si, &pi);
    DWORD spawnErr = ok ? 0 : GetLastError();
    if (logOk) CloseHandle(hLog);
    else if (hOut != INVALID_HANDLE_VALUE) CloseHandle(hOut);
    if (hNul != INVALID_HANDLE_VALUE) CloseHandle(hNul);
    if (!ok) {
        return {kUnknown, "couldn't start OpenCode: CreateProcess failed (" + std::to_string(spawnErr) + ")"};
    }
    CloseHandle(pi.hThread);

    AnswerResult found;
    double endedAt = 0.0;
    double deadline = NowSeconds() + wait;
    while (NowSeconds() < deadline) {
        SleepMs(1000);
        if (sid.empty()) {
            std::string text;
            if (ReadFileBytes(Config::probeLogFile(), text)) {
                std::string got = ExtractSessionId(text);
                if (!got.empty()) {
                    sid = got;
                    st.sid = sid;
                    st.model = model;
                    st.day = day;
                    st.count = 0;
                    st.drop = false;
                    std::vector<std::string> recent = {sid};
                    for (const auto& old : st.recent) {
                        if (old != sid && recent.size() < 5) recent.push_back(old);
                    }
                    st.recent = recent;
                    SaveState(st);
                }
            }
        }
        AnswerResult got = Answer(sid, (double)sinceMs, afterSeq);
        if (got.found) {
            found = got;
            break;
        }
        if (WaitForSingleObject(pi.hProcess, 0) == WAIT_OBJECT_0) {
            if (endedAt == 0.0) endedAt = NowSeconds();
            if (NowSeconds() - endedAt > 3.0) break;
        }
    }
    bool stillRunning = WaitForSingleObject(pi.hProcess, 0) == WAIT_TIMEOUT;
    if (stillRunning) {
        TerminateProcess(pi.hProcess, 1);
        WaitForSingleObject(pi.hProcess, 1000);
    }
    CloseHandle(pi.hProcess);

    ProbeState latest = LoadState();
    latest.sid = st.sid;
    latest.model = st.model;
    latest.day = st.day;
    latest.drop = st.drop;
    latest.count = latest.count + 1;
    st = latest;

    if (!found.found) {
        SaveState(st);
        std::string tail = LastLogLine();
        std::string note = tail.empty() ? "no answer in time" : tail;
        return {kUnknown, note};
    }
    if (found.verdict == kSpent) {
        if (!ip.empty() && st.hasLastSpent && !st.lastSpentIp.empty() && st.lastSpentIp != ip && found.backAt > 0.0 &&
            st.lastSpentBackAt > 0.0 && std::fabs(st.lastSpentBackAt - found.backAt) <= kSameBackSeconds) {
            // Different IPs, same "back at": that's the test chat's own limit. Ignore it; new chat next time.
            st.drop = true;
            st.hasLastSpent = false;
            st.lastSpentIp.clear();
            st.lastSpentBackAt = 0.0;
            SaveState(st);
            return {kUnknown, "the test chat itself is limited (a new one is made next time)"};
        }
        st.hasLastSpent = true;
        st.lastSpentIp = ip;
        st.lastSpentBackAt = found.backAt;
        SaveState(st);
        return {kSpent, "its free messages are used up (back around " + LocalClock(found.backAt) + ")"};
    }
    st.hasLastSpent = false;
    st.lastSpentIp.clear();
    st.lastSpentBackAt = 0.0;
    SaveState(st);
    std::string note = found.note;
    if (note.empty() && found.verdict == kWorks) note = "it answered";
    return {found.verdict, note};
}

}  // namespace probe
}  // namespace ch
