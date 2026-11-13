@echo off
title Medanta Hospital - Hand Hygiene & Scrub Station Monitor
echo ======================================================================
echo   Medanta Hospital - Hand Hygiene & Scrub Station Monitor
echo   Opening at: http://localhost:8196
echo ======================================================================
cd /d "%~dp0backend"
python handwash_tracker.py
pause
