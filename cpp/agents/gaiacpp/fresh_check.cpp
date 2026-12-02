// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include "fresh_check.h"

#include <algorithm>
#include <fstream>
#include <iterator>
#include <set>
#include <sstream>

#include <gaia/process.h>

namespace gaia::fresh {

namespace fs = std::filesystem;

namespace {

constexpr int kGitTimeoutMs = 120000;
constexpr size_t kListBytes = 16 * 1024 * 1024;

struct GitOut {
    int exitCode = -1;
    std::string out;
};

GitOut git(const std::string& dir, const std::string& args, size_t maxBytes = kListBytes) {
    const ProcessResult r = ProcessRunner::run("git -C " + shellQuoted(dir) + " " + args, kGitTimeoutMs, "", {}, maxBytes);
    return {r.timedOut ? -1 : r.exitCode, r.stdout_output};
}

std::string firstLine(const std::string& text) {
    const size_t end = text.find_first_of("\r\n");
    return end == std::string::npos ? text : text.substr(0, end);
}

std::vector<std::string> splitNul(const std::string& text) {
    std::vector<std::string> out;
    std::string item;
    std::istringstream in(text);
    while (std::getline(in, item, '\0')) {
        if (!item.empty()) out.push_back(item);
    }
    return out;
}

std::string withoutSlash(std::string p) {
    while (!p.empty() && p.back() == '/') p.pop_back();
    return p;
}

std::string slashed(const fs::path& p) {
    std::string s = p.generic_u8string();
    return s;
}

// Whether `inner` is `outer` or below it (both relative, '/'-separated).
bool within(const std::string& inner, const std::string& outer) {
    return inner == outer || (inner.size() > outer.size() && inner.compare(0, outer.size(), outer) == 0 &&
                              inner[outer.size()] == '/');
}

void collectChanged(const fs::path& root, const fs::path& entry, fs::file_time_type since, size_t& seen, size_t maxSeen,
                    std::vector<std::string>& out) {
    std::error_code ec;
    const std::string rel = slashed(fs::relative(entry, root, ec));
    if (ec || isScratchPath(rel)) return;
    if (fs::is_symlink(entry, ec)) return;
    if (fs::is_regular_file(entry, ec)) {
        ++seen;
        if (fs::last_write_time(entry, ec) > since && !ec) out.push_back(rel);
        return;
    }
    if (!fs::is_directory(entry, ec)) return;
    for (fs::directory_iterator it(entry, fs::directory_options::skip_permission_denied, ec), end; !ec && it != end;
         it.increment(ec)) {
        if (seen >= maxSeen) return;
        collectChanged(root, it->path(), since, seen, maxSeen, out);
    }
}

// Links `src` at `dst`, or, where something under it is left out, makes the folder and links
// each of its entries except those.
void linkTree(const fs::path& src, const fs::path& dst, const std::string& rel, const std::vector<std::string>& leaveOut) {
    std::error_code ec;
    for (const auto& out : leaveOut) {
        if (within(rel, out)) return;  // left out whole
    }
    const bool holdsLeftOut = std::any_of(leaveOut.begin(), leaveOut.end(), [&](const std::string& out) {
        return within(out, rel) && out != rel;
    });
    if (!holdsLeftOut || !fs::is_directory(src, ec) || fs::is_symlink(src, ec)) {
        fs::create_directories(dst.parent_path(), ec);
        if (fs::is_directory(src, ec)) {
            fs::create_directory_symlink(src, dst, ec);
        } else {
            fs::create_symlink(src, dst, ec);
        }
        return;
    }
    fs::create_directories(dst, ec);
    for (fs::directory_iterator it(src, fs::directory_options::skip_permission_denied, ec), end; !ec && it != end;
         it.increment(ec)) {
        const std::string name = it->path().filename().u8string();
        linkTree(it->path(), dst / it->path().filename(), rel + "/" + name, leaveOut);
    }
}

}  // namespace

std::string shellQuoted(const std::string& path) {
#ifdef _WIN32
    return "\"" + path + "\"";
#else
    std::string out = "'";
    for (const char ch : path) {
        if (ch == '\'') out += "'\\''";
        else out += ch;
    }
    return out + "'";
#endif
}

std::string gitRoot(const std::string& folder) {
    if (folder.empty()) return "";
    const GitOut r = git(folder, "rev-parse --show-toplevel", 65536);
    if (r.exitCode != 0) return "";
    return firstLine(r.out);
}

std::string headCommit(const std::string& root) {
    const GitOut r = git(root, "rev-parse --verify -q HEAD", 65536);
    return r.exitCode == 0 ? firstLine(r.out) : "";
}

bool isScratchPath(const std::string& relative) {
    static const std::set<std::string> folders = {
        "node_modules", ".venv",       "venv",         "env",          "site-packages", "__pycache__", ".pytest_cache",
        ".mypy_cache",  ".ruff_cache", ".cache",       ".tox",         ".nox",          ".gradle",     ".idea",
        ".vscode",      ".git",        "target",       ".next",        ".turbo",        ".parcel-cache",
        "coverage",     ".nyc_output", "htmlcov",      ".eggs",        ".hypothesis",   ".benchmarks", ".deno",
        ".pnpm-store",  ".yarn",       ".npm",         ".cargo",       ".rustup",       ".m2",         ".ipynb_checkpoints"};
    std::string part;
    std::istringstream in(relative);
    while (std::getline(in, part, '/')) {
        if (folders.count(part)) return true;
        if (part.size() > 9 && part.compare(part.size() - 9, 9, ".egg-info") == 0) return true;
    }
    for (const char* ext : {".pyc", ".pyo", ".log", ".tsbuildinfo", ".swp", ".coverage", ".DS_Store"}) {
        const std::string e = ext;
        if (relative.size() >= e.size() && relative.compare(relative.size() - e.size(), e.size(), e) == 0) return true;
    }
    return relative.find("/.coverage") != std::string::npos || relative.rfind(".coverage", 0) == 0;
}

std::vector<std::string> changedIgnoredFiles(const std::string& root, fs::file_time_type since, size_t maxSeen) {
    std::vector<std::string> out;
    const GitOut r = git(root, "ls-files -z --others --ignored --exclude-standard --directory");
    if (r.exitCode != 0) return out;
    size_t seen = 0;
    const fs::path base = fs::u8path(root);
    for (const auto& entry : splitNul(r.out)) {
        if (seen >= maxSeen) break;
        const std::string rel = withoutSlash(entry);
        if (rel.empty() || isScratchPath(rel)) continue;
        collectChanged(base, base / fs::u8path(rel), since, seen, maxSeen, out);
    }
    std::sort(out.begin(), out.end());
    out.erase(std::unique(out.begin(), out.end()), out.end());
    return out;
}

CleanCopy makeCleanCopy(const std::string& root, const std::string& dest, const std::vector<std::string>& leaveOut) {
    CleanCopy copy;
    const std::string head = headCommit(root);
    if (head.empty()) {
        copy.error = "the repository has no commit to start from";
        return copy;
    }
    std::error_code ec;
    fs::remove_all(fs::u8path(dest), ec);
    const ProcessResult cloned = ProcessRunner::run(
        "git clone -q --shared --no-checkout " + shellQuoted(root) + " " + shellQuoted(dest), kGitTimeoutMs);
    if (cloned.exitCode != 0) {
        copy.error = "git clone failed: " + firstLine(cloned.stderr_output);
        return copy;
    }
    if (git(dest, "-c advice.detachedHead=false checkout -q --detach " + head).exitCode != 0) {
        copy.error = "git checkout of " + head + " failed";
        return copy;
    }
    // The changes not committed yet, binary files included.
    const fs::path patch = fs::u8path(dest + ".patch");
    if (git(root, "diff --binary HEAD --output=" + shellQuoted(patch.u8string())).exitCode != 0) {
        copy.error = "git diff failed";
        return copy;
    }
    if (fs::file_size(patch, ec) > 0 && !ec) {
        if (git(dest, "apply --binary --whitespace=nowarn " + shellQuoted(patch.u8string())).exitCode != 0) {
            copy.error = "the uncommitted changes did not apply to a clean copy of HEAD";
            fs::remove(patch, ec);
            return copy;
        }
    }
    fs::remove(patch, ec);
    // Untracked files git doesn't ignore: new files the change adds.
    const GitOut untracked = git(root, "ls-files -z --others --exclude-standard");
    for (const auto& rel : splitNul(untracked.out)) {
        const fs::path from = fs::u8path(root) / fs::u8path(rel);
        const fs::path to = fs::u8path(dest) / fs::u8path(rel);
        fs::create_directories(to.parent_path(), ec);
        fs::copy(from, to, fs::copy_options::overwrite_existing | fs::copy_options::copy_symlinks, ec);
        if (!ec) copy.untracked.push_back(rel);
    }
    // What git ignores, as it is in the project (dependencies, builds), less what this run changed.
    const GitOut ignored = git(root, "ls-files -z --others --ignored --exclude-standard --directory");
    for (const auto& entry : splitNul(ignored.out)) {
        const std::string rel = withoutSlash(entry);
        if (rel.empty()) continue;
        linkTree(fs::u8path(root) / fs::u8path(rel), fs::u8path(dest) / fs::u8path(rel), rel, leaveOut);
    }
    copy.dir = dest;
    return copy;
}

std::string movedCommand(const std::string& command, const std::string& root, const std::string& copy) {
    if (root.empty() || root == "/") return command;
    std::string out;
    size_t i = 0;
    while (i < command.size()) {
        const size_t at = command.find(root, i);
        if (at == std::string::npos) break;
        const size_t after = at + root.size();
        const bool startsPath = at == 0 || std::string(" \t\n'\"=:;&|(`").find(command[at - 1]) != std::string::npos;
        const bool endsPath = after == command.size() || std::string("/ \t\n'\";&|)`").find(command[after]) != std::string::npos;
        out += command.substr(i, at - i);
        out += startsPath && endsPath ? copy : root;
        i = after;
    }
    return out + command.substr(i);
}

std::string changeDiff(const CleanCopy& copy, const std::string& base, size_t maxChars) {
    if (copy.dir.empty()) return "";
    const std::string list = copy.dir + ".paths";
    {
        std::ofstream paths(fs::u8path(list), std::ios::binary);
        for (const auto& rel : copy.untracked) paths << rel << '\0';
    }
    git(copy.dir, "add -u");
    if (!copy.untracked.empty()) {
        git(copy.dir, "add -f --pathspec-from-file=" + shellQuoted(list) + " --pathspec-file-nul");
    }
    std::error_code ec;
    fs::remove(fs::u8path(list), ec);
    const GitOut stat = git(copy.dir, "diff --cached --stat " + (base.empty() ? std::string("HEAD") : base), 65536);
    const GitOut diff = git(copy.dir, "diff --cached " + (base.empty() ? std::string("HEAD") : base), maxChars + 4096);
    std::string text = stat.out + "\n" + diff.out;
    if (text.size() > maxChars) {
        size_t cut = maxChars;
        while (cut > 0 && (static_cast<unsigned char>(text[cut]) & 0xC0) == 0x80) --cut;
        text = text.substr(0, cut) + "\n[... the diff goes on; read the files in the copy for the rest]";
    }
    return text;
}

std::vector<std::string> statusLines(const std::string& dir) {
    std::vector<std::string> out;
    const GitOut r = git(dir, "status --porcelain -uall");
    std::istringstream in(r.out);
    std::string line;
    while (std::getline(in, line)) {
        if (!line.empty() && line.back() == '\r') line.pop_back();
        if (!line.empty()) out.push_back(line);
    }
    return out;
}

}  // namespace gaia::fresh
