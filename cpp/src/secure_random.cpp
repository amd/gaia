// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

// Before any header: <stdlib.h> declares rand_s only when this is set.
#if defined(_WIN32) && !defined(_CRT_RAND_S)
#define _CRT_RAND_S
#endif

#include <stdlib.h>

#include "gaia/secure_random.h"

#include <cerrno>
#include <cstring>
#include <stdexcept>
#include <vector>

#if defined(__linux__)
#include <fcntl.h>
#include <sys/random.h>
#include <unistd.h>
#endif

namespace gaia {

namespace {

#if defined(__linux__)
// Only for a kernel without getrandom(): the same pool, read as a file.
void readUrandom(unsigned char* out, size_t n) {
    const int fd = open("/dev/urandom", O_RDONLY | O_CLOEXEC);
    if (fd < 0) {
        throw std::runtime_error(std::string("secureRandomBytes: cannot open /dev/urandom: ") + std::strerror(errno));
    }
    size_t done = 0;
    while (done < n) {
        const ssize_t got = read(fd, out + done, n - done);
        if (got > 0) {
            done += static_cast<size_t>(got);
        } else if (got < 0 && errno == EINTR) {
            continue;
        } else {
            const std::string why = got == 0 ? "it ended early" : std::strerror(errno);
            close(fd);
            throw std::runtime_error("secureRandomBytes: reading /dev/urandom failed: " + why);
        }
    }
    close(fd);
}
#endif

}  // namespace

void secureRandomBytes(unsigned char* out, size_t n) {
    if (n == 0) return;
#if defined(_WIN32)
    // rand_s draws from the system generator and needs no extra link library.
    size_t done = 0;
    while (done < n) {
        unsigned int word = 0;
        const errno_t err = rand_s(&word);
        if (err != 0) {
            throw std::runtime_error("secureRandomBytes: rand_s failed with error " + std::to_string(err));
        }
        for (size_t k = 0; k < sizeof(word) && done < n; ++k, word >>= 8) {
            out[done++] = static_cast<unsigned char>(word & 0xFF);
        }
    }
#elif defined(__linux__)
    size_t done = 0;
    while (done < n) {
        const ssize_t got = getrandom(out + done, n - done, 0);
        if (got > 0) {
            done += static_cast<size_t>(got);
        } else if (got < 0 && errno == EINTR) {
            continue;
        } else if (got < 0 && errno == ENOSYS) {
            readUrandom(out + done, n - done);
            return;
        } else {
            throw std::runtime_error(std::string("secureRandomBytes: getrandom() failed: ") +
                                     (got == 0 ? "it returned no bytes" : std::strerror(errno)));
        }
    }
#else
    // macOS and the BSDs: never fails.
    arc4random_buf(out, n);
#endif
}

std::string secureRandomHex(size_t digits) {
    static const char* hex = "0123456789abcdef";
    std::vector<unsigned char> bytes((digits + 1) / 2);
    secureRandomBytes(bytes.data(), bytes.size());
    std::string s;
    s.reserve(digits);
    for (size_t i = 0; i < digits; ++i) {
        const unsigned char b = bytes[i / 2];
        s.push_back(hex[i % 2 ? b & 0xF : b >> 4]);
    }
    return s;
}

}  // namespace gaia
