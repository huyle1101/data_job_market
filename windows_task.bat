@echo off
for /f %%i in ('powershell -NoProfile -Command "Get-Date -Format yyyyMMdd"') do set today=%%i
cd /d F:\data_job_market_repo
rem ops\ is kept on this machine only (not in git).
powershell -NoProfile -ExecutionPolicy Bypass -File F:\data_job_market_repo\ops\run_pipeline.ps1 orchestration\main_orchestrator.py >> F:\data_job_market_repo\wts_logs\log_%today%.txt 2>&1
