@echo off
for /f %%i in ('powershell -NoProfile -Command "Get-Date -Format yyyyMMdd"') do set today=%%i
cd /d F:\data_job_market_repo
F:\data_job_market_repo\venv\Scripts\python.exe F:\data_job_market_repo\orchestration\main_orchestrator.py >> F:\data_job_market_repo\wts_logs\log_%today%.txt 2>&1