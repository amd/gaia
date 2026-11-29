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
