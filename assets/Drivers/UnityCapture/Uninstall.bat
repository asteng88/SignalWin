@echo off
setlocal EnableDelayedExpansion
:: Unregisters BOTH DirectShow (32/64-bit) and Windows 11 Media Foundation virtual cameras.

set "UC_RAW_ARGS=%*"

>nul 2>&1 "%SYSTEMROOT%\system32\cacls.exe" "%SYSTEMROOT%\system32\config\system"
if '%errorlevel%' NEQ '0' (
    echo Requesting administrative privileges...
    goto UACPrompt
) else ( goto gotAdmin )

:UACPrompt
    echo Set UAC = CreateObject^("Shell.Application"^) > "%temp%\getadmin.vbs"
    set "params=!UC_RAW_ARGS:"=""!"
    echo UAC.ShellExecute "cmd.exe", "/c ""%~f0"" !params!", "", "runas", 1 >> "%temp%\getadmin.vbs"
    "%temp%\getadmin.vbs"
    del "%temp%\getadmin.vbs"
    exit /B

:gotAdmin
    pushd "%CD%"
    CD /D "%~dp0"

    echo [1/2] Unregistering DirectShow Virtual Camera filters...
    if exist "UnityCaptureFilter32.dll" regsvr32 /s /u "UnityCaptureFilter32.dll"
    if exist "UnityCaptureFilter64.dll" regsvr32 /s /u "UnityCaptureFilter64.dll"

    echo [2/2] Removing Windows 11 Media Foundation Virtual Cameras...
    if exist "UnityCaptureMFHost.exe" (
        "UnityCaptureMFHost.exe" --uninstall --devices 10 >nul 2>&1
    )
    if exist "UnityCaptureMFSource64.dll" regsvr32 /s /u "UnityCaptureMFSource64.dll"
    if exist "UnityCaptureMFSource32.dll" regsvr32 /s /u "UnityCaptureMFSource32.dll"

    echo Done.
    popd
    exit /B 0
