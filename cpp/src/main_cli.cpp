// Console entry point for couchhop-cli.exe.
#include "cli.h"
#include "common.h"

#include <winsock2.h>

int main() {
    WSADATA wsa{};
    WSAStartup(MAKEWORD(2, 2), &wsa);
    ch::Config::initFromEnv();
    int rc = ch::RunCli(true);
    WSACleanup();
    return rc;
}
