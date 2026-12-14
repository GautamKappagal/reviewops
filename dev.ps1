# Windows equivalent of the Makefile:  ./dev.ps1 venv|test|bench|run|build|up|down
param([Parameter(Mandatory = $true)][ValidateSet('venv', 'test', 'bench', 'bench-llm', 'run', 'build', 'up', 'down')][string]$Task)
$ErrorActionPreference = 'Stop'
Set-Location $PSScriptRoot
$py = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'

switch ($Task) {
    'venv'  { python -m venv .venv; & $py -m pip install -r app/requirements-dev.txt }
    'test'  { Push-Location app; try { & $py -m pytest -q } finally { Pop-Location } }
    'bench' { $env:PYTHONPATH = 'app'; & $py benchmark/run_benchmark.py }
    # LLM + rules on the main set and the held-out set (docs/LLM_EVAL.md). Settings come from the
    # environment, else from .env (LLM_BACKEND=openrouter + OPENROUTER_API_KEY: 29 requests, about one cent).
    'bench-llm' {
        if (Test-Path .env) {
            Get-Content .env | Where-Object { $_ -match '^\s*([A-Z_]+)=(.*)$' } | ForEach-Object {
                $name = $Matches[1]; $value = ($Matches[2] -replace '\s+#.*$', '').Trim()
                if (-not (Test-Path "env:$name")) { Set-Item "env:$name" $value }
            }
        }
        $env:PYTHONPATH = 'app'
        & $py benchmark/run_benchmark.py --delay auto
        & $py benchmark/run_benchmark.py --cases benchmark/heldout --delay auto
    }
    'run'   { Push-Location app; try { & $py -m uvicorn reviewops.main:app --reload --port 8000 } finally { Pop-Location } }
    'build' { docker build --target runtime -f app/Dockerfile -t reviewops:dev . }
    'up'    { docker compose up -d --build }
    'down'  { docker compose down }
}
exit $LASTEXITCODE
