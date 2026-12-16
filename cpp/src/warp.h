// Cloudflare WARP control through warp-cli: proxy mode, health, trace, leak state and rotation.
#pragma once
#include "common.h"

#include <map>
#include <string>
#include <vector>

namespace ch {
namespace warp {

struct TraceInfo {
    std::string ip;
    std::string warp;
    std::string colo;
    bool valid() const { return !ip.empty(); }
};

std::wstring FindWarpCli();
bool RunWarp(const std::vector<std::string>& args, std::string& out, int timeoutMs = 15000, DWORD* rc = nullptr);
bool Status(bool& connected, std::string& raw);
std::map<std::string, std::string> Settings();
bool ConfigOk(const std::map<std::string, std::string>& settings);
void ApplyProxyMode();
bool WaitConnected(double seconds);
bool EnsureConnected(double wait = 12.0);
TraceInfo Trace(double timeout = 6.0);
std::string EgressIp(double timeout = 6.0);
std::string NormalizePrefix(const std::string& address);
bool IsCloudflareV6(const std::string& address);
std::string GetWarpLocalV6();
void RecordWarpPath(const TraceInfo& info);
bool WarpPathLeaking(double maxAge = 120.0);
std::string HopOnce(int maxRegTries = 3);
std::string Hop(const std::string& oldPrefix = "", double timeout = 28.0);
bool RepairLeak();

}  // namespace warp
}  // namespace ch
