// Minimal native Win32 control window for couchhop (custom-drawn dark panel, no toolkit).
#include "ui.h"

#include "common.h"
#include "service.h"
#include "warp.h"

#include <shobjidl.h>

#include <algorithm>
#include <cstdio>
#include <functional>
#include <memory>
#include <thread>
#include <vector>

namespace ch {
namespace ui {

namespace {

constexpr UINT WM_APP_SNAP = WM_APP + 1;
constexpr UINT WM_APP_DONE = WM_APP + 2;
constexpr UINT WM_APP_CLOSE = WM_APP + 3;

constexpr int ID_BTN_NEW = 101;
constexpr int ID_BTN_FIX = 102;
constexpr int ID_BTN_WIRE = 103;
constexpr int ID_BTN_QUIT = 104;

constexpr COLORREF C_BG = RGB(0x10, 0x12, 0x14);
constexpr COLORREF C_CARD = RGB(0x19, 0x1c, 0x20);
constexpr COLORREF C_BORDER = RGB(0x26, 0x2b, 0x31);
constexpr COLORREF C_FG = RGB(0xe9, 0xe7, 0xe1);
constexpr COLORREF C_MUTED = RGB(0x8b, 0x92, 0x9c);
constexpr COLORREF C_BTN = RGB(0x22, 0x26, 0x2b);
constexpr COLORREF C_BTN_HOT = RGB(0x2c, 0x32, 0x38);
constexpr COLORREF C_BTN_DIS = RGB(0x1a, 0x1d, 0x21);
constexpr COLORREF C_DIS_FG = RGB(0x5b, 0x62, 0x6c);
constexpr COLORREF C_GREEN = RGB(0x4a, 0xde, 0x80);
constexpr COLORREF C_AMBER = RGB(0xfb, 0xbf, 0x24);
constexpr COLORREF C_RED = RGB(0xf8, 0x71, 0x71);

struct UiApp {
    HWND hwnd = nullptr;
    int dpi = 96;
    HFONT fTitle = nullptr;
    HFONT fSmall = nullptr;
    HFONT fBody = nullptr;
    HFONT fState = nullptr;
    HBRUSH brBg = nullptr;
    HBRUSH brCard = nullptr;
    HBRUSH brBorder = nullptr;
    HBRUSH brGreen = nullptr;
    HBRUSH brAmber = nullptr;
    HBRUSH brRed = nullptr;
    HBRUSH brBtn = nullptr;
    HBRUSH brBtnHot = nullptr;
    HBRUSH brBtnDis = nullptr;
    HWND buttons[4] = {nullptr, nullptr, nullptr, nullptr};
    bool hasSnap = false;
    service::Snapshot snap;
    service::Color color = service::Color::Red;
    std::string stateLabel = "starting...";
    std::string note;
    bool noteErr = false;
    bool busy = false;
};

int Px(const UiApp& app, int value) {
    return MulDiv(value, app.dpi, 96);
}

std::string AgeText(const service::Snapshot& snap) {
    return snap.hasLastHop ? FormatAge(snap.lastHopAge, true) : "never";
}

std::vector<std::string> BuildLines(const UiApp& app) {
    const std::string dot = "  \xC2\xB7  ";
    if (!app.hasSnap) {
        return {
            "WARP  checking...",
            "Exit  -",
            "Guard  -",
            "Proxy  127.0.0.1:" + std::to_string(Config::proxyPort()) + "  checking...",
        };
    }
    const service::Snapshot& s = app.snap;
    std::string warpLine = "WARP  " + (s.warpStatus.empty() ? std::string("unavailable") : s.warpStatus);
    if (s.warpConnected) {
        warpLine += dot + s.operationMode + "/" + s.tunnelProtocol + " :" + s.warpProxyPort;
    }
    std::string exitLine = "Exit  -";
    if (!s.exitIp.empty()) {
        exitLine = "Exit  " + s.exitIp + dot + "/64 " + warp::NormalizePrefix(s.exitIp) + dot + "warp=" +
                   (s.warpFlag.empty() ? std::string("?") : s.warpFlag);
    }
    std::string guardLine = "Guard  " + std::to_string(s.dayHops) + " hops today (" + std::to_string(s.hops) +
                            " total)" + dot + "last hop " + AgeText(s) + dot + "waiting " + std::to_string(s.pending);
    if (s.backoffRemaining > 0.0) {
        guardLine += dot + "paused " + std::to_string(std::max(1, (int)(s.backoffRemaining / 60.0) + 1)) + "m";
    } else if (s.waitingForBack) {
        guardLine += dot + "waiting for free messages " + std::to_string((int)s.waitBackRemaining) + "s";
    }
    std::string proxyLine = "Proxy  127.0.0.1:" + std::to_string(s.port) + " " + (s.proxyUp ? "up" : "down") + dot +
                            "OpenCode service " + (s.wiredTo == s.expectedProxy ? "wired" : "not wired");
    return {warpLine, exitLine, guardLine, proxyLine};
}

void EnableButtons(UiApp& app, bool enabled) {
    for (HWND btn : app.buttons) {
        if (!btn) continue;
        EnableWindow(btn, enabled ? TRUE : FALSE);
        InvalidateRect(btn, nullptr, TRUE);
    }
}

void StartWork(UiApp& app, const std::string& label, std::function<std::pair<std::string, bool>()> work) {
    if (app.busy) return;
    app.busy = true;
    app.note = label + "...";
    app.noteErr = false;
    EnableButtons(app, false);
    InvalidateRect(app.hwnd, nullptr, TRUE);
    HWND hwnd = app.hwnd;
    std::thread([hwnd, work = std::move(work)]() {
        std::string text;
        bool ok = false;
        try {
            auto result = work();
            text = result.first;
            ok = result.second;
        } catch (const std::exception& exc) {
            text = std::string("failed: ") + exc.what();
        } catch (...) {
            text = "failed";
        }
        PostMessageW(hwnd, WM_APP_DONE, ok ? 1 : 0, (LPARAM)new std::string(text));
    }).detach();
}

void PaintWindow(UiApp& app, HDC target) {
    RECT client;
    GetClientRect(app.hwnd, &client);
    HDC mem = CreateCompatibleDC(target);
    HBITMAP bmp = CreateCompatibleBitmap(target, client.right, client.bottom);
    HGDIOBJ oldBmp = SelectObject(mem, bmp);
    FillRect(mem, &client, app.brBg);
    SetBkMode(mem, TRANSPARENT);

    SelectObject(mem, app.fTitle);
    SetTextColor(mem, C_FG);
    RECT rcTitle{Px(app, 22), Px(app, 14), Px(app, 320), Px(app, 52)};
    DrawTextW(mem, L"couchhop", -1, &rcTitle, DT_LEFT | DT_VCENTER | DT_SINGLELINE);

    SelectObject(mem, app.fSmall);
    SetTextColor(mem, C_MUTED);
    RECT rcVer{Px(app, 22), Px(app, 14), client.right - Px(app, 24), Px(app, 52)};
    std::wstring version = Utf8ToWide(std::string("v") + Config::kVersion);
    DrawTextW(mem, version.c_str(), -1, &rcVer, DT_RIGHT | DT_VCENTER | DT_SINGLELINE);

    RECT card{Px(app, 22), Px(app, 58), Px(app, 22 + 476), Px(app, 58 + 176)};
    FillRect(mem, &card, app.brCard);
    FrameRect(mem, &card, app.brBorder);

    HBRUSH dotBrush = app.color == service::Color::Green ? app.brGreen
                      : app.color == service::Color::Amber ? app.brAmber
                                                           : app.brRed;
    HBRUSH oldBrush = (HBRUSH)SelectObject(mem, dotBrush);
    HPEN oldPen = (HPEN)SelectObject(mem, GetStockObject(NULL_PEN));
    Ellipse(mem, card.left + Px(app, 16), card.top + Px(app, 17), card.left + Px(app, 30), card.top + Px(app, 31));
    SelectObject(mem, oldBrush);
    SelectObject(mem, oldPen);

    SelectObject(mem, app.fState);
    SetTextColor(mem, C_FG);
    RECT rcState{card.left + Px(app, 40), card.top + Px(app, 10), card.right - Px(app, 16), card.top + Px(app, 40)};
    std::wstring stateText = Utf8ToWide(app.stateLabel);
    DrawTextW(mem, stateText.c_str(), -1, &rcState, DT_LEFT | DT_VCENTER | DT_SINGLELINE | DT_END_ELLIPSIS);

    SelectObject(mem, app.fBody);
    SetTextColor(mem, C_MUTED);
    auto lines = BuildLines(app);
    for (int i = 0; i < 4 && i < (int)lines.size(); i++) {
        RECT rc{card.left + Px(app, 16), card.top + Px(app, 50 + i * 25), card.right - Px(app, 12),
                card.top + Px(app, 50 + i * 25 + 22)};
        std::wstring text = Utf8ToWide(lines[(size_t)i]);
        DrawTextW(mem, text.c_str(), -1, &rc, DT_LEFT | DT_VCENTER | DT_SINGLELINE | DT_END_ELLIPSIS);
    }

    SelectObject(mem, app.fSmall);
    SetTextColor(mem, app.noteErr ? C_RED : C_MUTED);
    RECT rcNote{Px(app, 24), Px(app, 244), client.right - Px(app, 22), Px(app, 262)};
    std::wstring note = Utf8ToWide(app.note);
    DrawTextW(mem, note.c_str(), -1, &rcNote, DT_LEFT | DT_VCENTER | DT_SINGLELINE | DT_END_ELLIPSIS);

    BitBlt(target, 0, 0, client.right, client.bottom, mem, 0, 0, SRCCOPY);
    SelectObject(mem, oldBmp);
    DeleteObject(bmp);
    DeleteDC(mem);
}

void DrawButton(UiApp& app, const DRAWITEMSTRUCT* dis) {
    bool disabled = (dis->itemState & ODS_DISABLED) != 0;
    bool pressed = (dis->itemState & ODS_SELECTED) != 0;
    HBRUSH brush = disabled ? app.brBtnDis : (pressed ? app.brBtnHot : app.brBtn);
    FillRect(dis->hDC, &dis->rcItem, brush);
    wchar_t text[128] = {};
    GetWindowTextW(dis->hwndItem, text, 127);
    HGDIOBJ oldFont = SelectObject(dis->hDC, app.fBody);
    SetBkMode(dis->hDC, TRANSPARENT);
    SetTextColor(dis->hDC, disabled ? C_DIS_FG : C_FG);
    RECT rc = dis->rcItem;
    DrawTextW(dis->hDC, text, -1, &rc, DT_CENTER | DT_VCENTER | DT_SINGLELINE);
    SelectObject(dis->hDC, oldFont);
}

void HandleCommand(UiApp& app, int id) {
    switch (id) {
        case ID_BTN_NEW:
            StartWork(app, "getting a new address (this takes a few seconds)", []() -> std::pair<std::string, bool> {
                auto result = service::ManualHop();
                if (result.second.empty()) return {"no fresh address - see logs", false};
                return {"new address: " + result.second, true};
            });
            break;
        case ID_BTN_FIX:
            StartWork(app, "fixing", []() -> std::pair<std::string, bool> {
                if (!IsRunning() && !service::SpawnBackground()) {
                    return {"could not start the service - see logs", false};
                }
                if (IsPaused()) return {"a hop is already in progress - hold on", true};
                bool ok = warp::EnsureConnected();
                if (ok) return {"service running, WARP connected", true};
                return {"WARP did not reconnect - see logs", false};
            });
            break;
        case ID_BTN_WIRE:
            StartWork(app, "wiring OpenCode", []() -> std::pair<std::string, bool> {
                auto result = service::Wire(Config::proxyPort());
                return {result.second, result.first};
            });
            break;
        case ID_BTN_QUIT: {
            if (app.busy) break;
            app.busy = true;
            app.note = "stopping...";
            app.noteErr = false;
            EnableButtons(app, false);
            InvalidateRect(app.hwnd, nullptr, TRUE);
            HWND hwnd = app.hwnd;
            std::thread([hwnd]() {
                bool ok = false;
                std::string text;
                try {
                    ok = service::Stop();
                    if (!ok) {
                        text = "could not stop - OpenCode wiring could not be removed; service kept running - see logs";
                    }
                } catch (...) {
                    text = "could not stop the service - see logs";
                }
                if (ok) {
                    PostMessageW(hwnd, WM_APP_CLOSE, 0, 0);
                } else {
                    PostMessageW(hwnd, WM_APP_DONE, 0, (LPARAM)new std::string(text));
                }
            }).detach();
            break;
        }
        default:
            break;
    }
}

LRESULT CALLBACK WndProc(HWND hwnd, UINT msg, WPARAM wParam, LPARAM lParam) {
    UiApp* app = (UiApp*)GetWindowLongPtrW(hwnd, GWLP_USERDATA);
    switch (msg) {
        case WM_NCCREATE: {
            auto* cs = (CREATESTRUCTW*)lParam;
            SetWindowLongPtrW(hwnd, GWLP_USERDATA, (LONG_PTR)cs->lpCreateParams);
            return TRUE;
        }
        case WM_CREATE: {
            if (!app) return -1;
            app->hwnd = hwnd;
            HDC screen = GetDC(nullptr);
            app->dpi = screen ? GetDeviceCaps(screen, LOGPIXELSX) : 96;
            if (screen) ReleaseDC(nullptr, screen);
            auto makeFont = [&](int pt, bool bold) {
                return CreateFontW(-MulDiv(pt, app->dpi, 72), 0, 0, 0, bold ? FW_BOLD : FW_NORMAL, FALSE, FALSE, FALSE,
                                   DEFAULT_CHARSET, OUT_DEFAULT_PRECIS, CLIP_DEFAULT_PRECIS, CLEARTYPE_QUALITY,
                                   DEFAULT_PITCH | FF_DONTCARE, L"Segoe UI");
            };
            app->fTitle = makeFont(16, true);
            app->fState = makeFont(13, true);
            app->fBody = makeFont(10, false);
            app->fSmall = makeFont(9, false);
            app->brBg = CreateSolidBrush(C_BG);
            app->brCard = CreateSolidBrush(C_CARD);
            app->brBorder = CreateSolidBrush(C_BORDER);
            app->brGreen = CreateSolidBrush(C_GREEN);
            app->brAmber = CreateSolidBrush(C_AMBER);
            app->brRed = CreateSolidBrush(C_RED);
            app->brBtn = CreateSolidBrush(C_BTN);
            app->brBtnHot = CreateSolidBrush(C_BTN_HOT);
            app->brBtnDis = CreateSolidBrush(C_BTN_DIS);

            struct BtnSpec {
                int id;
                const wchar_t* text;
                int x;
                int w;
            };
            const BtnSpec specs[4] = {
                {ID_BTN_NEW, L"New IP", 22, 78},
                {ID_BTN_FIX, L"Fix", 108, 58},
                {ID_BTN_WIRE, L"Wire OpenCode", 174, 128},
                {ID_BTN_QUIT, L"Quit", 310, 62},
            };
            HINSTANCE inst = (HINSTANCE)GetWindowLongPtrW(hwnd, GWLP_HINSTANCE);
            for (int i = 0; i < 4; i++) {
                HWND btn = CreateWindowExW(0, L"BUTTON", specs[i].text, WS_CHILD | WS_VISIBLE | BS_OWNERDRAW,
                                           Px(*app, specs[i].x), Px(*app, 272), Px(*app, specs[i].w), Px(*app, 31),
                                           hwnd, (HMENU)(INT_PTR)specs[i].id, inst, nullptr);
                SendMessageW(btn, WM_SETFONT, (WPARAM)app->fBody, TRUE);
                app->buttons[i] = btn;
            }
            HWND target = hwnd;
            std::thread([target]() {
                while (true) {
                    auto* snap = new service::Snapshot(service::TakeSnapshot());
                    if (!PostMessageW(target, WM_APP_SNAP, 0, (LPARAM)snap)) {
                        delete snap;
                        break;
                    }
                    Sleep(2000);
                }
            }).detach();
            StartWork(*app, "starting the service", []() -> std::pair<std::string, bool> {
                bool ok = service::SpawnBackground();
                if (ok) return {"service started", true};
                return {"could not start the service - see logs", false};
            });
            return 0;
        }
        case WM_ERASEBKGND:
            return 1;
        case WM_PAINT: {
            PAINTSTRUCT ps;
            HDC hdc = BeginPaint(hwnd, &ps);
            if (app) PaintWindow(*app, hdc);
            EndPaint(hwnd, &ps);
            return 0;
        }
        case WM_DRAWITEM: {
            if (!app) break;
            const DRAWITEMSTRUCT* dis = (const DRAWITEMSTRUCT*)lParam;
            if (dis && (dis->CtlID >= 101 && dis->CtlID <= 104)) {
                DrawButton(*app, dis);
                return TRUE;
            }
            break;
        }
        case WM_COMMAND: {
            if (!app) break;
            int id = LOWORD(wParam);
            int code = HIWORD(wParam);
            if (code == BN_CLICKED && id >= 101 && id <= 104) {
                HandleCommand(*app, id);
                return 0;
            }
            break;
        }
        case WM_APP_SNAP: {
            if (!app) break;
            auto* snap = (service::Snapshot*)lParam;
            if (snap) {
                app->snap = *snap;
                delete snap;
                app->hasSnap = true;
                auto state = service::ProtectionState(app->snap);
                app->color = state.first;
                app->stateLabel = state.second;
                std::wstring title = L"couchhop - " + Utf8ToWide(state.second);
                SetWindowTextW(hwnd, title.c_str());
                InvalidateRect(hwnd, nullptr, TRUE);
            }
            return 0;
        }
        case WM_APP_DONE: {
            if (!app) break;
            app->busy = false;
            EnableButtons(*app, true);
            auto* text = (std::string*)lParam;
            if (text) {
                app->note = *text;
                delete text;
            }
            app->noteErr = (wParam == 0);
            InvalidateRect(hwnd, nullptr, TRUE);
            return 0;
        }
        case WM_APP_CLOSE:
            DestroyWindow(hwnd);
            return 0;
        case WM_DESTROY: {
            if (app) {
                for (HWND& btn : app->buttons) btn = nullptr;
                HFONT fonts[4] = {app->fTitle, app->fState, app->fBody, app->fSmall};
                for (HFONT f : fonts) {
                    if (f) DeleteObject(f);
                }
                HBRUSH brushes[9] = {app->brBg, app->brCard, app->brBorder, app->brGreen, app->brAmber,
                                     app->brRed, app->brBtn, app->brBtnHot, app->brBtnDis};
                for (HBRUSH b : brushes) {
                    if (b) DeleteObject(b);
                }
                app->fTitle = app->fState = app->fBody = app->fSmall = nullptr;
                app->brBg = app->brCard = app->brBorder = app->brGreen = app->brAmber = nullptr;
                app->brRed = app->brBtn = app->brBtnHot = app->brBtnDis = nullptr;
                app->hwnd = nullptr;
            }
            PostQuitMessage(0);
            return 0;
        }
        default:
            break;
    }
    return DefWindowProcW(hwnd, msg, wParam, lParam);
}

}  // namespace

int RunUi() {
    SetProcessDPIAware();
    SetCurrentProcessExplicitAppUserModelID(L"YOGUMMY.couchhop");
    HINSTANCE inst = GetModuleHandleW(nullptr);
    WNDCLASSEXW wc{};
    wc.cbSize = sizeof(wc);
    wc.lpfnWndProc = WndProc;
    wc.hInstance = inst;
    wc.hIcon = (HICON)LoadImageW(inst, MAKEINTRESOURCEW(1), IMAGE_ICON, GetSystemMetrics(SM_CXICON),
                                 GetSystemMetrics(SM_CYICON), 0);
    if (!wc.hIcon) wc.hIcon = LoadIconW(nullptr, MAKEINTRESOURCEW(32512));
    wc.hIconSm = (HICON)LoadImageW(inst, MAKEINTRESOURCEW(1), IMAGE_ICON, GetSystemMetrics(SM_CXSMICON),
                                   GetSystemMetrics(SM_CYSMICON), 0);
    if (!wc.hIconSm) wc.hIconSm = LoadIconW(nullptr, MAKEINTRESOURCEW(32512));
    wc.hCursor = LoadCursorW(nullptr, MAKEINTRESOURCEW(32512));
    wc.hbrBackground = nullptr;
    wc.lpszClassName = L"CouchhopUiWindow";
    if (!RegisterClassExW(&wc)) return 1;

    HDC screen = GetDC(nullptr);
    int dpi = screen ? GetDeviceCaps(screen, LOGPIXELSX) : 96;
    if (screen) ReleaseDC(nullptr, screen);
    DWORD style = WS_OVERLAPPED | WS_CAPTION | WS_SYSMENU | WS_MINIMIZEBOX | WS_CLIPCHILDREN;
    RECT rc{0, 0, MulDiv(520, dpi, 96), MulDiv(330, dpi, 96)};
    AdjustWindowRectEx(&rc, style, FALSE, 0);
    int width = rc.right - rc.left;
    int height = rc.bottom - rc.top;
    int x = std::max(0, (GetSystemMetrics(SM_CXSCREEN) - width) / 2);
    int y = std::max(0, (GetSystemMetrics(SM_CYSCREEN) - height) / 2);

    UiApp app;
    HWND hwnd = CreateWindowExW(0, L"CouchhopUiWindow", L"couchhop", style, x, y, width, height,
                                nullptr, nullptr, inst, &app);
    if (!hwnd) return 1;
    ShowWindow(hwnd, SW_SHOWNORMAL);
    UpdateWindow(hwnd);

    MSG msg{};
    while (GetMessageW(&msg, nullptr, 0, 0) > 0) {
        TranslateMessage(&msg);
        DispatchMessageW(&msg);
    }
    return 0;
}

}  // namespace ui
}  // namespace ch
