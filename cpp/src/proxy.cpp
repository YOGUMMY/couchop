// Local HTTP/CONNECT proxy on 127.0.0.1. OpenCode traffic goes out through WARP, or not at all.
#include "proxy.h"

#include "warp.h"

#include <algorithm>
#include <chrono>
#include <cstdio>
#include <cstring>
#include <mutex>
#include <thread>

namespace ch {
namespace proxy {

std::atomic<int64_t> g_epoch{0};

static const char* kNoRealIpReason = "couchhop: WARP is not carrying OpenCode traffic right now - retry in a moment";

static void LogProxy(const std::string& message) {
    AppendLog(Config::logFile(), "proxy: " + message);
}

static std::mutex g_errMutex;
static std::map<std::string, double> g_errLogged;

static std::string ThreadErrorText(int code) {
    char* buf = nullptr;
    DWORD n = FormatMessageA(FORMAT_MESSAGE_ALLOCATE_BUFFER | FORMAT_MESSAGE_FROM_SYSTEM | FORMAT_MESSAGE_IGNORE_INSERTS,
                             nullptr, (DWORD)code, 0, (LPSTR)&buf, 0, nullptr);
    std::string text;
    if (n && buf) {
        text.assign(buf, n);
        LocalFree(buf);
    }
    text = Trim(text);
    while (!text.empty() && (text.back() == '.' || text.back() == '\n' || text.back() == '\r')) text.pop_back();
    return text;
}

bool IsPinnedHost(const std::string& rawHost) {
    std::string host = Lower(Trim(rawHost));
    while (!host.empty() && (host.front() == '[' || host.front() == ']')) host.erase(host.begin());
    while (!host.empty() && host.back() == ']') host.pop_back();
    size_t pct = host.find('%');
    if (pct != std::string::npos) host = host.substr(0, pct);
    static const std::vector<std::string> hosts = {
        "opencode.ai", "www.opencode.ai", "api.opencode.ai",
        "opencode.com", "www.opencode.com", "api.opencode.com",
        "inference.opencode.ai",
    };
    for (const auto& h : hosts) {
        if (host == h) return true;
    }
    return EndsWith(host, ".opencode.ai") || EndsWith(host, ".opencode.com");
}

static SOCKET ConnectTcp(const std::string& host, int port, int timeoutSec, std::string* errorOut) {
    addrinfo hints{};
    hints.ai_family = AF_UNSPEC;
    hints.ai_socktype = SOCK_STREAM;
    hints.ai_protocol = IPPROTO_TCP;
    addrinfo* res = nullptr;
    std::string portStr = std::to_string(port);
    int rc = getaddrinfo(host.c_str(), portStr.c_str(), &hints, &res);
    if (rc != 0 || !res) {
        if (errorOut) *errorOut = "DNS lookup failed: " + ThreadErrorText(rc);
        return INVALID_SOCKET;
    }
    int lastErr = 0;
    SOCKET result = INVALID_SOCKET;
    for (addrinfo* ai = res; ai; ai = ai->ai_next) {
        SOCKET s = socket(ai->ai_family, ai->ai_socktype, ai->ai_protocol);
        if (s == INVALID_SOCKET) {
            lastErr = WSAGetLastError();
            continue;
        }
        if (ConnectWithTimeout(s, ai->ai_addr, (int)ai->ai_addrlen, timeoutSec * 1000)) {
            result = s;
            break;
        }
        lastErr = WSAGetLastError();
        closesocket(s);
    }
    freeaddrinfo(res);
    if (result == INVALID_SOCKET && errorOut) {
        *errorOut = "connect failed: " + ThreadErrorText(lastErr) + " (" + std::to_string(lastErr) + ")";
    }
    return result;
}

SOCKET Socks5Connect(const std::string& hostIn, int port, int timeoutSec, std::string* errorOut) {
    auto fail = [&](const std::string& msg) {
        if (errorOut) *errorOut = msg;
        return INVALID_SOCKET;
    };
    std::string host = Trim(hostIn);
    if (!host.empty() && host.front() == '[' && host.back() == ']') host = host.substr(1, host.size() - 2);
    SOCKET s = socket(AF_INET, SOCK_STREAM, IPPROTO_TCP);
    if (s == INVALID_SOCKET) return fail("socket() failed: " + ThreadErrorText(WSAGetLastError()));
    sockaddr_in proxyAddr{};
    proxyAddr.sin_family = AF_INET;
    proxyAddr.sin_port = htons((u_short)Config::kWarpProxyPort);
    proxyAddr.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
    if (!ConnectWithTimeout(s, (sockaddr*)&proxyAddr, sizeof(proxyAddr), timeoutSec * 1000)) {
        int err = WSAGetLastError();
        closesocket(s);
        return fail("WARP proxy connect failed: " + ThreadErrorText(err) + " (" + std::to_string(err) + ")");
    }
    DWORD tv = (DWORD)timeoutSec * 1000;
    setsockopt(s, SOL_SOCKET, SO_RCVTIMEO, (const char*)&tv, sizeof(tv));
    setsockopt(s, SOL_SOCKET, SO_SNDTIMEO, (const char*)&tv, sizeof(tv));
    auto cleanup = [&](const std::string& msg) {
        closesocket(s);
        return fail(msg);
    };
    const char greeting[3] = {5, 1, 0};
    if (!SendAll(s, greeting, 3)) return cleanup("SOCKS5 greeting send failed");
    char reply[4];
    if (!RecvExact(s, reply, 2)) return cleanup("SOCKS5 proxy closed during greeting");
    if (reply[0] != 5 || reply[1] != 0) return cleanup("SOCKS5 greeting refused");

    std::string req;
    req.push_back((char)5);
    req.push_back((char)1);
    req.push_back((char)0);
    in_addr v4{};
    in6_addr v6{};
    if (InetPtonA(AF_INET, host.c_str(), &v4) == 1) {
        req.push_back((char)1);
        req.append((const char*)&v4, 4);
    } else if (InetPtonA(AF_INET6, host.c_str(), &v6) == 1) {
        req.push_back((char)4);
        req.append((const char*)&v6, 16);
    } else {
        if (host.empty() || host.size() > 255) return cleanup("SOCKS5 host name is invalid");
        req.push_back((char)3);
        req.push_back((char)host.size());
        req += host;
    }
    req.push_back((char)((port >> 8) & 0xFF));
    req.push_back((char)(port & 0xFF));
    if (!SendAll(s, req.data(), req.size())) return cleanup("SOCKS5 connect request failed");
    if (!RecvExact(s, reply, 4)) return cleanup("SOCKS5 proxy closed during connect");
    if (reply[0] != 5 || reply[1] != 0) {
        return cleanup("SOCKS5 connect failed (code " + std::to_string((unsigned char)reply[1]) + ")");
    }
    int atyp = (unsigned char)reply[3];
    if (atyp == 1) {
        char skip[6];
        if (!RecvExact(s, skip, sizeof(skip))) return cleanup("SOCKS5 reply truncated");
    } else if (atyp == 4) {
        char skip[18];
        if (!RecvExact(s, skip, sizeof(skip))) return cleanup("SOCKS5 reply truncated");
    } else if (atyp == 3) {
        char len = 0;
        if (!RecvExact(s, &len, 1)) return cleanup("SOCKS5 reply truncated");
        std::string skip((size_t)(unsigned char)len + 2, '\0');
        if (!RecvExact(s, skip.data(), skip.size())) return cleanup("SOCKS5 reply truncated");
    } else {
        return cleanup("SOCKS5 reply has an unknown address type");
    }
    DWORD zero = 0;
    setsockopt(s, SOL_SOCKET, SO_RCVTIMEO, (const char*)&zero, sizeof(zero));
    setsockopt(s, SOL_SOCKET, SO_SNDTIMEO, (const char*)&zero, sizeof(zero));
    return s;
}

static void LogThrottled(const std::string& host, const std::string& error) {
    double now = NowSeconds();
    {
        std::lock_guard<std::mutex> lock(g_errMutex);
        auto it = g_errLogged.find(host);
        if (it != g_errLogged.end() && now - it->second <= 30.0) return;
        g_errLogged[host] = now;
    }
    LogProxy("could not reach " + host + ": " + error);
}

static SOCKET OpenUpstream(const std::string& rawHost, int port, std::string& err, bool& noRealIp) {
    noRealIp = false;
    std::string clean = Lower(Trim(rawHost));
    while (!clean.empty() && clean.front() == '[') clean.erase(clean.begin());
    while (!clean.empty() && clean.back() == ']') clean.pop_back();
    size_t pct = clean.find('%');
    if (pct != std::string::npos) clean = clean.substr(0, pct);
    if (clean == "127.0.0.1" || clean == "localhost" || clean == "::1") {
        std::string target = clean == "localhost" ? "127.0.0.1" : clean;
        return ConnectTcp(target, port, 8, &err);
    }
    if (!IsPinnedHost(clean)) {
        std::string socksErr;
        SOCKET s = Socks5Connect(clean, port, 5, &socksErr);
        if (s != INVALID_SOCKET) return s;
        return ConnectTcp(clean, port, 8, &err);
    }
    auto deadline = std::chrono::steady_clock::now() + std::chrono::seconds(30);
    std::string lastError;
    while (true) {
        if (warp::WarpPathLeaking()) {
            noRealIp = true;
            err = "WARP proxy is leaking the real address (warp=off); refusing OpenCode traffic";
            return INVALID_SOCKET;
        }
        for (int attempt = 0; attempt < 3; attempt++) {
            if (warp::WarpPathLeaking()) {
                noRealIp = true;
                err = "WARP proxy is leaking the real address (warp=off); refusing OpenCode traffic";
                return INVALID_SOCKET;
            }
            std::string socksErr;
            SOCKET s = Socks5Connect(clean, port, 10, &socksErr);
            if (s != INVALID_SOCKET) return s;
            lastError = socksErr;
            if (attempt < 2) SleepMs(800);
        }
        if (IsPaused() && std::chrono::steady_clock::now() < deadline) {
            SleepMs(500);
            continue;
        }
        noRealIp = true;
        err = "WARP proxy unavailable (" + (lastError.empty() ? std::string("no attempt made") : lastError) + ")";
        return INVALID_SOCKET;
    }
}

static bool Relay(SOCKET client, SOCKET upstream, bool watchEpoch) {
    int64_t startEpoch = g_epoch.load();
    BOOL on = TRUE;
    setsockopt(client, SOL_SOCKET, SO_KEEPALIVE, (const char*)&on, sizeof(on));
    setsockopt(upstream, SOL_SOCKET, SO_KEEPALIVE, (const char*)&on, sizeof(on));
    bool open[2] = {true, true};
    SOCKET sock[2] = {client, upstream};
    int openSides = 2;
    auto lastActive = std::chrono::steady_clock::now();
    while (openSides > 0) {
        if (watchEpoch && g_epoch.load() != startEpoch) return true;
        fd_set rfds;
        FD_ZERO(&rfds);
        if (open[0]) FD_SET(sock[0], &rfds);
        if (open[1]) FD_SET(sock[1], &rfds);
        timeval tv{};
        tv.tv_sec = watchEpoch ? 1 : 5;
        int ready = select(0, &rfds, nullptr, nullptr, &tv);
        if (ready < 0) return false;
        if (ready == 0) {
            double idle = std::chrono::duration<double>(std::chrono::steady_clock::now() - lastActive).count();
            if (idle > 900.0) return false;
            continue;
        }
        lastActive = std::chrono::steady_clock::now();
        for (int i = 0; i < 2; i++) {
            if (!open[i] || !FD_ISSET(sock[i], &rfds)) continue;
            char buf[65536];
            int got = recv(sock[i], buf, sizeof(buf), 0);
            if (got > 0) {
                if (!SendAll(sock[1 - i], buf, (size_t)got)) return false;
            } else {
                open[i] = false;
                openSides--;
                shutdown(sock[1 - i], SD_SEND);
            }
        }
    }
    return true;
}

static bool ReadLine(SOCKET s, std::string& line) {
    line.clear();
    while (line.size() < 65536) {
        char c = 0;
        int got = recv(s, &c, 1, 0);
        if (got <= 0) return false;
        if (c == '\n') {
            while (!line.empty() && line.back() == '\r') line.pop_back();
            return true;
        }
        line.push_back(c);
    }
    return false;
}

static void SendError(SOCKET s, int code, std::string reason) {
    for (char& c : reason) {
        if (c == '\r' || c == '\n') c = ' ';
    }
    if (reason.size() > 200) reason.resize(200);
    std::string msg = "HTTP/1.1 " + std::to_string(code) + " " + reason +
                      "\r\nConnection: close\r\nContent-Length: 0\r\n\r\n";
    SendAll(s, msg.data(), msg.size());
}

static void HandleClient(SOCKET client) {
    auto closeClient = [&]() { closesocket(client); };
    std::string reqLine;
    if (!ReadLine(client, reqLine) || reqLine.empty()) {
        closeClient();
        return;
    }
    auto parts = Split(reqLine, ' ');
    if (parts.size() < 3) {
        SendError(client, 400, "Bad Request");
        closeClient();
        return;
    }
    std::string method = parts[0];
    std::string target = parts[1];
    std::string proto = parts[2];
    for (char& c : method) c = (char)toupper((unsigned char)c);

    std::vector<std::string> headers;
    int64_t contentLength = 0;
    std::string line;
    bool sawEnd = false;
    while (true) {
        if (!ReadLine(client, line)) break;
        if (line.empty()) {
            sawEnd = true;
            break;
        }
        std::string low = Lower(line);
        if (StartsWith(low, "proxy-connection:")) continue;
        if (StartsWith(low, "content-length:")) {
            try {
                contentLength = std::stoll(Trim(low.substr(15)));
            } catch (...) {
                contentLength = 0;
            }
            if (contentLength < 0) contentLength = 0;
        }
        headers.push_back(line);
    }
    if (!sawEnd) {
        closeClient();
        return;
    }

    if (method == "CONNECT") {
        std::string host = target;
        int port = 443;
        size_t colon = target.rfind(':');
        if (colon == std::string::npos) {
            host = target;
        } else {
            host = target.substr(0, colon);
            std::string portText = target.substr(colon + 1);
            try {
                port = std::stoi(portText);
            } catch (...) {
                SendError(client, 400, "Bad Request");
                closeClient();
                return;
            }
            if (port < 1 || port > 65535) {
                SendError(client, 400, "Bad Request");
                closeClient();
                return;
            }
        }
        if (!host.empty() && host.front() == '[' && host.back() == ']') host = host.substr(1, host.size() - 2);
        std::string err;
        bool noRealIp = false;
        SOCKET upstream = OpenUpstream(host, port, err, noRealIp);
        if (upstream == INVALID_SOCKET) {
            if (noRealIp) {
                LogThrottled(host, std::string("NoRealIpError: ") + err);
                SendError(client, 503, kNoRealIpReason);
            } else {
                LogThrottled(host, err);
                SendError(client, 503, "couchhop: cannot reach " + host);
            }
            closeClient();
            return;
        }
        const std::string established = "HTTP/1.1 200 Connection Established\r\n\r\n";
        if (!SendAll(client, established.data(), established.size())) {
            closesocket(upstream);
            closeClient();
            return;
        }
        Relay(client, upstream, IsPinnedHost(host));
        closesocket(upstream);
        closeClient();
        return;
    }

    // Plain HTTP proxy request: target is an absolute URL.
    std::string host, path;
    int port = 80;
    std::string scheme;
    size_t schemePos = target.find("://");
    if (schemePos != std::string::npos) {
        scheme = Lower(target.substr(0, schemePos));
        std::string rest = target.substr(schemePos + 3);
        size_t slash = rest.find_first_of("/?#");
        std::string authority = slash == std::string::npos ? rest : rest.substr(0, slash);
        path = slash == std::string::npos ? "/" : rest.substr(slash);
        if (!path.empty() && path[0] == '?') path = "/" + path;
        size_t at = authority.rfind('@');
        if (at != std::string::npos) authority = authority.substr(at + 1);
        if (!authority.empty() && authority.front() == '[') {
            size_t close = authority.find(']');
            if (close == std::string::npos) {
                SendError(client, 400, "Bad Request");
                closeClient();
                return;
            }
            host = authority.substr(1, close - 1);
            if (close + 1 < authority.size() && authority[close + 1] == ':') {
                try {
                    port = std::stoi(authority.substr(close + 2));
                } catch (...) {
                    SendError(client, 400, "Bad Request");
                    closeClient();
                    return;
                }
            }
        } else {
            size_t colon = authority.rfind(':');
            if (colon != std::string::npos) {
                host = authority.substr(0, colon);
                try {
                    port = std::stoi(authority.substr(colon + 1));
                } catch (...) {
                    SendError(client, 400, "Bad Request");
                    closeClient();
                    return;
                }
            } else {
                host = authority;
            }
        }
        if (scheme == "https") port = 443;
    } else {
        // Origin-form target: rely on the Host header.
        host = "";
        path = target.empty() ? "/" : target;
        for (const auto& h : headers) {
            std::string low = Lower(h);
            if (StartsWith(low, "host:")) {
                std::string value = Trim(h.substr(5));
                if (!value.empty() && value.front() == '[') {
                    size_t close = value.find(']');
                    if (close != std::string::npos) {
                        host = value.substr(1, close - 1);
                        if (close + 1 < value.size() && value[close + 1] == ':') {
                            try {
                                port = std::stoi(value.substr(close + 2));
                            } catch (...) {
                            }
                        }
                    }
                } else {
                    size_t colon = value.rfind(':');
                    if (colon != std::string::npos) {
                        host = value.substr(0, colon);
                        try {
                            port = std::stoi(value.substr(colon + 1));
                        } catch (...) {
                        }
                    } else {
                        host = value;
                    }
                }
                break;
            }
        }
    }
    if (host.empty() || port < 1 || port > 65535) {
        SendError(client, 400, "Bad Request");
        closeClient();
        return;
    }
    std::string err;
    bool noRealIp = false;
    SOCKET upstream = OpenUpstream(host, port, err, noRealIp);
    if (upstream == INVALID_SOCKET) {
        if (noRealIp) {
            LogThrottled(host, std::string("NoRealIpError: ") + err);
            SendError(client, 503, kNoRealIpReason);
        } else {
            LogThrottled(host, err);
            SendError(client, 503, "couchhop: cannot reach " + host);
        }
        closeClient();
        return;
    }
    std::string head = method + " " + path + " " + proto + "\r\n";
    for (const auto& h : headers) head += h + "\r\n";
    head += "\r\n";
    if (!SendAll(upstream, head.data(), head.size())) {
        closesocket(upstream);
        closeClient();
        return;
    }
    if (contentLength > 0) {
        int64_t remaining = contentLength;
        while (remaining > 0) {
            char buf[65536];
            int want = (int)std::min<int64_t>(remaining, (int64_t)sizeof(buf));
            int got = recv(client, buf, want, 0);
            if (got <= 0) {
                closesocket(upstream);
                closeClient();
                return;
            }
            if (!SendAll(upstream, buf, (size_t)got)) {
                closesocket(upstream);
                closeClient();
                return;
            }
            remaining -= got;
        }
    }
    Relay(client, upstream, IsPinnedHost(host));
    closesocket(upstream);
    closeClient();
}

bool Server::Start(int port, std::string& errorOut) {
    port_ = port;
    listenSock_ = socket(AF_INET, SOCK_STREAM, IPPROTO_TCP);
    if (listenSock_ == INVALID_SOCKET) {
        errorOut = "socket() failed: " + ThreadErrorText(WSAGetLastError());
        return false;
    }
#ifdef SO_EXCLUSIVEADDRUSE
    BOOL exclusive = TRUE;
    setsockopt(listenSock_, SOL_SOCKET, SO_EXCLUSIVEADDRUSE, (const char*)&exclusive, sizeof(exclusive));
#endif
    sockaddr_in addr{};
    addr.sin_family = AF_INET;
    addr.sin_port = htons((u_short)port);
    addr.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
    if (bind(listenSock_, (sockaddr*)&addr, sizeof(addr)) == SOCKET_ERROR) {
        int code = WSAGetLastError();
        errorOut = ThreadErrorText(code) + " (" + std::to_string(code) + ")";
        closesocket(listenSock_);
        listenSock_ = INVALID_SOCKET;
        return false;
    }
    if (listen(listenSock_, SOMAXCONN) == SOCKET_ERROR) {
        int code = WSAGetLastError();
        errorOut = ThreadErrorText(code) + " (" + std::to_string(code) + ")";
        closesocket(listenSock_);
        listenSock_ = INVALID_SOCKET;
        return false;
    }
    running_.store(true);
    acceptThread_ = std::thread([this]() { AcceptLoop(); });
    epochThread_ = std::thread([this]() { EpochLoop(); });
    return true;
}

void Server::EpochLoop() {
    while (running_.load()) {
        for (int i = 0; i < 5 && running_.load(); i++) SleepMs(100);
        if (!running_.load()) break;
        int64_t value = ReadEpoch();
        if (value && value != g_epoch.load()) g_epoch.store(value);
    }
}

void Server::AcceptLoop() {
    while (running_.load()) {
        SOCKET client = accept(listenSock_, nullptr, nullptr);
        if (client == INVALID_SOCKET) {
            if (!running_.load()) break;
            SleepMs(20);
            continue;
        }
        std::thread([client]() { HandleClient(client); }).detach();
    }
}

void Server::Shutdown() {
    bool wasRunning = running_.exchange(false);
    if (listenSock_ != INVALID_SOCKET) {
        closesocket(listenSock_);
        listenSock_ = INVALID_SOCKET;
    }
    if (acceptThread_.joinable()) acceptThread_.join();
    if (epochThread_.joinable()) epochThread_.join();
    (void)wasRunning;
}

Server::~Server() {
    Shutdown();
}

std::unique_ptr<Server> StartProxy(int port, std::string& errorOut) {
    g_epoch.store(ReadEpoch());
    auto server = std::make_unique<Server>();
    if (!server->Start(port, errorOut)) return nullptr;
    return server;
}

}  // namespace proxy
}  // namespace ch
