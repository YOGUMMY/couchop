// Minimal SQLite wrapper backed by Windows' built-in winsqlite3.dll (no external dependency).
#include "sqlite.h"

#include <mutex>

namespace ch {
namespace sq {

namespace {

using fn_open_v2 = int(__cdecl*)(const char*, sqlite3**, int, const char*);
using fn_close = int(__cdecl*)(sqlite3*);
using fn_prepare_v2 = int(__cdecl*)(sqlite3*, const char*, int, sqlite3_stmt**, const char**);
using fn_step = int(__cdecl*)(sqlite3_stmt*);
using fn_finalize = int(__cdecl*)(sqlite3_stmt*);
using fn_bind_text = int(__cdecl*)(sqlite3_stmt*, int, const char*, int, void(__cdecl*)(void*));
using fn_bind_int64 = int(__cdecl*)(sqlite3_stmt*, int, long long);
using fn_column_text = const unsigned char* (__cdecl*)(sqlite3_stmt*, int);
using fn_column_int64 = long long (__cdecl*)(sqlite3_stmt*, int);
using fn_changes = int(__cdecl*)(sqlite3*);
using fn_busy_timeout = int(__cdecl*)(sqlite3*, int);

struct Api {
    fn_open_v2 open_v2 = nullptr;
    fn_close close = nullptr;
    fn_prepare_v2 prepare_v2 = nullptr;
    fn_step step = nullptr;
    fn_finalize finalize = nullptr;
    fn_bind_text bind_text = nullptr;
    fn_bind_int64 bind_int64 = nullptr;
    fn_column_text column_text = nullptr;
    fn_column_int64 column_int64 = nullptr;
    fn_changes changes = nullptr;
    fn_busy_timeout busy_timeout = nullptr;
    bool ok = false;
};

Api& GetApi() {
    static Api api;
    static std::once_flag once;
    std::call_once(once, []() {
        HMODULE mod = LoadLibraryW(L"winsqlite3.dll");
        if (!mod) mod = LoadLibraryW(L"sqlite3.dll");
        if (!mod) return;
        api.open_v2 = (fn_open_v2)GetProcAddress(mod, "sqlite3_open_v2");
        api.close = (fn_close)GetProcAddress(mod, "sqlite3_close");
        api.prepare_v2 = (fn_prepare_v2)GetProcAddress(mod, "sqlite3_prepare_v2");
        api.step = (fn_step)GetProcAddress(mod, "sqlite3_step");
        api.finalize = (fn_finalize)GetProcAddress(mod, "sqlite3_finalize");
        api.bind_text = (fn_bind_text)GetProcAddress(mod, "sqlite3_bind_text");
        api.bind_int64 = (fn_bind_int64)GetProcAddress(mod, "sqlite3_bind_int64");
        api.column_text = (fn_column_text)GetProcAddress(mod, "sqlite3_column_text");
        api.column_int64 = (fn_column_int64)GetProcAddress(mod, "sqlite3_column_int64");
        api.changes = (fn_changes)GetProcAddress(mod, "sqlite3_changes");
        api.busy_timeout = (fn_busy_timeout)GetProcAddress(mod, "sqlite3_busy_timeout");
        api.ok = api.open_v2 && api.close && api.prepare_v2 && api.step && api.finalize && api.bind_text &&
                 api.bind_int64 && api.column_text && api.column_int64;
    });
    return api;
}

}  // namespace

Db::~Db() {
    Close();
}

bool Db::Open(const std::string& utf8Path, bool readonly) {
    Close();
    Api& api = GetApi();
    if (!api.ok) return false;
    int flags = readonly ? 0x00000001 : 0x00000002;  // SQLITE_OPEN_READONLY / READWRITE
    sqlite3* h = nullptr;
    int rc = api.open_v2(utf8Path.c_str(), &h, flags, nullptr);
    if (rc != 0) {
        if (h) api.close(h);
        return false;
    }
    handle = h;
    if (api.busy_timeout) api.busy_timeout(handle, 3000);
    return true;
}

void Db::Close() {
    if (handle) {
        Api& api = GetApi();
        if (api.close) api.close(handle);
        handle = nullptr;
    }
}

bool Db::Exec(const char* sql) {
    if (!handle) return false;
    Api& api = GetApi();
    sqlite3_stmt* st = nullptr;
    if (api.prepare_v2(handle, sql, -1, &st, nullptr) != 0 || !st) {
        if (st) api.finalize(st);
        return false;
    }
    int rc = api.step(st);
    api.finalize(st);
    return rc == kDone || rc == kRow;
}

int Db::Changes() {
    if (!handle) return 0;
    Api& api = GetApi();
    return api.changes ? api.changes(handle) : 0;
}

Stmt::Stmt(Db& db, const char* sql) {
    if (!db.handle) return;
    Api& api = GetApi();
    if (!api.prepare_v2) return;
    sqlite3_stmt* st = nullptr;
    if (api.prepare_v2(db.handle, sql, -1, &st, nullptr) == 0) stmt_ = st;
    else if (st) api.finalize(st);
}

Stmt::~Stmt() {
    if (stmt_) {
        Api& api = GetApi();
        if (api.finalize) api.finalize(stmt_);
        stmt_ = nullptr;
    }
}

bool Stmt::BindText(int index, const std::string& value) {
    if (!stmt_) return false;
    Api& api = GetApi();
    auto transient = reinterpret_cast<void(__cdecl*)(void*)>((intptr_t)-1);
    return api.bind_text(stmt_, index, value.c_str(), (int)value.size(), transient) == 0;
}

bool Stmt::BindInt64(int index, int64_t value) {
    if (!stmt_) return false;
    Api& api = GetApi();
    return api.bind_int64(stmt_, index, (long long)value) == 0;
}

int Stmt::Step() {
    if (!stmt_) return 1;
    Api& api = GetApi();
    return api.step(stmt_);
}

std::string Stmt::ColumnText(int col) {
    if (!stmt_) return "";
    Api& api = GetApi();
    const unsigned char* text = api.column_text(stmt_, col);
    if (!text) return "";
    return std::string(reinterpret_cast<const char*>(text));
}

int64_t Stmt::ColumnInt64(int col) {
    if (!stmt_) return 0;
    Api& api = GetApi();
    return (int64_t)api.column_int64(stmt_, col);
}

}  // namespace sq
}  // namespace ch
