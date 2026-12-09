.PHONY: venv test bench run build up down
# Works on Linux/macOS and on Windows (Git Bash + make). On plain Windows PowerShell use ./dev.ps1 instead.
ifeq ($(OS),Windows_NT)
PY ?= python
BIN := Scripts
else
PY ?= python3
BIN := bin
endif
VENV := .venv

venv:
	$(PY) -m venv $(VENV)
	$(VENV)/$(BIN)/python -m pip install -r app/requirements-dev.txt

test:
	cd app && ../$(VENV)/$(BIN)/python -m pytest -q

bench:
	PYTHONPATH=app $(VENV)/$(BIN)/python benchmark/run_benchmark.py

run:
	cd app && ../$(VENV)/$(BIN)/python -m uvicorn reviewops.main:app --reload --port 8000

build:
	docker build --target runtime -f app/Dockerfile -t reviewops:dev .

up:
	docker compose up -d --build

down:
	docker compose down
