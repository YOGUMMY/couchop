// Command line for couchhop (native C++ port).
#include "cli.h"

#include "common.h"
#include "resume.h"
#include "service.h"
#include "ui.h"
#include "warp.h"

#include <cstdio>
#include <string>
#include <vector>

namespace ch {

namespace {

void Out(const std::string& line) {
    ConsoleOut(line);
}

int CmdStatus() {
    auto s = service::TakeSnapshot();
    auto state = service::ProtectionState(s);
    Out("couchhop " + std::string(Config::kVersion) + " - " + state.second);
    std::string running = "stopped";
    if (s.running) {
        running = "running";
        if (s.pid) running += " (pid " + std::to_string(s.pid) + ")";
        if (s.hasHeartbeat) running += ", heartbeat " + FormatAge(s.heartbeatAge, true);
    }
    Out("  service     " + running);
    std::string proxyLine;
    if (s.proxyUp && s.running) {
        proxyLine = "listening on 127.0.0.1:" + std::to_string(s.port);
    } else if (s.proxyUp) {
        proxyLine = "127.0.0.1:" + std::to_string(s.port) + " is in use by another process (original OpenHop?)";
    } else if (s.running && !s.proxyError.empty()) {
        proxyLine = "not listening on 127.0.0.1:" + std::to_string(s.port) + " (retrying: " + s.proxyError + ")";
    } else {
        proxyLine = "not listening on 127.0.0.1:" + std::to_string(s.port);
    }
    Out("  proxy       " + proxyLine);
    std::string warpLine = s.warpStatus;
    if (s.warpBin && s.warpConnected) {
        warpLine += " (" + s.operationMode + " / " + s.tunnelProtocol + " / port " + s.warpProxyPort;
        if (!s.warpConfigOk) warpLine += " - expected proxy / masque / 40000";
        warpLine += ")";
    }
    Out("  warp        " + warpLine);
    if (!s.exitIp.empty()) {
        Out("  exit ip     " + s.exitIp + "  /64 " + warp::NormalizePrefix(s.exitIp) + "  warp=" +
            (s.warpFlag.empty() ? std::string("?") : s.warpFlag) + "  colo=" + (s.colo.empty() ? "?" : s.colo));
    } else if (s.warpConnected) {
        Out("  exit ip     (trace got no answer)");
    } else {
        Out("  exit ip     (WARP not connected)");
    }
    std::string last = s.hasLastHop ? FormatAge(s.lastHopAge, true) : "never";
    std::string guardExtra;
    if (s.backoffRemaining > 0.0) {
        guardExtra = ", paused " + std::to_string(std::max(1, (int)(s.backoffRemaining / 60.0) + 1)) + "m";
    } else if (s.waitingForBack) {
        guardExtra = ", waiting for free messages " + std::to_string((int)s.waitBackRemaining) + "s";
    }
    Out("  guard       hops today " + std::to_string(s.dayHops) + ", total " + std::to_string(s.hops) +
        ", last hop " + last + ", waiting " + std::to_string(s.pending) + ", failed " +
        std::to_string(s.failedHops) + "/" + std::to_string(s.hopsMax) + guardExtra);
    Out(std::string("  opencode    cli ") + (s.opencodeCli.empty() ? "not found" : "found") + "; log " +
        (s.opencodeLogExists ? "found" : "missing") + "; service.json -> " +
        (s.wiredTo.empty() ? "not wired" : s.wiredTo));
    Out("  logs        " + s.logFile);
    return 0;
}

int CmdDoctor() {
    std::vector<std::pair<bool, std::string>> checks;
    checks.push_back({true, "native Windows build (C++20)"});
    std::wstring warpBin = warp::FindWarpCli();
    checks.push_back({!warpBin.empty(), "warp-cli: " + (warpBin.empty() ? std::string("not found") : WideToUtf8(warpBin))});
    bool connected = false;
    if (!warpBin.empty()) {
        std::string raw;
        warp::Status(connected, raw);
        checks.push_back({connected, "WARP status: " + raw});
        auto cur = warp::Settings();
        auto get = [&](const std::string& key) {
            auto it = cur.find(key);
            return it == cur.end() ? std::string("?") : it->second;
        };
        checks.push_back({warp::ConfigOk(cur), "WARP config: " + get("operation_mode") + " / " +
                                                    get("warp_tunnel_protocol") + " / port " + get("proxy_port") +
                                                    " (want proxy / masque / 40000)"});
        if (connected) {
            warp::TraceInfo info = warp::Trace(6.0);
            bool good = info.valid() && (info.warp == "on" || info.warp == "plus");
            std::string ipText = info.ip.empty() ? "no answer" : info.ip;
            std::string warpText = info.warp.empty() ? "?" : info.warp;
            std::string coloText = info.colo.empty() ? "?" : info.colo;
            checks.push_back({good, "WARP path: ip=" + ipText + " warp=" + warpText + " colo=" + coloText});
        }
    }
    std::wstring cli = resume::FindOpencodeCli();
    checks.push_back({!cli.empty(), "OpenCode CLI: " + (cli.empty() ? std::string("not found") : WideToUtf8(cli))});
    bool logOk = FileExists(Config::opencodeLog());
    checks.push_back({logOk, "OpenCode log: " + WideToUtf8(Config::opencodeLog()) + (logOk ? "" : " (missing)")});
    std::string expected = "http://127.0.0.1:" + std::to_string(Config::proxyPort());
    std::string wired = service::WiredTo();
    checks.push_back({wired == expected, "OpenCode service.json: " + (wired.empty() ? std::string("not wired") : wired) +
                                               " (want " + expected + ")"});
    bool running = IsRunning();
    checks.push_back({running, std::string("couchhop service: ") + (running ? "running" : "stopped - run: couchhop run")});
    bool listening = PortOpen(Config::proxyPort());
    std::string portText = "proxy port " + std::to_string(Config::proxyPort()) + ": ";
    if (running) {
        checks.push_back({listening, portText + (listening ? "listening" : "NOT listening")});
    } else if (listening) {
        checks.push_back({false, portText + "held by another process"});
    } else {
        checks.push_back({true, portText + "free"});
    }
    int bad = 0;
    for (const auto& c : checks) {
        Out(std::string(c.first ? "  [ok] " : "  [!!] ") + c.second);
        if (!c.first) bad++;
    }
    Out(bad == 0 ? "all good" : std::to_string(bad) + " check(s) need attention");
    return bad == 0 ? 0 : 1;
}

int CmdHop() {
    auto result = service::ManualHop();
    if (!result.second.empty()) {
        std::string oldText = result.first.empty() ? "?" : result.first;
        Out(oldText + " -> " + result.second + "  (/64 " + warp::NormalizePrefix(result.second) + ")");
        return 0;
    }
    Out("could not get a fresh address - see " + WideToUtf8(Config::logFile()));
    return 1;
}

void PrintHelp() {
    Out("usage: couchhop [--port PORT] [--version] <command>");
    Out("");
    Out("A small, quiet IP hopper for OpenCode's free limit.");
    Out("");
    Out("commands:");
    Out("  run                       run proxy, keeper and guard in the foreground");
    Out("  ui                        open the control window");
    Out("  status                    show live status");
    Out("  doctor                    run health checks");
    Out("  hop                       rotate to a new WARP address right now");
    Out("  wire                      point OpenCode's background service at couchhop");
    Out("  unwire                    remove couchhop's proxy settings from OpenCode");
    Out("  autostart {on,off,status} start couchhop when you sign in (HKCU Run)");
    Out("  stop                      stop the running service");
    Out("  version                   print the version");
    Out("");
    Out("options:");
    Out("  --port PORT               local proxy port (default 41987, or COUCHHOP_PORT)");
    Out("  --version                 print the version");
}

}  // namespace

int RunCli(bool consoleEnabled) {
    g_consoleMode.store(consoleEnabled);
    std::vector<std::string> argv = GetArgsUtf8();
    std::string command;
    std::string autostartAction;
    for (size_t i = 1; i < argv.size(); i++) {
        const std::string& arg = argv[i];
        if (arg == "-h" || arg == "--help") {
            PrintHelp();
            return 0;
        }
        if (arg == "--version") {
            Out("couchhop " + std::string(Config::kVersion));
            return 0;
        }
        if (arg == "--port" || StartsWith(arg, "--port=")) {
            std::string value;
            if (arg == "--port") {
                if (i + 1 >= argv.size()) {
                    Out("couchhop: error: --port needs a value");
                    return 2;
                }
                value = argv[++i];
            } else {
                value = arg.substr(7);
            }
            int port = 0;
            try {
                port = std::stoi(value);
            } catch (...) {
                port = 0;
            }
            if (port < 1 || port > 65535) {
                Out("couchhop: error: --port must be between 1 and 65535");
                return 2;
            }
            Config::setProxyPort(port);
            continue;
        }
        if (!arg.empty() && arg[0] == '-') {
            Out("couchhop: error: unknown option " + arg);
            return 2;
        }
        if (command.empty()) {
            command = arg;
        } else if (command == "autostart" && autostartAction.empty()) {
            autostartAction = arg;
        } else {
            Out("couchhop: error: unexpected argument " + arg);
            return 2;
        }
    }

    if (command == "run") return service::Run(Config::proxyPort());
    if (command == "ui") return ui::RunUi();
    if (command == "status") return CmdStatus();
    if (command == "doctor") return CmdDoctor();
    if (command == "hop") return CmdHop();
    if (command == "wire") {
        auto result = service::Wire(Config::proxyPort());
        Out(result.second);
        return result.first ? 0 : 1;
    }
    if (command == "unwire") {
        auto result = service::Unwire();
        Out(result.second);
        return result.first ? 0 : 1;
    }
    if (command == "autostart") {
        if (autostartAction == "status") {
            std::string value = service::AutostartStatus();
            Out(value.empty() ? "autostart: off" : "autostart: on - " + value);
            return 0;
        }
        if (autostartAction != "on" && autostartAction != "off") {
            Out("couchhop: error: autostart needs one of: on, off, status");
            return 2;
        }
        auto result = service::Autostart(autostartAction == "on");
        Out(result.second);
        return result.first ? 0 : 1;
    }
    if (command == "stop") {
        bool ok = service::Stop();
        Out(ok ? "couchhop stopped" : "could not stop the service - see the logs");
        return ok ? 0 : 1;
    }
    if (command == "version") {
        Out("couchhop " + std::string(Config::kVersion));
        return 0;
    }
    if (!command.empty()) {
        Out("couchhop: error: unknown command " + command);
        PrintHelp();
        return 2;
    }
    PrintHelp();
    return 0;
}

}  // namespace ch
