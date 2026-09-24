@echo off
REM ─────────────────────────────────────────────────────────────────────────
REM  alien-el15-bridge.bat  -  ALIENTEK EL15 SCPI bridge, Windows workstation
REM  Needs: pip install bleak   and Bluetooth enabled on this PC and on the EL15
REM  (EL15: Settings > Others > Bluetooth).  ADDRESS=auto scans for "EL15*".
REM ─────────────────────────────────────────────────────────────────────────

set ADDRESS=auto
set TCP_PORT=5027

echo.
echo  ALIENTEK EL15 SCPI bridge (Bluetooth LE)
echo  EL15 address : %ADDRESS%
echo  TCP address  : 127.0.0.1:%TCP_PORT%  (this PC only)
echo  Keep this window open.  Ctrl-C to stop.
echo.

python "%~dp0alien_el15_bridge.py" --address %ADDRESS% --host 127.0.0.1 --tcp-port %TCP_PORT%

echo.
echo  Bridge stopped.
pause
