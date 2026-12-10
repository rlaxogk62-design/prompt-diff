@echo off
rem prompt-diff hook runner (Windows).
rem Runs hook.py with Python 3 and always ends with exit code 0, so this hook never blocks
rem a prompt or a reply, even when Python is missing (Claude Code reads exit code 2 as 'block').
rem hook.py writes the record and prints nothing to stdout.
setlocal DisableDelayedExpansion
set "HOOK=%~dp0..\hook.py"
where /q py
if not errorlevel 1 (
  py -3 -X utf8 "%HOOK%"
  exit /b 0
)
python -c "import sys; sys.exit(0 if sys.version_info[0] == 3 else 1)" >nul 2>nul
if not errorlevel 1 (
  python -X utf8 "%HOOK%"
  exit /b 0
)
rem No Python 3: show one notice the first time (Korean, JSON-escaped), then stay quiet.
if not defined CLAUDE_PLUGIN_DATA exit /b 0
if exist "%CLAUDE_PLUGIN_DATA%\no-python.txt" exit /b 0
if not exist "%CLAUDE_PLUGIN_DATA%\" mkdir "%CLAUDE_PLUGIN_DATA%" >nul 2>nul
echo Python 3 was not found when Claude Code ran this hook.>"%CLAUDE_PLUGIN_DATA%\no-python.txt"
echo {"systemMessage": "\uc9c8\ubb38\ubcc4 \ubcc0\uacbd \uae30\ub85d(prompt-diff): \uc774 PC\uc5d0\uc11c \ud30c\uc774\uc36c 3\ub97c \ucc3e\uc9c0 \ubabb\ud574 \uae30\ub85d\ud558\uc9c0 \uc54a\uc2b5\ub2c8\ub2e4. python.org\uc5d0\uc11c \ud30c\uc774\uc36c 3\ub97c \uae50 \ub4a4 Claude Code\ub97c \ub2e4\uc2dc \uc5ec\uc138\uc694. \uc774 \uc548\ub0b4\ub294 \ud55c \ubc88\ub9cc \ub098\uc635\ub2c8\ub2e4."}
exit /b 0
