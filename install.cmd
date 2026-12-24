@echo off
setlocal
chcp 65001 >nul
pushd "%~dp0"
where py.exe >nul 2>&1
if not errorlevel 1 (
    py -3 -IB -c "import sys,tkinter,tomllib;sys.exit(sys.version_info < (3,11))" >nul 2>&1
    if not errorlevel 1 (
        py -3 -IB manage.py install --startup
        goto done
    )
)
python -IB -c "import sys,tkinter,tomllib;sys.exit(sys.version_info < (3,11))" >nul 2>&1
if errorlevel 1 (
    echo Python 3.11+ with tkinter is required. See README.md.
    popd
    pause
    exit /b 1
)
python -IB manage.py install --startup
:done
set "rc=%errorlevel%"
popd
pause
exit /b %rc%
