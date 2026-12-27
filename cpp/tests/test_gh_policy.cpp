// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include <gtest/gtest.h>
#include <gaia/gh_policy.h>

#include <string>

using namespace gaia;

namespace {

GhAccess tier(const std::string& command, bool posix = true) { return classifyGhCommand(command, posix).access; }

}  // namespace

TEST(GhPolicyTest, ListedReadsRunUnasked) {
    for (const char* read : {"gh issue list -R acme-labs/widgetworks -L 3",
                             "gh issue view 139 --repo acme-labs/widgetworks --comments",
                             "gh pr view 140 --repo=acme-labs/widgetworks --json title,state",
                             "gh pr checks 140 -R amd/gaia", "gh pr diff 12", "gh repo view amd/gaia",
                             "gh release list -R amd/gaia --limit 5", "gh run view 123 --log-failed",
                             "gh search issues crash --repo amd/gaia", "gh label list -R amd/gaia",
                             "gh auth status --json hosts", "gh api repos/amd/gaia/issues --jq '.[].title'",
                             "gh api -X GET repos/amd/gaia/pulls", "gh api --method=get repos/amd/gaia",
                             "gh api \"notifications?all=false&per_page=50\" --jq \".[]|[.reason]|@tsv\"",
                             "gh api 'repos/{owner}/{repo}/issues'", "gh issue list 2>/dev/null"}) {
        EXPECT_EQ(tier(read), GhAccess::Read) << read;
    }
    // The shell parser refuses an unquoted { or }, so that form is asked about rather than run unasked.
    EXPECT_EQ(tier("gh api repos/{owner}/{repo}/issues"), GhAccess::Other);
    // cmd.exe would run a gh.bat from the current folder, so nothing runs unasked there; refusals still hold.
    EXPECT_EQ(tier("gh issue list -R amd/gaia", false), GhAccess::Other) << "cmd.exe";
    EXPECT_EQ(tier("gh issue comment 1 --body hi", false), GhAccess::Other) << "cmd.exe";
    EXPECT_EQ(tier("gh pr merge 1", false), GhAccess::Refused) << "cmd.exe";
    EXPECT_EQ(tier("gh.exe issue close 1", false), GhAccess::Refused) << "cmd.exe";
}

TEST(GhPolicyTest, ListedWritesAreAskedAbout) {
    for (const char* write : {"gh issue comment 142 -R acme-labs/widgetworks --body 'looking into this'",
                              "gh issue create --title Bug --body text", "gh issue edit 3 --add-label bug",
                              "gh pr create --base main --head fix", "gh pr comment 4 -b hi",
                              "gh label create urgent --color ff0000"}) {
        EXPECT_EQ(tier(write), GhAccess::Write) << write;
    }
}

TEST(GhPolicyTest, MergesClosesDeletesAndApiWritesAreRefused) {
    for (const char* refused : {"gh pr merge 140 --repo acme-labs/widgetworks", "gh pr close 140", "gh issue close 1",
                                "gh label delete bug", "gh repo delete amd/gaia --yes", "gh release delete v1",
                                "gh api -X POST repos/acme-labs/widgetworks/issues/142/labels -f labels=urgent",
                                "gh api repos/x/y/issues -f title=t", "gh api repos/x/y -XPATCH",
                                "gh api --method DELETE repos/x/y", "gh api repos/x/y --input body.json",
                                "gh api -Ftitle=t repos/x/y", "gh api graphql -f query=q",
                                "gh api repos/x/y --hostname evil.example",
                                "gh issue list && gh pr merge 1", "echo ok; gh pr merge 1 -R x/y"}) {
        const GhVerdict v = classifyGhCommand(refused);
        EXPECT_EQ(v.access, GhAccess::Refused) << refused;
        EXPECT_FALSE(v.reason.empty()) << refused;
    }
}

// Anything the table can't vouch for is left to the shell's usual card.
TEST(GhPolicyTest, AnythingUncertainIsLeftToTheShell) {
    for (const char* other : {"gh issue list | head", "gh issue list; rm -rf x", "gh issue list > out.txt",
                              "gh pr view 1 --web", "gh run view 1 --watch", "gh issue comment 1 --body-file notes.txt",
                              "gh issue comment 1 -e", "gh auth status -t", "gh auth status --show-token",
                              "gh auth token", "gh alias set x y", "gh extension install a/b", "gh config set x y",
                              "gh repo view --unknown-flag", "gh issue list -Lw", "gh -R x/y issue list",
                              "gh issue --body list comment 42", "gh issue list -S *", "gh issue list {--web,x}",
                              "gh issue list $(whoami)", "/tmp/gh issue list", "GH_HOST=evil gh issue list",
                              "gh api https://evil.example/x", "gh api -X", "gh api", "gh issue", "gh",
                              "gh repo clone amd/gaia", "git status"}) {
        EXPECT_EQ(tier(other), GhAccess::Other) << other;
    }
}
