# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

<#
.SYNOPSIS
    Unit tests for CppFailureKind.ps1, on lines copied from real STX job logs.

.EXAMPLE
    pwsh -File .github/scripts/tests/CppFailureKind.Tests.ps1
#>

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

. (Join-Path (Split-Path -Parent $PSScriptRoot) 'CppFailureKind.ps1')

$script:Passed = 0
$script:Failed = 0

function Assert-Equal {
    param($Expected, $Actual, [string]$Name)
    if ($Expected -eq $Actual) {
        $script:Passed++
        Write-Host "  [PASS] $Name"
    } else {
        $script:Failed++
        Write-Host "  [FAIL] $Name (expected '$Expected', got '$Actual')"
    }
}

$probe = "  probe: C:\tools\w64devkit\bin\mingw32-make.exe could not be executed -- Program 'mingw32-make.exe' failed to run: An Application Control policy has blocked this fileAt C:\x\CppBuildTools.ps1:153 char:19"
$configure = @'
    Building C object CMakeFiles/cmTC_83603.dir/testCCompiler.c.obj
    process_begin: CreateProcess(C:\tools\w64devkit\bin\cc.exe, C:\tools\w64devkit\bin\cc.exe -o testCCompiler.c.obj -c C:\x\testCCompiler.c, ...) failed.
    make (e=4551): An Application Control policy has blocked this file.
'@
$build = @'
[100%] Building RC object CMakeFiles/gaiacpp.dir/agents/gaiacpp/gaiacpp.rc.obj
process_begin: CreateProcess(C:\tools\w64devkit\bin\windres.exe, C:\tools\w64devkit\bin\windres.exe -O coff, ...) failed.
make (e=4551): An Application Control policy has blocked this file.
'@
$compileError = "C:/x/cpp/src/agent.cpp:120:15: error: 'foo' was not declared in this scope"

Write-Host "`nA program the machine blocks"
foreach ($case in @(
        @('failure', '', $probe, 'mingw32-make.exe'),
        @('skipped', '', $probe, 'mingw32-make.exe'),
        @('failure', '', $configure, 'cc.exe'),
        @('failure', '', $build, 'windres.exe'),
        @('failure', '', "Program 'tests_integration.exe' failed to run: An Application Control policy has blocked this file", 'tests_integration.exe'))) {
    $got = Get-CppFailure -BuildOutcome $case[0] -Phase $case[1] -BuildLog $case[2]
    Assert-Equal 'runner-setup' $got.Kind "$($case[3]) blocked is the runner's fault"
    Assert-Equal "blocked $($case[3]) with its Windows Application Control policy, so no test ran" $got.Detail "$($case[3]) is named"
}

Write-Host "`nA change that does not compile"
foreach ($mistake in @(
        $compileError,
        'collect2.exe: error: ld returned 1 exit status',
        'C:\x\cpp\src\agent.cpp(120,15): error C2065: ''foo'': undeclared identifier [C:\x\gaia_core.vcxproj]',
        'agent.obj : error LNK2019: unresolved external symbol "foo"')) {
    Assert-Equal 'build' (Get-CppFailure -BuildOutcome 'failure' -BuildLog $mistake).Kind "not the runner: $mistake"
    Assert-Equal 'build' (Get-CppFailure -BuildOutcome 'failure' -BuildLog "$mistake`n$build").Kind 'nor beside a blocked program'
}
Assert-Equal 'build' (Get-CppFailure -BuildOutcome 'failure' -BuildLog '').Kind 'an empty log blames nobody'
Assert-Equal 'runner-setup' (Get-CppFailure -BuildOutcome 'skipped').Kind 'a job that never reached the build is runner setup'
Assert-Equal 'runner-setup' (Get-CppFailure -BuildOutcome 'success' -Phase 'lemonade').Kind 'so is Lemonade not starting'

Write-Host "`nTests that ran"
$ran = "[  FAILED  ] A.B (12 ms)`n[  FAILED  ] A.B`n"
$got = Get-CppFailure -BuildOutcome 'success' -Phase 'tests' -TestLog $ran
Assert-Equal 'tests' $got.Kind 'a failing test is a failing test'
Assert-Equal 'failed tests: A.B' $got.Detail 'and is named once'

$load = $ran + '{"message":"Failed to load model ''Gemma-4-E4B-it-GGUF'': llama-server failed to start","param":"model"}'
$server = "[Info] (LlamaCpp) Loading model: Gemma-4-E4B-it-GGUF`r`n" +
    "[Error] (Process) 0.05 E llama_model_load: error loading model: vk::Queue::submit: ErrorOutOfDeviceMemory`r`n[Info] x"
$got = Get-CppFailure -BuildOutcome 'success' -Phase 'tests' -TestLog $load -ServerLog $server
Assert-Equal 'runner-setup' $got.Kind 'a model that will not load is the runner'
Assert-Equal 'could not load Gemma-4-E4B-it-GGUF (llama-server failed to start: vk::Queue::submit: ErrorOutOfDeviceMemory); failed tests: A.B' `
    $got.Detail "llama-server's own reason is given"
Assert-Equal 'could not load Gemma-4-E4B-it-GGUF (llama-server failed to start); failed tests: A.B' `
    (Get-CppFailure -BuildOutcome 'success' -Phase 'tests' -TestLog $load).Detail 'no server log, no invented reason'

Write-Host "`nTool model setup and retries"
$mixed = @'
[Info] (LlamaCpp) Loading model: Gemma-4-E4B-it-GGUF
[Error] (Process) 0.05 E mtmd_init_from_file: error: vk::Queue::submit: ErrorOutOfDeviceMemory
[Info] (LlamaCpp) Loading model: Gemma-4-E4B-it-GGUF
[Info] (WrappedServer) llama-server is ready at http://127.0.0.1:8001
[Info] (LlamaCpp) Loading model: Qwen3-VL-4B-Instruct-GGUF
[Error] (Process) 0.04 E llama_init_from_model: failed to initialize the context: another error
'@
$got = Get-CppFailure -Phase 'tests' -TestLog $load -ServerLog $mixed
Assert-Equal 'could not load Gemma-4-E4B-it-GGUF (llama-server failed to start: vk::Queue::submit: ErrorOutOfDeviceMemory); failed tests: A.B' `
    $got.Detail 'a retry and a later model must not replace the cause'
$next = $mixed + "`n[Info] (Server) Starting HTTP server on localhost:13305`n[Info] (LlamaCpp) Loading model: Gemma-4-E4B-it-GGUF"
Assert-Equal 'could not load Gemma-4-E4B-it-GGUF (llama-server failed to start); failed tests: A.B' `
    (Get-CppFailure -Phase 'tests' -TestLog $load -ServerLog $next).Detail 'a previous job cannot supply the reason'
$got = Get-CppFailure -Phase 'load Gemma-4-E4B-it-GGUF' -ServerLog $mixed
Assert-Equal 'runner-setup' $got.Kind 'a failed preload happens before CTest'
Assert-Equal 'could not load Gemma-4-E4B-it-GGUF (vk::Queue::submit: ErrorOutOfDeviceMemory) before any test ran' `
    $got.Detail 'name the model and its error when preloading fails'
Assert-Equal 'could not load Gemma-4-E4B-it-GGUF before any test ran' `
    (Get-CppFailure -Phase 'load Gemma-4-E4B-it-GGUF' -ServerLog $next).Detail 'a missing reason does not hide the model'
Assert-Equal 'could not load Qwen3-VL-4B-Instruct-GGUF (another error) before any test ran' `
    (Get-CppFailure -Phase 'load Qwen3-VL-4B-Instruct-GGUF' -ServerLog $mixed).Detail 'match the requested model exactly'
Assert-Equal 'could not load Gemma-4 before any test ran' `
    (Get-CppFailure -Phase 'load Gemma-4' -ServerLog $mixed).Detail 'no match on just a prefix'
Assert-Equal 'could not pull Gemma-4-E4B-it-GGUF before any test ran' `
    (Get-CppFailure -Phase 'pull Gemma-4-E4B-it-GGUF' -ServerLog $mixed).Detail 'a pull failure is not a model load'

Write-Host ""
Write-Host "Passed: $script:Passed  Failed: $script:Failed"
if ($script:Failed -gt 0) { exit 1 }
exit 0
