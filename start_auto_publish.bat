@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo ==========================================================
echo  디에이치방배 주차장 35개 구역 자동 수집 + GitHub Pages 배포
echo  수집 주기: 5분 (300초) / 종료: Ctrl+C
echo ==========================================================
python collector.py --interval 300 --publish
pause
