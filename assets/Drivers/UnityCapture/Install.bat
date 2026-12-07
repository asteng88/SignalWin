@echo off
setlocal EnableDelayedExpansion
:: Registers DirectShow (32/64-bit) and, on Windows 11+, Media Foundation virtual cameras.
:: Optional arguments:
::   /s              Silent mode (no interactive pause)
::   /name "MyCam"   Custom friendly camera name (default: "Unity Video Capture")
::   /devices N      Number of virtual camera devices (default: 1)

set "UC_SCRIPT=%~f0"
set "UC_DIR=%~dp0"
set "UC_SILENT=0"
set "UC_NAME="
set "UC_DEVICES=1"
set "UC_RAW_ARGS=%*"

:parseArgs
if "%~1"=="" goto checkAdmin
if /I "%~1"=="/s" (
    set "UC_SILENT=1"
    shift /1
    goto parseArgs
)
if /I "%~1"=="--silent" (
    set "UC_SILENT=1"
    shift /1
    goto parseArgs
)
if /I "%~1"=="/name" (
    set "UC_NAME=%~2"
    shift /1
    shift /1
    goto parseArgs
)
if /I "%~1"=="--name" (
    set "UC_NAME=%~2"
    shift /1
    shift /1
    goto parseArgs
)
if /I "%~1"=="/devices" (
    set "UC_DEVICES=%~2"
    shift /1
    shift /1
    goto parseArgs
)
if /I "%~1"=="--devices" (
    set "UC_DEVICES=%~2"
    shift /1
    shift /1
    goto parseArgs
)
shift /1
goto parseArgs

:checkAdmin
>nul 2>&1 "%SYSTEMROOT%\system32\cacls.exe" "%SYSTEMROOT%\system32\config\system"
if '%errorlevel%' NEQ '0' (
    echo Requesting administrative privileges...
    goto UACPrompt
) else ( goto gotAdmin )

:UACPrompt
    echo Set UAC = CreateObject^("Shell.Application"^) > "%temp%\getadmin.vbs"
    set "params=!UC_RAW_ARGS:"=""!"
    echo UAC.ShellExecute "cmd.exe", "/c """"!UC_SCRIPT!"" !params!""", "", "runas", 1 >> "%temp%\getadmin.vbs"
    "%temp%\getadmin.vbs"
    del "%temp%\getadmin.vbs"
    exit /B

:gotAdmin
    pushd "%CD%"
    CD /D "%UC_DIR%"

    echo [1/2] Registering DirectShow Virtual Camera filters...
    if "%UC_NAME%"=="" (
        if exist "UnityCaptureFilter32.dll" regsvr32 /s "UnityCaptureFilter32.dll" "/i:UnityCaptureDevices=%UC_DEVICES%"
        if exist "UnityCaptureFilter64.dll" regsvr32 /s "UnityCaptureFilter64.dll" "/i:UnityCaptureDevices=%UC_DEVICES%"
    ) else (
        if exist "UnityCaptureFilter32.dll" regsvr32 /s "UnityCaptureFilter32.dll" "/i:UnityCaptureDevices=%UC_DEVICES%" "/i:UnityCaptureName=%UC_NAME%"
        if exist "UnityCaptureFilter64.dll" regsvr32 /s "UnityCaptureFilter64.dll" "/i:UnityCaptureDevices=%UC_DEVICES%" "/i:UnityCaptureName=%UC_NAME%"
    )

    echo [2/2] Checking Windows 11 Media Foundation Virtual Camera support...
    if exist "UnityCaptureMFHost.exe" (
        "UnityCaptureMFHost.exe" --status >nul 2>&1
        if !errorlevel! EQU 0 (
            if exist "UnityCaptureMFSource64.dll" regsvr32 /s /i:UnityCaptureDevices=%UC_DEVICES% "UnityCaptureMFSource64.dll"
            if exist "UnityCaptureMFSource32.dll" regsvr32 /s /i:UnityCaptureDevices=%UC_DEVICES% "UnityCaptureMFSource32.dll"
            if "%UC_NAME%"=="" (
                "UnityCaptureMFHost.exe" --install --devices %UC_DEVICES%
            ) else (
                "UnityCaptureMFHost.exe" --install --devices %UC_DEVICES% --name "%UC_NAME%"
            )
        ) else (
            echo Windows 11 Media Foundation API not available on this OS; DirectShow installed cleanly.
        )
    )

    echo Done.
    popd
    exit /B 0
