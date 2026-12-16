// Keep WARP connected in proxy mode and catch its silent leaks.
#include "keeper.h"

#include "warp.h"

namespace ch {

static void Log(const std::string& message) {
    AppendLog(Config::logFile(), "keeper: " + message);
}

void KeeperLoop(HANDLE stopEvent) {
    double lastLeakCheck = 0.0;
    int leaks = 0;
    while (WaitForSingleObject(stopEvent, 0) != WAIT_OBJECT_0) {
        try {
            if (!IsPaused()) {
                bool connected = false;
                std::string raw;
                warp::Status(connected, raw);
                if (connected && !warp::ConfigOk(warp::Settings())) {
                    Log("WARP was switched out of proxy mode - putting it back");
                    warp::ApplyProxyMode();
                    SleepMs(500);
                    std::string out;
                    warp::RunWarp({"connect"}, out, 15000);
                    if (!warp::WaitConnected(12.0)) {
                        Log("WARP did not reconnect after re-applying proxy mode");
                    }
                } else if (!connected) {
                    Log("WARP is not connected (" + (raw.empty() ? std::string("unknown") : raw) + ") - reconnecting");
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
                        if (info.valid() && info.warp != "on" && info.warp != "plus") {
                            leaks++;
                            Log("leak check: traffic left with your own IP (warp=" + info.warp + ") [" +
                                std::to_string(leaks) + "/2]");
                            if (leaks >= 2) {
                                leaks = 0;
                                if (warp::RepairLeak()) {
                                    Log("WARP leak repaired");
                                } else {
                                    Log("WARP still leaking; OpenCode stays blocked instead of using your own IP");
                                }
                            }
                        } else if (info.valid()) {
                            leaks = 0;
                        }
                    }
                }
            }
        } catch (const std::exception& exc) {
            Log(std::string("error: ") + exc.what());
        } catch (...) {
            Log("error: unknown");
        }
        if (WaitForSingleObject(stopEvent, (DWORD)(kKeeperTickSeconds * 1000)) != WAIT_TIMEOUT) break;
    }
}

}  // namespace ch
