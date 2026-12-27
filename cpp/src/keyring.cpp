// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include "gaia/keyring.h"
#include "gaia/json_utils.h"

#include <filesystem>
#include <fstream>
#include <iterator>
#include <mutex>
#include <stdexcept>
#include <vector>

#include <nlohmann/json.hpp>

#include "gaia/types.h"
#include "path_utils.h"

#ifdef _WIN32
#include <windows.h>
#include <bcrypt.h>
#include <wincred.h>

#include "win_utf8.h"
#else
#include "gaia/process.h"
#include "shell_quote.h"
#ifdef CPPHTTPLIB_OPENSSL_SUPPORT
#include <openssl/evp.h>
#endif
#endif

namespace gaia {

namespace {

std::mutex& backendMutex() {
    static std::mutex m;
    return m;
}
KeyringBackend& testBackend() {
    static KeyringBackend b;
    return b;
}

#ifdef _WIN32
// keyring stores the password as UTF-16 in the credential blob.
std::optional<std::string> readTarget(const std::string& target, const std::string* requireUser) {
    PCREDENTIALW cred = nullptr;
    if (!CredReadW(detail::widen(target).c_str(), CRED_TYPE_GENERIC, 0, &cred)) {
        const DWORD err = GetLastError();
        if (err == ERROR_NOT_FOUND) return std::nullopt;
        throw std::runtime_error("Windows Credential Manager refused to read '" + target +
                                 "' (error " + std::to_string(err) + ").");
    }
    std::optional<std::string> out;
    const bool userOk = !requireUser ||
                        (cred->UserName && detail::narrow(cred->UserName, wcslen(cred->UserName)) == *requireUser);
    if (userOk && cred->CredentialBlob) {
        out = detail::narrow(reinterpret_cast<const wchar_t*>(cred->CredentialBlob),
                     cred->CredentialBlobSize / sizeof(wchar_t));
    }
    CredFree(cred);
    return out;
}

std::optional<std::string> osRead(const std::string& service, const std::string& username) {
    if (auto v = readTarget(service, &username)) return v;
    return readTarget(username + "@" + service, nullptr);
}
#else
std::optional<std::string> osRead(const std::string& service, const std::string& username) {
#ifdef __APPLE__
    const ProcessResult r = ProcessRunner::run("security find-generic-password -s " + detail::shellQuote(service) +
                                                   " -a " + detail::shellQuote(username) + " -w",
                                               15000);
    if (r.exitCode == 44) return std::nullopt;  // errSecItemNotFound
    if (r.exitCode != 0) {
        throw std::runtime_error("The macOS Keychain couldn't be read: " + r.stderr_output.substr(0, 200));
    }
#else
    const ProcessResult r = ProcessRunner::run("secret-tool lookup service " + detail::shellQuote(service) +
                                                   " username " + detail::shellQuote(username),
                                               15000);
    if (r.exitCode == 127) {
        throw std::runtime_error(
            "Reading keyring secrets needs secret-tool (package libsecret-tools) and a running "
            "Secret Service such as GNOME Keyring or KWallet. Install it, or use ${ENV_VAR} "
            "references instead.");
    }
    if (r.exitCode == 1 && r.stdout_output.empty()) {
        if (r.stderr_output.find("ecret") != std::string::npos ||
            r.stderr_output.find("bus") != std::string::npos) {
            throw std::runtime_error("The Secret Service isn't reachable: " +
                                     r.stderr_output.substr(0, 200) +
                                     " Start GNOME Keyring (or KWallet) in this session.");
        }
        return std::nullopt;
    }
    if (r.exitCode != 0) {
        throw std::runtime_error("secret-tool failed: " + r.stderr_output.substr(0, 200));
    }
#endif
    std::string v = r.stdout_output;
    while (!v.empty() && (v.back() == '\n' || v.back() == '\r')) v.pop_back();
    return v;
}
#endif

// gaia.connectors.vault's envelope: "GAIAV1", version 1, 12-byte nonce, AES-256-GCM ciphertext + 16-byte tag.
constexpr const char* kService = "gaia.connections";
constexpr const char* kMasterKeyUser = "vault-master-key";
constexpr const char* kVaultMagic = "GAIAV1";
constexpr size_t kMagicBytes = 6, kNonceBytes = 12, kTagBytes = 16, kKeyBytes = 32;
constexpr const char* kVaultAad = "gaia.connections:vault:v1";

std::filesystem::path vaultPath() {
    const std::string override = paths::trim(paths::envValue("GAIA_VAULT_FILE"));
    const std::string home = paths::homeDir();
    if (!override.empty()) {
        const std::string expanded =
            override[0] == '~' && !home.empty() ? home + override.substr(1) : override;
        return std::filesystem::u8path(expanded);
    }
    if (home.empty()) return {};
    return std::filesystem::u8path(home) / ".gaia" / "connectors" / "vault.enc";
}

std::vector<unsigned char> masterKey(const std::filesystem::path& vault) {
    const std::optional<std::string> raw = readKeyringSecret(kService, kMasterKeyUser);
    if (!raw) {
        throw std::runtime_error("GAIA's saved keys at " + vault.u8string() +
                                 " can't be opened: their master key (" + std::string(kMasterKeyUser) +
                                 ") is missing from the OS credential store. Save the key again in GAIA.");
    }
    std::string hex;
    for (char c : *raw) {
        if (c != ' ' && c != '\t' && c != '\r' && c != '\n') hex += c;
    }
    std::vector<unsigned char> key;
    auto nibble = [](char c) -> int {
        if (c >= '0' && c <= '9') return c - '0';
        if (c >= 'a' && c <= 'f') return c - 'a' + 10;
        if (c >= 'A' && c <= 'F') return c - 'A' + 10;
        return -1;
    };
    for (size_t i = 0; i + 1 < hex.size(); i += 2) {
        const int hi = nibble(hex[i]), lo = nibble(hex[i + 1]);
        if (hi < 0 || lo < 0) break;
        key.push_back(static_cast<unsigned char>(hi * 16 + lo));
    }
    if (hex.size() != kKeyBytes * 2 || key.size() != kKeyBytes) {
        throw std::runtime_error("The master key for GAIA's saved keys in the OS credential store is not 32 bytes "
                                 "of hex. Save the key again in GAIA.");
    }
    return key;
}

// AES-256-GCM decrypt with the vault's AAD; false when the tag doesn't verify.
bool gcmDecrypt(const std::vector<unsigned char>& key, const unsigned char* nonce, const unsigned char* data,
                size_t dataLen, std::string& plain) {
    const size_t ctLen = dataLen - kTagBytes;
    const unsigned char* tag = data + ctLen;
    const auto* aad = reinterpret_cast<const unsigned char*>(kVaultAad);
    const size_t aadLen = std::char_traits<char>::length(kVaultAad);
    std::vector<unsigned char> out(ctLen + 1);
#ifdef _WIN32
    BCRYPT_ALG_HANDLE alg = nullptr;
    BCRYPT_KEY_HANDLE k = nullptr;
    auto fail = [&](const char* step, NTSTATUS st) {
        if (k) BCryptDestroyKey(k);
        if (alg) BCryptCloseAlgorithmProvider(alg, 0);
        throw std::runtime_error(std::string("Windows couldn't open GAIA's saved keys (") + step + ", status " +
                                 std::to_string(static_cast<long>(st)) + ").");
    };
    NTSTATUS st = BCryptOpenAlgorithmProvider(&alg, BCRYPT_AES_ALGORITHM, nullptr, 0);
    if (!BCRYPT_SUCCESS(st)) fail("AES", st);
    st = BCryptSetProperty(alg, BCRYPT_CHAINING_MODE, reinterpret_cast<PUCHAR>(const_cast<wchar_t*>(BCRYPT_CHAIN_MODE_GCM)),
                           sizeof(BCRYPT_CHAIN_MODE_GCM), 0);
    if (!BCRYPT_SUCCESS(st)) fail("GCM", st);
    st = BCryptGenerateSymmetricKey(alg, &k, nullptr, 0, const_cast<PUCHAR>(key.data()),
                                    static_cast<ULONG>(key.size()), 0);
    if (!BCRYPT_SUCCESS(st)) fail("key", st);
    BCRYPT_AUTHENTICATED_CIPHER_MODE_INFO info;
    BCRYPT_INIT_AUTH_MODE_INFO(info);
    info.pbNonce = const_cast<PUCHAR>(nonce);
    info.cbNonce = static_cast<ULONG>(kNonceBytes);
    info.pbAuthData = const_cast<PUCHAR>(aad);
    info.cbAuthData = static_cast<ULONG>(aadLen);
    info.pbTag = const_cast<PUCHAR>(tag);
    info.cbTag = static_cast<ULONG>(kTagBytes);
    ULONG written = 0;
    st = BCryptDecrypt(k, const_cast<PUCHAR>(data), static_cast<ULONG>(ctLen), &info, nullptr, 0, out.data(),
                       static_cast<ULONG>(ctLen), &written, 0);
    BCryptDestroyKey(k);
    BCryptCloseAlgorithmProvider(alg, 0);
    if (!BCRYPT_SUCCESS(st)) return false;
    plain.assign(reinterpret_cast<const char*>(out.data()), written);
    return true;
#elif defined(CPPHTTPLIB_OPENSSL_SUPPORT)
    EVP_CIPHER_CTX* ctx = EVP_CIPHER_CTX_new();
    if (!ctx) throw std::runtime_error("OpenSSL couldn't start a cipher to open GAIA's saved keys.");
    int len = 0, total = 0;
    bool ok = EVP_DecryptInit_ex(ctx, EVP_aes_256_gcm(), nullptr, nullptr, nullptr) == 1 &&
              EVP_CIPHER_CTX_ctrl(ctx, EVP_CTRL_GCM_SET_IVLEN, static_cast<int>(kNonceBytes), nullptr) == 1 &&
              EVP_DecryptInit_ex(ctx, nullptr, nullptr, key.data(), nonce) == 1 &&
              EVP_DecryptUpdate(ctx, nullptr, &len, aad, static_cast<int>(aadLen)) == 1 &&
              EVP_DecryptUpdate(ctx, out.data(), &len, data, static_cast<int>(ctLen)) == 1;
    total = len;
    ok = ok && EVP_CIPHER_CTX_ctrl(ctx, EVP_CTRL_GCM_SET_TAG, static_cast<int>(kTagBytes),
                                   const_cast<unsigned char*>(tag)) == 1 &&
         EVP_DecryptFinal_ex(ctx, out.data() + total, &len) == 1;
    EVP_CIPHER_CTX_free(ctx);
    if (!ok) return false;
    plain.assign(reinterpret_cast<const char*>(out.data()), static_cast<size_t>(total + len));
    return true;
#else
    (void)key, (void)nonce, (void)data, (void)tag, (void)aad, (void)aadLen;
    throw std::runtime_error("This gaiacpp was built without OpenSSL, so it can't open the keys GAIA saved. "
                             "Set the key in an environment variable instead.");
#endif
}

// The vault's entries, or nullopt when there is no vault file.
std::optional<nlohmann::json> vaultEntries() {
    const std::filesystem::path path = vaultPath();
    std::error_code ec;
    if (path.empty() || !std::filesystem::exists(path, ec)) return std::nullopt;
    std::ifstream in(path, std::ios::binary);
    if (!in) throw std::runtime_error("Can't read GAIA's saved keys at " + path.u8string() + ".");
    const std::string blob((std::istreambuf_iterator<char>(in)), std::istreambuf_iterator<char>());
    const std::string where = " at " + path.u8string();
    if (blob.size() < kMagicBytes + 1 + kNonceBytes + kTagBytes || blob.compare(0, kMagicBytes, kVaultMagic) != 0) {
        throw std::runtime_error("GAIA's saved keys" + where + " are corrupt or cut short. Save the key again in GAIA.");
    }
    if (static_cast<unsigned char>(blob[kMagicBytes]) != 1) {
        throw std::runtime_error("GAIA's saved keys" + where + " use a newer format than this gaiacpp reads. "
                                 "Update gaiacpp.");
    }
    const auto* bytes = reinterpret_cast<const unsigned char*>(blob.data());
    const size_t head = kMagicBytes + 1;
    std::string plain;
    if (!gcmDecrypt(masterKey(path), bytes + head, bytes + head + kNonceBytes, blob.size() - head - kNonceBytes,
                    plain)) {
        throw std::runtime_error("GAIA's saved keys" + where + " don't open with the master key in the OS "
                                 "credential store. Save the key again in GAIA.");
    }
    const nlohmann::json doc = parseBoundedJsonOrDiscarded(plain);
    if (!doc.is_object() || doc.value("v", 0) != 1 || !doc.contains("entries") || !doc["entries"].is_object()) {
        throw std::runtime_error("GAIA's saved keys" + where + " hold an unexpected layout. Update gaiacpp.");
    }
    return doc["entries"];
}

}  // namespace

std::optional<std::string> readGaiaSecret(const std::string& slot) {
    if (const std::optional<nlohmann::json> entries = vaultEntries()) {
        const auto it = entries->find(slot);
        if (it != entries->end() && it->is_string()) return it->get<std::string>();
    }
    // Saved before the vault existed, and not yet moved into it by GAIA.
    std::optional<std::string> legacy = readKeyringSecret(kService, slot);
    if (legacy && (legacy->rfind("gaia-chunked-v2:", 0) == 0 || legacy->rfind(std::string("\0gaia-chunked\0", 14), 0) == 0)) {
        throw std::runtime_error("GAIA saved " + slot + " in pieces, which gaiacpp doesn't read. Open GAIA once "
                                 "so it moves the key into its vault, then try again.");
    }
    return legacy;
}

void setKeyringBackendForTesting(KeyringBackend backend) {
    std::lock_guard<std::mutex> lock(backendMutex());
    testBackend() = std::move(backend);
}

std::optional<std::string> readKeyringSecret(const std::string& service, const std::string& username) {
    {
        std::lock_guard<std::mutex> lock(backendMutex());
        if (testBackend()) return testBackend()(service, username);
    }
    return osRead(service, username);
}

std::string resolveKeyringReference(const std::string& reference) {
    const size_t colon = reference.find(':');
    if (colon == std::string::npos || colon == 0 || colon + 1 >= reference.size()) {
        throw std::runtime_error("Keyring reference '" + reference +
                                 "' must look like gaia.connections:<connector>:<KEY>, e.g. "
                                 "gaia.connections:mcp-github:GITHUB_PERSONAL_ACCESS_TOKEN.");
    }
    const std::string service = reference.substr(0, colon);
    const std::string username = reference.substr(colon + 1);
    // Any other service would hand another app's secret to the MCP server.
    if (service != kService) {
        throw std::runtime_error("Keyring reference '" + reference + "' points outside GAIA's own secrets. Only " +
                                 kService + " is allowed.");
    }
    std::optional<std::string> secret = readKeyringSecret(service, username);
    if (!secret || secret->empty()) {
        throw std::runtime_error("The OS keyring has no secret for " + reference +
                                 ". Run `gaia connectors configure " +
                                 username.substr(0, username.find(':')) + "` to save it again.");
    }
    return *secret;
}

} // namespace gaia
