param([ValidateSet('Check','Start','Stop')][string]$Action='Check')
$ErrorActionPreference='Stop'
$projectRoot=[IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
$pythonPath=Join-Path $projectRoot '.venv\Scripts\python.exe'
Push-Location -LiteralPath $projectRoot
try {
    switch ($Action) {
        'Check' { & $pythonPath -m src.channels.feishu --check }
        'Start' { & $pythonPath -m src.channels.feishu }
        'Stop'  { & $pythonPath -m src.channels.feishu --stop }
    }
    $resultCode=$LASTEXITCODE
} finally { Pop-Location }
exit $resultCode
