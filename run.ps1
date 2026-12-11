param([string]$RuntimeRoot = (Join-Path $PSScriptRoot 'runtime'), [ValidateRange(1,65535)][int]$Port = 8091)
$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot
# Reuse an existing environment with the complete application dependencies.
$pythonPath = $null
foreach ($environment in @('video-venv', 'asr-venv')) {
    $candidate = Join-Path $RuntimeRoot "$environment\Scripts\python.exe"
    if (-not (Test-Path -LiteralPath $candidate)) { continue }
    & $candidate -c "import importlib.util,sys; sys.exit(0 if all(importlib.util.find_spec(m) for m in ['fastapi','uvicorn','httpx','pydantic_settings','PIL','reportlab','fitz','openpyxl']) else 1)"
    if ($LASTEXITCODE -eq 0) { $pythonPath = $candidate; break }
}
if (-not $pythonPath) { throw 'No existing Python environment contains all application dependencies. Install requirements.txt into the application environment. No automatic downloads are performed.' }
$env:PYTHONUTF8 = '1'
Write-Host "http://127.0.0.1:$Port"
& $pythonPath -m uvicorn app.main:app --host 127.0.0.1 --port $Port --workers 1
if ($LASTEXITCODE -ne 0) { throw 'Server exited with an error. See the output above.' }
