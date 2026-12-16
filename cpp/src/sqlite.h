// Minimal SQLite wrapper backed by Windows' built-in winsqlite3.dll (no external dependency).
#pragma once
#include "common.h"

#include <string>

struct sqlite3;
struct sqlite3_stmt;

namespace ch {
namespace sq {

struct Db {
    sqlite3* handle = nullptr;
    ~Db();
    bool Open(const std::string& utf8Path, bool readonly);
    void Close();
    bool Exec(const char* sql);
    int Changes();
};

class Stmt {
public:
    Stmt(Db& db, const char* sql);
    ~Stmt();
    bool Ok() const { return stmt_ != nullptr; }
    bool BindText(int index, const std::string& value);
    bool BindInt64(int index, int64_t value);
    int Step();  // 100 = row, 101 = done, anything else = error
    std::string ColumnText(int col);
    int64_t ColumnInt64(int col);

private:
    sqlite3_stmt* stmt_ = nullptr;
};

constexpr int kRow = 100;
constexpr int kDone = 101;

}  // namespace sq
}  // namespace ch
