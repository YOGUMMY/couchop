// Watch OpenCode for free limits and WARP-rotate /64s with probe-first resume.
#include "guard.h"

#include "json.h"
#include "probe.h"
#include "resume.h"
#include "sqlite.h"
#include "warp.h"

#include <algorithm>
#include <cctype>
#include <ctime>
#include <set>

namespace ch {

static const char* const kEmDash = "\xE2\x80\x94";
static const char* const kCheck = "\xE2\x9C\x93";

static void Log(const std::string& message) {
    AppendLog(Config::logFile(), "guard: " + message);
}

static const char* const kWallPatterns[] = {
    "quotaexceeded",
    "quota exceeded",
    "quota_exceeded",
    "free usage limit",
    "free usage exceeded",
    "rate limit exceeded",
    "rate_limit_exceeded",
    "429 too many requests",
    "free-tier usage limit",
    "too many requests",
    "exceeded your current quota",
    "usage limit reached",
    "credits exhausted",
    "status=429",
    "status: 429",
    "status 429",
    "code=429",
    "resource_exhausted",
    "ratelimit",
};

static bool TextHasWall(const std::string& lowerText) {
    for (const char* pattern : kWallPatterns) {
        if (lowerText.find(pattern) != std::string::npos) return true;
    }
    return false;
}

static bool IsWordChar(char c) {
    return std::isalnum((unsigned char)c) != 0 || c == '_';
}

static std::string SessionIdIn(const std::string& line) {
    const std::string marker = "sessionID=";
    size_t pos = 0;
    while ((pos = line.find(marker, pos)) != std::string::npos) {
        if (pos == 0 || !IsWordChar(line[pos - 1])) {
            size_t start = pos + marker.size();
            if (line.compare(start, 4, "ses_") == 0) {
                size_t i = start + 4;
                while (i < line.size() && std::isalnum((unsigned char)line[i]) != 0) i++;
                if (i > start + 4) return line.substr(start, i - start);
            }
        }
        pos += marker.size();
    }
    return "";
}

// --- when free messages come back --------------------------------------------------

struct FreeBack {
    double at = 0.0;
    double to = 0.0;
};

static FreeBack g_backCache;
static double g_backCacheAt = 0.0;
static bool g_backCacheValid = false;

static FreeBack FreeLimitBack(double now) {
    if (g_backCacheValid && now - g_backCacheAt < 60.0 &&
        (g_backCache.to > 0.0 ? g_backCache.to : g_backCache.at) > now) {
        return g_backCache;
    }
    FreeBack value;
    bool found = false;
    std::wstring dbPath = resume::OpencodeDbPath();
    if (FileExists(dbPath)) {
        sq::Db db;
        if (db.Open(WideToUtf8(dbPath), true)) {
            sq::Stmt st(db,
                        "SELECT time_created, data FROM session_message WHERE data LIKE '%provider.free-limit%' "
                        "ORDER BY time_created DESC LIMIT 5");
            if (st.Ok()) {
                while (st.Step() == sq::kRow) {
                    int64_t created = st.ColumnInt64(0);
                    std::string data = st.ColumnText(1);
                    Json d;
                    if (!JsonParse(data, d) || !d.isObject()) continue;
                    double ms = 0.0;
                    const Json* retry = nullptr;
                    const Json* err = d.find("error");
                    if (err && err->isObject()) retry = err->find("retryAfterMs");
                    if (!retry) retry = d.find("retryAfterMs");
                    if (retry) ms = retry->asNumber(0.0);
                    double at = (double)created / 1000.0 + ms / 1000.0;
                    if (ms > 0.0 && now < at && at < now + 26.0 * 3600.0) {
                        value.at = (double)(int64_t)at;
                        value.to = 0.0;
                        found = true;
                        break;
                    }
                }
            }
        }
    }
    if (!found) {
        double day = (double)((int64_t)(now / 86400.0)) * 86400.0;
        if (now >= day + 3600.0) day += 86400.0;
        value.at = std::max(day, (double)(int64_t)now);
        value.to = day + 3600.0;
    }
    g_backCache = value;
    g_backCacheAt = now;
    g_backCacheValid = true;
    return value;
}

static std::string LocalClock(double epoch) {
    if (epoch <= 0.0) return "?";
    time_t t = (time_t)epoch;
    tm local{};
    localtime_s(&local, &t);
    char buf[16];
    strftime(buf, sizeof(buf), "%H:%M", &local);
    return buf;
}

static std::string UsedUpLine(double now) {
    FreeBack back = FreeLimitBack(now);
    std::string clock = LocalClock(back.at);
    std::string when = back.to > 0.0 ? "between " + clock + " and " + LocalClock(back.to) : "around " + clock;
    return "every address tried today is used up. OpenCode refills them " + when +
           " (your time). couchhop keeps trying.";
}

// --- state -------------------------------------------------------------------------

static Json MapToJson(const std::map<std::string, double>& values) {
    Json obj = Json::object();
    for (const auto& kv : values) obj.set(kv.first, Json::number(kv.second));
    return obj;
}

static void ReadNumberMap(const Json* v, std::map<std::string, double>& out, bool skipWildcard) {
    out.clear();
    if (!v || !v->isObject()) return;
    for (const auto& kv : v->obj) {
        if (kv.first.empty()) continue;
        if (skipWildcard && kv.first == "*") continue;
        out[kv.first] = kv.second.asNumber(0.0);
    }
}

GuardState LoadGuardState() {
    GuardState state;
    double now = NowSeconds();
    int64_t logSize = FileSize(Config::opencodeLog());
    state.offset = logSize > 0 ? logSize : 0;
    state.dayKey = (double)(int64_t)NextFreeReset(now);
    std::string text;
    if (!ReadFileBytes(Config::guardStateFile(), text)) return state;
    Json j;
    if (!JsonParse(text, j) || !j.isObject()) return state;

    auto num = [&](const char* key, double def) -> double {
        const Json* v = j.find(key);
        return v ? v->asNumber(def) : def;
    };

    if (const Json* v = j.find("offset")) state.offset = v->asInt(state.offset);
    if (const Json* v = j.find("pending")) ReadNumberMap(v, state.pending, true);
    if (const Json* v = j.find("resumed")) ReadNumberMap(v, state.resumed, false);
    state.lastHop = num("last_hop", 0.0);
    state.lastOkHop = num("last_ok_hop", 0.0);
    state.hops = (int)num("hops", 0.0);
    state.dayHops = (int)num("day_hops", 0.0);
    state.failedHops = (int)num("failed_hops", 0.0);
    state.backoffUntil = num("backoff_until", 0.0);
    state.hopCounted = num("hop_counted", 0.0);
    state.backoffLogged = num("backoff_logged", 0.0);
    state.pauseStarted = num("pause_started", 0.0);
    state.goodHops = (int)num("good_hops", 0.0);
    state.goodHopAt = num("good_hop_at", 0.0);
    state.hopsMax = (int)num("hops_max", (double)kGuardFailedHopsMax);
    if (state.hopsMax <= 0) state.hopsMax = kGuardFailedHopsMax;
    double goodUnverified = num("good_unverified", 0.0);
    if (goodUnverified != 0.0) {
        state.hasGoodUnverified = true;
        state.goodUnverified = goodUnverified;
    }
    double probeSpent = num("probe_spent", 0.0);
    if (probeSpent != 0.0) {
        state.hasProbeSpent = true;
        state.probeSpent = probeSpent;
    }
    state.waitBackUntil = num("wait_back_until", 0.0);
    state.waitBackHop = num("wait_back_hop", 0.0);
    if (const Json* v = j.find("current"); v && v->isString()) state.current = v->str;

    state.burntUntil.clear();
    if (const Json* until = j.find("burnt_until")) {
        if (until->isObject()) {
            for (const auto& kv : until->obj) {
                if (!kv.first.empty()) state.burntUntil[kv.first] = kv.second.asNumber(0.0);
            }
        }
    } else if (const Json* legacy = j.find("burnt")) {
        double expiry = (double)(int64_t)NextFreeReset(now);
        if (legacy->isArray()) {
            for (const auto& item : legacy->arr) {
                std::string prefix = warp::NormalizePrefix(item.asString());
                if (!prefix.empty()) state.burntUntil[prefix] = expiry;
            }
        }
    }

    if (!j.find("day_key")) {
        state.dayKey = (double)(int64_t)NextFreeReset(now);
        const Json* legacyDay = j.find("day");
        if (!legacyDay || !legacyDay->isString() || legacyDay->str != TodayKey()) state.dayHops = 0;
    } else {
        state.dayKey = num("day_key", 0.0);
    }

    state.blacklist.clear();
    for (const auto& kv : state.burntUntil) state.blacklist.push_back(kv.first);
    return state;
}

bool SaveGuardState(const GuardState& state) {
    Json j = Json::object();
    Json blacklist = Json::array();
    Json burnt = Json::object();
    for (const auto& kv : state.burntUntil) {
        blacklist.push(Json::string(kv.first));
        burnt.set(kv.first, Json::number(kv.second));
    }
    j.set("blacklist", std::move(blacklist));
    j.set("burnt_until", std::move(burnt));
    j.set("offset", Json::number((double)state.offset));
    j.set("last_hop", Json::number(state.lastHop));
    j.set("hops", Json::number((double)state.hops));
    j.set("current", Json::string(state.current));
    j.set("pending", MapToJson(state.pending));
    j.set("resumed", MapToJson(state.resumed));
    j.set("failed_hops", Json::number((double)state.failedHops));
    j.set("backoff_until", Json::number(state.backoffUntil));
    j.set("hop_counted", Json::number(state.hopCounted));
    j.set("backoff_logged", Json::number(state.backoffLogged));
    j.set("pause_started", Json::number(state.pauseStarted));
    j.set("day_key", Json::number(state.dayKey));
    j.set("day_hops", Json::number((double)state.dayHops));
    j.set("last_ok_hop", Json::number(state.lastOkHop));
    j.set("good_hops", Json::number((double)state.goodHops));
    j.set("good_hop_at", Json::number(state.goodHopAt));
    j.set("hops_max", Json::number((double)state.hopsMax));
    if (state.hasGoodUnverified) j.set("good_unverified", Json::number(state.goodUnverified));
    if (state.hasProbeSpent) j.set("probe_spent", Json::number(state.probeSpent));
    if (state.waitBackUntil != 0.0) j.set("wait_back_until", Json::number(state.waitBackUntil));
    if (state.waitBackHop != 0.0) j.set("wait_back_hop", Json::number(state.waitBackHop));
    return WriteFileAtomic(Config::guardStateFile(), JsonDump(j));
}

// --- Guard -------------------------------------------------------------------------

Guard::Guard(int port) : state(LoadGuardState()), port_(port) {}

void Guard::Save() {
    state.blacklist.clear();
    for (const auto& kv : state.burntUntil) state.blacklist.push_back(kv.first);
    SaveGuardState(state);
}

void Guard::RollDay() {
    int64_t day = (int64_t)NextFreeReset(Now());
    if ((int64_t)state.dayKey != day) {
        state.dayKey = (double)day;
        state.dayHops = 0;
    }
}

void Guard::CountNewIp(GuardState& state, double now) {
    int64_t day = (int64_t)NextFreeReset(now);
    if ((int64_t)state.dayKey != day) {
        state.dayKey = (double)day;
        state.dayHops = 0;
    }
    state.dayHops += 1;
}

void Guard::CountGoodIp(GuardState& state, bool verified) {
    double hop = state.lastOkHop;
    if (state.goodHopAt != hop) {
        state.goodHopAt = hop;
        state.goodHops += 1;
        if (!verified) {
            state.hasGoodUnverified = true;
            state.goodUnverified = hop;
            return;
        }
    }
    if (verified) {
        state.hasGoodUnverified = false;
        state.goodUnverified = 0.0;
    }
}

void Guard::UncountUnverifiedIp(GuardState& state) {
    double hop = state.hasGoodUnverified ? state.goodUnverified : 0.0;
    if (hop != 0.0 && hop == state.lastOkHop) {
        state.goodHops = std::max(0, state.goodHops - 1);
        state.hasGoodUnverified = false;
        state.goodUnverified = 0.0;
        state.goodHopAt = 0.0;
    }
}

std::vector<std::string> Guard::StuckSessions() {
    return resume::StuckSessions(kGuardStuckLookback, 0.0, Now());
}

std::set<std::string> Guard::ArchivedChats(const std::vector<std::string>& sids) {
    return resume::ArchivedChats(sids);
}

std::vector<std::string> Guard::Resumable(GuardState& state) {
    double lastHop = state.lastOkHop;
    std::set<std::string> ours;
    for (const auto& sid : probe::TestChats()) ours.insert(sid);
    std::vector<std::string> sids;
    for (const auto& kv : state.pending) {
        if (kv.first.empty() || ours.count(kv.first)) continue;
        auto it = state.resumed.find(kv.first);
        double resumedAt = it == state.resumed.end() ? 0.0 : it->second;
        if (resumedAt < lastHop) sids.push_back(kv.first);
    }
    if (sids.empty()) return {};
    auto archived = ArchivedChats(sids);
    std::vector<std::string> out;
    for (const auto& sid : sids) {
        if (!archived.count(sid)) out.push_back(sid);
    }
    return out;
}

void Guard::Prune(GuardState& state) {
    double cutoff = Now() - kGuardPendingMaxAge;
    for (auto* bucket : {&state.pending, &state.resumed}) {
        for (auto it = bucket->begin(); it != bucket->end();) {
            if (it->second < cutoff) it = bucket->erase(it);
            else ++it;
        }
    }
}

void Guard::BlacklistAdd(GuardState& state, const std::string& addr) {
    std::string prefix = warp::NormalizePrefix(addr);
    if (prefix.empty()) return;
    double now = Now();
    for (auto it = state.burntUntil.begin(); it != state.burntUntil.end();) {
        if (it->second <= now) it = state.burntUntil.erase(it);
        else ++it;
    }
    state.burntUntil.erase(prefix);
    state.burntUntil[prefix] = NextFreeReset(now);
    while (state.burntUntil.size() > kGuardBlacklistMax) state.burntUntil.erase(state.burntUntil.begin());
    state.blacklist.clear();
    for (const auto& kv : state.burntUntil) state.blacklist.push_back(kv.first);
}

bool Guard::IsBurnt(GuardState& state, const std::string& addr) {
    std::string prefix = warp::NormalizePrefix(addr);
    if (prefix.empty()) return false;
    auto it = state.burntUntil.find(prefix);
    return it != state.burntUntil.end() && it->second > Now();
}

// --- probe helpers -----------------------------------------------------------------

std::string Guard::ProbeModel(const std::vector<std::string>& sids) {
    try {
        for (const auto& sid : sids) {
            std::string model = resume::SessionModel(sid);
            if (!model.empty()) return model;
        }
        resume::SessionInfo info;
        if (resume::LatestSessionInfo(info)) return resume::SessionModel(info.id);
    } catch (...) {
    }
    return "";
}

std::string Guard::TestIpFirst(GuardState& state, const std::vector<std::string>& sids) {
    std::string model = ProbeModel(sids);
    std::string verdict;
    std::string note;
    try {
        auto result = probe::CheckIp(model, state.current, probe::kWaitSeconds, port_);
        verdict = result.first;
        note = result.second;
    } catch (const std::exception& exc) {
        verdict = probe::kUnknown;
        note = exc.what();
    } catch (...) {
        verdict = probe::kUnknown;
        note = "unknown error";
    }
    size_t n = sids.empty() ? 1 : sids.size();
    if (verdict == probe::kWorks) {
        Log("tested the new IP in couchhop's own hidden chat: it answered " + std::string(kCheck) + " " + kEmDash +
            " sending 'continue' to " + std::to_string(n) + " chat(s)");
    } else if (verdict == probe::kSpent) {
        Log("tested the new IP in couchhop's own hidden chat: " + note + " " + kEmDash +
            " your chats get no 'continue' on this IP yet");
    } else {
        Log("couldn't test the new IP (" + note + ") " + kEmDash + " sending 'continue' directly");
    }
    return verdict;
}

bool Guard::WaitForBack(GuardState& state) {
    double now = Now();
    double back = 0.0;
    try {
        back = probe::LastBackAt();
    } catch (...) {
        back = 0.0;
    }
    if (back == 0.0 || !(back - now > 0.0 && back - now <= kGuardWaitForBackSeconds)) return false;
    state.waitBackUntil = back + kGuardBackMarginSeconds;
    state.waitBackHop = state.lastOkHop;
    state.hasProbeSpent = false;
    state.probeSpent = 0.0;
    Save();
    Log("this address gets its free messages back in " + std::to_string((int)(back - now) + 1) + "s " + kEmDash +
        " waiting for it instead of skipping it, then testing it again");
    return true;
}

bool Guard::CheckWaitForBack(GuardState& state, int64_t now, const std::vector<std::string>& sessions) {
    double until = state.waitBackUntil;
    if (until == 0.0) return false;
    if (state.waitBackHop != state.lastOkHop) {
        state.waitBackUntil = 0.0;
        state.waitBackHop = 0.0;
        Save();
        return false;
    }
    if (!sessions.empty()) {
        for (const auto& sid : sessions) state.pending.emplace(sid, (double)now);
        Save();
    }
    if ((double)now < until) return true;
    state.waitBackUntil = 0.0;
    state.waitBackHop = 0.0;
    Save();
    Log("the address should have its free messages back now " + std::string(kEmDash) + " testing it again");
    DispatchAutoResume(state);
    return true;
}

bool Guard::IpKnownSpent(GuardState& state) {
    double spent = state.hasProbeSpent ? state.probeSpent : 0.0;
    return spent != 0.0 && spent == state.lastOkHop;
}

// --- auto resume dispatch ----------------------------------------------------------

bool Guard::DispatchAutoResume(GuardState& state) {
    try {
        try {
            resume::ClearClientLocks();
        } catch (...) {
        }
        std::vector<std::string> sids = Resumable(state);
        SleepSeconds(3.0);  // the proxy closes OpenCode's old tunnels within ~2 s of the IP change
        std::string verdict = TestIpFirst(state, sids);
        if (verdict == probe::kSpent) {
            if (WaitForBack(state)) return true;
            Log("trying the next address");
            state.hasProbeSpent = true;
            state.probeSpent = state.lastOkHop;
            Save();
            return true;
        }
        CountGoodIp(state, verdict == probe::kWorks);
        bool ok = false;
        try {
            auto result = resume::ResumeActiveSession(sids, port_);
            ok = result.first;
            if (!ok) Log("[auto-resume] request not started: " + result.second);
        } catch (const std::exception& exc) {
            Log(std::string("[auto-resume] note: ") + exc.what());
        } catch (...) {
            Log("[auto-resume] note: unknown error");
        }
        if (ok) {
            Log("[auto-resume] request started for " + std::to_string(sids.empty() ? 1 : sids.size()) + " chat(s)");
        }
        double now = Now();
        for (const auto& sid : sids) {
            state.resumed[sid] = now;
            state.pending.erase(sid);
        }
        Prune(state);
        Save();
        return true;
    } catch (const std::exception& exc) {
        Log(std::string("[auto-resume] note: ") + exc.what());
    } catch (...) {
        Log("[auto-resume] note: unknown error");
    }
    return false;
}

// --- log following -----------------------------------------------------------------

static bool ReadSegment(const std::wstring& path, int64_t offset, int64_t length, std::string& out) {
    out.clear();
    if (length <= 0) return true;
    HANDLE h = CreateFileW(path.c_str(), GENERIC_READ, FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE,
                           nullptr, OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, nullptr);
    if (h == INVALID_HANDLE_VALUE) return false;
    LARGE_INTEGER pos{};
    pos.QuadPart = offset;
    if (!SetFilePointerEx(h, pos, nullptr, FILE_BEGIN)) {
        CloseHandle(h);
        return false;
    }
    out.resize((size_t)length);
    size_t total = 0;
    while (total < out.size()) {
        DWORD want = (DWORD)std::min<size_t>(out.size() - total, 1u << 20);
        DWORD got = 0;
        if (!ReadFile(h, out.data() + total, want, &got, nullptr) || got == 0) break;
        total += got;
    }
    CloseHandle(h);
    out.resize(total);
    return true;
}

std::pair<bool, std::vector<std::string>> Guard::ReadNewLogBytes(GuardState& state, bool scan) {
    std::wstring path = Config::opencodeLog();
    if (!FileExists(path)) return {false, {}};
    int64_t size = FileSize(path);
    if (size < 0) return {false, {}};
    int64_t offset = state.offset;
    if (!scan) {
        if (size != offset) {
            state.offset = size;
            Save();
        }
        return {false, {}};
    }
    if (size < offset) offset = 0;
    int64_t delta = size - offset;
    bool wall = false;
    std::vector<std::string> sessions;
    if (delta > 0 && delta < kGuardMaxReadBytes) {
        std::string chunk;
        if (ReadSegment(path, offset, delta, chunk)) {
            std::string chunkLower = Lower(chunk);
            if (TextHasWall(chunkLower)) {
                std::set<std::string> ours;
                try {
                    for (const auto& sid : probe::TestChats()) ours.insert(sid);
                } catch (...) {
                }
                for (const auto& line : SplitLines(chunk)) {
                    std::string low = Lower(line);
                    if (!TextHasWall(low)) continue;
                    std::string sid = SessionIdIn(line);
                    if (!sid.empty() && ours.count(sid)) continue;
                    wall = true;
                    if (!sid.empty() && std::find(sessions.begin(), sessions.end(), sid) == sessions.end()) {
                        sessions.push_back(sid);
                    }
                }
            }
        }
    }
    state.offset = size;
    Save();
    return {wall, sessions};
}

// --- wall bookkeeping --------------------------------------------------------------

bool Guard::NoteWall(GuardState& state, int64_t now) {
    int64_t backoffUntil = (int64_t)state.backoffUntil;
    if (backoffUntil != 0 && now >= backoffUntil) {
        state.backoffUntil = 0.0;
        state.failedHops = 0;
        Log("rotation pause is over " + std::string(kEmDash) + " trying again on the next limit");
    }
    if (now < (int64_t)state.backoffUntil) {
        if (now - (int64_t)state.backoffLogged >= 60) {
            state.backoffLogged = (double)now;
            Save();
            int64_t left = std::max<int64_t>(0, ((int64_t)state.backoffUntil - now) / 60);
            Log("limit seen again, but auto-rotation is paused for ~" + std::to_string(left) +
                " more min (new IPs kept hitting the limit immediately)");
        }
        return true;
    }

    int hopsMax = kGuardFailedHopsMax;
    state.hopsMax = hopsMax;
    int64_t lastHop = (int64_t)state.lastOkHop;
    if (lastHop != 0 && now - lastHop <= (int64_t)kGuardRewallSeconds) {
        if ((int64_t)state.hopCounted != lastHop) {
            state.hopCounted = (double)lastHop;
            state.failedHops += 1;
            UncountUnverifiedIp(state);
            Log("limit came back " + std::to_string(now - lastHop) + "s after the last IP change (failed attempt " +
                std::to_string(state.failedHops) + " of " + std::to_string(hopsMax) + ")");
        }
    } else if (lastHop != 0) {
        state.failedHops = 0;
    }

    if (state.failedHops >= hopsMax) {
        state.backoffUntil = (double)(now + (int64_t)kGuardBackoffSeconds);
        state.backoffLogged = (double)now;
        state.pauseStarted = (double)now;
        Log("pausing auto-rotation for " + std::to_string((int)kGuardBackoffSeconds / 60) + " min: the last " +
            std::to_string(hopsMax) +
            " new addresses hit the limit again immediately. It will try one more address by itself after that; you "
            "can also press 'New IP'.");
        Log(UsedUpLine((double)now));
    }
    Save();
    return now < (int64_t)state.backoffUntil;
}

// --- rotation ----------------------------------------------------------------------

struct PauseGuard {
    bool active = false;
    ~PauseGuard() {
        if (active) ClearPause();
    }
    void Release() {
        if (active) {
            ClearPause();
            active = false;
        }
    }
};

std::string Guard::Rotate(GuardState& state) {
    if (warp::FindWarpCli().empty()) {
        Log("wall detected but warp-cli is not installed for WARP rotation");
        return "";
    }
    if (IsPaused()) {
        Log("another rotation is already in progress " + std::string(kEmDash) + " waiting");
        return "";
    }
    std::string oldV6;
    try {
        oldV6 = warp::EgressIp(8.0);
    } catch (...) {
        oldV6.clear();
    }
    if (oldV6.empty()) {
        try {
            oldV6 = warp::GetWarpLocalV6();
        } catch (...) {
            oldV6.clear();
        }
    }
    std::string oldPrefix = warp::NormalizePrefix(oldV6);
    int64_t now = (int64_t)Now();
    Log("wall detected " + std::string(kEmDash) + " rotating WARP /64 (was: " + (oldV6.empty() ? "?" : oldV6) + ")");
    BlacklistAdd(state, oldV6);
    Save();

    std::string newV6;
    PauseGuard pause;
    WritePause(kGuardRotatePauseSeconds, "guard");
    pause.active = true;
    for (int attempt = 1; attempt <= kGuardMaxHopTries; attempt++) {
        std::string cand;
        try {
            cand = warp::HopOnce();
        } catch (const std::exception& exc) {
            Log("try " + std::to_string(attempt) + ": hop error: " + exc.what());
            cand.clear();
        } catch (...) {
            Log("try " + std::to_string(attempt) + ": hop error");
            cand.clear();
        }
        if (cand.empty()) {
            if (warp::WarpPathLeaking(60.0)) {
                Log("try " + std::to_string(attempt) + ": WARP is connected but traffic leaves with your own IP " +
                    kEmDash + " not rotating further; OpenCode stays blocked until WARP is repaired");
                break;
            }
            Log("try " + std::to_string(attempt) + ": tunnel repair failed");
            continue;
        }
        if (!oldPrefix.empty() && warp::NormalizePrefix(cand) == oldPrefix) {
            Log("try " + std::to_string(attempt) + ": WARP returned the same address again (" + cand + ") " + kEmDash +
                " not a new IP");
            continue;
        }
        if (IsBurnt(state, cand)) {
            Log("try " + std::to_string(attempt) + ": cloudflare returned a blacklisted /64 (" + cand + ") " + kEmDash +
                " again");
            continue;
        }
        newV6 = cand;
        break;
    }
    if (newV6.empty() && !warp::WarpPathLeaking(60.0)) {
        Log("everything blacklisted " + std::string(kEmDash) + " recycling oldest block");
        std::string cand;
        try {
            cand = warp::HopOnce();
        } catch (...) {
            cand.clear();
        }
        if (!cand.empty()) newV6 = cand;
    }
    pause.Release();

    state.lastHop = (double)now;
    bool sameAddress = !oldPrefix.empty() && !newV6.empty() && warp::NormalizePrefix(newV6) == oldPrefix;
    if (!newV6.empty() && !sameAddress) {
        state.current = newV6;
        state.hops += 1;
        CountNewIp(state, Now());
        Save();
        Log("rotated #" + std::to_string(state.hops) + ": " + oldV6 + " -> " + newV6 + " " + kCheck);
        BumpEpoch();
        state.lastOkHop = Now();
        DispatchAutoResume(state);
    } else if (sameAddress) {
        state.lastOkHop = Now();
        state.hopCounted = state.lastOkHop;
        state.failedHops += 1;
        Save();
        Log("rotation ended on the same address (" + newV6 + ") " + kEmDash +
            " chat left paused instead of looping");
    } else {
        Save();
        Log("rotation failed " + std::string(kEmDash) + " keeper will keep the tunnel alive, retrying next wall");
    }
    return newV6;
}

bool Guard::EndPause(GuardState& state, int64_t now) {
    if (state.backoffUntil == 0.0 || (double)now < state.backoffUntil) return false;
    state.backoffUntil = 0.0;
    state.failedHops = 0;
    state.backoffLogged = 0.0;
    state.hopCounted = 0.0;
    Save();
    Log("rotation pause is over");
    if (state.pending.empty()) return false;
    Log("trying a fresh IP for " + std::to_string(state.pending.size()) + " chat(s) that are still waiting");
    Rotate(state);
    return true;
}

bool Guard::RescueStuckAtStart(bool asked) {
    try {
        int64_t now = (int64_t)Now();
        if (asked) {
            if (now < (int64_t)state.backoffUntil) {
                state.backoffUntil = 0.0;
                state.failedHops = 0;
                state.backoffLogged = 0.0;
                state.hopCounted = 0.0;
            }
        } else if (now < (int64_t)state.backoffUntil) {
            return false;
        }
        std::vector<std::string> stuck = StuckSessions();
        if (!asked && !stuck.empty() && now - (int64_t)state.lastHop < (int64_t)kGuardCooldownSeconds) {
            return false;
        }
        if (stuck.empty()) {
            if (asked) Log("asked to help chats stopped at the free limit, but none are stopped now");
            return false;
        }
        if (asked) {
            Log("the user asked to help " + std::to_string(stuck.size()) + " chat(s) stopped at the free limit " +
                kEmDash + " getting a new IP and sending them 'continue'");
        } else {
            Log(std::to_string(stuck.size()) +
                " chat(s) were already stuck on the free limit when the guard started " + kEmDash +
                " getting a new IP and sending them 'continue'");
        }
        for (const auto& sid : stuck) state.pending.emplace(sid, (double)now);
        Save();
        Rotate(state);
        return true;
    } catch (const std::exception& exc) {
        Log(std::string("start-up check failed: ") + exc.what());
    } catch (...) {
        Log("start-up check failed");
    }
    return false;
}

// --- one pass ----------------------------------------------------------------------

bool Guard::Tick() {
    RollDay();
    int64_t now = (int64_t)Now();
    bool attempted = false;

    if (FileExists(Config::kickFile())) {
        RemoveFile(Config::kickFile());
        if ((int64_t)state.backoffUntil > now) {
            Log("the user asked to try again now");
            state.backoffUntil = (double)now;
        }
    }
    if (FileExists(Config::rescueFile())) {
        RemoveFile(Config::rescueFile());
        return RescueStuckAtStart(true);
    }

    if (EndPause(state, now)) attempted = true;

    auto logResult = ReadNewLogBytes(state);
    bool wall = logResult.first;
    std::vector<std::string> sessions = logResult.second;
    if (CheckWaitForBack(state, now, sessions)) return attempted;

    bool probeWall = IpKnownSpent(state);
    wall = wall || probeWall;
    if (!wall) return attempted;

    if (NoteWall(state, now)) {
        state.hasProbeSpent = false;
        state.probeSpent = 0.0;
        Save();
        return attempted;
    }

    for (const auto& sid : sessions) state.pending.emplace(sid, (double)now);
    Save();

    int64_t lastHop = (int64_t)state.lastHop;
    int64_t age = now - lastHop;
    bool hunting = state.failedHops > 0 && now - (int64_t)state.lastOkHop <= (int64_t)kGuardRewallSeconds;
    if (age >= (int64_t)kGuardCooldownSeconds || (hunting && age >= (int64_t)kGuardHuntGapSeconds)) {
        if (hunting && age < (int64_t)kGuardCooldownSeconds) {
            Log("that address was already used up " + std::string(kEmDash) + " trying the next one right away");
        }
        state.hasProbeSpent = false;
        state.probeSpent = 0.0;
        Rotate(state);
        attempted = true;
    } else if (probeWall) {
        Log("that address was already used up " + std::string(kEmDash) + " trying the next one in " +
            std::to_string(std::max<int64_t>(1, (int64_t)kGuardHuntGapSeconds - age)) + "s");
    } else {
        std::vector<std::string> waiting = Resumable(state);
        if (!waiting.empty()) {
            Log(std::to_string(waiting.size()) + " more chat(s) hit the limit around the last IP change (" +
                std::to_string(age) + "s ago) " + kEmDash + " sending them 'continue'");
            DispatchAutoResume(state);
        } else {
            Log("wall seen but in cooldown (" + std::to_string(age) + "s < " +
                std::to_string((int)kGuardCooldownSeconds) + "s) " + kEmDash + " waiting");
        }
    }
    return attempted;
}

void GuardLoop(HANDLE stopEvent, int port) {
    Guard guard(port);
    std::wstring warpBin = warp::FindWarpCli();
    Log("guard up (poll " + std::to_string((int)kGuardPollSeconds) + "s, cooldown " +
        std::to_string((int)kGuardCooldownSeconds) + "s, warp=" + (warpBin.empty() ? "none" : "found") + ")");
    guard.RescueStuckAtStart(false);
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
