# Windows equivalent of the Makefile:  ./dev.ps1 venv|test|bench|run|build|up|down
param([Parameter(Mandatory = $true)][ValidateSet('venv', 'test', 'bench', 'bench-llm', 'run', 'build', 'up', 'down')][string]$Task)
$ErrorActionPreference = 'Stop'
Set-Location $PSScriptRoot
$py = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'

switch ($Task) {
    'venv'  { python -m venv .venv; & $py -m pip install -r app/requirements-dev.txt }
    'test'  { Push-Location app; try { & $py -m pytest -q } finally { Pop-Location } }
    'bench' { $env:PYTHONPATH = 'app'; & $py benchmark/run_benchmark.py }
    # Same benchmark against a local LLM (docker compose --profile llm up -d ollama; see docs/LLM_EVAL.md)
    'bench-llm' {
        $env:PYTHONPATH = 'app'; $env:LLM_BACKEND = 'ollama'; $env:OLLAMA_URL = 'http://localhost:11434'
        if (-not $env:OLLAMA_MODEL) { $env:OLLAMA_MODEL = 'llama3.2:1b' }
        & $py benchmark/run_benchmark.py
    }
    'run'   { Push-Location app; try { & $py -m uvicorn reviewops.main:app --reload --port 8000 } finally { Pop-Location } }
    'build' { docker build --target runtime -f app/Dockerfile -t reviewops:dev . }
    'up'    { docker compose up -d --build }
    'down'  { docker compose down }
}
exit $LASTEXITCODE
