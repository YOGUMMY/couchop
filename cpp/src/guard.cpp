// Watch OpenCode's log for the free limit: hop WARP to a fresh /64 and send 'continue'.
#include "guard.h"

#include "json.h"
#include "proxy.h"
#include "resume.h"
#include "warp.h"

#include <algorithm>
#include <chrono>
#include <set>

namespace ch {

static const char* kWallPatterns[] = {
    "provider.free-limit",
    "free usage limit",
    "free usage exceeded",
    "free-tier usage limit",
    "usage limit reached",
    "quota exceeded",
    "quotaexceeded",
    "quota_exceeded",
    "exceeded your current quota",
    "credits exhausted",
    "resource_exhausted",
    "rate limit exceeded",
    "rate_limit_exceeded",
    "429 too many requests",
    "status=429",
    "status: 429",
    "code=429",
};

static void Log(const std::string& message) {
    AppendLog(Config::logFile(), "guard: " + message);
}

static std::string ExtractSessionId(const std::string& line) {
    const std::string marker = "sessionID=ses_";
    size_t pos = line.find(marker);
    if (pos == std::string::npos) return "";
    size_t start = pos + std::string("sessionID=").size();
    size_t i = pos + marker.size();
    while (i < line.size()) {
        char c = line[i];
        bool ok = (c >= 'A' && c <= 'Z') || (c >= 'a' && c <= 'z') || (c >= '0' && c <= '9');
        if (!ok) break;
        i++;
    }
    if (i == pos + marker.size()) return "";  // need at least one char after "ses_"
    return line.substr(start, i - start);
}

std::pair<bool, std::vector<std::string>> ScanWallText(const std::string& text) {
    bool wall = false;
    std::vector<std::string> sessions;
    for (const auto& rawLine : SplitLines(text)) {
        std::string low = Lower(rawLine);
        bool hit = false;
        for (const char* pattern : kWallPatterns) {
            if (low.find(pattern) != std::string::npos) {
                hit = true;
                break;
            }
        }
        if (!hit) continue;
        wall = true;
        std::string sid = ExtractSessionId(rawLine);
        if (!sid.empty() && std::find(sessions.begin(), sessions.end(), sid) == sessions.end()) {
            sessions.push_back(sid);
        }
    }
    return {wall, sessions};
}

GuardState LoadGuardState() {
    GuardState state;
    int64_t logSize = FileSize(Config::opencodeLog());
    state.offset = logSize > 0 ? logSize : 0;
    state.day = TodayKey();
    std::string text;
    if (!ReadFileBytes(Config::guardStateFile(), text)) return state;
    Json j;
    if (!JsonParse(text, j) || !j.isObject()) return state;
    if (const Json* v = j.find("offset"); v && v->isNumber()) state.offset = v->asInt();
    if (const Json* v = j.find("pending"); v && v->isObject()) {
        for (const auto& kv : v->obj) state.pending[kv.first] = kv.second.asNumber();
    }
    if (const Json* v = j.find("resumed"); v && v->isObject()) {
        for (const auto& kv : v->obj) state.resumed[kv.first] = kv.second.asNumber();
    }
    if (const Json* v = j.find("last_hop")) state.last_hop = v->asNumber();
    if (const Json* v = j.find("last_ok_hop")) state.last_ok_hop = v->asNumber();
    if (const Json* v = j.find("hops")) state.hops = (int)v->asInt();
    if (const Json* v = j.find("day_hops")) state.day_hops = (int)v->asInt();
    if (const Json* v = j.find("day"); v && v->isString()) state.day = v->str;
    if (const Json* v = j.find("current"); v && v->isString()) state.current = v->str;
    if (const Json* v = j.find("burnt"); v && v->isArray()) {
        for (const auto& item : v->arr) {
            if (item.isString()) state.burnt.push_back(item.str);
        }
    }
    return state;
}

bool SaveGuardState(const GuardState& state) {
    Json j = Json::object();
    j.set("offset", Json::number((double)state.offset));
    Json pending = Json::object();
    for (const auto& kv : state.pending) pending.set(kv.first, Json::number(kv.second));
    j.set("pending", std::move(pending));
    Json resumed = Json::object();
    for (const auto& kv : state.resumed) resumed.set(kv.first, Json::number(kv.second));
    j.set("resumed", std::move(resumed));
    j.set("last_hop", Json::number(state.last_hop));
    j.set("last_ok_hop", Json::number(state.last_ok_hop));
    j.set("hops", Json::number((double)state.hops));
    j.set("day", Json::string(state.day));
    j.set("day_hops", Json::number((double)state.day_hops));
    j.set("current", Json::string(state.current));
    Json burnt = Json::array();
    for (const auto& b : state.burnt) burnt.push(Json::string(b));
    j.set("burnt", std::move(burnt));
    return WriteFileAtomic(Config::guardStateFile(), JsonDump(j));
}

Guard::Guard(int port) : state(LoadGuardState()), port_(port) {}

void Guard::RollDay() {
    std::string today = TodayKey();
    if (state.day != today) {
        state.day = today;
        state.day_hops = 0;
        state.burnt.clear();
    }
}

std::pair<bool, std::vector<std::string>> Guard::ScanLog() {
    std::wstring path = Config::opencodeLog();
    if (!FileExists(path)) return {false, {}};
    int64_t size = FileSize(path);
    if (size < 0) return {false, {}};
    int64_t offset = state.offset;
    if (size < offset || size - offset > (int64_t)kGuardMaxReadBytes) {
        offset = std::max<int64_t>(0, size - (int64_t)kGuardMaxReadBytes);
    }
    if (size <= offset) return {false, {}};
    HANDLE h = CreateFileW(path.c_str(), GENERIC_READ, FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE,
                           nullptr, OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, nullptr);
    if (h == INVALID_HANDLE_VALUE) return {false, {}};
    LARGE_INTEGER pos{};
    pos.QuadPart = offset;
    if (!SetFilePointerEx(h, pos, nullptr, FILE_BEGIN)) {
        CloseHandle(h);
        return {false, {}};
    }
    std::string data;
    data.resize((size_t)(size - offset));
    size_t total = 0;
    while (total < data.size()) {
        DWORD want = (DWORD)std::min<size_t>(data.size() - total, 1u << 20);
        DWORD got = 0;
        if (!ReadFile(h, data.data() + total, want, &got, nullptr) || got == 0) break;
        total += got;
    }
    CloseHandle(h);
    data.resize(total);
    size_t cut = data.rfind('\n');
    if (cut == std::string::npos) return {false, {}};  // only a partial line so far
    std::string complete = data.substr(0, cut + 1);
    state.offset = offset + (int64_t)complete.size();
    auto result = ScanWallText(complete);
    Save();
    return result;
}

void Guard::RememberWall(const std::vector<std::string>& sessions) {
    double now = NowSeconds();
    if (!sessions.empty()) {
        size_t count = 0;
        for (const auto& sid : sessions) {
            if (count >= kGuardMaxPending) break;
            state.pending.emplace(sid, now);
            count++;
        }
    } else {
        state.pending.emplace(kGuardNoSession, now);
    }
}

void Guard::Prune() {
    double cutoff = NowSeconds() - kGuardPendingMaxAge;
    for (auto* bucket : {&state.pending, &state.resumed}) {
        for (auto it = bucket->begin(); it != bucket->end();) {
            if (it->second < cutoff) it = bucket->erase(it);
            else ++it;
        }
    }
}

std::string Guard::Rotate() {
    std::string oldIp;
    try {
        oldIp = warp::EgressIp(8.0);
    } catch (...) {
    }
    std::string oldPrefix = warp::NormalizePrefix(oldIp);
    std::set<std::string> burnt(state.burnt.begin(), state.burnt.end());
    if (!oldPrefix.empty()) burnt.insert(oldPrefix);
    Log("rotating WARP (current address " + (oldIp.empty() ? std::string("unknown") : oldIp) + ")");
    std::string newIp;
    WritePause(420.0, "guard");
    for (int attempt = 1; attempt <= kGuardMaxHops; attempt++) {
        std::string candidate;
        try {
            candidate = warp::Hop(oldPrefix);
        } catch (const std::exception& exc) {
            Log("hop " + std::to_string(attempt) + "/" + std::to_string(kGuardMaxHops) + " failed: " + exc.what());
            candidate.clear();
        } catch (...) {
            Log("hop " + std::to_string(attempt) + "/" + std::to_string(kGuardMaxHops) + " failed");
            candidate.clear();
        }
        if (candidate.empty()) {
            Log("hop " + std::to_string(attempt) + "/" + std::to_string(kGuardMaxHops) +
                ": WARP did not come back with an address");
            continue;
        }
        std::string prefix = warp::NormalizePrefix(candidate);
        if (!oldPrefix.empty() && prefix == oldPrefix) {
            Log("hop " + std::to_string(attempt) + "/" + std::to_string(kGuardMaxHops) + ": same /64 again (" +
                candidate + ") - trying again");
            continue;
        }
        if (burnt.count(prefix)) {
            Log("hop " + std::to_string(attempt) + "/" + std::to_string(kGuardMaxHops) + ": " + prefix +
                " was already used up today - trying again");
            continue;
        }
        newIp = candidate;
        break;
    }
    ClearPause();
    state.burnt.assign(burnt.begin(), burnt.end());
    if (state.burnt.size() > kGuardBurntKeep) {
        state.burnt.erase(state.burnt.begin(), state.burnt.begin() + (std::ptrdiff_t)(state.burnt.size() - kGuardBurntKeep));
    }
    return newIp;
}

void Guard::AfterHop(const std::string& newIp) {
    double now = NowSeconds();
    state.current = newIp;
    state.hops += 1;
    state.day_hops += 1;
    state.last_hop = now;
    state.last_ok_hop = now;
    std::vector<std::string> sids;
    for (const auto& kv : state.pending) {
        if (kv.first != kGuardNoSession) sids.push_back(kv.first);
    }
    if (sids.empty()) {
        std::string latest = resume::LatestSession();
        if (!latest.empty()) sids.push_back(latest);
    }
    Save();
    BumpEpoch();
    Log("new address " + newIp + " (/64 " + warp::NormalizePrefix(newIp) + ") - hop #" +
        std::to_string(state.hops) + " (" + std::to_string(state.day_hops) + " today)");
    if (!sids.empty()) {
        SleepMs(1500);  // the proxy closes OpenCode's old tunnels on the epoch bump by now
        try {
            resume::ResumeSessions(sids, port_);
        } catch (const std::exception& exc) {
            Log(std::string("resume failed: ") + exc.what());
        } catch (...) {
            Log("resume failed");
        }
    } else {
        Log("no waiting chat to continue");
    }
    for (const auto& kv : state.pending) state.resumed[kv.first] = now;
    state.pending.clear();
    Save();
}

void Guard::AfterFailedHop() {
    state.last_hop = NowSeconds();
    state.last_ok_hop = 0.0;
    Save();
}

bool Guard::Tick() {
    RollDay();
    auto [wall, sessions] = ScanLog();
    if (wall) {
        RememberWall(sessions);
        if (!sessions.empty()) {
            std::set<std::string> unique(sessions.begin(), sessions.end());
            Log("limit line seen for " + std::to_string(unique.size()) + " chat(s)");
        } else {
            Log("limit line seen (no chat id)");
        }
    }
    Prune();
    Save();
    if (state.pending.empty()) return false;

    double now = NowSeconds();
    double lastOk = state.last_ok_hop;
    if (wall && lastOk > 0.0 && now - lastOk >= 0.0 && now - lastOk <= kGuardStragglerSeconds) {
        std::vector<std::string> stragglers;
        bool already = false;
        for (const auto& sid : sessions) {
            auto it = state.resumed.find(sid);
            if (it != state.resumed.end() && it->second >= lastOk - 1.0) already = true;
            else stragglers.push_back(sid);
        }
        if (!stragglers.empty() && !already && state.pending.find(kGuardNoSession) == state.pending.end()) {
            Log(std::to_string(stragglers.size()) +
                " more chat(s) hit the old wall - sending 'continue' on the new address");
            try {
                resume::ResumeSessions(stragglers, port_);
            } catch (const std::exception& exc) {
                Log(std::string("resume failed: ") + exc.what());
            } catch (...) {
                Log("resume failed");
            }
            for (const auto& sid : stragglers) {
                state.resumed[sid] = now;
                state.pending.erase(sid);
            }
            Save();
            return false;
        }
    }

    double age = now - state.last_hop;
    bool recentOk = lastOk > 0.0 && (now - lastOk) <= kGuardRewallSeconds;
    double wait = recentOk ? kGuardHuntGapSeconds : kGuardCooldownSeconds;
    if (age < wait) {
        if (wall) {
            Log("cooldown: wall seen " + std::to_string((int)age) + "s after the last hop - waiting " +
                std::to_string((int)(wait - age) + 1) + "s");
        }
        return false;
    }
    if (IsPaused()) {
        Log("another rotation is already in progress - waiting");
        return false;
    }
    Log("rotating for " + std::to_string(state.pending.size()) + " waiting chat(s)");
    std::string newIp = Rotate();
    if (!newIp.empty()) {
        AfterHop(newIp);
    } else {
        AfterFailedHop();
        Log("rotation failed - next try in " + std::to_string((int)kGuardCooldownSeconds) + "s");
    }
    return true;
}

void GuardLoop(HANDLE stopEvent, int port) {
    Guard guard(port);
    Log("watching " + WideToUtf8(Config::opencodeLog()));
    while (WaitForSingleObject(stopEvent, (DWORD)(kGuardPollSeconds * 1000)) == WAIT_TIMEOUT) {
        try {
            guard.Tick();
        } catch (const std::exception& exc) {
            Log(std::string("error: ") + exc.what());
        } catch (...) {
            Log("error: unknown");
        }
    }
}

}  // namespace ch
