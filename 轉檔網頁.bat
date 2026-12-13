@echo off
rem Open the local video conversion web page (Chinese UI is in tools\convert_web.html).
cd /d "%~dp0"
title cr6 convert web
py -3 tools\convert_web.py || python tools\convert_web.py
pause
