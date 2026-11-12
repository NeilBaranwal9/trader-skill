@echo off
title NSE Intraday Paper Trader Watchdog
cd /d "C:\Users\Neil baranwal\Downloads\trader-skill"
echo [%date% %time%] NSE Watchdog started. Launching intraday daemon...

:loop
python run_intraday_nse.py
echo [%date% %time%] NSE Daemon exited. Restarting in 30 seconds...
timeout /t 30 /nobreak >nul
goto loop
