// Cloudflare WARP control through warp-cli: proxy mode, health, trace and rotation.
#include "warp.h"

#include "json.h"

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
    std::vector<std::vector<std::wstring>> variants;
    std::vector<std::wstring> first = {exe, L"--accept-tos"};
    for (const auto& a : args) first.push_back(Utf8ToWide(a));
    variants.push_back(first);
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

bool EnsureConnected(double wait) {
    bool connected = false;
    std::string raw;
    Status(connected, raw);
    if (connected && ConfigOk(Settings())) return true;
    if (Lower(raw).find("connecting") != std::string::npos) {
        if (WaitConnected(5.0) && ConfigOk(Settings())) return true;
    }
    if (!ConfigOk(Settings())) {
        ApplyProxyMode();
        SleepMs(500);
    }
    std::string out;
    RunWarp({"connect"}, out, 15000);
    if (WaitConnected(wait)) return true;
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
        std::string reg;
        DWORD code = 1;
        if (RunWarp({"registration", "new"}, reg, 20000, &code) && code == 0) {
            ApplyProxyMode();
            RunWarp({"connect"}, out, 15000);
            return WaitConnected(wait);
        }
    }
    return false;
}

TraceInfo Trace(double timeout) {
    TraceInfo best;
    std::wstring curl = JoinPath(EnvGetW(L"SystemRoot").empty() ? L"C:\\Windows" : EnvGetW(L"SystemRoot"), L"System32\\curl.exe");
    if (!FileExists(curl)) {
        std::wstring found;
        if (FindOnPath(L"curl.exe", found)) curl = found;
        else return best;
    }
    std::vector<std::string> urls = {
        "https://opencode.ai/cdn-cgi/trace",
        "https://www.cloudflare.com/cdn-cgi/trace",
    };
    int seconds = (int)timeout;
    if (seconds < 2) seconds = 2;
    for (const auto& url : urls) {
        std::vector<std::wstring> argv = {
            curl, L"-x", L"socks5h://127.0.0.1:" + std::to_wstring(Config::kWarpProxyPort),
            L"-s", L"-m", std::to_wstring(seconds), Utf8ToWide(url),
        };
        std::string out;
        DWORD code = 1;
        if (!RunHiddenArgs(argv, (int)(timeout * 1000) + 2000, &out, &code)) continue;
        TraceInfo info;
        for (const auto& line : SplitLines(out)) {
            size_t eq = line.find('=');
            if (eq == std::string::npos) continue;
            std::string key = Trim(line.substr(0, eq));
            std::string value = Trim(line.substr(eq + 1));
            if (key == "ip") info.ip = value;
            else if (key == "warp") info.warp = Lower(value);
            else if (key == "colo") info.colo = value;
        }
        if (!info.ip.empty()) return info;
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

std::string Hop(const std::string& oldPrefix, double timeout) {
    (void)oldPrefix;
    std::string out;
    RunWarp({"tunnel", "rotate-keys"}, out, 15000);
    RunWarp({"tunnel", "endpoint", "reset"}, out, 15000);
    RunWarp({"disconnect"}, out, 15000);
    SleepMs(1000);
    RunWarp({"connect"}, out, 15000);
    auto started = std::chrono::steady_clock::now();
    int leaks = 0;
    while (std::chrono::duration<double>(std::chrono::steady_clock::now() - started).count() < timeout) {
        SleepMs(1500);
        bool connected = false;
        std::string raw;
        Status(connected, raw);
        if (!connected) continue;
        TraceInfo info = Trace(5.0);
        if (!info.valid()) continue;
        if (info.warp != "on" && info.warp != "plus") {
            leaks++;
            if (leaks == 2 || leaks == 4) {
                RunWarp({"disconnect"}, out, 15000);
                SleepMs(1000);
                RunWarp({"connect"}, out, 15000);
            }
            continue;
        }
        if (!info.ip.empty()) return info.ip;
    }
    return "";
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
