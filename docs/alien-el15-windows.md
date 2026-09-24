# EL15 bridge on a Windows workstation

Runs the bridge on a PC with Bluetooth, within range of the EL15. EEZ Studio
connects to `127.0.0.1:5027`.

## Prerequisites

- Python 3.10+, plus `pip install bleak`. Checked here: bleak 3.0.2 installs
  from wheels on Windows 11 ARM64 with Python 3.12.
- Bluetooth on in Windows. **No pairing:** BLE GATT access needs none, so
  don't add the EL15 under Windows' Bluetooth devices.
- The EL15's USB-C cable only powers it; there is no COM port to find.
- On the EL15: **Settings → Others → Bluetooth → ON**.

## Find and test the EL15

(WORKSTATION / PowerShell)
```powershell
python "C:\path\to\eez-alien-el15\alien_el15_driver.py" --scan
python "C:\path\to\eez-alien-el15\alien_el15_driver.py"
```
`--scan` marks devices advertising the `FFF0` service. The second command is
a read-only smoke test: identity, versions, name, one real-time reading and
the CAP current.

## Run the bridge

Double-click `alien-el15-bridge.bat`, or (WORKSTATION / PowerShell):
```powershell
python "C:\path\to\eez-alien-el15\alien_el15_bridge.py" --host 127.0.0.1
```
Add `--address AA:BB:CC:DD:EE:FF` to pin one unit. `*SAV` states are written
to `el15-states.json` next to the script (`--state-file` to move it).

## EEZ Studio

Install `alien-el15-X.Y.Z.zip`, then add instrument → **ALIENTEK EL15** →
Ethernet → `127.0.0.1`, port `5027`.

| Shortcut | Toolbar | What it does |
|---|---|---|
| Configure | ✓ | Mode CC/CV/CR/CP, its level, input on/off |
| Live | ✓ | V, I, P, mode, load state, then temperature/time, or mAh/Wh/time in CAP, or mΩ in DCR. Updates every 1 s (BLE poll rate); shows "BLE LINK DOWN" instead of stalling. |
| Input | ✓ | Load on/off, showing the current state |
| Battery | ✓ | Select a CAP test (with discharge current) or a DCR test, and optionally start it. The cut-off voltage and DCR currents are set on the panel. |
| Logger | ✓ | CSV logging on the bridge host |
| Input On / Input Off, Lock Panel / Unlock Panel | | |
| Clear Protection, Log Stop, Reset (confirm), Diag | | |
