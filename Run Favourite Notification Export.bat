@echo off
setlocal

if exist ".venv\Scripts\python.exe" (
    set "PYTHON_EXE=.venv\Scripts\python.exe"
) else if exist "..\DAMY ONLINE\.venv\Scripts\python.exe" (
    set "PYTHON_EXE=..\DAMY ONLINE\.venv\Scripts\python.exe"
) else (
    set "PYTHON_EXE=py"
)

%PYTHON_EXE% app.py

echo.
pause
