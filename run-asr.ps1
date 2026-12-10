param([ValidateRange(1,65535)][int]$Port = 8001)
$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot
$pythonPath = Join-Path $PSScriptRoot 'runtime\asr-venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $pythonPath)) { throw 'Existing Python environment is missing: runtime/asr-venv. No automatic downloads are performed.' }
$env:PYTHONUTF8 = '1'
Write-Host "http://127.0.0.1:$Port"
& $pythonPath -m uvicorn asr.main:app --host 127.0.0.1 --port $Port --workers 1
if ($LASTEXITCODE -ne 0) { throw 'Server exited with an error. See the output above.' }
