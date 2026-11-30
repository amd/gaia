// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

#include <gtest/gtest.h>

#include "../agents/gaiacpp/skill_grants.h"

using namespace gaia;

TEST(SkillGrants, OnlyShellExecutePermissionsNameAProgram) {
    const auto got = grantedPrograms({"shell:execute:pytest", "shell:execute:git", "network:read", "shell:execute:",
                                      "files:write:reports"});
    EXPECT_EQ(got, (std::set<std::string>{"pytest", "git"}));
}

TEST(SkillGrants, APlainPytestRunIsCovered) {
    for (const char* ok : {
             "pytest",
             "pytest -q",
             "pytest -x -q tests/",
             "pytest tests/test_core.py::TestThing::test_one -v",
             "pytest tests/test_core.py::test_param[a-1]",
             "pytest -k \"defaults and not slow\" --tb=short",
             "pytest -k 'flag_value' --maxfail=3 --no-header",
             "pytest -m unit --tb short -qq",
             "pytest -p no:cacheprovider tests",
             "python -m pytest -q tests/test_options.py",
             "python3 -m pytest --collect-only",
             "  pytest   -q  ",
         }) {
        EXPECT_TRUE(pytestRunIsCovered(ok)) << ok;
    }
}

TEST(SkillGrants, AnythingElseOnTheLineIsAskedAbout) {
    for (const char* ask : {
             "pytest; rm -rf build",
             "pytest && git push",
             "pytest | tee out.txt",
             "pytest > results.txt",
             "pytest $(cat args)",
             "pytest `cat args`",
             "pytest $TESTS",
             "pytest tests/*.py",
             "pytest # and more",
             "pytest \\\n -q",
             "pytest\n-q",
             "FOO=1 pytest",
             "PYTHONPATH=evil pytest",
             "env pytest",
             "sudo pytest",
             "./pytest",
             ".venv/bin/pytest",
             "/usr/bin/pytest",
             "pytestx",
             "python -m pytest.evil",
             "python -c 'import pytest'",
             "python script.py",
             "python -m pip install pytest",
             "",
             "   ",
         }) {
        EXPECT_FALSE(pytestRunIsCovered(ask)) << ask;
    }
}

TEST(SkillGrants, APytestRunMayEndByShorteningItsOutputAndNothingElse) {
    const auto covered = [](const std::string& line) { return pytestRunIsCovered(withoutOutputTrim(line)); };
    EXPECT_TRUE(covered("python3 -m pytest -q tests/ 2>&1"));
    EXPECT_TRUE(covered("python3 -m pytest -q tests/ 2>&1 | tail -20"));
    EXPECT_TRUE(covered("pytest -q | tail -5"));
    EXPECT_TRUE(covered("pytest -q 2>&1 | head -n 40"));
    EXPECT_EQ(withoutOutputTrim("pytest -q"), "pytest -q");
    // Anything that names a path, runs a second program or comes in another order still asks.
    EXPECT_FALSE(covered("pytest -q 2>&1 | tail -20 | sh"));
    EXPECT_FALSE(covered("pytest -q | tail -f /etc/passwd"));
    EXPECT_FALSE(covered("pytest -q | tail -c 5"));
    EXPECT_FALSE(covered("pytest -q > out.txt"));
    EXPECT_FALSE(covered("pytest -q 2>/tmp/x"));
    EXPECT_FALSE(covered("pytest -q | tail -20 2>&1"));
    EXPECT_FALSE(covered("pytest -q; rm -rf x | tail -1"));
    EXPECT_FALSE(covered("pytest -q $(cat x) | tail -1"));
    EXPECT_FALSE(covered("pytest -q | tail -1 && python3 -c 1"));
}

TEST(SkillGrants, FlagsThatChangeWhatRunsOrWriteFilesAreAskedAbout) {
    for (const char* ask : {
             "pytest --pdb",
             "pytest --trace",
             "pytest -c /tmp/evil.ini",
             "pytest --rootdir=/tmp",
             "pytest -o addopts=--pdb",
             "pytest --override-ini addopts=-pevil",
             "pytest --junitxml=out.xml",
             "pytest --basetemp=/tmp/x",
             "pytest -p evil_plugin",
             "pytest -p no:",
             "pytest -pevil",
             "pytest --tb=bogus",
             "pytest --maxfail=many",
             "pytest -k",
             "pytest --cov",
             "pytest -n 4",
             "pytest --lf",
             "pytest -xq",
         }) {
        EXPECT_FALSE(pytestRunIsCovered(ask)) << ask;
    }
}

TEST(SkillGrants, ATestPathOutsideTheFolderIsAskedAbout) {
    for (const char* ask : {
             "pytest /etc",
             "pytest ../other/tests",
             "pytest tests/../../other",
             "pytest C:/other/tests",
             "pytest tests[1]/x.py",
         }) {
        EXPECT_FALSE(pytestRunIsCovered(ask)) << ask;
    }
    EXPECT_TRUE(pytestRunIsCovered("pytest tests/unit/..hidden/test_a.py")) << "two dots inside a name are a name";
}

TEST(SkillGrants, OnlyOnePlainCommandInsideTheFolderIsPutToTheRules) {
    EXPECT_EQ(*grantableWords("git status"), (std::vector<std::string>{"git", "status"}));
    EXPECT_EQ(*grantableWords("  gh issue list --limit 5  "), (std::vector<std::string>{"gh", "issue", "list", "--limit", "5"}));
    EXPECT_EQ(*grantableWords("git log --format=short src/app.py"),
              (std::vector<std::string>{"git", "log", "--format=short", "src/app.py"}));
    EXPECT_EQ(*grantableWords("git commit -m \"fix parser\""), (std::vector<std::string>{"git", "commit", "-m", "fix parser"}));
    for (const char* no : {"", "   ", "git status; ls", "git status && ls", "git status | cat", "git status > out",
                           "git status $(id)", "git status `id`", "git status $HOME", "git add *", "git status # x",
                           "git -C /etc status", "git -C/etc status", "git --git-dir=/tmp/x status",
                           "git diff --output=/tmp/x", "git diff ../other", "python a/../../b.py", "git show C:/x",
                           "FOO=1 git status", "git status\nls", "git diff [-]-output=x", "git log -- a[1].py", "git log --author=\"a;b\"", "git st\xC3\xA9tus"}) {
        EXPECT_FALSE(grantableWords(no).has_value()) << no;
    }
}

TEST(SkillGrants, OnlyAPlainAllowFromTheRulesIsAYes) {
    EXPECT_TRUE(grantCheckAllows("{\"outcome\": \"allow\", \"reason\": \"\"}\n"));
    EXPECT_FALSE(grantCheckAllows("{\"outcome\": \"confirm\", \"reason\": \"asks\"}"));
    EXPECT_FALSE(grantCheckAllows("{\"outcome\": \"refuse\", \"reason\": \"no\"}"));
    EXPECT_FALSE(grantCheckAllows("usage: gaia skill [-h] <subcommand>"));
    EXPECT_FALSE(grantCheckAllows(""));
    EXPECT_FALSE(grantCheckAllows("allow"));
    EXPECT_FALSE(grantCheckAllows("{\"outcome\": [\"allow\"]}"));
    EXPECT_FALSE(grantCheckAllows("{not json"));
}

TEST(SkillGrants, ALeadingCdIsSplitOffOnlyInItsPlainForm) {
    const auto split = leadingCd("cd /work/proj && python3 -m pytest -q");
    ASSERT_TRUE(split.has_value());
    EXPECT_EQ(split->first, "/work/proj");
    EXPECT_EQ(split->second, "python3 -m pytest -q");
    EXPECT_EQ(leadingCd("  cd  sub/dir  &&  git status")->first, "sub/dir");
    EXPECT_EQ(leadingCd("cd a && cd b && pytest")->second, "cd b && pytest") << "the rest is judged as written";
    for (const char* no : {"pytest -q", "cd /work/proj", "cd /work/proj &&", "cd /work/proj; pytest", "cd /work/proj || pytest",
                           "cd \"/work/my proj\" && pytest", "cd $HOME && pytest", "cd ~/proj && pytest",
                           "cd - && pytest", "cd -P x && pytest", "cdx y && pytest", "cd a b && pytest", "",
                           "cd .. && pytest", "cd link/../.. && pytest", "cd a/../b && pytest"}) {
        EXPECT_FALSE(leadingCd(no).has_value()) << no;
    }
}
