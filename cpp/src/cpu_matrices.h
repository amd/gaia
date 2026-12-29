// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#pragma once

#include <cstdint>
#include <filesystem>
#include <map>
#include <string>
#include <vector>

#include "gaia/export.h"

// Which of a model's matrices to keep off an AMD GPU under Vulkan on Windows. llama.cpp multiplies a
// prompt piece of a few tokens by a 16-bit matrix (f16 or bf16) with a shader built for that exact number
// of tokens, and AMD's Windows driver can crash compiling one, taking the model server with it. Mirrors
// src/gaia/llm/cpu_matrices.py, which says more.
namespace gaia {

/// Above this the matrices are the model, not a few helpers, and stay on the GPU.
inline constexpr std::uint64_t kMaxCpuMatrixBytes = 256ull << 20;

/// Every tensor in the GGUF file: bytes for an f16/bf16 matrix, else 0. Throws std::runtime_error when it
/// can't be read.
GAIA_API std::map<std::string, std::uint64_t> tensorSizes(const std::filesystem::path& gguf);

/// The weight files `checkpoint` names: "org/repo:variant", or a file's own path. `modelsDir` is Lemonade's
/// models_dir; empty or "auto" is its Hugging Face default.
GAIA_API std::vector<std::filesystem::path> modelFiles(const std::string& checkpoint, const std::string& modelsDir);

/// --override-tensor entries that keep the files' 16-bit matrices on the CPU.
GAIA_API std::vector<std::string> cpuPlacements(const std::vector<std::filesystem::path>& files);

/// `args` with `placements` added to its tensor override, or as a new one.
GAIA_API std::string withCpuMatrices(const std::string& args, const std::vector<std::string>& placements);

/// `args`, single-spaced, without what withCpuMatrices added.
GAIA_API std::string withoutCpuMatrices(const std::string& args);

}  // namespace gaia
