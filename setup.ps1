$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot
$env:PYTHONUTF8 = '1'
foreach ($tool in @('git','ffmpeg','ffprobe')) {
    if (-not (Get-Command $tool -ErrorAction SilentlyContinue)) { throw "Missing $tool. See README.md, then reopen PowerShell." }
}
$python = '.\runtime\asr-venv\Scripts\python.exe'
if (-not (Test-Path $python)) {
    $hasPython = (Get-Command python -ErrorAction SilentlyContinue) -and ((python -V 2>&1) -match '^Python 3\.12\.')
    if ($hasPython) { python -m venv runtime\asr-venv }
    else { py -3.12 -m venv runtime\asr-venv }
    if ($LASTEXITCODE -ne 0) { throw 'Install Python 3.12 with the py launcher.' }
}
& $python -m pip install -r requirements.txt -r asr/requirements.txt
if ($LASTEXITCODE -ne 0) { throw 'Dependency installation failed. See the error above.' }
New-Item -ItemType Directory -Force -Path runtime/asr-cache/gigaam | Out-Null
& $python -c "import gigaam; gigaam.load_model('v3_e2e_ctc', device='cpu', fp16_encoder=False, download_root='runtime/asr-cache/gigaam')"
if ($LASTEXITCODE -ne 0) { throw 'GigaAM setup failed. Check your internet connection and retry.' }
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
Write-Host 'OK. Configure .env as described in README.md, then run start.cmd.'
