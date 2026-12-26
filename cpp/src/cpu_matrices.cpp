// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include "cpu_matrices.h"

#include <algorithm>
#include <cctype>
#include <fstream>
#include <iostream>
#include <set>
#include <sstream>
#include <stdexcept>

#include "gaia/types.h"  // getEnvVar
#include "path_utils.h"
#include "text_util.h"

namespace gaia {
namespace fs = std::filesystem;
namespace {

constexpr std::uint64_t kMaxItems = 1ull << 20, kMaxText = 1ull << 26;
constexpr std::uint32_t kF16 = 1, kBf16 = 30, kString = 8, kArray = 9;

class Header {
public:
    explicit Header(const fs::path& path) : in_(path, std::ios::binary) {
        if (!in_) throw std::runtime_error("it can't be opened");
    }
    std::string bytes(std::uint64_t n) {
        std::string out(static_cast<size_t>(n), '\0');
        if (!in_.read(out.data(), static_cast<std::streamsize>(n))) throw std::runtime_error("the file ends inside its header");
        return out;
    }
    std::uint64_t number(int size) {
        const std::string raw = bytes(static_cast<std::uint64_t>(size));
        std::uint64_t n = 0;
        for (int i = size; i-- > 0;) n = n << 8 | static_cast<unsigned char>(raw[static_cast<size_t>(i)]);
        return n;
    }
    std::uint64_t count(std::uint64_t limit) {
        const std::uint64_t n = number(8);
        if (n > limit) throw std::runtime_error("a count of " + std::to_string(n) + " in its header");
        return n;
    }
    std::string text() { return bytes(count(kMaxText)); }
    void skip(std::uint64_t n) { in_.seekg(static_cast<std::streamoff>(n), std::ios::cur); }
    void skipValue(std::uint64_t kind) {
        if (kind == kString) return skip(count(kMaxText));
        if (kind != kArray) return skip(sizeOf(kind));
        const std::uint64_t item = number(4), n = count(kMaxText);
        if (item != kString) return skip(sizeOf(item) * n);
        for (std::uint64_t i = 0; i < n; ++i) skip(count(kMaxText));
    }

private:
    static std::uint64_t sizeOf(std::uint64_t kind) {
        static constexpr int kBytes[] = {1, 1, 2, 2, 4, 4, 4, 1, 0, 0, 8, 8, 8};
        if (kind >= std::size(kBytes) || kBytes[kind] == 0) {
            throw std::runtime_error("a value of type " + std::to_string(kind) + " in its header");
        }
        return static_cast<std::uint64_t>(kBytes[kind]);
    }
    std::ifstream in_;
};

fs::path hubFolder(const std::string& modelsDir) {
    if (!modelsDir.empty() && modelsDir != "auto") return fs::u8path(modelsDir);
    if (const std::string cache = getEnvVar("HF_HUB_CACHE"); !cache.empty()) return fs::u8path(cache);
    if (const std::string home = getEnvVar("HF_HOME"); !home.empty()) return fs::u8path(home) / "hub";
    return fs::u8path(paths::homeDir()) / ".cache" / "huggingface" / "hub";
}

bool endsWith(const std::string& s, const std::string& end) {
    return s.size() >= end.size() && s.compare(s.size() - end.size(), end.size(), end) == 0;
}

// "blk.12.ssm_alpha.weight" -> "ssm_alpha.weight": every layer has its own copy.
std::string withoutLayer(const std::string& name) {
    if (name.rfind("blk.", 0) != 0) return name;
    const size_t end = name.find('.', 4);
    if (end == std::string::npos || end == 4 ||
        !std::all_of(name.begin() + 4, name.begin() + static_cast<std::ptrdiff_t>(end),
                     [](unsigned char c) { return std::isdigit(c); })) {
        return name;
    }
    return name.substr(end + 1);
}

}  // namespace

std::map<std::string, std::uint64_t> tensorSizes(const fs::path& gguf) {
    Header in(gguf);
    if (in.bytes(4) != "GGUF") throw std::runtime_error("it is not a GGUF file");
    in.number(4);
    const std::uint64_t tensors = in.count(kMaxItems), values = in.count(kMaxItems);
    for (std::uint64_t i = 0; i < values; ++i) {
        in.text();
        in.skipValue(in.number(4));
    }
    std::map<std::string, std::uint64_t> found;
    for (std::uint64_t i = 0; i < tensors; ++i) {
        const std::string name = in.text();
        const std::uint64_t dims = in.number(4);
        if (dims > 8) throw std::runtime_error("a tensor of " + std::to_string(dims) + " dimensions in its header");
        std::uint64_t bytes = 2;
        int sides = 0;
        for (std::uint64_t d = 0; d < dims; ++d) {
            const std::uint64_t n = in.number(8);
            bytes *= n;
            sides += n > 1 ? 1 : 0;
        }
        const std::uint64_t kind = in.number(4);
        in.number(8);
        found[name] = (kind == kF16 || kind == kBf16) && sides > 1 ? bytes : 0;
    }
    return found;
}

std::vector<fs::path> modelFiles(const std::string& checkpoint, const std::string& modelsDir) {
    std::error_code ec;
    if (endsWith(detail::lowerAscii(checkpoint), ".gguf") && fs::is_regular_file(fs::u8path(checkpoint), ec)) {
        return {fs::u8path(checkpoint)};
    }
    const size_t colon = checkpoint.find(':');
    std::string repo = checkpoint.substr(0, colon);
    const std::string wanted = colon == std::string::npos ? "" : detail::lowerAscii(checkpoint.substr(colon + 1));
    for (size_t at = 0; (at = repo.find('/', at)) != std::string::npos; at += 2) repo.replace(at, 1, "--");
    const fs::path snapshots = hubFolder(modelsDir) / fs::u8path("models--" + repo) / "snapshots";
    std::vector<fs::path> files;
    ec.clear();
    for (fs::recursive_directory_iterator it(snapshots, ec), end; !ec && it != end; it.increment(ec)) {
        const std::string name = detail::lowerAscii(it->path().filename().u8string());
        const std::string inside = detail::lowerAscii(it->path().lexically_relative(snapshots).generic_u8string());
        if (endsWith(name, ".gguf") && name.rfind("mmproj", 0) != 0 && inside.find(wanted) != std::string::npos) {
            files.push_back(it->path());
        }
    }
    std::sort(files.begin(), files.end());
    return files;
}

std::vector<std::string> cpuPlacements(const std::vector<fs::path>& files) {
    std::map<std::string, std::uint64_t> sizes;
    for (const auto& file : files) sizes.merge(tensorSizes(file));
    std::uint64_t total = 0;
    std::set<std::string> names;
    for (const auto& [name, bytes] : sizes) {
        total += bytes;
        if (bytes == 0 || !endsWith(name, ".weight")) continue;
        // Every layer has its own copy; llama.cpp matches any part of a name.
        const std::string kind = withoutLayer(name);
        const bool alike = std::all_of(sizes.begin(), sizes.end(), [&](const auto& other) {
            return other.second > 0 || other.first.find(kind) == std::string::npos;
        });
        names.insert((alike ? kind : name) + "=CPU");
    }
    if (total > kMaxCpuMatrixBytes) {
        std::cerr << "[Lemonade] The model's 16-bit matrices take " << (total >> 20) << " MB, so they stay on the GPU."
                  << std::endl;
        return {};
    }
    return {names.begin(), names.end()};
}

std::string withCpuMatrices(const std::string& args, const std::vector<std::string>& placements) {
    if (placements.empty()) return args;
    std::string extra;
    for (const auto& placement : placements) extra += (extra.empty() ? "" : ",") + placement;
    std::istringstream in(args);
    std::string out, previous;
    bool added = false;
    for (std::string word; in >> word; previous = word) {
        if (!added && previous == "--override-tensor") {
            word += "," + extra;
            added = true;
        }
        out += (out.empty() ? "" : " ") + word;
    }
    if (!added) out += (out.empty() ? "" : " ") + ("--override-tensor " + extra);
    return out;
}

std::string withoutCpuMatrices(const std::string& args) {
    std::istringstream in(args);
    std::string out;
    for (std::string word; in >> word;) {
        if (word == "--override-tensor" && in >> word) {
            std::istringstream entries(word);
            std::string kept;
            for (std::string entry; std::getline(entries, entry, ',');) {
                if (!endsWith(entry, ".weight=CPU")) kept += (kept.empty() ? "" : ",") + entry;
            }
            if (kept.empty()) continue;
            word = "--override-tensor " + kept;
        }
        out += (out.empty() ? "" : " ") + word;
    }
    return out;
}

}  // namespace gaia
