param([string]$RuntimeRoot = 'D:\hackatons\hack_ai_2026\proj\runtime', [ValidateRange(1,65535)][int]$Port = 8001)
$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot
$pythonPath = Join-Path $RuntimeRoot 'asr-venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $pythonPath)) { throw 'Existing Python environment is missing: runtime/asr-venv. No automatic downloads are performed.' }
$env:PYTHONUTF8 = '1'
$env:AI_CACHE_ROOT = Join-Path $RuntimeRoot 'asr-cache'
$env:GIGAAM_LOCAL_ONLY = 'true'
$env:GIGAAM_MODEL = 'v3_e2e_ctc'
Write-Host "http://127.0.0.1:$Port"
& $pythonPath -m uvicorn asr.main:app --host 127.0.0.1 --port $Port --workers 1
if ($LASTEXITCODE -ne 0) { throw 'Server exited with an error. See the output above.' }
