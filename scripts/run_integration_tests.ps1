# Full integration suite against docker-compose.test.yml
$ErrorActionPreference = "Stop"
Set-Location (Split-Path $PSScriptRoot -Parent)

Write-Host "Starting test Postgres (5433) + Redis (6380)..."
docker compose -f docker-compose.test.yml up -d --wait

$env:LEADFORGE_TEST_COMPOSE = "1"
Write-Host "Running integration tests (pass 1)..."
.\.venv\Scripts\python.exe -m pytest tests/test_integration.py -v --tb=short
Write-Host "Running integration tests (pass 2 — repeatability)..."
.\.venv\Scripts\python.exe -m pytest tests/test_integration.py -v --tb=short

Write-Host "Integration suite completed successfully."
