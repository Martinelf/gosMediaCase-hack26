param(
    [switch]$Install,
    [switch]$CheckOnly,
    [ValidateRange(1, 65535)][int]$Port = 8001
)

$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath (Split-Path -Parent $PSScriptRoot)
$pythonPath = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'

if ($Install) {
    if (-not (Test-Path -LiteralPath $pythonPath)) {
        # Reuse an existing compatible CPU torch installation, when available.
        python -m venv --system-site-packages (Join-Path $PSScriptRoot '.venv')
        if ($LASTEXITCODE -ne 0) { throw 'Could not create ai_service/.venv.' }
    }
    & $pythonPath -c "import torch, torchaudio; assert torch.__version__.split('+')[0] == torchaudio.__version__.split('+')[0] == '2.8.0'"
    if ($LASTEXITCODE -ne 0) {
        & $pythonPath -m pip install torch==2.8.0 torchaudio==2.8.0 --index-url https://download.pytorch.org/whl/cpu
        if ($LASTEXITCODE -ne 0) { throw 'PyTorch installation failed. Check Internet access to download.pytorch.org.' }
    }
    & $pythonPath -m pip install -r (Join-Path $PSScriptRoot 'requirements-asr.txt')
    if ($LASTEXITCODE -ne 0) {
        throw 'GigaAM installation failed. Run this command in a regular PowerShell terminal with Internet access to GitHub and PyPI.'
    }
}

if (-not (Test-Path -LiteralPath $pythonPath)) {
    throw 'Run .\ai_service\run.ps1 -Install first.'
}

# Keep downloaded weights in this checkout, including on the first startup.
if (-not $env:TORCH_HOME) { $env:TORCH_HOME = Join-Path $PSScriptRoot '.cache\torch' }
if (-not $env:HF_HOME) { $env:HF_HOME = Join-Path $PSScriptRoot '.cache\huggingface' }
$env:PYTHONUTF8 = '1'

Write-Host 'Checking FFmpeg, dependencies and existing local GigaAM weights...'
# A module avoids Windows PowerShell 5.1 stripping quotes from python -c code.
& $pythonPath -m ai_service.scripts.check_asr
if ($LASTEXITCODE -ne 0) { throw 'GigaAM preflight failed. See the error above; the server was not started.' }
if ($CheckOnly) { return }

Write-Host "GigaAM API: http://127.0.0.1:$Port (Ctrl+C to stop)"
& $pythonPath -m uvicorn ai_service.app.main:app --host 127.0.0.1 --port $Port --workers 1
if ($LASTEXITCODE -ne 0) { throw 'The GigaAM API exited with an error.' }
