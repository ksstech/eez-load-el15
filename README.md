# eez-load-el15

Bluetooth LE driver, standard-SCPI LAN bridge and EEZ Studio extension for
the **ALIENTEK EL15** DC electronic load: 0.1–60 V, 0–12 A, 150 W, with CC /
CV / CR / CP, battery-capacity and internal-resistance tests.

**The EL15 has no USB data interface.** Its USB-C port is power input
(manual V1.3: "USB TYPE-C Power Input Port", 5 V ⎓ 2 A). The port carries
data only in firmware-upgrade (DFU) mode, as HID `2E3C:5745 "ATK-PTEL15"`.
This was verified on the RPi: the device is present in DFU mode and absent
in normal running (see [docs/protocol.md](docs/protocol.md)). The only
remote-control link is
**Bluetooth LE**, which firmware V1.6 added and ALIENTEK's atk-xtool phone
app uses. So this bridge talks BLE, not USB. Otherwise it is the same
three-layer design as
[eez-psu-ps2k](https://github.com/ksstech/eez-psu-ps2k) and its sibling
[eez-psu-dp100](https://github.com/ksstech/eez-psu-dp100), and it speaks
the same SCPI conventions as the DP100 bridge.

---

## Architecture

```
EL15  Bluetooth LE (GATT FFF0: notify FFF1, write FFF3)   -- USB-C is power only
     │   frames AF/DF, device id 0x0307, 8-bit sum checksum, float32 values
     ▼
load_el15_driver.py  ── AlienEl15: BLE via bleak on a private asyncio loop,
     │                   blocking thread-safe API, frame reassembly, decode,
     │                   reconnect by last address, CSV logging
     ▼
load_el15_bridge.py  ── El15Bridge: SCPI table on scpi_core.py, per-mode
     │                   setpoint cache, *SAV/*RCL store, 1 Hz watchdog poll
     ▼  TCP 5027, newline-terminated SCPI
     ├── EEZ Studio  ── eezstudio/: Configure, Live, Input, Battery, Logger ...
     └── pyvisa / scripts / anything with a socket
```

## Enable Bluetooth on the EL15 first

It is **off by default**. On the unit: **Settings → Others → Bluetooth → ON**
(manual §3.8). The load then advertises a name starting `EL15`, which the
bridge scans for. You can change the name, up to 9 characters, with
`SYST:COMM:BLE:NAME`.

## Device address: automatic

The bridge does not need a BLE address. The default is `--address auto`: the
bridge scans for a Bluetooth device whose name starts with `EL15`
(`EL15_BLE` on the units tested). Vh-rp5 runs this way.

To replace an EL15, switch Bluetooth on at the new unit (see above). Do not
change any configuration file. Pin an address only when two EL15 units are
in range. Use `--address AA:BB:CC:DD:EE:FF`, and find the address with
`load_el15_driver.py --scan`.

## Repository structure

| Path | Purpose |
|---|---|
| `load_el15_driver.py` | `AlienEl15` driver. `--scan` lists BLE advertisers; with no argument it runs a read-only smoke test. |
| `load_el15_bridge.py` | SCPI bridge. `--write-sdl` regenerates the EEZ command catalogue. |
| `scpi_core.py` | Shared SCPI engine and TCP server. **Identical copy** in eez-psu-dp100. |
| `load-el15-monitor.py` | Health check: TCP → `*IDN?` → BLE link → reading → error queue |
| `load-el15-install.sh` | RPi installer: `python3-bleak`, rfkill unblock, files, systemd service and timer |
| `load-el15-bridge.sh` / `.bat` | Manual launchers |
| `ate-load-el15-bridge.service`, `ate-load-el15-monitor.{service,timer}` | systemd units |
| `eezstudio/` | EEZ Studio extension |
| `tests/` | Frame-layer tests (verbatim DM40GUI vectors, fragmentation, decode) and bridge tests against a simulated EL15 |
| `docs/protocol.md` | The BLE protocol, with per-fact sources |
| `docs/scpi-reference.md` | Commands, their reasoning, and what is front-panel only |
| `docs/load-el15-rpi.md`, `docs/load-el15-windows.md` | Deployment |
| `docs/EL15 DC Electronic Load User Manual V1.3.pdf` | ALIENTEK's manual |

No udev rule is needed, because there is no USB device to name.

## Quick start

**Windows workstation**, with the EL15 within Bluetooth range (WORKSTATION / PowerShell):
```powershell
pip install bleak
python "C:\path\to\eez-load-el15\load_el15_driver.py" --scan
python "C:\path\to\eez-load-el15\load_el15_bridge.py" --host 127.0.0.1
```

**Raspberry Pi** (HOST / bash, from a checkout of this repo). The address is
optional. Without it, the bridge uses `auto` and looks for the name `EL15*`:
```bash
bash load-el15-install.sh
```
To pin one unit, add its address: `bash load-el15-install.sh AA:BB:CC:DD:EE:FF`.

**EEZ Studio**: install `load-el15-X.Y.Z.zip`, then *Add instrument →
ALIENTEK EL15 → Ethernet → host, port 5027*.

## Command set

The model is the **Keysight EL30000**, a standard-SCPI electronic load. The
command set is split by what the EL15's Bluetooth protocol actually allows;
see [docs/scpi-reference.md](docs/scpi-reference.md).

```
*IDN?                          ALIENTEK,EL15,<BLE address>,<firmware>
FUNC CURR|VOLT|RES|POW         CC / CV / CR / CP           FUNC?
CURR 2.5  VOLT 12  RES 10  POW 20   per-mode levels (held until that mode is selected)
INP ON|OFF                     load on/off (alias OUTP)      INP?
MEAS:VOLT?;CURR?;POW?;RES?     one BLE poll, four values
FUNC:MODE BATT;:BATT:LEV 1     battery capacity test at 1 A
FETC:AHO?;WHO?;ETIM?           capacity Ah, energy Wh, elapsed s
FUNC:MODE DCR;:MEAS:DCR?       internal resistance, ohm
SYST:MEAS:TEMP?  SYST:FAN:SPE? internal temperature, fan 0-5
SYST:RWL / SYST:LOC            panel lock / unlock
STAT:QUES:COND?                bit0 OV 1 OC 3 OP 4 OT 9 UV 10 reverse 11 leak 12 BLE down
```

**Front panel only.** Protection levels, turn-on voltage / UVP, the timer,
the CAP cut-off voltage, DCR currents, and DT/AUTO/LIST/SCAN aren't in the
EL15's Bluetooth protocol. Neither ALIENTEK's own app nor any open-source
implementation sends them. Their SCPI names return `-113 Undefined header`
rather than something faked.

## Status: what has been verified

**Verified against a real EL15** on 2026-09-24. The unit was firmware 1.8,
hardware 2.0, BLE address `73:25:F1:D2:55:7F` (the original unit, since
replaced), with nothing connected to its
input. The link ran from Windows 11 ARM64 with bleak 3.0.2.

- **Discovery.** The unit advertises as `EL15_BLE`, with service `FFF0`.
  The About screen and the name characteristic both say `EL15`. The bridge's
  default name scan finds it.
- **GATT.** Notify is `FFF1` and write is `FFF3`. The write characteristic is
  write-without-response, and the driver detects that.
- **Identify, versions, name.** Device type `0x0307`. Firmware 1.8 and
  hardware 2.0 match the About screen; the boot byte reads `0.0`. The name
  reads back as `EL15`.
- **Real-time block.**
  - A poll takes 54 ms.
  - The state word reads `0x0000` (mode 0) while the unit sits in a menu
    such as About.
  - CC/CV/CR/CP/CAP/DCR decode as `0x0001/0x0009/0x0011/0x0019/0x0002/0x000A`.
  - Load on sets bit 9 (`0x0201`) and lock sets bit 10 (`0x0401`).
  - Temperature reads about 30.3 °C.
- **Every write opcode is answered**: mode (`0x03`), setpoint (`0x04`) in all
  four basic modes, and control (`0x09`: load on/off, lock/unlock).
- **Setpoints travel as float32**, so 0.1 A reads back as 0.10000099986.
  The bridge rounds level readbacks to 5 decimals.
- **The EL15 keeps a separate setpoint per mode.** Returning to CC restored
  0.1 A. That matches the bridge's per-mode level handling.
- **Bridge end to end:**
  - `*IDN?`, `*TST?` and `*RST` work.
  - A level set for another mode is held and applied by `FUNCtion`.
  - `INP ON/OFF` shows up in OPER bit 12; battery mode sets OPER bit 14.
  - `-222` and `-113` errors behave as specified.
  - The panel lock works, and so does the BLE-name query.
- **All 13 EEZ shortcuts** were run against the live bridge through
  `eez/tools/run-shortcut.js`, including a 3 s CSV log. The health monitor
  passes all stages.
- **Connection time:** about 16 s on Windows, including service discovery.
  A reconnect by known address skips the 10 s scan.

**Deployed on the RPi** (vh-rp5, bleak 0.20.2 on BlueZ 5.66), 2026-09-24:
- The bridge runs as `ate-load-el15-bridge`, port 5027. It was first pinned
  to the EL15's address. It now runs with `--address auto` (checked on
  2026-12-14), so it finds a replacement unit by its name `EL15*`.
- Over the LAN from the workstation, `*IDN?`, measurements, mode, load
  on/off and status all work, and all 13 EEZ shortcuts pass (the CSV log is
  written on the RPi). The health monitor passes.
- Two Linux-specific problems were found and fixed there:
  - **Orphaned BLE link.** A link left open with no owner stops the EL15
    advertising, so the bridge could never find it again. The driver now
    drops such a link before connecting.
  - **Unclean stop.** `systemctl stop` (SIGTERM) used to end the process
    without closing the link. SIGTERM now runs the normal shutdown.

  Both fixes are verified by reproducing the fault.

**Not yet tested:** anything with current flowing, because no source was
connected. That covers CC/CV/CR/CP regulation readings, a CAP discharge to
cut-off, a DCR measurement, protection trips and `INP:PROT:CLE`.

Also verified before hardware was available, and still in force:
- The frame builder reproduces DM40GUI's verbatim frames.
- The decoder agrees with DM40GUI's parser on 3,000 random packets.
- 42 unit tests pass on Windows (Python 3.12) and on the RPi (Python 3.11).

## Related work

[rssdev10/el15](https://github.com/rssdev10/el15) (Rust, MIT) is an
independent EL15 controller. It is an iced GUI, a CLI, a USB-HID DFU firmware
flasher, and a SCPI server styled on the Rigol DL3000, all over BLE. This repo
differs in three ways:
- it follows the Keysight EL30000 / SCPI-1999 model, with an error queue and
  the IEEE 488.2 status registers;
- it shares one SCPI engine and status layout with eez-psu-dp100;
- it ships an EEZ Studio extension.

## Development

Run the tests (WORKSTATION / PowerShell):
```powershell
python -m unittest discover -s "C:\path\to\eez-load-el15\tests"
```
Versioning and releases work exactly as in eez-psu-dp100:
- bridge `__version__` → tag `bridge-vX.Y.Z`;
- `eezstudio/package.json` → tag `vX.Y.Z`;
- `--write-sdl` whenever the commands change.

## License

MIT, see [LICENSE](LICENSE). The EL15 manual PDF is ALIENTEK's document.
