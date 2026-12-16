// Watch OpenCode's log for the free limit and rotate WARP /64s with probe-first resume.
#pragma once
#include "common.h"

#include <map>
#include <set>
#include <string>
#include <utility>
#include <vector>

namespace ch {

constexpr double kGuardPollSeconds = 10.0;
constexpr double kGuardCooldownSeconds = 75.0;
constexpr double kGuardRewallSeconds = 180.0;
constexpr int kGuardFailedHopsMax = 15;
constexpr double kGuardHuntGapSeconds = 12.0;
constexpr double kGuardBackoffSeconds = 3 * 60.0;
constexpr int kGuardMaxHopTries = 8;
constexpr size_t kGuardBlacklistMax = 200;
constexpr int64_t kGuardMaxReadBytes = 50'000'000;
constexpr double kGuardPendingMaxAge = 30 * 60.0;
constexpr double kGuardStuckLookback = 30 * 60.0;
constexpr double kGuardWaitForBackSeconds = 150.0;
constexpr double kGuardBackMarginSeconds = 5.0;
constexpr double kGuardRotatePauseSeconds = 300.0;

struct GuardState {
    int64_t offset = 0;
    std::map<std::string, double> pending;
    std::map<std::string, double> resumed;
    std::map<std::string, double> burntUntil;
    std::vector<std::string> blacklist;
    double lastHop = 0.0;
    double lastOkHop = 0.0;
    int hops = 0;
    int dayHops = 0;
    double dayKey = 0.0;
    std::string current;
    int failedHops = 0;
    double backoffUntil = 0.0;
    double hopCounted = 0.0;
    double backoffLogged = 0.0;
    double pauseStarted = 0.0;
    int goodHops = 0;
    double goodHopAt = 0.0;
    bool hasGoodUnverified = false;
    double goodUnverified = 0.0;
    bool hasProbeSpent = false;
    double probeSpent = 0.0;
    double waitBackUntil = 0.0;
    double waitBackHop = 0.0;
    int hopsMax = kGuardFailedHopsMax;
};

GuardState LoadGuardState();
bool SaveGuardState(const GuardState& state);

class Guard {
public:
    explicit Guard(int port);
    bool Tick();
    bool RescueStuckAtStart(bool asked = false);

    GuardState state;

private:
    int port_;

    double Now() const { return NowSeconds(); }
    void Save();
    void RollDay();

    void CountNewIp(GuardState& state, double now);
    void CountGoodIp(GuardState& state, bool verified);
    void UncountUnverifiedIp(GuardState& state);

    std::vector<std::string> StuckSessions();
    std::set<std::string> ArchivedChats(const std::vector<std::string>& sids);
    std::vector<std::string> Resumable(GuardState& state);
    void Prune(GuardState& state);

    void BlacklistAdd(GuardState& state, const std::string& addr);
    bool IsBurnt(GuardState& state, const std::string& addr);

    std::string ProbeModel(const std::vector<std::string>& sids);
    std::string TestIpFirst(GuardState& state, const std::vector<std::string>& sids);
    bool WaitForBack(GuardState& state);
    bool CheckWaitForBack(GuardState& state, int64_t now, const std::vector<std::string>& sessions);
    bool IpKnownSpent(GuardState& state);

    bool DispatchAutoResume(GuardState& state);

    std::pair<bool, std::vector<std::string>> ReadNewLogBytes(GuardState& state, bool scan = true);

    bool NoteWall(GuardState& state, int64_t now);

    std::string Rotate(GuardState& state);
    bool EndPause(GuardState& state, int64_t now);
};

void GuardLoop(HANDLE stopEvent, int port);

}  // namespace ch
