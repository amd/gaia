# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

<#
.SYNOPSIS
    Says whether the STX integration job failed on the machine or on the change.

.DESCRIPTION
    Dot-sourced by the "Classify the failure" step in .github/workflows/build_cpp.yml
    and covered by .github/scripts/tests/CppFailureKind.Tests.ps1. Takes log text and
    returns text, so it is tested off Windows. Targets Windows PowerShell 5.1.
#>

function Get-BlockedProgram {
    <#
    .SYNOPSIS
        The program Windows' Application Control policy refused to start, or $null.
    #>
    param([AllowEmptyString()][AllowNull()][string]$Log)

    if (-not $Log) { return $null }
    $at = $Log.IndexOf('An Application Control policy has blocked this file')
    if ($at -lt 0) { return $null }
    # PowerShell and make each name the program just before the reason.
    $named = [regex]::Matches($Log.Substring(0, $at), "Program '([^'\r\n]+)' failed to run|CreateProcess\(([^,\r\n]+),")
    if ($named.Count -eq 0) { return 'a program' }
    $last = $named[$named.Count - 1]
    $path = if ($last.Groups[1].Success) { $last.Groups[1].Value } else { $last.Groups[2].Value }
    return ($path -split '[\\/]')[-1]
}

function Get-CppFailure {
    <#
    .SYNOPSIS
        Kind ("runner-setup", "build" or "tests") and one line of detail for a failed job.

    .PARAMETER BuildLog
        Output of the build-tools step, or of the build step once that has started.

    .PARAMETER Phase
        Empty before Lemonade starts, then "lemonade", then "tests".
    #>
    param(
        [string]$BuildOutcome = '',
        [string]$Phase = '',
        [AllowEmptyString()][AllowNull()][string]$BuildLog = '',
        [AllowEmptyString()][AllowNull()][string]$TestLog = '',
        [AllowEmptyString()][AllowNull()][string]$ServerLog = ''
    )

    if ($Phase -eq '') {
        # A compile or link error in the change outranks a blocked program in the same parallel build.
        $compileError = $BuildLog -match ':\d+: (fatal )?error: |: error: ld returned |: (fatal )?error (C|LNK)\d+'
        $blocked = Get-BlockedProgram -Log $BuildLog
        if ($blocked -and -not $compileError) {
            return @{ Kind = 'runner-setup'; Detail = "blocked $blocked with its Windows Application Control policy, so no test ran" }
        }
        if ($BuildOutcome -eq 'failure') {
            return @{ Kind = 'build'; Detail = "could not build the integration tests: a compile error in this change, or a toolchain the runner blocks (see 'Attribute a C++ toolchain failure')" }
        }
        return @{ Kind = 'runner-setup'; Detail = 'failed while preparing Python, Lemonade or the build tools, before any test ran' }
    }
    if ($Phase -eq 'lemonade') {
        return @{ Kind = 'runner-setup'; Detail = 'could not start Lemonade or load its first model, before any test ran' }
    }

    $failed = @([regex]::Matches($TestLog, '(?m)^\[  FAILED  \] (\w+\.\w+)\s*$') |
        ForEach-Object { $_.Groups[1].Value } | Sort-Object -Unique)
    $load = [regex]::Match($TestLog, "Failed to load model '([^']+)': ([^`"\\]+)")
    if ($load.Success) {
        # Lemonade's answer says only that llama-server failed; its log holds llama-server's own reason.
        $why = $load.Groups[2].Value.Trim()
        $reasons = [regex]::Matches($ServerLog, '(?:error loading model|failed to initialize the context): ([^\r\n]+)')
        if ($reasons.Count -gt 0) { $why += ': ' + $reasons[$reasons.Count - 1].Groups[1].Value.Trim() }
        return @{ Kind = 'runner-setup'; Detail = "could not load $($load.Groups[1].Value) ($why); failed tests: $($failed -join ', ')" }
    }
    return @{ Kind = 'tests'; Detail = "failed tests: $(if ($failed) { $failed -join ', ' } else { 'see the job log' })" }
}
