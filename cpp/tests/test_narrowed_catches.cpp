// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// CleanConsole's answer search used to swallow every exception; it now takes only
// a JSON failure. Each test drives a case where that failure is expected. The
// agent's streamed-reply catch is driven by AgentStreaming tests in
// test_agent_resilience.cpp (an SSE body is not JSON and falls through).

#include <gtest/gtest.h>

#include <iostream>
#include <sstream>
#include <string>

#include <gaia/clean_console.h>

namespace {

class CoutCapture {
public:
    CoutCapture() : oldBuf_(std::cout.rdbuf(captured_.rdbuf())) {}
    ~CoutCapture() { std::cout.rdbuf(oldBuf_); }
    CoutCapture(const CoutCapture&) = delete;
    CoutCapture& operator=(const CoutCapture&) = delete;
    std::string str() const { return captured_.str(); }

private:
    std::ostringstream captured_;
    std::streambuf* oldBuf_;
};

}  // namespace

TEST(NarrowedCatches, FinalAnswerSkipsBracesThatAreNotJsonAndFindsTheAnswer) {
    gaia::CleanConsole console;
    CoutCapture cap;
    EXPECT_NO_THROW(console.printFinalAnswer(R"(Set {not json} then {"answer": "Found it"})"));
    EXPECT_NE(cap.str().find("Found it"), std::string::npos) << cap.str();
}

TEST(NarrowedCatches, FinalAnswerOfOnlyBrokenJsonPrintsTheText) {
    gaia::CleanConsole console;
    CoutCapture cap;
    EXPECT_NO_THROW(console.printFinalAnswer("{\"answer\": \"cut off}"));
    EXPECT_NE(cap.str().find("cut off"), std::string::npos) << cap.str();
}

TEST(NarrowedCatches, FinalAnswerNestedTooDeepIsSkippedNotThrown) {
    // parseBoundedJson rejects this depth with a json::parse_error.
    gaia::CleanConsole console;
    CoutCapture cap;
    const std::string deep =
        R"({"answer": )" + std::string(300, '[') + "1" + std::string(300, ']') + "} plain words";
    EXPECT_NO_THROW(console.printFinalAnswer(deep));
    EXPECT_NE(cap.str().find("plain words"), std::string::npos);
}
