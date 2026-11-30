@echo off
rem ============================================================
rem  Local secrets template. Copy to secrets.bat and edit.
rem  secrets.bat is git-ignored; this sample is not.
rem
rem  Keep this file ASCII-only: cmd parses .bat bytes in the OEM
rem  codepage (chcp 936), so a UTF-8 Chinese comment gets split
rem  mid-byte and the tail of the line runs as a command.
rem
rem  Deliberately NO *_URL entries: upstream URLs come from the
rem  active backend profile (configs\backend.bat), otherwise
rem  switching backends would silently keep the old ports.
rem ============================================================

rem ---- your own service ----
set "SHENYING_TOKEN=dev-token"

rem ---- upstream model suite keys (ask the suite owner) ----
set "SHENYING_RECHECK_KEY=change-me"
set "SHENYING_AUDIO_RECHECK_KEY=%SHENYING_RECHECK_KEY%"

rem ---- liveness suite key (feature removed, debug only) ----
set "SHENYING_LIVENESS_KEY=change-me"
