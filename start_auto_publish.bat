@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo ==========================================================
echo  디에이치방배 주차장 35개 구역 연속 자동 수집 + GitHub Pages 배포
echo  포스팅 완료 즉시 다음 사이클 자동 시작 / 종료: Ctrl+C
echo ==========================================================
python collector.py --interval 0 --publish
pause
