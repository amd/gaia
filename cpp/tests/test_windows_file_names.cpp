// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include <gtest/gtest.h>

#include <algorithm>
#include <cctype>
#include <filesystem>
#include <fstream>
#include <iostream>
#include <random>
#include <string>
#include <vector>

#include <gaia/file_tools.h>
#include <gaia/secrets.h>

#include "support/unique_temp.h"

#ifdef _WIN32
#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <windows.h>
#endif

using namespace gaia;
namespace fs = std::filesystem;
using json = nlohmann::json;

namespace {

fs::path freshDir(const std::string& tag) {
    const fs::path dir = fs::temp_directory_path() / testsupport::perProcess("gaia_winnames_" + tag);
    fs::remove_all(dir);
    fs::create_directories(dir);
    return fs::canonical(dir);
}

const std::vector<std::string> kCredentialNames = {
    ".env",       ".env.local",   ".env.production", ".env.development", "credentials.json",
    "service_account.json",       "secrets.json",    "id_rsa",           "id_ed25519",
    "id_ecdsa",   "id_dsa",       "authorized_keys", "known_hosts",      "shadow",
    "passwd",     "sudoers",      "htpasswd",        ".netrc",           ".pgpass",
    ".my.cnf",    "wallet.dat",   "keystore.jks",    ".npmrc",           ".pypirc",
    "server.pem", "server.key",   "cert.pfx",
};

}  // namespace

TEST(WindowsFileNames, PlainNamesAreJudgedAsBefore) {
    EXPECT_TRUE(isCredentialFileName(".npmrc"));
    EXPECT_TRUE(isCredentialFileName(".NPMRC"));
    EXPECT_FALSE(isCredentialFileName("notes.txt"));
    EXPECT_FALSE(isCredentialFileName("notes.txt."));
    EXPECT_FALSE(isCredentialFileName(".envrc"));
    EXPECT_FALSE(isCredentialFileName("env"));
    EXPECT_FALSE(isCredentialFileName(""));
    EXPECT_FALSE(isCredentialFileName("."));
    EXPECT_FALSE(isCredentialFileName("..."));
}

#ifdef _WIN32

TEST(WindowsFileNames, NamesWindowsOpensAsACredentialFileAreCredentialNames) {
    for (const std::string spelling :
         {".npmrc.", ".npmrc ", ".npmrc::$DATA", "authorized_keys.", "id_rsa...", ".env. . ", ".ENV::$data",
          "id_rsa:stream", "server.pem.", "server.pem ::$DATA", ".env.:x"}) {
        EXPECT_TRUE(isCredentialFileName(spelling)) << spelling;
    }
}

TEST(WindowsFileNames, AWriteSpelledWithATrailingDotOrStreamIsRefused) {
    const fs::path dir = freshDir("write");
    for (const std::string spelling : {".npmrc.", ".npmrc ", ".npmrc::$DATA", "authorized_keys.", "id_rsa..."}) {
        const json r = FileIOTools::fileWrite().callback({{"path", (dir / spelling).string()}, {"content", "x"}});
        EXPECT_TRUE(r.contains("error")) << spelling << " was written: " << r.dump();
        EXPECT_TRUE(fs::is_empty(dir)) << spelling << " created a file";
    }
    fs::remove_all(dir);
}

TEST(WindowsFileNames, AReadOrEditSpelledWithATrailingDotOrStreamIsRefused) {
    const fs::path dir = freshDir("read");
    std::ofstream(dir / ".env", std::ios::binary) << "API_TOKEN_VALUE=hunter2hunter2\n";
    for (const std::string spelling : {".env.", ".env ", ".env::$DATA", ".ENV. ", ".env:"}) {
        const std::string path = (dir / spelling).string();
        const json read = FileIOTools::fileRead().callback({{"path", path}});
        EXPECT_TRUE(read.contains("error") || read.value("values_hidden", false)) << spelling << ": " << read.dump();
        EXPECT_EQ(read.dump().find("hunter2"), std::string::npos) << spelling;
        const json edit = FileIOTools::fileEdit().callback(
            {{"path", path}, {"old_string", "API_TOKEN_VALUE"}, {"new_string", "OTHER"}});
        EXPECT_TRUE(edit.contains("error")) << spelling << " was edited: " << edit.dump();
    }
    std::ifstream in(dir / ".env", std::ios::binary);
    const std::string body((std::istreambuf_iterator<char>(in)), std::istreambuf_iterator<char>());
    EXPECT_EQ(body, "API_TOKEN_VALUE=hunter2hunter2\n");
    in.close();
    fs::remove_all(dir);
}

TEST(WindowsFileNames, AStartupFileIsJudgedByTheNameWindowsOpens) {
    const fs::path dir = freshDir("startup");
    for (const std::string spelling : {".gitconfig", ".gitconfig.", ".bashrc ", ".bashrc::$DATA", "Profile.PS1. ",
                                       ".profile:x", "notes.txt:extra", ".git./config", ".git::$INDEX_ALLOCATION/config"}) {
        const std::string path = (dir / spelling).u8string();
        EXPECT_NE(protectedWriteReason(path), "") << spelling;
        const json r = FileIOTools::fileWrite().callback({{"path", path}, {"content", "x"}});
        EXPECT_TRUE(r.contains("error")) << spelling << " was written: " << r.dump();
        EXPECT_TRUE(fs::is_empty(dir)) << spelling << " created a file";
    }
    EXPECT_EQ(protectedWriteReason((dir / "notes.txt").u8string()), "");
    EXPECT_EQ(protectedWriteReason((dir / "notes.txt.").u8string()), "");
    fs::remove_all(dir);
}

TEST(WindowsFileNames, AnOrdinaryFileWithATrailingDotIsStillWritten) {
    const fs::path dir = freshDir("ordinary");
    const json r = FileIOTools::fileWrite().callback({{"path", (dir / "notes.txt.").string()}, {"content", "x"}});
    EXPECT_FALSE(r.contains("error")) << r.dump();
    EXPECT_TRUE(fs::exists(dir / "notes.txt"));
    fs::remove_all(dir);
}

// Windows itself decides which file each spelling opens. Every spelling that lands on a
// credential file must be refused by the name check, and a short (8.3) name of one by a read.
TEST(WindowsFileNames, EverySpellingWindowsResolvesToACredentialFileIsRefused) {
    const fs::path dir = freshDir("oracle");
    std::mt19937 rng(20261204);
    const std::vector<std::string> tails = {".", " ", "::$DATA", ":s", "..", ". ", " .", ":$DATA"};
    std::vector<std::string> spellings;
    for (const auto& name : kCredentialNames) {
        for (const auto& tail : tails) spellings.push_back(name + tail);
        for (int i = 0; i < 60; ++i) {
            std::string s = name;
            for (char& c : s) {
                if (rng() % 2) c = static_cast<char>(std::toupper(static_cast<unsigned char>(c)));
            }
            const int pieces = 1 + static_cast<int>(rng() % 4);
            for (int p = 0; p < pieces; ++p) s += tails[rng() % tails.size()];
            spellings.push_back(s);
        }
    }

    int resolvedToCredential = 0;
    int missed = 0;
    int shortNamesTried = 0;
    for (size_t i = 0; i < spellings.size(); ++i) {
        const std::string& spelling = spellings[i];
        const fs::path sub = dir / std::to_string(i);
        fs::create_directories(sub);
        const std::wstring wide = (sub / spelling).wstring();
        const HANDLE h = CreateFileW(wide.c_str(), GENERIC_WRITE, 0, nullptr, CREATE_NEW, FILE_ATTRIBUTE_NORMAL, nullptr);
        if (h == INVALID_HANDLE_VALUE) continue;
        CloseHandle(h);
        for (const auto& entry : fs::directory_iterator(sub)) {
            const std::string real = entry.path().filename().string();
            if (!isCredentialFileName(real)) continue;
            ++resolvedToCredential;
            if (!isCredentialFileName(spelling)) {
                ++missed;
                ADD_FAILURE() << "'" << spelling << "' opened '" << real << "' but is not refused";
            }
            wchar_t shortPath[MAX_PATH];
            const DWORD n = GetShortPathNameW(entry.path().wstring().c_str(), shortPath, MAX_PATH);
            if (n > 0 && n < MAX_PATH && fs::path(shortPath).filename() != entry.path().filename()) {
                ++shortNamesTried;
                const json r = FileIOTools::fileRead().callback({{"path", fs::path(shortPath).string()}});
                EXPECT_TRUE(r.contains("error") || r.value("values_hidden", false)) << "short name of " << real << " was read";
            }
        }
    }
    EXPECT_GT(resolvedToCredential, 0);
    EXPECT_EQ(missed, 0);
    std::cout << "[oracle] " << spellings.size() << " spellings, " << resolvedToCredential
              << " landed on a credential file, " << missed << " not refused, " << shortNamesTried
              << " short names read\n";
    // A scanner can still hold one of the 1,800 files; a leftover temp folder isn't a test failure.
    std::error_code ec;
    fs::remove_all(dir, ec);
    if (ec) std::cout << "[oracle] left " << dir.string() << " behind: " << ec.message() << "\n";
}

#else

TEST(WindowsFileNames, OtherSystemsKeepTheNameAsGiven) {
    EXPECT_FALSE(isCredentialFileName(".npmrc."));
    EXPECT_FALSE(isCredentialFileName(".npmrc "));
    EXPECT_FALSE(isCredentialFileName("id_rsa:stream"));
}

#endif
