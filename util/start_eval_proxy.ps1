# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
# Called inside the scored lane's try/finally. Start-Isolated strips judge
# credentials. Only gaia_resilience arms faults, all lanes record requests.
$recordingId = [guid]::NewGuid().ToString()
$upstream = $env:LEMONADE_BASE_URL
$proxy = Start-Isolated @("src/gaia/eval/provider_fault.py","--port","13306","--upstream",$upstream,"--record-requests",$recordingId) "$PWD" `
  (Join-Path $PWD "eval-out\provider-fault.log") (Join-Path $PWD "eval-out\provider-fault.err.log")
if (-not $proxy) { throw "Could not start the eval proxy. See eval-out\provider-fault.err.log." }
$url = "http://127.0.0.1:13306"
foreach ($attempt in 1..6) {
    if ($proxy.HasExited) { break }
    try {
        $state = Invoke-RestMethod -Uri "$url/__provider_fault__/state" -TimeoutSec 5
        if ($state.recording_id -eq $recordingId -and $null -ne $state.request_seq) {
            $env:LEMONADE_BASE_URL = $url
            $env:GAIA_PROVIDER_FAULT_URL = $url
            return $proxy
        }
    } catch {
        Write-Host "Waiting for the eval proxy (attempt $attempt)..."
    }
    Start-Sleep -Seconds 2
}
if (-not $proxy.HasExited) { Stop-Process -Id $proxy.Id -Force }
throw "Eval proxy not ready on port 13306. See eval-out\provider-fault.err.log."
