// Local HTTP/CONNECT proxy on 127.0.0.1. OpenCode traffic goes out through WARP, or not at all.
#pragma once
#include "common.h"

#include <atomic>
#include <memory>
#include <string>
#include <thread>

namespace ch {
namespace proxy {

extern std::atomic<int64_t> g_epoch;

bool IsPinnedHost(const std::string& host);
SOCKET Socks5Connect(const std::string& host, int port, int timeoutSec, std::string* errorOut = nullptr);

class Server {
public:
    ~Server();
    bool Start(int port, std::string& errorOut);
    void Shutdown();
    bool Running() const { return running_.load(); }
    int Port() const { return port_; }

private:
    void AcceptLoop();
    void EpochLoop();
    SOCKET listenSock_ = INVALID_SOCKET;
    std::thread acceptThread_;
    std::thread epochThread_;
    std::atomic<bool> running_{false};
    int port_ = 0;
};

std::unique_ptr<Server> StartProxy(int port, std::string& errorOut);

}  // namespace proxy
}  // namespace ch
