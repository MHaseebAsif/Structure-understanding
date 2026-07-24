# Step 27 — Compass voice + multi-agent integration against docker-compose.test.yml
$ErrorActionPreference = "Stop"
Set-Location (Split-Path $PSScriptRoot -Parent)

Write-Host "Starting test Postgres (5433) + Redis (6380)..."
docker compose -f docker-compose.test.yml up -d --wait

$env:LEADFORGE_TEST_COMPOSE = "1"
Write-Host "Running Compass integration tests (pass 1)..."
.\.venv\Scripts\python.exe -m pytest tests/test_compass_integration.py -v --tb=short
Write-Host "Running Compass integration tests (pass 2 — repeatability)..."
.\.venv\Scripts\python.exe -m pytest tests/test_compass_integration.py -v --tb=short

Write-Host "Compass integration suite completed successfully."
