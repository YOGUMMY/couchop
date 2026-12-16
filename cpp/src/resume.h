// Send 'continue' to chats that hit the limit, and clear OpenCode Desktop's client-side locks.
#pragma once
#include "common.h"

#include <string>
#include <vector>

namespace ch {
namespace resume {

std::wstring FindOpencodeCli();
int ClearClientLocks();
std::wstring OpencodeDbPath();
std::string SessionDirectory(const std::string& sessionId);
std::string LatestSession();
// 1 = arrived, 0 = not arrived, -1 = unknown (database or session unavailable).
int ContinueArrived(const std::string& sessionId, int64_t sinceMs);
int ResumeSessions(const std::vector<std::string>& sessionIds, int port);

}  // namespace resume
}  // namespace ch
