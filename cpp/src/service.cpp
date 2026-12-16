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
#include <thread>

namespace ch {
namespace service {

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
    std::string error;
    std::unique_ptr<proxy::Server> server = proxy::StartProxy(port, error);
    if (!server) {
        std::string message = "cannot listen on 127.0.0.1:" + std::to_string(port) + ": " + error;
        Log(message);
        ConsoleOut("couchhop: " + message);
        return 2;
    }

    HANDLE stopEvent = CreateEventW(nullptr, TRUE, FALSE, nullptr);
    Log("couchhop " + std::string(Config::kVersion) + " up: proxy on 127.0.0.1:" + std::to_string(port) +
        ", state in " + WideToUtf8(Config::homeDir()));
    ConsoleOut("couchhop up: proxy on 127.0.0.1:" + std::to_string(port) + " (Ctrl+C to stop)");
    std::thread([stopEvent]() { KeeperLoop(stopEvent); }).detach();
    std::thread([stopEvent, port]() { GuardLoop(stopEvent, port); }).detach();
    g_interrupted.store(false);
    SetConsoleCtrlHandler(ConsoleCtrlHandler, TRUE);

    while (!g_interrupted.load()) {
        WriteHeartbeat();
        if (FileExists(Config::quitFile())) {
            Log("stop requested");
            break;
        }
        for (int i = 0; i < 10 && !g_interrupted.load(); i++) SleepMs(100);
    }
    Log("stopped");
    SetConsoleCtrlHandler(ConsoleCtrlHandler, FALSE);
    SetEvent(stopEvent);
    server->Shutdown();
    RemoveFileQuiet(Config::quitFile());
    // stopEvent stays open on purpose: detached keeper/guard threads may still be waking up
    // and the process exits right after this function returns.
    return 0;
}

bool Stop(double waitSeconds) {
    EnsureDirs();
    if (!IsRunning()) {
        RemoveFileQuiet(Config::quitFile());
        return true;
    }
    if (!WriteFileBytes(Config::quitFile(), "stop")) return false;
    auto deadline = std::chrono::steady_clock::now() + std::chrono::milliseconds((int64_t)(waitSeconds * 1000));
    while (std::chrono::steady_clock::now() < deadline && IsRunning()) SleepMs(200);
    RemoveFileQuiet(Config::quitFile());
    return !IsRunning();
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

static std::string RestartOpencode() {
    std::wstring cli = resume::FindOpencodeCli();
    if (cli.empty()) return " (opencode CLI not found - restart OpenCode yourself)";
    DWORD code = 1;
    bool finished = RunHiddenArgs({cli, L"service", L"restart"}, 10000, nullptr, &code);
    return (finished && code == 0) ? " (OpenCode service restarted)" : " (restart OpenCode to apply)";
}

static bool LoadServiceJson(Json& cfg) {
    std::string text;
    if (!ReadFileBytes(ServiceJsonPath(), text)) {
        cfg = Json::object();
        return true;
    }
    if (!JsonParse(text, cfg) || !cfg.isObject()) cfg = Json::object();
    return true;
}

std::pair<bool, std::string> Wire(int port) {
    std::string proxyUrl = "http://127.0.0.1:" + std::to_string(port);
    Json cfg;
    LoadServiceJson(cfg);
    Json* env = cfg.find("env");
    if (!env || !env->isObject()) {
        cfg.set("env", Json::object());
        env = cfg.find("env");
    }
    for (const char* key : {"HTTPS_PROXY", "HTTP_PROXY", "https_proxy", "http_proxy"}) {
        env->set(key, Json::string(proxyUrl));
    }
    for (const char* key : {"NO_PROXY", "no_proxy"}) {
        env->set(key, Json::string("127.0.0.1,localhost,::1"));
    }
    if (!WriteFileAtomic(ServiceJsonPath(), JsonDump(cfg, true))) {
        return {false, "could not write " + WideToUtf8(ServiceJsonPath())};
    }
    return {true, "OpenCode background service now uses " + proxyUrl + RestartOpencode()};
}

std::pair<bool, std::string> Unwire() {
    Json cfg;
    LoadServiceJson(cfg);
    Json* env = cfg.find("env");
    if (env && env->isObject()) {
        for (const char* key : {"HTTPS_PROXY", "HTTP_PROXY", "https_proxy", "http_proxy", "NO_PROXY", "no_proxy"}) {
            env->erase(key);
        }
        if (env->obj.empty()) cfg.erase("env");
    }
    if (!WriteFileAtomic(ServiceJsonPath(), JsonDump(cfg, true))) {
        return {false, "could not write " + WideToUtf8(ServiceJsonPath())};
    }
    return {true, "OpenCode background service is back on its normal connection" + RestartOpencode()};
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
    WritePause(300.0, "manual");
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
        ClearPause();
        Log("hop: manual rotation " + (oldIp.empty() ? std::string("?") : oldIp) + " -> " + candidate);
        return {oldIp, candidate};
    }
    ClearPause();
    Log("hop: manual rotation failed (no fresh address)");
    return {oldIp, ""};
}

// --- status snapshot ---------------------------------------------------------------

Snapshot TakeSnapshot() {
    Snapshot s;
    s.port = Config::proxyPort();
    s.expectedProxy = "http://127.0.0.1:" + std::to_string(s.port);
    s.running = IsRunning();
    double now = NowSeconds();

    std::string hbText;
    if (ReadFileBytes(Config::heartbeatFile(), hbText)) {
        Json hb;
        if (JsonParse(hbText, hb) && hb.isObject()) {
            if (const Json* pid = hb.find("pid"); pid && pid->isNumber()) s.pid = (long long)pid->asInt();
            if (const Json* at = hb.find("at"); at && at->isNumber()) {
                s.hasHeartbeat = true;
                s.heartbeatAge = std::max(0.0, now - at->asNumber());
            }
        }
    }

    s.proxyUp = PortOpen(s.port);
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
    if (!snap.proxyUp) return {Color::Red, "proxy is not listening"};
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
