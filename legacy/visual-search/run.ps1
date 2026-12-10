param([int]$Port = 8091)
$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot
$pythonPath = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $pythonPath)) {
    python -m venv .venv
    if ($LASTEXITCODE -ne 0) { throw 'Virtual environment creation failed.' }
}
& $pythonPath -c "import fastapi, httpx, PIL, pydantic_settings, multipart, defusedxml, uvicorn"
if ($LASTEXITCODE -ne 0) {
    & $pythonPath -m pip install -r requirements.txt
    if ($LASTEXITCODE -ne 0) { throw 'Dependency installation failed.' }
}
Write-Host "PhotoSearch: http://127.0.0.1:$Port (Ctrl+C to stop)"
Write-Host "Video: http://127.0.0.1:$Port/video (requires FFmpeg and ffprobe in PATH)"
Write-Host 'Log file: artifacts/logs/service.log (or LOG_FILE from .env)'
& $pythonPath -m uvicorn app.main:app --host 127.0.0.1 --port $Port --no-access-log --log-level critical
