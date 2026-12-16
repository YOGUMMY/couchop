// Tiny JSON model/parser/serializer for state files and warp-cli output.
#include "json.h"

#include <algorithm>
#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <cstring>

namespace ch {

static void DumpString(const std::string& s, std::string& out) {
    out.push_back('"');
    for (unsigned char c : s) {
        switch (c) {
            case '"': out += "\\\""; break;
            case '\\': out += "\\\\"; break;
            case '\b': out += "\\b"; break;
            case '\f': out += "\\f"; break;
            case '\n': out += "\\n"; break;
            case '\r': out += "\\r"; break;
            case '\t': out += "\\t"; break;
            default:
                if (c < 0x20) {
                    char buf[8];
                    snprintf(buf, sizeof(buf), "\\u%04x", (int)c);
                    out += buf;
                } else {
                    out.push_back((char)c);
                }
        }
    }
    out.push_back('"');
}

static void DumpValue(const Json& v, bool pretty, int indent, std::string& out) {
    auto pad = [&](int n) { out.append((size_t)n, ' '); };
    switch (v.type) {
        case Json::Null: out += "null"; break;
        case Json::Bool: out += v.b ? "true" : "false"; break;
        case Json::Number: {
            char buf[64];
            if (std::isfinite(v.num)) {
                if (v.num == (double)(int64_t)v.num && std::fabs(v.num) < 9e15) {
                    snprintf(buf, sizeof(buf), "%lld", (long long)(int64_t)v.num);
                } else {
                    snprintf(buf, sizeof(buf), "%.17g", v.num);
                }
            } else {
                snprintf(buf, sizeof(buf), "null");
            }
            out += buf;
            break;
        }
        case Json::String: DumpString(v.str, out); break;
        case Json::Array: {
            if (v.arr.empty()) {
                out += "[]";
                break;
            }
            out += "[";
            for (size_t i = 0; i < v.arr.size(); i++) {
                if (i) out += ",";
                if (pretty) {
                    out += "\n";
                    pad(indent + 2);
                }
                DumpValue(v.arr[i], pretty, indent + 2, out);
            }
            if (pretty) {
                out += "\n";
                pad(indent);
            }
            out += "]";
            break;
        }
        case Json::Object: {
            if (v.obj.empty()) {
                out += "{}";
                break;
            }
            out += "{";
            for (size_t i = 0; i < v.obj.size(); i++) {
                if (i) out += ",";
                if (pretty) {
                    out += "\n";
                    pad(indent + 2);
                }
                DumpString(v.obj[i].first, out);
                out += pretty ? ": " : ":";
                DumpValue(v.obj[i].second, pretty, indent + 2, out);
            }
            if (pretty) {
                out += "\n";
                pad(indent);
            }
            out += "}";
            break;
        }
    }
}

std::string JsonDump(const Json& v, bool pretty, int indent) {
    std::string out;
    DumpValue(v, pretty, indent, out);
    return out;
}

namespace {

struct Parser {
    const std::string& s;
    size_t i = 0;
    int depth = 0;

    explicit Parser(const std::string& text) : s(text) {}

    void Ws() {
        while (i < s.size() && (s[i] == ' ' || s[i] == '\t' || s[i] == '\n' || s[i] == '\r')) i++;
    }
    bool Literal(const char* word) {
        size_t n = strlen(word);
        if (s.compare(i, n, word) != 0) return false;
        i += n;
        return true;
    }
    static void AppendUtf8(std::string& out, unsigned cp) {
        if (cp <= 0x7F) {
            out.push_back((char)cp);
        } else if (cp <= 0x7FF) {
            out.push_back((char)(0xC0 | (cp >> 6)));
            out.push_back((char)(0x80 | (cp & 0x3F)));
        } else if (cp <= 0xFFFF) {
            out.push_back((char)(0xE0 | (cp >> 12)));
            out.push_back((char)(0x80 | ((cp >> 6) & 0x3F)));
            out.push_back((char)(0x80 | (cp & 0x3F)));
        } else {
            out.push_back((char)(0xF0 | (cp >> 18)));
            out.push_back((char)(0x80 | ((cp >> 12) & 0x3F)));
            out.push_back((char)(0x80 | ((cp >> 6) & 0x3F)));
            out.push_back((char)(0x80 | (cp & 0x3F)));
        }
    }
    bool Hex4(unsigned& out) {
        if (i + 4 > s.size()) return false;
        out = 0;
        for (int k = 0; k < 4; k++) {
            char c = s[i++];
            out <<= 4;
            if (c >= '0' && c <= '9') out |= (unsigned)(c - '0');
            else if (c >= 'a' && c <= 'f') out |= (unsigned)(c - 'a' + 10);
            else if (c >= 'A' && c <= 'F') out |= (unsigned)(c - 'A' + 10);
            else return false;
        }
        return true;
    }
    bool String(std::string& out) {
        if (i >= s.size() || s[i] != '"') return false;
        i++;
        out.clear();
        while (i < s.size()) {
            char c = s[i++];
            if (c == '"') return true;
            if (c != '\\') {
                out.push_back(c);
                continue;
            }
            if (i >= s.size()) return false;
            char e = s[i++];
            switch (e) {
                case '"': out.push_back('"'); break;
                case '\\': out.push_back('\\'); break;
                case '/': out.push_back('/'); break;
                case 'b': out.push_back('\b'); break;
                case 'f': out.push_back('\f'); break;
                case 'n': out.push_back('\n'); break;
                case 'r': out.push_back('\r'); break;
                case 't': out.push_back('\t'); break;
                case 'u': {
                    unsigned cp = 0;
                    if (!Hex4(cp)) return false;
                    if (cp >= 0xD800 && cp <= 0xDBFF && i + 1 < s.size() && s[i] == '\\' && s[i + 1] == 'u') {
                        i += 2;
                        unsigned low = 0;
                        if (!Hex4(low)) return false;
                        if (low >= 0xDC00 && low <= 0xDFFF) cp = 0x10000 + ((cp - 0xD800) << 10) + (low - 0xDC00);
                    }
                    AppendUtf8(out, cp);
                    break;
                }
                default: return false;
            }
        }
        return false;
    }
    bool Value(Json& out) {
        Ws();
        if (i >= s.size() || depth > 64) return false;
        char c = s[i];
        if (c == '{') {
            i++;
            depth++;
            out = Json::object();
            Ws();
            if (i < s.size() && s[i] == '}') {
                i++;
                depth--;
                return true;
            }
            while (true) {
                Ws();
                std::string key;
                if (!String(key)) return false;
                Ws();
                if (i >= s.size() || s[i] != ':') return false;
                i++;
                Json value;
                if (!Value(value)) return false;
                out.set(key, std::move(value));
                Ws();
                if (i >= s.size()) return false;
                if (s[i] == ',') {
                    i++;
                    continue;
                }
                if (s[i] == '}') {
                    i++;
                    depth--;
                    return true;
                }
                return false;
            }
        }
        if (c == '[') {
            i++;
            depth++;
            out = Json::array();
            Ws();
            if (i < s.size() && s[i] == ']') {
                i++;
                depth--;
                return true;
            }
            while (true) {
                Json value;
                if (!Value(value)) return false;
                out.push(std::move(value));
                Ws();
                if (i >= s.size()) return false;
                if (s[i] == ',') {
                    i++;
                    continue;
                }
                if (s[i] == ']') {
                    i++;
                    depth--;
                    return true;
                }
                return false;
            }
        }
        if (c == '"') {
            std::string v;
            if (!String(v)) return false;
            out = Json::string(v);
            return true;
        }
        if (c == 't') {
            if (!Literal("true")) return false;
            out = Json::boolean(true);
            return true;
        }
        if (c == 'f') {
            if (!Literal("false")) return false;
            out = Json::boolean(false);
            return true;
        }
        if (c == 'n') {
            if (!Literal("null")) return false;
            out = Json::makeNull();
            return true;
        }
        size_t start = i;
        if (i < s.size() && (s[i] == '-' || s[i] == '+')) i++;
        bool digits = false;
        while (i < s.size() && s[i] >= '0' && s[i] <= '9') {
            i++;
            digits = true;
        }
        if (i < s.size() && s[i] == '.') {
            i++;
            while (i < s.size() && s[i] >= '0' && s[i] <= '9') {
                i++;
                digits = true;
            }
        }
        if (digits && i < s.size() && (s[i] == 'e' || s[i] == 'E')) {
            i++;
            if (i < s.size() && (s[i] == '-' || s[i] == '+')) i++;
            while (i < s.size() && s[i] >= '0' && s[i] <= '9') i++;
        }
        if (!digits) return false;
        out = Json::number(std::strtod(s.substr(start, i - start).c_str(), nullptr));
        return true;
    }
};

}  // namespace

bool JsonParse(const std::string& text, Json& out) {
    Parser p(text);
    if (!p.Value(out)) return false;
    p.Ws();
    return p.i == text.size();
}

}  // namespace ch
