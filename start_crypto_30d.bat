@echo off
title Crypto 30-Day Paper Trader Watchdog
cd /d "C:\Users\Neil baranwal\Downloads\trader-skill"
echo [%date% %time%] Watchdog started. Launching 30-day daemon...

:loop
python run_crypto_30d.py
echo [%date% %time%] Daemon exited. Restarting in 30 seconds...
timeout /t 30 /nobreak >nul
goto loop
