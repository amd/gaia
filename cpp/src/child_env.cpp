// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

// Kept out of process.cpp so code that only sets a scope does not link the process runner.

#include "gaia/process.h"

#include <map>
#include <string>
#include <utility>

namespace gaia {

namespace {
// The variables of the ChildEnvScope alive on this thread, if any.
thread_local const std::map<std::string, std::string>* t_childEnv = nullptr;
}  // namespace

ChildEnvScope::ChildEnvScope(std::map<std::string, std::string> vars) : vars_(std::move(vars)), previous_(t_childEnv) {
    if (previous_) vars_.insert(previous_->begin(), previous_->end());
    t_childEnv = &vars_;
}

ChildEnvScope::~ChildEnvScope() { t_childEnv = previous_; }

const std::map<std::string, std::string>& ChildEnvScope::current() {
    static const std::map<std::string, std::string> none;
    return t_childEnv ? *t_childEnv : none;
}

}  // namespace gaia
