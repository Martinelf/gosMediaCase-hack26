param([ValidateRange(1,65535)][int]$Port = 8091)
$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot
$pythonPath = Join-Path $PSScriptRoot 'runtime\video-venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $pythonPath)) { throw 'Existing Python environment is missing: runtime/video-venv. No automatic downloads are performed.' }
$env:PYTHONUTF8 = '1'
Write-Host "http://127.0.0.1:$Port"
& $pythonPath -m uvicorn app.main:app --host 127.0.0.1 --port $Port --workers 1
if ($LASTEXITCODE -ne 0) { throw 'Server exited with an error. See the output above.' }
