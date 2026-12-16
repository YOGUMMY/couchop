// Tiny JSON model/parser/serializer for state files and warp-cli output.
#pragma once
#include <string>
#include <utility>
#include <vector>

namespace ch {

struct Json {
    enum Type { Null, Bool, Number, String, Array, Object };
    Type type = Null;
    bool b = false;
    double num = 0.0;
    std::string str;
    std::vector<Json> arr;
    std::vector<std::pair<std::string, Json>> obj;

    static Json makeNull() { return Json(); }
    static Json boolean(bool v) {
        Json j;
        j.type = Bool;
        j.b = v;
        return j;
    }
    static Json number(double v) {
        Json j;
        j.type = Number;
        j.num = v;
        return j;
    }
    static Json string(const std::string& v) {
        Json j;
        j.type = String;
        j.str = v;
        return j;
    }
    static Json array() {
        Json j;
        j.type = Array;
        return j;
    }
    static Json object() {
        Json j;
        j.type = Object;
        return j;
    }

    bool isObject() const { return type == Object; }
    bool isArray() const { return type == Array; }
    bool isNumber() const { return type == Number; }
    bool isString() const { return type == String; }

    const Json* find(const std::string& key) const {
        if (type != Object) return nullptr;
        for (const auto& kv : obj) {
            if (kv.first == key) return &kv.second;
        }
        return nullptr;
    }
    Json* find(const std::string& key) {
        if (type != Object) return nullptr;
        for (auto& kv : obj) {
            if (kv.first == key) return &kv.second;
        }
        return nullptr;
    }
    void set(const std::string& key, Json value) {
        if (type != Object) {
            type = Object;
            obj.clear();
        }
        for (auto& kv : obj) {
            if (kv.first == key) {
                kv.second = std::move(value);
                return;
            }
        }
        obj.emplace_back(key, std::move(value));
    }
    void erase(const std::string& key) {
        if (type != Object) return;
        obj.erase(std::remove_if(obj.begin(), obj.end(),
                                 [&](const std::pair<std::string, Json>& kv) { return kv.first == key; }),
                  obj.end());
    }
    void push(Json value) {
        if (type != Array) {
            type = Array;
            arr.clear();
        }
        arr.push_back(std::move(value));
    }
    double asNumber(double def = 0.0) const {
        if (type == Number) return num;
        if (type == String) {
            try {
                return std::stod(str);
            } catch (...) {
                return def;
            }
        }
        return def;
    }
    int64_t asInt(int64_t def = 0) const {
        if (type == Number) return (int64_t)num;
        if (type == String) {
            try {
                return std::stoll(str);
            } catch (...) {
                return def;
            }
        }
        return def;
    }
    std::string asString(const std::string& def = "") const {
        if (type == String) return str;
        if (type == Number) {
            char buf[64];
            if (num == (double)(int64_t)num) snprintf(buf, sizeof(buf), "%lld", (long long)(int64_t)num);
            else snprintf(buf, sizeof(buf), "%.17g", num);
            return buf;
        }
        if (type == Bool) return b ? "true" : "false";
        return def;
    }
};

std::string JsonDump(const Json& v, bool pretty = false, int indent = 0);
bool JsonParse(const std::string& text, Json& out);

}  // namespace ch
