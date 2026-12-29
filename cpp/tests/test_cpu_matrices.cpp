// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include <gtest/gtest.h>

#include <filesystem>
#include <fstream>
#include <string>
#include <tuple>
#include <vector>

#include "cpu_matrices.h"
#include "support/unique_temp.h"

using namespace gaia;
namespace fs = std::filesystem;

namespace {

using Tensor = std::tuple<std::string, std::vector<std::uint64_t>, std::uint32_t>;
constexpr std::uint32_t kF32 = 0, kF16 = 1, kQ4 = 12, kBf16 = 30;

std::string number(std::uint64_t n, int size) {
    std::string out;
    for (int i = 0; i < size; ++i) out += static_cast<char>(n >> (8 * i) & 0xff);
    return out;
}
std::string text(const std::string& s) { return number(s.size(), 8) + s; }

// A GGUF header with a string, a list of strings and a number ahead of the tensors, as real files have.
std::string gguf(const std::vector<Tensor>& tensors) {
    std::string out = "GGUF" + number(3, 4) + number(tensors.size(), 8) + number(3, 8);
    out += text("general.architecture") + number(8, 4) + text("any");
    out += text("tokenizer.ggml.tokens") + number(9, 4) + number(8, 4) + number(2, 8) + text("a") + text("bc");
    out += text("any.block_count") + number(4, 4) + number(2, 4);
    for (const auto& [name, shape, kind] : tensors) {
        out += text(name) + number(shape.size(), 4);
        for (const auto side : shape) out += number(side, 8);
        out += number(kind, 4) + number(0, 8);
    }
    return out;
}

class CpuMatrices : public ::testing::Test {
protected:
    void SetUp() override { fs::create_directories(root_); }
    void TearDown() override {
        std::error_code ec;
        fs::remove_all(root_, ec);
    }
    fs::path write(const std::string& inside, const std::string& body) const {
        const fs::path file = root_ / fs::u8path(inside);
        fs::create_directories(file.parent_path());
        std::ofstream(file, std::ios::binary) << body;
        return file;
    }
    fs::path root_ = fs::temp_directory_path() / testsupport::perProcess("gaia_cpu_matrices");
};

}  // namespace

TEST_F(CpuMatrices, EveryHalfPrecisionMatrixIsNamedOncePerKind) {
    const auto file = write("m.gguf", gguf({{"blk.0.new_kind.weight", {2560, 32}, kF16},
                                            {"blk.11.new_kind.weight", {2560, 32}, kF16},
                                            {"helper.weight", {2048, 128}, kBf16},
                                            {"blk.0.attn_q.weight", {2048, 2048}, kQ4},
                                            {"blk.0.norm.weight", {2048}, kF16},
                                            {"scale.weight", {2048, 1}, kBf16},
                                            {"out.weight", {2048, 64}, kF32}}));
    EXPECT_EQ(cpuPlacements({file}), (std::vector<std::string>{"^blk[.][0-9]+[.]new_kind[.]weight$=CPU", "^helper[.]weight$=CPU"}));
}

TEST_F(CpuMatrices, ALayerStoredSmallerStaysOnTheGpu) {
    const auto file = write("m.gguf", gguf({{"blk.0.attn_q.weight", {2048, 64}, kF16}, {"blk.1.attn_q.weight", {2048, 64}, kQ4}}));
    EXPECT_EQ(cpuPlacements({file}), std::vector<std::string>{"^blk[.]0[.]attn_q[.]weight$=CPU"});
}

TEST_F(CpuMatrices, AnOutputMatrixDoesNotTakeEveryLayersOutputAlong) {
    const auto file = write("m.gguf", gguf({{"output.weight", {4096, 2048}, kF16}, {"blk.0.attn_output.weight", {2048, 2048}, kQ4}}));
    const auto placed = cpuPlacements({file});
    EXPECT_EQ(placed, std::vector<std::string>{"^output[.]weight$=CPU"});
    EXPECT_EQ(withoutCpuMatrices(withCpuMatrices("--parallel 3", placed)), "--parallel 3");
}

TEST_F(CpuMatrices, PlacementNamesAreLiteralAndEndAtTheTensorBoundary) {
    const auto file = write("m.gguf", gguf({{"blk.0.helper.weight", {2048, 64}, kF16},
                                            {"blk.12.helper.weight", {1024, 64}, kF16},
                                            {"blk.12.helper_weight.weight", {8192, 4096}, kQ4},
                                            {"blk.0.helper.weight_scale", {8192, 4096}, kQ4},
                                            {"other.helper.weight", {8192, 4096}, kQ4}}));
    EXPECT_EQ(cpuPlacements({file}), std::vector<std::string>{"^blk[.][0-9]+[.]helper[.]weight$=CPU"});
}

TEST_F(CpuMatrices, AModelThatIsAllHalfPrecisionStaysOnTheGpu) {
    const auto file = write("m.gguf", gguf({{"blk.0.attn_q.weight", {8192, 16384}, kBf16}, {"a.weight", {64, 64}, kF16}}));
    EXPECT_TRUE(cpuPlacements({file}).empty());
}

TEST_F(CpuMatrices, AFileThatIsNotAWholeModelIsAnError) {
    EXPECT_THROW(tensorSizes(root_ / "missing.gguf"), std::runtime_error);
    EXPECT_THROW(tensorSizes(write("a.gguf", "not a model")), std::runtime_error);
    const std::string whole = gguf({{"helper.weight", {2048, 128}, kBf16}});
    EXPECT_THROW(tensorSizes(write("b.gguf", whole.substr(0, whole.size() - 20))), std::runtime_error);
    EXPECT_THROW(tensorSizes(write("c.gguf", "GGUF" + number(3, 4) + std::string(16, '\xff'))),
                 std::runtime_error);
}

TEST_F(CpuMatrices, FindsTheDownloadedFileAndNotTheImageReader) {
    const std::string folder = "models--Org--Repo-GGUF/snapshots/abc/";
    const auto wanted = write(folder + "Repo-Q4_K_M.gguf", "x");
    write(folder + "Repo-Q8_0.gguf", "x");
    write(folder + "mmproj-F16.gguf", "x");
    EXPECT_EQ(modelFiles("Org/Repo-GGUF:Q4_K_M", root_.u8string()), std::vector<fs::path>{wanted});
    EXPECT_EQ(modelFiles(wanted.u8string(), ""), std::vector<fs::path>{wanted}) << "a file the person registered";
    EXPECT_TRUE(modelFiles("Org/Other-GGUF:Q4_K_M", root_.u8string()).empty());
}

TEST(CpuMatricesArgs, JoinTheTensorOverrideAlreadyThereAndComeOffAgain) {
    const std::vector<std::string> placements = {"^a[.]weight$=CPU", "^b[.]weight$=CPU"};
    const std::string tables = "--parallel 3 --override-tensor token_embd=Vulkan0";
    EXPECT_EQ(withCpuMatrices(tables, placements), tables + ",^a[.]weight$=CPU,^b[.]weight$=CPU");
    EXPECT_EQ(withoutCpuMatrices(withCpuMatrices(tables, placements)), tables);
    EXPECT_EQ(withCpuMatrices("--parallel 3", placements), "--parallel 3 --override-tensor ^a[.]weight$=CPU,^b[.]weight$=CPU");
    EXPECT_EQ(withoutCpuMatrices(withCpuMatrices("--parallel 3", placements)), "--parallel 3");
    EXPECT_EQ(withCpuMatrices(tables, {}), tables);
    const std::string custom = "--parallel 1 --override-tensor output.weight=CPU";
    EXPECT_EQ(withoutCpuMatrices(custom), custom);
}

TEST(CpuMatricesArgs, CustomRangesAndOrderingAreLeftAlone) {
    for (const auto* entry : {"^blk[.][0-7][.]ffn_gate[.]weight$=CPU", "^a[.]weight$=CPU,token_embd=Vulkan0",
                              "^b[.]weight$=CPU,^a[.]weight$=CPU", "^a.b[.]weight$=CPU"}) {
        const auto saved = std::string("--parallel 1 --override-tensor ") + entry;
        EXPECT_EQ(withoutCpuMatrices(saved), saved);
    }
}

TEST_F(CpuMatrices, CachedRevisionsAreNeverCombined) {
    const std::string cache = "models--Org--Repo-GGUF/";
    const auto half = gguf({{"blk.0.helper.weight", {1024, 64}, kF16}});
    write(cache + "snapshots/abc/Repo-Q4_K_M.gguf", half);
    const auto active = write(cache + "snapshots/def/Repo-Q4_K_M.gguf", gguf({{"blk.0.helper.weight", {8192, 8192}, kQ4}}));
    const auto lookup = [&] { return modelFiles("Org/Repo-GGUF:Q4_K_M", root_.u8string()); };
    EXPECT_THROW(lookup(), std::runtime_error);
    write(cache + "refs/main", "def\n");
    EXPECT_EQ(lookup(), std::vector<fs::path>{active});
    EXPECT_TRUE(cpuPlacements(lookup()).empty());
}

TEST_F(CpuMatrices, OnlyOneCompleteSetOfShardsMaySupplyPlacements) {
    const std::string folder = "models--Org--Repo-GGUF/snapshots/abc/";
    const auto half = gguf({{"blk.0.helper.weight", {1024, 64}, kF16}});
    write(folder + "Repo-mmproj-Q4_K_M.gguf", "x");
    write(folder + "imatrix-Q4_K_M.gguf", "x");
    write(folder + "Repo-Q4_K_M-extra.gguf", "x");
    const auto first = write(folder + "Repo-Q4_K_M-00001-of-00002.gguf", half);
    const auto lookup = [&] { return modelFiles("Org/Repo-GGUF:Q4_K_M", root_.u8string()); };
    EXPECT_THROW(lookup(), std::runtime_error);
    const auto last = write(folder + "Repo-Q4_K_M-00002-of-00002.gguf", half);
    EXPECT_EQ(lookup(), (std::vector<fs::path>{first, last}));
    EXPECT_EQ(modelFiles(first.u8string(), ""), lookup());
    EXPECT_THROW(cpuPlacements(lookup()), std::runtime_error);
    EXPECT_TRUE(modelFiles("Org/Repo-GGUF:Q4", root_.u8string()).empty());
    const auto whole = write(folder + "Other-Q4_K_M.gguf", half);
    EXPECT_THROW(lookup(), std::runtime_error);
    EXPECT_EQ(modelFiles("Org/Repo-GGUF:Other-Q4_K_M.gguf", root_.u8string()), std::vector<fs::path>{whole});
}
