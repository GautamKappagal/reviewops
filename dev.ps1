# Windows equivalent of the Makefile:  ./dev.ps1 venv|test|bench|run|build|up|down
param([Parameter(Mandatory = $true)][ValidateSet('venv', 'test', 'bench', 'run', 'build', 'up', 'down')][string]$Task)
$ErrorActionPreference = 'Stop'
Set-Location $PSScriptRoot
$py = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'

switch ($Task) {
    'venv'  { python -m venv .venv; & $py -m pip install -r app/requirements-dev.txt }
    'test'  { Push-Location app; try { & $py -m pytest -q } finally { Pop-Location } }
    'bench' { $env:PYTHONPATH = 'app'; & $py benchmark/run_benchmark.py }
    'run'   { Push-Location app; try { & $py -m uvicorn reviewops.main:app --reload --port 8000 } finally { Pop-Location } }
    'build' { docker build --target runtime -f app/Dockerfile -t reviewops:dev . }
    'up'    { docker compose up -d --build }
    'down'  { docker compose down }
}
exit $LASTEXITCODE
