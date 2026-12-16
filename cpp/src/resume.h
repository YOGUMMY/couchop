// Send 'continue' to chats that hit the limit, and clear OpenCode Desktop's client-side locks.
#pragma once
#include "common.h"

#include <map>
#include <set>
#include <string>
#include <utility>
#include <vector>

namespace ch {
namespace resume {

struct SessionInfo {
    std::string id;
    std::string directory;
    std::string title;
    bool valid() const { return !id.empty(); }
};

std::wstring FindOpencodeCli();
int ClearClientLocks();
std::wstring OpencodeDbPath();
std::string SessionDirectory(const std::string& sessionId);
std::string LatestSession();
bool LatestSessionInfo(SessionInfo& out);
std::string ModelFromJsonText(const std::string& text);
std::string SessionModel(const std::string& sessionId);
std::set<std::string> ArchivedChats(const std::vector<std::string>& sessionIds);
std::vector<std::string> StuckSessions(double maxAge = 30 * 60.0, double minAge = 0.0, double now = -1.0);
std::map<std::string, std::string> FailedResumes(double maxAge = 15 * 60.0);
// ok: 1 = arrived, 0 = failed, -1 = unknown (saved as null).
void SaveResult(const std::string& sid, int ok, const std::string& reason = "");
std::vector<wchar_t> BuildEnvBlock(const std::vector<std::pair<std::wstring, std::wstring>>& overrides);
void StopStaleContinue(const std::wstring& cli, const std::string& sessionId);
// 1 = arrived, 0 = not arrived, -1 = unknown (database or session unavailable).
int ContinueArrived(const std::string& sessionId, int64_t sinceMs);
int ResumeSessions(const std::vector<std::string>& sessionIds, int port);
// Empty sessionIds = resume the latest non-archived chat (or generic CLI continue).
std::pair<bool, std::string> ResumeActiveSession(const std::vector<std::string>& sessionIds, int port);

}  // namespace resume
}  // namespace ch
