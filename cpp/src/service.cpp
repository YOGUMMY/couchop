// Service lifecycle: run/stop, OpenCode wiring, autostart, manual hop and status snapshots.
#include "service.h"

#include "guard.h"
#include "json.h"
#include "keeper.h"
#include "proxy.h"
#include "resume.h"
#include "warp.h"

#include <algorithm>
#include <chrono>
#include <cstdio>
#include <set>
#include <thread>

namespace ch {
namespace service {

constexpr double kBindRetrySeconds = 2.5;
constexpr double kStaleWireRetrySeconds = 30.0;

static void Log(const std::string& message) {
    AppendLog(Config::logFile(), message);
}

static std::wstring CurrentExePath() {
    std::wstring buf(32768, L'\0');
    DWORD n = GetModuleFileNameW(nullptr, buf.data(), (DWORD)buf.size());
    if (n == 0) return L"";
    buf.resize(n);
    return buf;
}

static std::wstring ServiceExe() {
    std::wstring gui = JoinPath(Config::exeDir(), L"couchhop.exe");
    if (FileExists(gui)) return gui;
    return CurrentExePath();
}

// --- OpenCode wiring helpers -------------------------------------------------------

std::wstring ServiceJsonPath() {
    return JoinPath(Config::opencodeConfigDir(), L"service.json");
}

std::string WiredTo() {
    std::string text;
    if (!ReadFileBytes(ServiceJsonPath(), text)) return "";
    Json cfg;
    if (!JsonParse(text, cfg) || !cfg.isObject()) return "";
    const Json* env = cfg.find("env");
    if (!env || !env->isObject()) return "";
    const Json* value = env->find("HTTPS_PROXY");
    if (!value || !value->isString()) return "";
    return value->str;
}

static bool ReadServiceConfig(bool& exists, Json& cfg) {
    exists = FileExists(ServiceJsonPath());
    if (!exists) {
        cfg = Json::object();
        return true;
    }
    std::string text;
    if (!ReadFileBytes(ServiceJsonPath(), text)) return false;
    if (!JsonParse(text, cfg) || !cfg.isObject()) return false;
    return true;
}

static std::vector<std::string> ProxyEnvValues(const Json& cfg) {
    std::vector<std::string> values;
    const Json* env = cfg.find("env");
    if (!env || !env->isObject()) return values;
    for (const char* key : {"HTTPS_PROXY", "HTTP_PROXY", "https_proxy", "http_proxy"}) {
        const Json* value = env->find(key);
        if (value && value->isString() && !Trim(value->str).empty()) values.push_back(Trim(value->str));
    }
    return values;
}

static bool IsLoopbackProxyUrl(const std::string& url, int& portOut) {
    std::string s = Trim(url);
    if (s.empty()) return false;
    size_t scheme = s.find("://");
    if (scheme != std::string::npos) s = s.substr(scheme + 3);
    size_t cut = s.find_first_of("/?#");
    if (cut != std::string::npos) s = s.substr(0, cut);
    size_t at = s.rfind('@');
    if (at != std::string::npos) s = s.substr(at + 1);
    std::string host;
    std::string portText;
    if (!s.empty() && s.front() == '[') {
        size_t close = s.find(']');
        if (close == std::string::npos) return false;
        host = s.substr(1, close - 1);
        if (close + 1 < s.size()) {
            if (s[close + 1] != ':') return false;
            portText = s.substr(close + 2);
        }
    } else {
        size_t colon = s.rfind(':');
        if (colon == std::string::npos) return false;
        host = s.substr(0, colon);
        portText = s.substr(colon + 1);
    }
    host = Lower(Trim(host));
    if (host != "127.0.0.1" && host != "localhost" && host != "::1") return false;
    if (portText.empty()) return false;
    int port = 0;
    try {
        size_t used = 0;
        port = std::stoi(portText, &used);
        if (used != portText.size()) return false;
    } catch (...) {
        return false;
    }
    if (port < 1 || port > 65535) return false;
    portOut = port;
    return true;
}

static bool HasStaleDeadLoopbackWire() {
    bool exists = false;
    Json cfg;
    if (!ReadServiceConfig(exists, cfg) || !exists) return false;
    for (const auto& value : ProxyEnvValues(cfg)) {
        int port = 0;
        if (IsLoopbackProxyUrl(value, port) && !PortOpen(port)) return true;
    }
    return false;
}

static bool NeedsUnwireForStop(bool running) {
    bool exists = false;
    Json cfg;
    if (!ReadServiceConfig(exists, cfg) || !exists) return false;
    for (const auto& value : ProxyEnvValues(cfg)) {
        int port = 0;
        if (!IsLoopbackProxyUrl(value, port)) continue;
        if (running) {
            if (port == Config::proxyPort()) return true;
        } else if (!PortOpen(port)) {
            return true;
        }
    }
    return false;
}

static bool RestartOpencode(std::string* message) {
    std::string local;
    std::string& out = message ? *message : local;
    std::wstring cli = resume::FindOpencodeCli();
    if (cli.empty()) {
        out = " (opencode CLI not found - restart OpenCode yourself)";
        return false;
    }
    DWORD code = 1;
    bool finished = RunHiddenArgs({cli, L"service", L"restart"}, 10000, nullptr, &code);
    if (finished && code == 0) {
        out = " (OpenCode service restarted)";
        return true;
    }
    out = " (opencode service restart failed - restart OpenCode yourself)";
    return false;
}

static bool RecoverStaleWire() {
    if (!HasStaleDeadLoopbackWire()) return true;
    Log("OpenCode service.json points at a dead local proxy - clearing stale wiring");
    auto result = Unwire();
    Log((result.first ? "stale OpenCode wiring cleared: " : "could not clear stale OpenCode wiring: ") +
        result.second);
    return result.first;
}

static bool PrepareShutdown() {
    if (!NeedsUnwireForStop(true) && !HasStaleDeadLoopbackWire()) return true;
    auto result = Unwire();
    Log((result.first ? "stop: " : "stop failed: ") + result.second);
    return result.first;
}

// --- run / stop --------------------------------------------------------------------

static std::atomic<bool> g_interrupted{false};

static BOOL WINAPI ConsoleCtrlHandler(DWORD) {
    g_interrupted.store(true);
    return TRUE;
}

int Run(int port) {
    EnsureDirs();
    RemoveFileQuiet(Config::quitFile());
    RemoveFileQuiet(Config::pauseFile());
    if (!AcquireSingleInstance()) {
        Log("already running - second start ignored");
        ConsoleOut("couchhop is already running");
        return 1;
    }

    g_interrupted.store(false);
    SetConsoleCtrlHandler(ConsoleCtrlHandler, TRUE);
    HANDLE stopEvent = CreateEventW(nullptr, TRUE, FALSE, nullptr);
    std::thread([stopEvent]() { KeeperLoop(stopEvent); }).detach();

    std::unique_ptr<proxy::Server> server;
    bool proxyBound = false;
    bool guardStarted = false;
    bool announced = false;
    bool attemptedBind = false;
    std::string proxyError;
    std::string loggedBindError;
    auto nextBindAttempt = std::chrono::steady_clock::time_point{};

    auto ensureProxy = [&]() -> bool {
        if (proxyBound && server && !server->Running()) {
            Log("proxy listener on 127.0.0.1:" + std::to_string(port) + " stopped unexpectedly - restarting");
            server->Shutdown();
            server.reset();
            proxyBound = false;
            attemptedBind = false;
        }
        if (proxyBound && server && server->Running()) return true;
        auto now = std::chrono::steady_clock::now();
        if (attemptedBind && now < nextBindAttempt) return false;
        attemptedBind = true;
        nextBindAttempt = now + std::chrono::milliseconds((int)(kBindRetrySeconds * 1000.0));
        std::string error;
        std::unique_ptr<proxy::Server> candidate = proxy::StartProxy(port, error);
        if (!candidate) {
            proxyBound = false;
            proxyError = error;
            if (error != loggedBindError) {
                loggedBindError = error;
                std::string message = "cannot listen on 127.0.0.1:" + std::to_string(port) + ": " + error +
                                      " - retrying every " + std::to_string((int)kBindRetrySeconds) + "s";
                Log(message);
                ConsoleOut("couchhop: " + message);
            }
            return false;
        }
        server = std::move(candidate);
        proxyBound = true;
        proxyError.clear();
        loggedBindError.clear();
        Log("proxy listening on 127.0.0.1:" + std::to_string(port));
        if (!announced) {
            announced = true;
            ConsoleOut("couchhop up: proxy on 127.0.0.1:" + std::to_string(port) + " (Ctrl+C to stop)");
        }
        if (!guardStarted) {
            guardStarted = true;
            std::thread([stopEvent, port]() { GuardLoop(stopEvent, port); }).detach();
        }
        return true;
    };

    Log("couchhop " + std::string(Config::kVersion) + " starting: proxy target 127.0.0.1:" +
        std::to_string(port) + ", state in " + WideToUtf8(Config::homeDir()));
    ensureProxy();
    WriteHeartbeat(proxyBound, port, proxyError);
    bool stalePending = !RecoverStaleWire();
    double nextStaleRetry = NowSeconds() + kStaleWireRetrySeconds;
    if (!proxyBound) {
        ConsoleOut("couchhop starting with proxy unavailable - retrying (Ctrl+C to stop)");
    }

    while (true) {
        if (g_interrupted.load()) {
            g_interrupted.store(false);
            Log("interrupted");
            if (PrepareShutdown()) break;
            Log("keeping service up: could not unwire OpenCode before stop");
        }

        bool bound = ensureProxy();
        if (stalePending && NowSeconds() >= nextStaleRetry) {
            if (RecoverStaleWire()) {
                stalePending = false;
            } else {
                nextStaleRetry = NowSeconds() + kStaleWireRetrySeconds;
            }
        }
        WriteHeartbeat(bound, port, proxyError);
        if (FileExists(Config::quitFile())) {
            Log("stop requested");
            if (PrepareShutdown()) break;
            Log("keeping service up: could not unwire OpenCode before stop");
            RemoveFileQuiet(Config::quitFile());
        }
        for (int i = 0; i < 10 && !g_interrupted.load(); i++) SleepMs(100);
    }

    SetConsoleCtrlHandler(ConsoleCtrlHandler, FALSE);
    SetEvent(stopEvent);
    if (server) {
        server->Shutdown();
        server.reset();
    }
    RemoveFileQuiet(Config::quitFile());
    Log("stopped");
    // stopEvent stays open on purpose: detached keeper/guard threads may still be waking up
    // and the process exits right after this function returns.
    return 0;
}

bool Stop(double waitSeconds) {
    EnsureDirs();
    if (!IsRunning()) {
        RemoveFileQuiet(Config::quitFile());
        if (HasStaleDeadLoopbackWire()) {
            auto result = Unwire();
            Log((result.first ? "stop: " : "stop failed: ") + result.second);
            return result.first;
        }
        return true;
    }
    if (NeedsUnwireForStop(true) || HasStaleDeadLoopbackWire()) {
        auto result = Unwire();
        Log((result.first ? "stop: " : "stop failed: ") + result.second);
        if (!result.first) return false;
    }
    if (!WriteFileBytes(Config::quitFile(), "stop")) return false;
    auto deadline = std::chrono::steady_clock::now() + std::chrono::milliseconds((int64_t)(waitSeconds * 1000));
    while (std::chrono::steady_clock::now() < deadline && IsRunning()) SleepMs(200);
    bool stopped = !IsRunning();
    if (stopped) RemoveFileQuiet(Config::quitFile());
    return stopped;
}

bool SpawnBackground() {
    if (IsRunning()) return true;
    std::vector<std::wstring> argv = {ServiceExe(), L"--port", Utf8ToWide(std::to_string(Config::proxyPort())), L"run"};
    if (!SpawnDetached(argv, Config::exeDir())) {
        Log("could not start background service (CreateProcess failed: " + std::to_string(GetLastError()) + ")");
        return false;
    }
    for (int i = 0; i < 20; i++) {
        SleepMs(200);
        if (IsRunning()) return true;
    }
    return false;
}

// --- OpenCode wiring ---------------------------------------------------------------

std::pair<bool, std::string> Wire(int port) {
    std::string proxyUrl = "http://127.0.0.1:" + std::to_string(port);
    bool exists = false;
    Json cfg = Json::object();
    if (!ReadServiceConfig(exists, cfg)) {
        return {false, "could not read " + WideToUtf8(ServiceJsonPath())};
    }
    Json* env = cfg.find("env");
    if (!env || !env->isObject()) {
        cfg.set("env", Json::object());
        env = cfg.find("env");
    }
    bool changed = false;
    auto setValue = [&](const char* key, const std::string& value) {
        Json* current = env->find(key);
        if (!current || !current->isString() || current->str != value) {
            env->set(key, Json::string(value));
            changed = true;
        }
    };
    for (const char* key : {"HTTPS_PROXY", "HTTP_PROXY", "https_proxy", "http_proxy"}) {
        setValue(key, proxyUrl);
    }
    for (const char* key : {"NO_PROXY", "no_proxy"}) {
        setValue(key, "127.0.0.1,localhost,::1");
    }
    if (!changed && exists) {
        return {true, "OpenCode background service already uses " + proxyUrl};
    }
    if (!WriteFileAtomic(ServiceJsonPath(), JsonDump(cfg, true))) {
        return {false, "could not write " + WideToUtf8(ServiceJsonPath())};
    }
    std::string restartMessage;
    bool restarted = RestartOpencode(&restartMessage);
    if (!restarted) {
        return {false, "wrote " + proxyUrl + " to OpenCode service.json" + restartMessage};
    }
    return {true, "OpenCode background service now uses " + proxyUrl + restartMessage};
}

std::pair<bool, std::string> Unwire() {
    std::wstring path = ServiceJsonPath();
    bool exists = FileExists(path);
    if (!exists) {
        return {true, "OpenCode background service is not wired (no service.json)"};
    }
    std::string text;
    Json cfg;
    if (!ReadFileBytes(path, text) || !JsonParse(text, cfg) || !cfg.isObject()) {
        return {false, "could not read " + WideToUtf8(path)};
    }
    Json* env = cfg.find("env");
    if (!env || !env->isObject()) {
        return {true, "OpenCode background service is not wired"};
    }
    bool changed = false;
    for (const char* key : {"HTTPS_PROXY", "HTTP_PROXY", "https_proxy", "http_proxy", "NO_PROXY", "no_proxy"}) {
        if (env->find(key)) {
            env->erase(key);
            changed = true;
        }
    }
    if (!changed) {
        return {true, "OpenCode background service is not wired"};
    }
    if (env->obj.empty()) cfg.erase("env");
    if (!WriteFileAtomic(path, JsonDump(cfg, true))) {
        return {false, "could not write " + WideToUtf8(path)};
    }
    std::string restartMessage;
    bool restarted = RestartOpencode(&restartMessage);
    if (!restarted) {
        WriteFileAtomic(path, text);
        return {false, "removed couchhop proxy settings from OpenCode service.json" + restartMessage};
    }
    return {true, "OpenCode background service is back on its normal connection" + restartMessage};
}

// --- autostart (HKCU Run, no admin needed) -----------------------------------------

static const wchar_t* kRunKey = L"Software\\Microsoft\\Windows\\CurrentVersion\\Run";

std::pair<bool, std::string> Autostart(bool enable) {
    HKEY key = nullptr;
    LONG rc = RegOpenKeyExW(HKEY_CURRENT_USER, kRunKey, 0, KEY_SET_VALUE, &key);
    if (rc != ERROR_SUCCESS) {
        return {false, "could not update autostart: registry error " + std::to_string(rc)};
    }
    if (enable) {
        std::wstring command = BuildCommandLine({ServiceExe(), L"run"});
        rc = RegSetValueExW(key, L"couchhop", 0, REG_SZ, (const BYTE*)command.c_str(),
                            (DWORD)((command.size() + 1) * sizeof(wchar_t)));
        RegCloseKey(key);
        if (rc != ERROR_SUCCESS) {
            return {false, "could not update autostart: registry error " + std::to_string(rc)};
        }
        return {true, "autostart on: " + WideToUtf8(command)};
    }
    rc = RegDeleteValueW(key, L"couchhop");
    RegCloseKey(key);
    if (rc != ERROR_SUCCESS && rc != ERROR_FILE_NOT_FOUND) {
        return {false, "could not update autostart: registry error " + std::to_string(rc)};
    }
    return {true, "autostart off"};
}

std::string AutostartStatus() {
    HKEY key = nullptr;
    if (RegOpenKeyExW(HKEY_CURRENT_USER, kRunKey, 0, KEY_READ, &key) != ERROR_SUCCESS) return "";
    DWORD type = 0;
    DWORD bytes = 0;
    if (RegQueryValueExW(key, L"couchhop", nullptr, &type, nullptr, &bytes) != ERROR_SUCCESS || bytes == 0) {
        RegCloseKey(key);
        return "";
    }
    std::wstring value(bytes / sizeof(wchar_t), L'\0');
    LONG rc = RegQueryValueExW(key, L"couchhop", nullptr, &type, (BYTE*)value.data(), &bytes);
    RegCloseKey(key);
    if (rc != ERROR_SUCCESS) return "";
    while (!value.empty() && value.back() == L'\0') value.pop_back();
    return WideToUtf8(value);
}

// --- manual hop --------------------------------------------------------------------

struct ScopedPause {
    bool active = false;
    ~ScopedPause() {
        if (active) ClearPause();
    }
    void Release() {
        if (active) {
            ClearPause();
            active = false;
        }
    }
};

std::pair<std::string, std::string> ManualHop(int attempts) {
    if (IsPaused()) {
        Log("hop: another rotation is already in progress");
        return {"", ""};
    }
    std::string oldIp;
    try {
        oldIp = warp::EgressIp(8.0);
    } catch (...) {
    }
    if (oldIp.empty()) {
        try {
            oldIp = warp::GetWarpLocalV6();
        } catch (...) {
        }
    }
    std::string oldPrefix = warp::NormalizePrefix(oldIp);
    if (!IsRunning()) {
        // No service owns the keeper loop, so make sure WARP is actually up before rotating.
        warp::EnsureConnected();
    }
    GuardState gs = LoadGuardState();
    double now = NowSeconds();
    std::set<std::string> burnt;
    for (const auto& kv : gs.burntUntil) {
        if (kv.second > now) burnt.insert(kv.first);
    }
    int tries = std::max(1, attempts);
    ScopedPause pause;
    WritePause(300.0, "manual");
    pause.active = true;
    for (int i = 0; i < tries; i++) {
        std::string candidate;
        try {
            candidate = warp::HopOnce();
        } catch (const std::exception& exc) {
            Log(std::string("hop: error: ") + exc.what());
            candidate.clear();
        } catch (...) {
            Log("hop: error");
            candidate.clear();
        }
        std::string prefix = warp::NormalizePrefix(candidate);
        if (candidate.empty() || prefix.empty()) continue;
        if (!oldPrefix.empty() && prefix == oldPrefix) {
            Log("hop: got the same /64 again (" + candidate + ") \xE2\x80\x94 trying again");
            continue;
        }
        if (burnt.count(prefix)) {
            Log("hop: " + prefix + " was already used up today \xE2\x80\x94 trying again");
            continue;
        }
        resume::ClearClientLocks();
        pause.Release();
        Log("hop: manual rotation " + (oldIp.empty() ? std::string("?") : oldIp) + " -> " + candidate);
        return {oldIp, candidate};
    }
    pause.Release();
    Log("hop: manual rotation failed (no fresh address)");
    return {oldIp, ""};
}

// --- status snapshot ---------------------------------------------------------------

static bool LooksLikePortInUse(const std::string& error) {
    std::string low = Lower(error);
    return low.find("10048") != std::string::npos || low.find("in use") != std::string::npos ||
           low.find("already in use") != std::string::npos;
}

Snapshot TakeSnapshot() {
    Snapshot s;
    s.port = Config::proxyPort();
    s.expectedProxy = "http://127.0.0.1:" + std::to_string(s.port);
    s.running = IsRunning();
    double now = NowSeconds();

    bool heartbeatHasProxy = false;
    bool heartbeatProxyUp = false;
    int heartbeatPort = 0;
    std::string heartbeatProxyError;
    std::string hbText;
    if (ReadFileBytes(Config::heartbeatFile(), hbText)) {
        Json hb;
        if (JsonParse(hbText, hb) && hb.isObject()) {
            if (const Json* pid = hb.find("pid"); pid && pid->isNumber()) s.pid = (long long)pid->asInt();
            if (const Json* at = hb.find("at"); at && at->isNumber()) {
                s.hasHeartbeat = true;
                s.heartbeatAge = std::max(0.0, now - at->asNumber());
            }
            if (const Json* proxy = hb.find("proxy_up"); proxy && proxy->type == Json::Bool) {
                heartbeatHasProxy = true;
                heartbeatProxyUp = proxy->b;
            }
            if (const Json* port = hb.find("port"); port && port->isNumber()) {
                heartbeatPort = (int)port->asInt();
            }
            if (const Json* proxyError = hb.find("proxy_error"); proxyError && proxyError->isString()) {
                heartbeatProxyError = proxyError->str;
            }
        }
    }

    bool portListening = PortOpen(s.port);
    s.proxyUp = portListening;
    if (s.running && heartbeatHasProxy) {
        s.proxyUp = heartbeatProxyUp && portListening && (heartbeatPort == 0 || heartbeatPort == s.port);
        s.proxyError = heartbeatProxyError;
    }
    s.warpBin = !warp::FindWarpCli().empty();
    bool connected = false;
    std::string raw;
    warp::Status(connected, raw);
    s.warpConnected = connected;
    s.warpStatus = raw.empty() ? "unavailable" : raw;

    auto settings = warp::Settings();
    if (!settings.empty()) {
        s.warpConfigOk = warp::ConfigOk(settings);
        auto mode = settings.find("operation_mode");
        if (mode != settings.end()) s.operationMode = mode->second;
        auto proto = settings.find("warp_tunnel_protocol");
        if (proto != settings.end()) s.tunnelProtocol = proto->second;
        auto port = settings.find("proxy_port");
        if (port != settings.end()) s.warpProxyPort = port->second;
    }
    if (connected) {
        warp::TraceInfo info = warp::Trace(5.0);
        s.exitIp = info.ip;
        s.warpFlag = info.warp;
        s.colo = info.colo;
    }

    GuardState gs = LoadGuardState();
    s.hops = gs.hops;
    s.dayHops = gs.dayHops;
    s.pending = gs.pending.size();
    s.current = gs.current;
    if (gs.lastHop > 0.0) {
        s.hasLastHop = true;
        s.lastHopAge = std::max(0.0, now - gs.lastHop);
    }
    s.failedHops = gs.failedHops;
    s.hopsMax = gs.hopsMax > 0 ? gs.hopsMax : kGuardFailedHopsMax;
    s.backoffUntil = gs.backoffUntil;
    s.backoffRemaining = gs.backoffUntil > 0.0 ? std::max(0.0, gs.backoffUntil - now) : 0.0;
    s.guardPaused = s.backoffRemaining > 0.0;
    s.waitBackUntil = gs.waitBackUntil;
    s.waitBackRemaining = gs.waitBackUntil > 0.0 ? std::max(0.0, gs.waitBackUntil - now) : 0.0;
    s.waitingForBack = s.waitBackRemaining > 0.0;
    s.probeSpent = gs.hasProbeSpent && gs.probeSpent > 0.0;

    s.wiredTo = WiredTo();
    s.opencodeCli = WideToUtf8(resume::FindOpencodeCli());
    s.opencodeLogExists = FileExists(Config::opencodeLog());
    s.logFile = WideToUtf8(Config::logFile());
    return s;
}

std::pair<Color, std::string> ProtectionState(const Snapshot& snap) {
    if (!snap.running) {
        if (snap.proxyUp) return {Color::Red, "port " + std::to_string(snap.port) + " is in use - stop OpenHop"};
        return {Color::Red, "service stopped"};
    }
    if (!snap.proxyUp) {
        if (LooksLikePortInUse(snap.proxyError)) {
            return {Color::Red, "port " + std::to_string(snap.port) + " is in use - stop OpenHop"};
        }
        return {Color::Red, "proxy is not listening"};
    }
    if (!snap.warpConnected) return {Color::Amber, "reconnecting WARP"};
    if (snap.warpFlag == "on" || snap.warpFlag == "plus") {
        if (snap.backoffRemaining > 0.0) {
            int minutes = std::max(1, (int)(snap.backoffRemaining / 60.0) + 1);
            return {Color::Amber, "paused " + std::to_string(minutes) + "m - addresses used up"};
        }
        if (snap.waitingForBack || snap.waitBackRemaining > 0.0) {
            return {Color::Amber, "waiting for free messages"};
        }
        if (snap.pending > 0) return {Color::Amber, "limit seen - hopping"};
        return {Color::Green, "protected"};
    }
    if (snap.warpFlag == "off") return {Color::Red, "WARP is leaking - repairing"};
    return {Color::Amber, "checking WARP"};
}

}  // namespace service
}  // namespace ch
