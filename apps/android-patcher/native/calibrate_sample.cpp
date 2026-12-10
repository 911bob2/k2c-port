// SPDX-License-Identifier: AGPL-3.0-or-later
//
// What the patcher compiles on the device before a build, to measure how fast this device
// compiles: the time it takes here, set against the time it took on the reference device, scales
// the known amount of work of the whole build into an estimate (Estimate.java, estimate.json).
//
// It is never linked or run. It only has to give the compiler a second or two of the kind of
// work the game's generated C++ gives it: templates to instantiate, inlining, a large function.
#include <algorithm>
#include <functional>
#include <map>
#include <memory>
#include <numeric>
#include <regex>
#include <sstream>
#include <string>
#include <unordered_map>
#include <vector>

namespace calibrate {

template <typename Key, typename Value>
struct Table {
    std::map<Key, std::vector<Value>> ordered;
    std::unordered_map<Key, std::shared_ptr<Value>> hashed;

    void add(const Key &key, const Value &value) {
        ordered[key].push_back(value);
        hashed[key] = std::make_shared<Value>(value);
    }

    template <typename Function>
    Value fold(Value start, Function function) const {
        for (const auto &entry : ordered) {
            start = std::accumulate(entry.second.begin(), entry.second.end(), start, function);
        }
        return start;
    }

    std::vector<Key> keys() const {
        std::vector<Key> out;
        for (const auto &entry : hashed) {
            out.push_back(entry.first);
        }
        std::sort(out.begin(), out.end());
        return out;
    }
};

template <typename Number>
Number work(Number seed) {
    Table<std::string, Number> by_name;
    Table<Number, Number> by_number;
    std::ostringstream text;
    for (int i = 0; i < 64; ++i) {
        text.str("");
        text << "item-" << i << '-' << seed;
        by_name.add(text.str(), static_cast<Number>(seed + i));
        by_number.add(static_cast<Number>(i % 7), static_cast<Number>(seed * i));
    }
    std::function<Number(Number, Number)> plus = [](Number a, Number b) { return static_cast<Number>(a + b); };
    Number total = by_name.fold(seed, plus) + by_number.fold(seed, std::plus<Number>());
    for (const auto &key : by_name.keys()) {
        total = static_cast<Number>(total + static_cast<Number>(key.size()));
    }
    return total;
}

long long words(const std::string &text) {
    static const std::regex word("([A-Za-z]+)-([0-9]+)(?:-([0-9.]+))?");
    static const std::wregex wide(L"(\\w+)\\s*=\\s*(\\d+)");
    long long count = 0;
    for (std::sregex_iterator it(text.begin(), text.end(), word), end; it != end; ++it) {
        count += static_cast<long long>((*it)[1].length()) + std::stoll((*it)[2].str());
    }
    std::wstring copy(text.begin(), text.end());
    std::wsmatch match;
    if (std::regex_search(copy, match, wide)) {
        count += static_cast<long long>(match[2].length());
    }
    return count;
}

}  // namespace calibrate

long long k2c_calibrate(long long seed) {
    long long total = 0;
    total += calibrate::work<short>(static_cast<short>(seed));
    total += calibrate::work<int>(static_cast<int>(seed));
    total += calibrate::work<long long>(seed);
    total += static_cast<long long>(calibrate::work<float>(static_cast<float>(seed)));
    total += static_cast<long long>(calibrate::work<double>(static_cast<double>(seed)));
    total += calibrate::work<unsigned>(static_cast<unsigned>(seed));
    total += calibrate::work<unsigned long long>(static_cast<unsigned long long>(seed));
    total += calibrate::words("item-1-2.5 item-22 other = 7");
    return total;
}
