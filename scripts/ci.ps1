# Local CI quality gate - no GitHub required.
#   powershell -ExecutionPolicy Bypass -File scripts/ci.ps1 [-SkipFrontend]
# Steps: full pytest suite (includes retrieval quality gates) -> frontend
# typecheck/unit tests/build. Any failing step exits non-zero.
param([switch]$SkipFrontend, [switch]$WithFrontendTests, [switch]$SingleProcess)
$ErrorActionPreference = 'Stop'
$root = [System.IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
Set-Location $root
$python = Join-Path $root '.venv\Scripts\python.exe'

Write-Host '== 1/2 Backend: isolated pytest batches (含检索质量门禁) ==' -ForegroundColor Cyan
if ($SingleProcess) {
    & $python -m pytest -q
} else {
    $ciStamp = Get-Date -Format 'yyyyMMdd-HHmmss-fff'
    $ciOutput = Join-Path '.runtime/local-ci' $ciStamp
    & $python scripts/test_batches.py --output $ciOutput
}
if ($LASTEXITCODE -ne 0) { throw "pytest failed ($LASTEXITCODE)" }

if (-not $SkipFrontend) {
    Write-Host '== 2/2 Frontend: typecheck + vitest + build ==' -ForegroundColor Cyan
    Set-Location (Join-Path $root 'frontend')
    if (-not (Test-Path 'node_modules')) { npm ci }
    npm run typecheck
    if ($LASTEXITCODE -ne 0) { throw "frontend typecheck failed ($LASTEXITCODE)" }
    npm test
    if ($LASTEXITCODE -ne 0) { throw "frontend unit tests failed ($LASTEXITCODE)" }
    npm run build
    if ($LASTEXITCODE -ne 0) { throw "frontend build failed ($LASTEXITCODE)" }
    Set-Location $root
}
Write-Host 'LOCAL CI PASSED' -ForegroundColor Green
