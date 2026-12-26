// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include "cpu_matrices.h"

#include <algorithm>
#include <cctype>
#include <fstream>
#include <iomanip>
#include <iostream>
#include <regex>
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

// Mirrors _weight_set and custom_models.quant_of in the Python client.
const std::regex kShard(R"(-([0-9]{5})-of-([0-9]{5})$)", std::regex::icase);

std::vector<fs::path> weightSet(const fs::path& path) {
    const std::string stem = path.stem().u8string();
    std::smatch shard;
    if (!std::regex_search(stem, shard, kShard)) return {path};
    const int number = std::stoi(shard[1].str());
    const int total = std::stoi(shard[2].str());
    if (number < 1 || number > total) throw std::runtime_error("invalid model shard number");
    std::vector<fs::path> files;
    for (int i = 1; i <= total; ++i) {
        std::ostringstream name;
        name << shard.prefix().str() << '-' << std::setfill('0') << std::setw(5) << i << "-of-" << shard[2].str()
             << path.extension().u8string();
        const auto part = path.parent_path() / fs::u8path(name.str());
        if (!fs::is_regular_file(part)) throw std::runtime_error("incomplete model shards");
        files.push_back(part);
    }
    return files;
}

std::string quantOf(const fs::path& path) {
    const auto stem = std::regex_replace(detail::lowerAscii(path.stem().u8string()), kShard, "");
    static const std::regex quant(
        R"((?:^|[-_.])((?:ud-)?(?:i?q[0-9]+(?:_[a-z0-9]+)*|bf16|f16|f32|mxfp4(?:_moe)?|tq[0-9]_[0-9]))$)");
    std::smatch match;
    return std::regex_search(stem, match, quant) ? match[1].str() : stem;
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
            // Saturate oversized matrix products before the byte count can wrap.
            bytes = n && bytes > kMaxCpuMatrixBytes / n ? kMaxCpuMatrixBytes + 1 : bytes * n;
            sides += n > 1 ? 1 : 0;
        }
        const std::uint64_t kind = in.number(4);
        in.number(8);
        if (!found.emplace(name, (kind == kF16 || kind == kBf16) && sides > 1 ? bytes : 0).second) {
            throw std::runtime_error("duplicate tensor in the model file");
        }
    }
    return found;
}

std::vector<fs::path> modelFiles(const std::string& checkpoint, const std::string& modelsDir) {
    std::error_code ec;
    if (detail::endsWith(detail::lowerAscii(checkpoint), ".gguf") && fs::is_regular_file(fs::u8path(checkpoint), ec)) {
        return weightSet(fs::u8path(checkpoint));
    }
    const size_t colon = checkpoint.find(':');
    std::string repo = checkpoint.substr(0, colon);
    const std::string wanted = colon == std::string::npos ? "" : detail::lowerAscii(checkpoint.substr(colon + 1));
    for (size_t at = 0; (at = repo.find('/', at)) != std::string::npos; at += 2) repo.replace(at, 1, "--");
    const fs::path snapshots = hubFolder(modelsDir) / fs::u8path("models--" + repo) / "snapshots";
    const auto ref = snapshots.parent_path() / "refs" / "main";
    const bool pinned = fs::is_regular_file(ref);
    std::string revision;
    if (pinned) {
        std::ifstream in(ref);
        if (!(in >> revision)) throw std::runtime_error("cannot read the model revision");
    }
    std::vector<fs::path> files;
    if (!fs::is_directory(snapshots)) return files;
    for (const auto& item : fs::recursive_directory_iterator(snapshots)) {
        const auto& path = item.path();
        const auto name = detail::lowerAscii(path.filename().u8string());
        if (!detail::endsWith(name, ".gguf") || !item.is_regular_file()) continue;
        const auto relative = path.lexically_relative(snapshots);
        const auto snapshot = *relative.begin();
        if (relative == snapshot || (pinned && snapshot.u8string() != revision)) continue;
        const auto inside = detail::lowerAscii(relative.lexically_relative(snapshot).generic_u8string());
        if (name.find("mmproj") != std::string::npos || inside.find("imatrix") != std::string::npos) continue;
        if (!wanted.empty() && wanted != inside && wanted != name && wanted != quantOf(path)) continue;
        if (files.empty()) files = weightSet(path);
        else if (!std::binary_search(files.begin(), files.end(), path)) {
            throw std::runtime_error("ambiguous model files in the download cache");
        }
    }
    return files;
}

std::vector<std::string> cpuPlacements(const std::vector<fs::path>& files) {
    std::map<std::string, std::uint64_t> sizes;
    for (const auto& file : files) {
        auto tensors = tensorSizes(file);
        sizes.merge(tensors);
        if (!tensors.empty()) throw std::runtime_error("duplicate tensor across model files");
    }
    std::uint64_t total = 0;
    std::set<std::string> onGpu;
    for (const auto& [name, bytes] : sizes) {
        if (bytes > kMaxCpuMatrixBytes - total) {
            total = kMaxCpuMatrixBytes + 1;
            break;
        }
        total += bytes;
        if (!bytes) {
            const auto kind = withoutLayer(name);
            if (kind != name) onGpu.insert(kind);
        }
    }
    if (total > kMaxCpuMatrixBytes) {
        std::cerr << "[Lemonade] The model's 16-bit matrices exceed the CPU placement limit and stay on the GPU."
                  << std::endl;
        return {};
    }
    // The overrides are regular expressions. Match just this tensor, and
    // share a layer pattern only when no layer needs to stay on the GPU.
    std::set<std::string> names;
    for (const auto& [name, bytes] : sizes) {
        if (!bytes || !detail::endsWith(name, ".weight")) continue;
        const auto kind = withoutLayer(name);
        const bool grouped = kind != name && !onGpu.count(kind);
        std::string pattern = grouped ? "^blk[.][0-9]+[.]" : "^";
        for (const unsigned char c : grouped ? kind : name) {
            if (c == '.') pattern += "[.]";
            else if (std::isalnum(c) || c == '_') pattern += static_cast<char>(c);
            else throw std::runtime_error("unexpected characters in a matrix name");
        }
        names.insert(pattern + "$=CPU");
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
    std::vector<std::string> flags;
    for (std::string word; in >> word;) flags.push_back(word);
    const auto original = detail::join(flags, " ");
    if (flags.size() < 2 || flags[flags.size() - 2] != "--override-tensor") return original;
    const auto entries = detail::splitNonEmpty(flags.back(), ',');
    if (entries.empty() || detail::join(entries, ",") != flags.back()) return original;
    const bool tables = entries.front() == "token_embd=Vulkan0";
    const auto first = entries.begin() + (tables ? 1 : 0);
    // Only undo the sorted list of literal patterns we could have generated.
    static const std::regex placement(
        R"(\^(?:blk\[\.\]\[0-9\]\+\[\.\])?[A-Za-z0-9_]+(?:\[\.\][A-Za-z0-9_]+)*\[\.\]weight\$=CPU)");
    if (first == entries.end()) return original;
    for (auto it = first; it != entries.end(); ++it) {
        if ((it != first && *(it - 1) >= *it) || !std::regex_match(*it, placement)) return original;
    }
    if (tables) flags.back() = entries.front();
    else flags.resize(flags.size() - 2);
    return detail::join(flags, " ");
}

}  // namespace gaia
