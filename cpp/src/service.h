// Service lifecycle: run/stop, OpenCode wiring, autostart, manual hop and status snapshots.
#pragma once
#include "common.h"

#include <string>
#include <utility>

namespace ch {
namespace service {

enum class Color { Green, Amber, Red };

struct Snapshot {
    bool running = false;
    long long pid = 0;
    bool hasHeartbeat = false;
    double heartbeatAge = 0.0;
    int port = 0;
    bool proxyUp = false;
    std::string proxyError;
    bool warpBin = false;
    bool warpConnected = false;
    std::string warpStatus = "unavailable";
    bool warpConfigOk = false;
    std::string operationMode = "?";
    std::string tunnelProtocol = "?";
    std::string warpProxyPort = "?";
    std::string exitIp;
    std::string warpFlag;
    std::string colo;
    int hops = 0;
    int dayHops = 0;
    size_t pending = 0;
    std::string current;
    bool hasLastHop = false;
    double lastHopAge = 0.0;
    int failedHops = 0;
    int hopsMax = 15;
    double backoffUntil = 0.0;
    double backoffRemaining = 0.0;
    bool guardPaused = false;
    double waitBackUntil = 0.0;
    double waitBackRemaining = 0.0;
    bool waitingForBack = false;
    bool probeSpent = false;
    std::string wiredTo;
    std::string expectedProxy;
    std::string opencodeCli;
    bool opencodeLogExists = false;
    std::string logFile;
};

std::wstring ServiceJsonPath();
std::string WiredTo();
int Run(int port);
bool Stop(double waitSeconds = 6.0);
bool SpawnBackground();
std::pair<bool, std::string> Wire(int port);
std::pair<bool, std::string> Unwire();
std::pair<bool, std::string> Autostart(bool enable);
std::string AutostartStatus();
std::pair<std::string, std::string> ManualHop(int attempts = 8);
Snapshot TakeSnapshot();
std::pair<Color, std::string> ProtectionState(const Snapshot& snap);

}  // namespace service
}  // namespace ch
