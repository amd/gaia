// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// The shared string helpers in cpp/src/text_util.h, at their edges: empty input,
// bytes >= 0x80, embedded NULs, and every byte value.

#include <gtest/gtest.h>

#include <cctype>
#include <string>
#include <vector>

#include "path_utils.h"
#include "text_util.h"

using gaia::detail::endsWith;
using gaia::detail::join;
using gaia::detail::lowerAscii;
using gaia::detail::programName;
using gaia::detail::splitLines;
using gaia::detail::splitNonEmpty;
using gaia::detail::startsWith;
using gaia::detail::trim;
using gaia::detail::trimAllSpace;

namespace {

std::string withNul(const char* a, const char* b) {
    std::string s(a);
    s.push_back('\0');
    s += b;
    return s;
}

}  // namespace

TEST(TextUtilLowerAscii, EmptyStaysEmpty) { EXPECT_EQ(lowerAscii(""), ""); }

TEST(TextUtilLowerAscii, LowersOnlyAsciiLetters) {
    EXPECT_EQ(lowerAscii("MiXeD 123 _-[]@`{"), "mixed 123 _-[]@`{");
}

TEST(TextUtilLowerAscii, MatchesTheCLocaleForEveryAsciiByte) {
    // The copies it replaced used std::tolower in the C locale; ASCII must not move.
    for (int c = 0; c < 128; ++c) {
        const std::string in(1, static_cast<char>(c));
        EXPECT_EQ(lowerAscii(in), std::string(1, static_cast<char>(std::tolower(c)))) << "byte " << c;
    }
}

TEST(TextUtilLowerAscii, LeavesEveryHighByteAlone) {
    for (int c = 128; c < 256; ++c) {
        const std::string in(1, static_cast<char>(c));
        EXPECT_EQ(lowerAscii(in), in) << "byte " << c;
    }
}

TEST(TextUtilLowerAscii, KeepsUtf8Intact) {
    // "ÄÖÜ" and a Cyrillic capital: a byte-wise locale lower would corrupt them.
    const std::string utf8 = "\xC3\x84\xC3\x96\xC3\x9C \xD0\x96 ABC";
    EXPECT_EQ(lowerAscii(utf8), "\xC3\x84\xC3\x96\xC3\x9C \xD0\x96 abc");
}

TEST(TextUtilLowerAscii, KeepsEmbeddedNul) {
    const std::string out = lowerAscii(withNul("AB", "CD"));
    EXPECT_EQ(out, withNul("ab", "cd"));
    EXPECT_EQ(out.size(), 5u);
}

TEST(TextUtilTrim, EmptyAndAllSpace) {
    EXPECT_EQ(trim(""), "");
    EXPECT_EQ(trim(" \t\r\n "), "");
    EXPECT_EQ(trimAllSpace(""), "");
    EXPECT_EQ(trimAllSpace(" \t\r\n\f\v"), "");
}

TEST(TextUtilTrim, TrimLeavesFormFeedAndVerticalTabButTrimAllSpaceDoesNot) {
    EXPECT_EQ(trim("\f x \v"), "\f x \v");
    EXPECT_EQ(trimAllSpace("\f x \v"), "x");
}

TEST(TextUtilTrim, KeepsInnerSpaceAndOneCharacter) {
    EXPECT_EQ(trim("  a  b  "), "a  b");
    EXPECT_EQ(trim("x"), "x");
    EXPECT_EQ(trim(" x"), "x");
    EXPECT_EQ(trim("x "), "x");
}

TEST(TextUtilTrim, NulIsNotSpace) {
    const std::string nulEdges = withNul("", "a") + std::string(1, '\0');
    EXPECT_EQ(trim(nulEdges), nulEdges);
    EXPECT_EQ(trim(" " + withNul("a", "b") + " "), withNul("a", "b"));
}

TEST(TextUtilTrim, NonBreakingSpaceIsNotTrimmed) {
    // U+00A0 is two bytes in UTF-8; neither is ASCII space.
    EXPECT_EQ(trim("\xC2\xA0x\xC2\xA0"), "\xC2\xA0x\xC2\xA0");
    EXPECT_EQ(trimAllSpace("\xC2\xA0x\xC2\xA0"), "\xC2\xA0x\xC2\xA0");
}

TEST(TextUtilSplitLines, EmptyIsOneEmptyLine) {
    EXPECT_EQ(splitLines(""), std::vector<std::string>{""});
}

TEST(TextUtilSplitLines, KeepsEmptyFieldsLikePythonSplit) {
    EXPECT_EQ(splitLines("\n"), (std::vector<std::string>{"", ""}));
    EXPECT_EQ(splitLines("a\n\nb\n"), (std::vector<std::string>{"a", "", "b", ""}));
}

TEST(TextUtilSplitLines, KeepsCarriageReturnAndNul) {
    EXPECT_EQ(splitLines("a\r\nb"), (std::vector<std::string>{"a\r", "b"}));
    EXPECT_EQ(splitLines(withNul("a", "b\nc")), (std::vector<std::string>{withNul("a", "b"), "c"}));
}

TEST(TextUtilSplitNonEmpty, DropsEmptyFields) {
    EXPECT_TRUE(splitNonEmpty("", ';').empty());
    EXPECT_TRUE(splitNonEmpty(";;;", ';').empty());
    EXPECT_EQ(splitNonEmpty(";a;;b;", ';'), (std::vector<std::string>{"a", "b"}));
    EXPECT_EQ(splitNonEmpty("a", ';'), std::vector<std::string>{"a"});
}

TEST(TextUtilSplitNonEmpty, SplitsOnNulAndKeepsHighBytes) {
    EXPECT_EQ(splitNonEmpty(withNul("a", "b"), '\0'), (std::vector<std::string>{"a", "b"}));
    EXPECT_EQ(splitNonEmpty("\xC3\xA9;\xC3\xA8", ';'), (std::vector<std::string>{"\xC3\xA9", "\xC3\xA8"}));
}

TEST(TextUtilJoin, EmptySingleAndEmptySeparator) {
    EXPECT_EQ(join({}, ", "), "");
    EXPECT_EQ(join({"a"}, ", "), "a");
    EXPECT_EQ(join({"a", "b"}, ""), "ab");
    EXPECT_EQ(join({"", ""}, ","), ",");
}

TEST(TextUtilJoin, RoundTripsSplitLines) {
    for (const std::string s : {"", "\n", "a\nb", "a\n\nb\n", "\n\n"}) {
        EXPECT_EQ(join(splitLines(s), "\n"), s) << s;
    }
}

TEST(TextUtilJoin, SeparatorMayHoldNul) {
    EXPECT_EQ(join({"a", "b"}, std::string(1, '\0')), withNul("a", "b"));
}

TEST(TextUtilAffixes, EmptyAffixAlwaysMatches) {
    EXPECT_TRUE(startsWith("", ""));
    EXPECT_TRUE(endsWith("", ""));
    EXPECT_TRUE(startsWith("abc", ""));
    EXPECT_TRUE(endsWith("abc", ""));
}

TEST(TextUtilAffixes, LongerAffixNeverMatches) {
    EXPECT_FALSE(startsWith("ab", "abc"));
    EXPECT_FALSE(endsWith("bc", "abc"));
    EXPECT_FALSE(startsWith("", "a"));
}

TEST(TextUtilAffixes, CaseAndNulCount) {
    EXPECT_FALSE(startsWith("Data:", "data:"));
    EXPECT_TRUE(endsWith("/API/v1", "/v1"));
    EXPECT_FALSE(endsWith(withNul("x", "/api/v1"), std::string("/api/v1\0", 8)));
    EXPECT_TRUE(startsWith(withNul("a", "b"), withNul("a", "")));
}

TEST(TextUtilProgramName, DropsFoldersCaseAndWindowsSuffixes) {
    EXPECT_EQ(programName("grep"), "grep");
    EXPECT_EQ(programName("/usr/bin/Curl"), "curl");
    EXPECT_EQ(programName("C:\\Git\\usr\\bin\\grep.EXE"), "grep");
    for (const char* ext : {".exe", ".cmd", ".bat", ".com"}) {
        EXPECT_EQ(programName(std::string("dir/Tool") + ext), "tool") << ext;
    }
    EXPECT_EQ(programName("python3.12"), "python3.12");
    EXPECT_EQ(programName("run.sh"), "run.sh");
    EXPECT_EQ(programName("dir.exe/tool"), "tool");
}

TEST(TextUtilProgramName, DropsStackedSuffixesInAnyOrder) {
    EXPECT_EQ(programName("curl.com.exe"), "curl");
    EXPECT_EQ(programName("curl.exe.com"), "curl");
    EXPECT_EQ(programName("curl.cmd.bat.exe"), "curl");
}

TEST(TextUtilProgramName, KeepsANameThatIsOnlyASuffix) {
    EXPECT_EQ(programName(""), "");
    EXPECT_EQ(programName("bin/"), "");
    EXPECT_EQ(programName(".exe"), ".exe");
    EXPECT_EQ(programName("a.exe"), "a");
}

TEST(PathUtils, ParentFolderStopsAtARootAndKeepsADrivesSlash) {
    const std::vector<std::pair<std::string, std::vector<std::string>>> climbs = {
        {"C:\\work\\proj\\stats.py", {"C:\\work\\proj", "C:\\work", "C:\\"}},
        {"c:/work/proj/", {"c:/work", "c:/"}},
        {"c:/x", {"c:/"}},
        {"c://x//y", {"c://x", "c:/"}},
        {"/work/proj", {"/work", "/"}},
        {"\\\\server\\share\\a\\b", {"\\\\server\\share\\a", "\\\\server\\share"}},
        {"//server/share/a", {"//server/share"}},
        {"a/b/c", {"a/b", "a"}},
        // Roots, bare names, and paths relative to a drive's current folder have no parent to name.
        {"C:\\", {}}, {"c:/", {}}, {"c:", {}}, {"c:notes/a", {}}, {"/", {}}, {"", {}}, {"a", {}},
        {"\\\\server\\share\\", {}}, {"\\\\server\\share", {}}, {"\\\\server", {}}, {"//", {}},
    };
    for (const auto& [path, want] : climbs) {
        std::vector<std::string> got;
        for (std::string up = gaia::paths::parentFolder(path); !up.empty() && got.size() < 9;
             up = gaia::paths::parentFolder(up)) {
            got.push_back(up);
        }
        EXPECT_EQ(got, want) << path;
    }
}
