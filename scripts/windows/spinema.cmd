@echo off
rem Launches Spinema from its install folder (the Start menu shortcut, or a
rem console). No arguments: watches every optical drive found, shares the
rem mount over SMB, the same default as scripts/install.sh on Linux.
rem bin\ first on PATH: ffmpeg, ffprobe and edge264 are looked up by name
rem (osplatform.py never hard-codes this folder).
setlocal
set "PATH=%~dp0bin;%PATH%"
"%~dp0python\python.exe" "%~dp0src\bd3d_fs.py" %*
