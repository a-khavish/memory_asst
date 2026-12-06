@echo off
REM Build capture.exe. Run this from a "Developer Command Prompt for VS"
REM (or "x64 Native Tools Command Prompt for VS") so cl.exe is on PATH --
REM a plain PowerShell/cmd window won't have it unless you've set up the
REM MSVC environment yourself.
REM
REM Install option if you don't have Visual Studio: the free
REM "Build Tools for Visual Studio" from
REM https://visualstudio.microsoft.com/downloads/  -> "Tools for Visual Studio"
REM -> "Build Tools for Visual Studio" -> select the "Desktop development
REM with C++" workload during install. That gives you cl.exe and this
REM Developer Command Prompt without installing the full IDE.

cl /std:c++17 /EHsc /O2 capture.cpp /link user32.lib /out:capture.exe

if %ERRORLEVEL% EQU 0 (
    echo.
    echo Built native\capture.exe
) else (
    echo.
    echo Build failed. Make sure you're running this from a
    echo "Developer Command Prompt for VS", not a plain cmd/PowerShell window.
)
