// Windowed entry point for couchhop.exe: no args opens the control window, any other args run the CLI.
#include "cli.h"
#include "common.h"
#include "ui.h"

#include <winsock2.h>
#include <cstdio>

int WINAPI WinMain(HINSTANCE, HINSTANCE, LPSTR, int) {
    WSADATA wsa{};
    WSAStartup(MAKEWORD(2, 2), &wsa);
    ch::Config::initFromEnv();
    auto args = ch::GetArgsUtf8();
    int rc = 0;
    if (args.size() <= 1) {
        rc = ch::ui::RunUi();
    } else if (AttachConsole(ATTACH_PARENT_PROCESS)) {
        FILE* f = nullptr;
        freopen_s(&f, "CONOUT$", "w", stdout);
        freopen_s(&f, "CONOUT$", "w", stderr);
        rc = ch::RunCli(true);
        fflush(stdout);
        FreeConsole();
    } else {
        rc = ch::RunCli(false);
    }
    WSACleanup();
    return rc;
}
