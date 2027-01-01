// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include "gpu_linux.h"

#ifdef __linux__
#include <algorithm>
#include <cerrno>
#include <fstream>
#include <system_error>
#include <vector>

#include <grp.h>
#include <sys/stat.h>
#include <unistd.h>
#endif

namespace gaia::gpu_linux {

namespace fs = std::filesystem;

namespace {

fs::path& root() {
    static fs::path r = "/";
    return r;
}

#ifdef __linux__
// The group that owns the device, or "" when it is root's or has no name.
std::string groupName(gid_t gid) {
    std::vector<char> buf(16384);
    struct group entry {};
    struct group* found = nullptr;
    if (getgrgid_r(gid, &entry, buf.data(), buf.size(), &found) != 0 || !found) return {};
    const std::string name = found->gr_name;
    return name == "root" ? std::string() : name;
}
#endif

}  // namespace

std::optional<BlockedGpu> blockedGpu() {
#ifdef __linux__
    std::vector<std::string> names;
    std::error_code ec;
    for (fs::directory_iterator it(root() / "sys/class/drm", ec), end; !ec && it != end; it.increment(ec)) {
        const std::string name = it->path().filename().string();
        if (name.rfind("renderD", 0) == 0) names.push_back(name);
    }
    if (names.empty()) return {};
    std::sort(names.begin(), names.end());

    for (const std::string& name : names) {
        std::string vendor;
        std::ifstream in(root() / "sys/class/drm" / name / "device/vendor");
        // Not a PCI GPU this check knows.
        if (!(in >> vendor)) return {};
        // NVIDIA's Vulkan driver uses /dev/nvidia*, so its render node decides nothing.
        if (vendor == "0x10de") return {};
        if (::access((root() / "dev/dri" / name).c_str(), R_OK | W_OK) == 0) return {};
    }

    const std::string where = (root() / "dev/dri" / names.front()).string();
    struct stat st {};
    if (::stat(where.c_str(), &st) == 0) return BlockedGpu{where, groupName(st.st_gid), false};
    return BlockedGpu{where, "", errno == ENOENT};
#else
    return {};
#endif
}

std::string describe(const BlockedGpu& gpu) {
    if (gpu.missing) {
        return "The GPU's device (" + gpu.device + ") is missing, so models can't use the GPU. In a container, "
               "pass /dev/dri through to it; otherwise reinstall the GPU driver and restart the PC.";
    }
    return "Your account can't open the GPU (" + gpu.device + "), so models can't use it. " +
           (gpu.group.empty() ? std::string("Give your account read and write access to it")
                              : "Add your account to the " + gpu.group + " group") +
           ", then sign out and back in, and restart GAIA.";
}

std::string accessProblem() {
    const auto gpu = blockedGpu();
    return gpu ? describe(*gpu) : std::string();
}

bool ownedByAnotherAccount(long long pid) {
#ifdef __linux__
    struct stat st {};
    return pid > 0 && ::stat(("/proc/" + std::to_string(pid)).c_str(), &st) == 0 && st.st_uid != ::geteuid();
#else
    (void)pid;
    return false;
#endif
}

namespace testing {
void setRoot(const fs::path& r) { root() = r; }
}  // namespace testing

}  // namespace gaia::gpu_linux
