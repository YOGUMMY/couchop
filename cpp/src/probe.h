// Test a new IP in couchhop's own hidden chat before sending 'continue' to your chats.
// Mirrors OpenHop's ip_probe: a small message goes to an archived test chat through the
// local proxy. An answer means the address works; provider.free-limit means it is spent;
// anything else (or no answer in time) is unknown and the guard sends 'continue' anyway.
#pragma once
#include "common.h"

#include <string>
#include <utility>
#include <vector>

namespace ch {
namespace probe {

constexpr double kWaitSeconds = 45.0;
constexpr int kMaxMessages = 40;
constexpr double kSameBackSeconds = 5.0;

extern const char* const kWorks;
extern const char* const kSpent;
extern const char* const kUnknown;

// Archived test chats used lately (their limit errors in opencode.log are not the user's).
std::vector<std::string> TestChats();
// When the address from the last spent probe gets its free messages back (epoch seconds, 0 = unknown).
double LastBackAt();
// Send the test message through the new IP. Returns (works|spent|unknown, plain-words note).
std::pair<std::string, std::string> CheckIp(const std::string& model, const std::string& ip, double wait, int port);

}  // namespace probe
}  // namespace ch
