// Watch OpenCode's log for the free limit: hop WARP to a fresh /64 and send 'continue'.
#pragma once
#include "common.h"

#include <map>
#include <string>
#include <utility>
#include <vector>

namespace ch {

struct GuardState {
    int64_t offset = 0;
    std::map<std::string, double> pending;
    std::map<std::string, double> resumed;
    double last_hop = 0.0;
    double last_ok_hop = 0.0;
    int hops = 0;
    int day_hops = 0;
    std::string day;
    std::string current;
    std::vector<std::string> burnt;
};

constexpr double kGuardPollSeconds = 3.0;
constexpr double kGuardCooldownSeconds = 75.0;
constexpr double kGuardRewallSeconds = 180.0;
constexpr double kGuardHuntGapSeconds = 12.0;
constexpr double kGuardStragglerSeconds = 20.0;
constexpr int kGuardMaxHops = 8;
constexpr double kGuardPendingMaxAge = 30 * 60.0;
constexpr size_t kGuardMaxPending = 12;
constexpr size_t kGuardBurntKeep = 120;
constexpr size_t kGuardMaxReadBytes = 8'000'000;
constexpr const char* kGuardNoSession = "*";

GuardState LoadGuardState();
bool SaveGuardState(const GuardState& state);
std::pair<bool, std::vector<std::string>> ScanWallText(const std::string& text);

class Guard {
public:
    explicit Guard(int port);
    bool Tick();
    GuardState state;

private:
    int port_;
    void Save() { SaveGuardState(state); }
    void RollDay();
    std::pair<bool, std::vector<std::string>> ScanLog();
    void RememberWall(const std::vector<std::string>& sessions);
    void Prune();
    std::string Rotate();
    void AfterHop(const std::string& newIp);
    void AfterFailedHop();
};

void GuardLoop(HANDLE stopEvent, int port);

}  // namespace ch
