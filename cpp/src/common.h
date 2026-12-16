// Shared Windows helpers for couchhop (C++ port). Winsock headers come first.
#pragma once
#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <winsock2.h>
#include <ws2tcpip.h>
#include <windows.h>

#include <atomic>
#include <cstdint>
#include <functional>
#include <map>
#include <set>
#include <string>
#include <vector>

namespace ch {

struct Config {
    static constexpr const char* kVersion = "1.5";
    static constexpr int kWarpProxyPort = 40000;
    static int g_proxyPort;

    static void initFromEnv();
    static int proxyPort() { return g_proxyPort; }
    static void setProxyPort(int port) { g_proxyPort = port; }

    static std::wstring homeDir();
    static std::wstring stateDir();
    static std::wstring guardDir();
    static std::wstring logDir();
    static std::wstring continueDir();
    static std::wstring logFile();
    static std::wstring heartbeatFile();
    static std::wstring guardStateFile();
    static std::wstring epochFile();
    static std::wstring pauseFile();
    static std::wstring quitFile();
    static std::wstring warpLeakFile();
    static std::wstring probeStateFile();
    static std::wstring probeDir();
    static std::wstring probeLogFile();
    static std::wstring resumeResultFile();
    static std::wstring kickFile();
    static std::wstring rescueFile();
    static std::wstring opencodeDir();
    static std::wstring opencodeLog();
    static std::wstring opencodeConfigDir();
    static std::wstring exeDir();
};

std::string WideToUtf8(const std::wstring& w);
std::wstring Utf8ToWide(const std::string& s);
std::string Trim(const std::string& s);
std::string Lower(std::string s);
bool StartsWith(const std::string& s, const std::string& prefix);
bool EndsWith(const std::string& s, const std::string& suffix);
std::vector<std::string> Split(const std::string& s, char delim);
std::string Join(const std::vector<std::string>& parts, const std::string& sep);
std::string ReplaceAll(std::string s, const std::string& from, const std::string& to);
std::vector<std::string> SplitLines(const std::string& text);

void EnsureDirs();
void AppendLog(const std::wstring& path, const std::string& message, size_t maxBytes = 1000000);
bool FileExists(const std::wstring& path);
bool DirExists(const std::wstring& path);
bool ReadFileBytes(const std::wstring& path, std::string& out);
bool WriteFileBytes(const std::wstring& path, const std::string& data);
bool WriteFileAtomic(const std::wstring& path, const std::string& data);
bool RemoveFile(const std::wstring& path);
void RemoveFileQuiet(const std::wstring& path);
std::wstring JoinPath(const std::wstring& a, const std::wstring& b);
std::wstring ParentDir(const std::wstring& path);
std::wstring FileName(const std::wstring& path);
int64_t FileSize(const std::wstring& path);
double FileMtime(const std::wstring& path);
bool MakeDirs(const std::wstring& path);

std::wstring EnvGetW(const wchar_t* name);
std::string EnvGetA(const char* name);
std::wstring UserProfile();
std::wstring LocalAppData();
std::wstring RoamingAppData();

std::wstring QuoteArg(const std::wstring& arg);
std::wstring BuildCommandLine(const std::vector<std::wstring>& args);
bool RunHiddenArgs(const std::vector<std::wstring>& args, int timeoutMs, std::string* output, DWORD* exitCode);
bool SpawnDetached(const std::vector<std::wstring>& args, const std::wstring& cwd);
bool PortOpen(int port, int timeoutMs = 600);
bool ConnectWithTimeout(SOCKET s, const sockaddr* addr, int addrLen, int timeoutMs);
bool SendAll(SOCKET s, const char* data, size_t len);
bool RecvExact(SOCKET s, char* data, size_t len);
void CloseSocket(SOCKET s);

bool AcquireSingleInstance();
bool IsRunning();
void WriteHeartbeat(bool proxyUp = false, int port = 0, const std::string& proxyError = "");
double HeartbeatAge(bool* known);
void WritePause(double seconds, const std::string& reason);
void ClearPause();
double PauseRemaining();
bool IsPaused();
void BumpEpoch();
int64_t ReadEpoch();
std::string FormatAge(double seconds, bool known);
std::string TodayKey();
std::string UtcDayKey();
std::string UtcNowStamp();
double NextFreeReset(double nowSec);
bool FindOnPath(const std::wstring& exeName, std::wstring& outPath);
int64_t NowMs();
double NowSeconds();
int64_t UnixNanos();
void SleepMs(int ms);
void SleepSeconds(double seconds);

extern std::atomic<bool> g_consoleMode;
void ConsoleOut(const std::string& line);

std::vector<std::string> GetArgsUtf8();

}  // namespace ch
