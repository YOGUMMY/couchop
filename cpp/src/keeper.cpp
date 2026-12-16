// Keep WARP connected in proxy mode and catch its silent leaks.
#include "keeper.h"

#include "warp.h"

namespace ch {

static void Log(const std::string& message) {
    AppendLog(Config::logFile(), "keeper: " + message);
}

// Leak state machine matching OpenHop's path watch: report once, repair at most every 2 min.
struct LeakWatch {
    int leaks = 0;
    bool reported = false;
    double lastRepair = 0.0;

    void Observe(const warp::TraceInfo& info, double now) {
        if (!info.valid()) return;
        std::string flag = Lower(info.warp);
        if (flag == "off") {
            leaks++;
            if (!reported) {
                reported = true;
                Log("WARP says Connected, but traffic is leaving with your own IP (warp=off) \xE2\x80\x94 "
                    "blocking OpenCode traffic and repairing WARP");
            }
            if (leaks >= 2 && now - lastRepair >= kKeeperRepairGapSeconds && !IsPaused()) {
                lastRepair = now;
                if (warp::RepairLeak()) {
                    leaks = 0;
                    reported = false;
                    Log("traffic goes through WARP again (leak repaired)");
                } else {
                    Log("WARP still leaking; OpenCode stays blocked instead of using your own IP");
                }
            }
        } else if (flag == "on" || flag == "plus") {
            if (reported) Log("traffic goes through WARP again");
            leaks = 0;
            reported = false;
        }
    }
};

void KeeperLoop(HANDLE stopEvent) {
    double lastLeakCheck = 0.0;
    LeakWatch watch;
    while (WaitForSingleObject(stopEvent, 0) != WAIT_OBJECT_0) {
        double waitSeconds = kKeeperTickSeconds;
        try {
            if (!IsPaused()) {
                bool connected = false;
                std::string raw;
                warp::Status(connected, raw);
                if (connected && !warp::ConfigOk(warp::Settings())) {
                    if (!IsPaused()) {
                        Log("WARP was switched out of proxy mode \xE2\x80\x94 putting it back");
                        warp::ApplyProxyMode();
                        SleepMs(500);
                        std::string out;
                        warp::RunWarp({"connect"}, out, 15000);
                        if (!warp::WaitConnected(12.0)) {
                            Log("WARP did not reconnect after re-applying proxy mode");
                        }
                    }
                } else if (!connected) {
                    Log("WARP is not connected (" + (raw.empty() ? std::string("unknown") : raw) +
                        ") \xE2\x80\x94 reconnecting");
                    if (warp::EnsureConnected()) {
                        Log("WARP connected");
                    } else {
                        Log("could not bring WARP up; OpenCode stays blocked until it is back");
                    }
                } else {
                    double now = NowSeconds();
                    if (now - lastLeakCheck >= kKeeperLeakCheckSeconds) {
                        lastLeakCheck = now;
                        warp::TraceInfo info = warp::Trace(5.0);
                        watch.Observe(info, now);
                    }
                    if (!IsPaused()) {
                        double remaining = (lastLeakCheck + kKeeperLeakCheckSeconds) - NowSeconds();
                        if (remaining < waitSeconds) waitSeconds = remaining;
                        if (waitSeconds < 1.0) waitSeconds = 1.0;
                    }
                }
            }
        } catch (const std::exception& exc) {
            Log(std::string("error: ") + exc.what());
        } catch (...) {
            Log("error: unknown");
        }
        DWORD waitMs = (DWORD)(waitSeconds * 1000.0);
        if (waitMs < 1000) waitMs = 1000;
        if (WaitForSingleObject(stopEvent, waitMs) != WAIT_TIMEOUT) break;
    }
}

}  // namespace ch
