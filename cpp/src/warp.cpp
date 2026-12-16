// Cloudflare WARP control through warp-cli: proxy mode, health, trace, leak state and rotation.
#include "warp.h"

#include "json.h"

#include <algorithm>
#include <cctype>
#include <chrono>
#include <cstdio>
#include <thread>

namespace ch {
namespace warp {

std::wstring FindWarpCli() {
    std::wstring env = EnvGetW(L"COUCHHOP_WARP_CLI");
    if (!env.empty() && FileExists(env)) return env;
    std::wstring found;
    if (FindOnPath(L"warp-cli.exe", found)) return found;
    std::wstring pf = EnvGetW(L"ProgramFiles");
    std::wstring pf86 = EnvGetW(L"ProgramFiles(x86)");
    std::vector<std::wstring> candidates;
    if (!pf.empty()) candidates.push_back(JoinPath(pf, L"Cloudflare\\Cloudflare WARP\\warp-cli.exe"));
    if (!pf86.empty()) candidates.push_back(JoinPath(pf86, L"Cloudflare\\Cloudflare WARP\\warp-cli.exe"));
    candidates.push_back(JoinPath(LocalAppData(), L"Cloudflare\\Cloudflare WARP\\warp-cli.exe"));
    for (const auto& c : candidates) {
        if (FileExists(c)) return c;
    }
    return L"";
}

bool RunWarp(const std::vector<std::string>& args, std::string& out, int timeoutMs, DWORD* rcOut) {
    std::wstring exe = FindWarpCli();
    if (exe.empty()) {
        out = "warp-cli not found";
        if (rcOut) *rcOut = 1;
        return false;
    }
    bool hasAcceptTos = false;
    for (const auto& a : args) {
        if (a == "--accept-tos") hasAcceptTos = true;
    }
    std::vector<std::vector<std::wstring>> variants;
    if (!hasAcceptTos) {
        std::vector<std::wstring> first = {exe, L"--accept-tos"};
        for (const auto& a : args) first.push_back(Utf8ToWide(a));
        variants.push_back(first);
    }
    std::vector<std::wstring> second = {exe};
    for (const auto& a : args) second.push_back(Utf8ToWide(a));
    variants.push_back(second);

    out.clear();
    if (rcOut) *rcOut = 1;
    for (const auto& argv : variants) {
        DWORD code = 1;
        std::string text;
        bool finished = RunHiddenArgs(argv, timeoutMs, &text, &code);
        out = Trim(text);
        if (rcOut) *rcOut = code;
        if (finished && code == 0) return true;
    }
    return false;
}

static bool ExtractJson(const std::string& text, Json& out) {
    size_t start = text.find('{');
    size_t end = text.rfind('}');
    if (start == std::string::npos || end == std::string::npos || end <= start) return false;
    return JsonParse(text.substr(start, end - start + 1), out);
}

static std::string JsonValueString(const Json& v) {
    switch (v.type) {
        case Json::String: return v.str;
        case Json::Number: return v.asString();
        case Json::Bool: return v.b ? "true" : "false";
        case Json::Object: {
            std::string joined;
            for (size_t i = 0; i < v.obj.size(); i++) {
                if (i) joined += ",";
                joined += Lower(v.obj[i].first);
            }
            return joined;
        }
        case Json::Array: {
            std::string joined;
            for (size_t i = 0; i < v.arr.size(); i++) {
                if (i) joined += ",";
                joined += Lower(JsonValueString(v.arr[i]));
            }
            return joined;
        }
        default: return "";
    }
}

bool Status(bool& connected, std::string& raw) {
    connected = false;
    raw = "unavailable";
    std::string out;
    DWORD code = 1;
    if (RunWarp({"-j", "status"}, out, 8000, &code) && code == 0) {
        Json data;
        if (ExtractJson(out, data) && data.isObject()) {
            const Json* st = data.find("status");
            if (st) {
                raw = Trim(JsonValueString(*st));
                if (raw.empty()) raw = "unavailable";
                connected = Lower(raw) == "connected";
                return true;
            }
        }
    }
    out.clear();
    if (RunWarp({"status"}, out, 8000, &code) && code == 0) {
        auto lines = SplitLines(out);
        std::string chosen;
        for (const auto& line : lines) {
            std::string low = Lower(line);
            if (low.find("status") != std::string::npos || low.find("connected") != std::string::npos) {
                chosen = Trim(line);
                break;
            }
        }
        if (chosen.empty() && !lines.empty()) chosen = Trim(lines.front());
        raw = chosen.empty() ? "unavailable" : chosen;
        std::string low = Lower(raw);
        connected = low.find("connected") != std::string::npos && low.find("disconnected") == std::string::npos;
    }
    return false;
}

std::map<std::string, std::string> Settings() {
    std::map<std::string, std::string> result;
    std::string out;
    DWORD code = 1;
    if (!RunWarp({"-j", "settings", "list"}, out, 6000, &code) || code != 0) return result;
    Json data;
    if (!ExtractJson(out, data) || !data.isObject()) return result;
    const Json* settings = data.find("settings");
    const Json* src = (settings && settings->isObject()) ? settings : &data;
    if (!src->isObject()) return result;
    for (const auto& kv : src->obj) {
        result[kv.first] = JsonValueString(kv.second);
    }
    return result;
}

static const std::string* Field(const std::map<std::string, std::string>& s, const std::string& key) {
    auto it = s.find(key);
    return it == s.end() ? nullptr : &it->second;
}

bool ConfigOk(const std::map<std::string, std::string>& s) {
    const std::string* mode = Field(s, "operation_mode");
    const std::string* port = Field(s, "proxy_port");
    const std::string* proto = Field(s, "warp_tunnel_protocol");
    return mode && Lower(*mode) == "proxy" && port && *port == "40000" && proto && Lower(*proto) == "masque";
}

void ApplyProxyMode() {
    const std::string wantProto = "masque";
    const std::string wantPort = "40000";
    const std::string wantMode = "proxy";
    auto cur = Settings();
    std::string out;
    const std::string* proto = Field(cur, "warp_tunnel_protocol");
    if (!proto || Lower(*proto) != wantProto) {
        RunWarp({"tunnel", "protocol", "set", "MASQUE"}, out, 10000);
    }
    const std::string* port = Field(cur, "proxy_port");
    if (!port || *port != wantPort) {
        RunWarp({"proxy", "port", "40000"}, out, 15000);
    }
    const std::string* mode = Field(cur, "operation_mode");
    if (!mode || Lower(*mode) != wantMode) {
        RunWarp({"mode", "proxy"}, out, 15000);
    }
}

bool WaitConnected(double seconds) {
    auto deadline = std::chrono::steady_clock::now() + std::chrono::milliseconds((int64_t)(seconds * 1000));
    while (true) {
        bool connected = false;
        std::string raw;
        Status(connected, raw);
        if (connected) return true;
        if (std::chrono::steady_clock::now() >= deadline) return false;
        SleepMs(800);
    }
}

static bool WaitForRegistration(int maxTries) {
    for (int attempt = 0; attempt < maxTries; attempt++) {
        std::string out;
        DWORD code = 1;
        if (RunWarp({"registration", "new"}, out, 20000, &code) && code == 0) return true;
        if (attempt + 1 < maxTries) SleepMs(4000);
    }
    return false;
}

bool EnsureConnected(double wait) {
    bool connected = false;
    std::string raw;
    Status(connected, raw);
    if (connected && ConfigOk(Settings())) return true;
    if (Lower(raw).find("connecting") != std::string::npos) {
        auto graceDeadline = std::chrono::steady_clock::now() + std::chrono::seconds(8);
        while (std::chrono::steady_clock::now() < graceDeadline) {
            SleepMs(1000);
            Status(connected, raw);
            if (connected) {
                if (ConfigOk(Settings())) return true;
                break;
            }
            if (Lower(raw).find("connecting") == std::string::npos) break;
        }
    }
    if (IsPaused()) return false;  // the guard or a manual hop is changing the IP right now
    if (!ConfigOk(Settings())) {
        ApplyProxyMode();
        SleepMs(500);
    }
    std::string out;
    RunWarp({"connect"}, out, 15000);
    if (WaitConnected(wait)) return true;
    if (IsPaused()) return false;
    RunWarp({"disconnect"}, out, 15000);
    SleepMs(500);
    RunWarp({"tunnel", "endpoint", "reset"}, out, 15000);
    RunWarp({"tunnel", "rotate-keys"}, out, 15000);
    ApplyProxyMode();
    RunWarp({"connect"}, out, 15000);
    if (WaitConnected(wait)) return true;
    Status(connected, raw);
    std::string low = Lower(raw);
    if (low.find("registration missing") != std::string::npos || low.find("not registered") != std::string::npos) {
        if (IsPaused()) return false;
        if (WaitForRegistration(3)) {
            if (IsPaused()) return false;
            ApplyProxyMode();
            RunWarp({"connect"}, out, 15000);
            return WaitConnected(wait);
        }
    }
    return false;
}

// --- leak state --------------------------------------------------------------------

void RecordWarpPath(const TraceInfo& info) {
    Json j = Json::object();
    j.set("checked", Json::number(NowSeconds()));
    j.set("warp", Json::string(info.warp));
    j.set("leak", Json::boolean(info.warp == "off"));
    WriteFileAtomic(Config::warpLeakFile(), JsonDump(j));
}

bool WarpPathLeaking(double maxAge) {
    std::string text;
    if (!ReadFileBytes(Config::warpLeakFile(), text)) return false;
    Json j;
    if (!JsonParse(text, j) || !j.isObject()) return false;
    const Json* leak = j.find("leak");
    if (!leak || leak->type != Json::Bool || !leak->b) return false;
    const Json* checked = j.find("checked");
    if (!checked || checked->type != Json::Number) return false;
    double age = NowSeconds() - checked->num;
    return age <= maxAge;
}

static bool ParseTraceText(const std::string& out, TraceInfo& info) {
    info = TraceInfo{};
    for (const auto& line : SplitLines(out)) {
        size_t eq = line.find('=');
        if (eq == std::string::npos) continue;
        std::string key = Trim(line.substr(0, eq));
        std::string value = Trim(line.substr(eq + 1));
        if (key == "ip") info.ip = value;
        else if (key == "warp") info.warp = Lower(value);
        else if (key == "colo") info.colo = value;
    }
    return !info.ip.empty();
}

TraceInfo Trace(double timeout) {
    TraceInfo best;
    std::wstring curl = JoinPath(EnvGetW(L"SystemRoot").empty() ? L"C:\\Windows" : EnvGetW(L"SystemRoot"), L"System32\\curl.exe");
    if (!FileExists(curl)) {
        std::wstring found;
        if (FindOnPath(L"curl.exe", found)) curl = found;
        else return best;
    }
    static const char* kTraceUrls[] = {
        "https://opencode.ai/cdn-cgi/trace",
        "https://cloudflare.com/cdn-cgi/trace",
        "https://1.1.1.1/cdn-cgi/trace",
    };
    int seconds = (int)timeout;
    if (seconds < 2) seconds = 2;
    for (const char* url : kTraceUrls) {
        std::vector<std::wstring> argv = {
            curl, L"-x", L"socks5h://127.0.0.1:" + std::to_wstring(Config::kWarpProxyPort),
            L"-s", L"-m", std::to_wstring(seconds), Utf8ToWide(url),
        };
        std::string out;
        DWORD code = 1;
        if (!RunHiddenArgs(argv, (int)(timeout * 1000) + 2000, &out, &code)) continue;
        TraceInfo info;
        if (ParseTraceText(out, info)) {
            RecordWarpPath(info);
            return info;
        }
    }
    return best;
}

std::string EgressIp(double timeout) {
    TraceInfo info = Trace(timeout);
    if (info.warp == "on" || info.warp == "plus") return info.ip;
    return "";
}

std::string NormalizePrefix(const std::string& address) {
    std::string clean = Trim(address);
    size_t pct = clean.find('%');
    if (pct != std::string::npos) clean = clean.substr(0, pct);
    if (clean.empty()) return "";
    if (clean.find(':') == std::string::npos) {
        IN_ADDR v4{};
        if (InetPtonA(AF_INET, clean.c_str(), &v4) != 1) return "";
        char buf[INET_ADDRSTRLEN] = {};
        if (!InetNtopA(AF_INET, &v4, buf, sizeof(buf))) return "";
        return Lower(buf);
    }
    IN6_ADDR v6{};
    if (InetPtonA(AF_INET6, clean.c_str(), &v6) != 1) return "";
    for (int k = 8; k < 16; k++) v6.u.Byte[k] = 0;
    wchar_t buf[INET6_ADDRSTRLEN] = {};
    if (!InetNtopW(AF_INET6, &v6, buf, INET6_ADDRSTRLEN)) return "";
    return Lower(WideToUtf8(buf));
}

static bool V4InNet(uint32_t ipHost, uint32_t netHost, int bits) {
    uint32_t mask = bits == 0 ? 0u : (0xFFFFFFFFu << (32 - bits));
    return (ipHost & mask) == (netHost & mask);
}

bool IsCloudflareV6(const std::string& address) {
    std::string clean = Trim(address);
    size_t pct = clean.find('%');
    if (pct != std::string::npos) clean = clean.substr(0, pct);
    if (clean.empty()) return false;
    if (clean.find(':') == std::string::npos) {
        IN_ADDR v4{};
        if (InetPtonA(AF_INET, clean.c_str(), &v4) != 1) return false;
        uint32_t ip = ntohl(v4.s_addr);
        struct Net { const char* base; int bits; };
        static const Net kCf[] = {
            {"173.245.48.0", 20}, {"103.21.244.0", 22}, {"103.22.200.0", 22}, {"103.31.4.0", 22},
            {"141.101.64.0", 18}, {"108.162.192.0", 18}, {"190.93.240.0", 20}, {"188.114.96.0", 20},
            {"197.234.240.0", 22}, {"198.41.128.0", 17}, {"162.158.0.0", 15}, {"104.16.0.0", 13},
            {"104.24.0.0", 14}, {"172.64.0.0", 13}, {"131.0.72.0", 22},
        };
        for (const auto& n : kCf) {
            IN_ADDR base{};
            if (InetPtonA(AF_INET, n.base, &base) != 1) continue;
            if (V4InNet(ip, ntohl(base.s_addr), n.bits)) return true;
        }
        return false;
    }
    IN6_ADDR v6{};
    if (InetPtonA(AF_INET6, clean.c_str(), &v6) != 1) return false;
    const unsigned char* b = v6.u.Byte;
    // Reject loopback (::1), link-local (fe80::/10), multicast (ff00::/8), and unique-local (fc00::/7).
    if ((b[0] == 0xfe && (b[1] & 0xc0) == 0x80) || b[0] == 0xff || (b[0] & 0xfe) == 0xfc) return false;
    bool loopback = true;
    for (int i = 0; i < 15; i++) {
        if (b[i] != 0) loopback = false;
    }
    if (loopback && b[15] <= 1) return false;
    return (b[0] == 0x26 && b[1] == 0x06) || (b[0] == 0x2a && b[1] == 0x09);
}

static bool ExtractIpv6(const std::string& line, IN6_ADDR& out) {
    for (const auto& rawToken : Split(line, ' ')) {
        std::string token = Trim(rawToken);
        if (token.find(':') == std::string::npos) continue;
        size_t pct = token.find('%');
        if (pct != std::string::npos) token = token.substr(0, pct);
        if (token.find('%') != std::string::npos) continue;
        IN6_ADDR v6{};
        if (InetPtonA(AF_INET6, token.c_str(), &v6) == 1) {
            out = v6;
            return true;
        }
    }
    return false;
}

static bool Ipv6Usable(const IN6_ADDR& v6) {
    const unsigned char* b = v6.u.Byte;
    if (b[0] == 0xff) return false;                          // multicast
    if (b[0] == 0xfe && (b[1] & 0xc0) == 0x80) return false; // link-local
    bool loopback = true;
    for (int i = 0; i < 15; i++) {
        if (b[i] != 0) loopback = false;
    }
    if (loopback) return false;
    return true;
}

static bool Ipv6Global(const IN6_ADDR& v6) {
    const unsigned char* b = v6.u.Byte;
    if (!Ipv6Usable(v6)) return false;
    if ((b[0] & 0xfe) == 0xfc) return false;  // unique local
    return true;
}

static std::string Ipv6String(const IN6_ADDR& v6) {
    wchar_t buf[INET6_ADDRSTRLEN] = {};
    if (!InetNtopW(AF_INET6, &v6, buf, INET6_ADDRSTRLEN)) return "";
    return Lower(WideToUtf8(buf));
}

std::string GetWarpLocalV6() {
    std::string out;
    DWORD code = 1;
    if (RunHiddenArgs({L"netsh", L"interface", L"ipv6", L"show", L"addresses", L"CloudflareWARP"}, 5000, &out, &code) &&
        code == 0) {
        for (const auto& line : SplitLines(out)) {
            IN6_ADDR v6{};
            if (!ExtractIpv6(line, v6)) continue;
            if (!Ipv6Usable(v6)) continue;
            std::string text = Ipv6String(v6);
            if (text.empty()) continue;
            if (IsCloudflareV6(text) || Ipv6Global(v6)) return text;
        }
    }
    out.clear();
    if (RunHiddenArgs({L"netsh", L"interface", L"ipv6", L"show", L"addresses"}, 5000, &out, &code) && code == 0) {
        for (const auto& line : SplitLines(out)) {
            IN6_ADDR v6{};
            if (!ExtractIpv6(line, v6)) continue;
            if (!Ipv6Usable(v6)) continue;
            std::string text = Ipv6String(v6);
            if (!text.empty() && IsCloudflareV6(text)) return text;
        }
    }
    return "";
}

// --- rotation ----------------------------------------------------------------------

std::string HopOnce(int maxRegTries) {
    std::string out;
    RunWarp({"tunnel", "rotate-keys"}, out, 15000);
    RunWarp({"tunnel", "endpoint", "reset"}, out, 15000);
    RunWarp({"disconnect"}, out, 15000);
    SleepMs(1000);
    RunWarp({"connect"}, out, 15000);

    int leaks = 0;
    for (int i = 0; i < 8; i++) {
        SleepMs(1500);
        bool connected = false;
        std::string raw;
        Status(connected, raw);
        if (!connected) continue;
        std::string v6 = EgressIp(5.0);
        if (!v6.empty()) {
            BumpEpoch();
            return v6;
        }
        if (WarpPathLeaking(30)) {
            leaks++;
            if (leaks == 2 || leaks == 5) {
                RunWarp({"disconnect"}, out, 15000);
                SleepMs(1000);
                RunWarp({"connect"}, out, 15000);
            }
            continue;
        }
        std::string local = GetWarpLocalV6();
        if (!local.empty() && IsCloudflareV6(local)) {
            BumpEpoch();
            return local;
        }
    }

    bool connected = false;
    std::string raw;
    Status(connected, raw);
    std::string rawLow = Lower(raw);
    if (!connected && (rawLow.find("registration missing") != std::string::npos ||
                       rawLow.find("not registered") != std::string::npos)) {
        if (!WaitForRegistration(maxRegTries)) return "";
    }

    ApplyProxyMode();
    RunWarp({"connect"}, out, 15000);

    auto started = std::chrono::steady_clock::now();
    while (true) {
        SleepMs(2000);
        connected = false;
        raw.clear();
        Status(connected, raw);
        if (connected) {
            std::string v6 = EgressIp(5.0);
            if (!v6.empty()) {
                BumpEpoch();
                return v6;
            }
            std::string local = GetWarpLocalV6();
            if (!local.empty() && IsCloudflareV6(local)) {
                BumpEpoch();
                return local;
            }
        }
        double waited = std::chrono::duration<double>(std::chrono::steady_clock::now() - started).count();
        bool stillConnecting = Lower(raw).find("connecting") != std::string::npos;
        if (waited >= 45.0 || (waited >= 16.0 && !stillConnecting)) return "";
    }
}

std::string Hop(const std::string& oldPrefix, double timeout) {
    (void)oldPrefix;
    (void)timeout;
    return HopOnce();
}

bool RepairLeak() {
    std::string out;
    for (int phase = 0; phase < 2; phase++) {
        bool hard = phase == 1;
        RunWarp({"disconnect"}, out, 15000);
        SleepMs(800);
        if (hard) {
            RunWarp({"tunnel", "endpoint", "reset"}, out, 15000);
            RunWarp({"tunnel", "rotate-keys"}, out, 15000);
        }
        ApplyProxyMode();
        RunWarp({"connect"}, out, 15000);
        auto deadline = std::chrono::steady_clock::now() + std::chrono::seconds(15);
        while (std::chrono::steady_clock::now() < deadline) {
            SleepMs(1500);
            bool connected = false;
            std::string raw;
            Status(connected, raw);
            if (!connected) continue;
            TraceInfo info = Trace(5.0);
            if (info.warp == "on" || info.warp == "plus") return true;
            if (info.warp == "off") break;  // connected but leaking: go to the hard reset
        }
    }
    return false;
}

}  // namespace warp
}  // namespace ch
