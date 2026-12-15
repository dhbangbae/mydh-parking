@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo 로컬 대시보드 서버 시작: http://127.0.0.1:8080
python server.py
pause
