# ALIENTEK EL15 remote-control protocol (Bluetooth LE)

The protocol as implemented by `alien_el15_driver.py`. ALIENTEK publishes no
protocol document, so everything here comes from the sources below. Each
fact names its source.

**Labels**
- **[INFERENCE]** — reasoning, not a source.
- **[HW]** — verified on the project's unit (firmware 1.8, hardware 2.0)
  on 2026-09-24, with no source connected to the input.

## Sources

| # | Source | What it established |
|---|---|---|
| S1 | [maj113/DM40GUI](https://github.com/maj113/DM40GUI), commit `7ae5e00` (2026-04-26, MIT). Its EL15 support is marked "experimental". | GATT UUIDs in use, poll and discovery frames (verbatim), status layout. The only open-source EL15 implementation found. |
| S2 | ALIENTEK **atk-xtool** Android app, from the official EL15 resource pack on the [English product page](https://en.alientek.com/Product_Details/72.html). It is a .NET MAUI app, and `ATKMobileBLE.dll` was decompiled with ilspycmd for reference only; none of its code is copied here. | Frame builder/parser, device-type enum, `EL15Info` opcodes, state-word bit map, alarm strings, poll timing |
| S3 | EL15 User Manual V1.3 (`docs/`) | Specifications, ranges, "USB TYPE-C Power Input Port", Bluetooth menu, DFU-only USB |

S1 and S2 agree everywhere they overlap. S2 also fills the gaps: the full
opcode table, the bit map and the alarm codes. The driver's frame builder
reproduces S1's verbatim frames byte for byte. Its decoder matches S1's
parser on 3,000 random packets (development cross-check; see
`tests/test_protocol.py`).

## Why Bluetooth and not USB

- S3: the USB-C port is "USB TYPE-C Power Input Port, 5 V ⎓ 2 A".
- The only PC software ALIENTEK ships is **ATK-EL15 UPGRADE**, a firmware
  updater. It uses USB-HID, and the manual has you select *Settings → Others →
  DFU* first. The updater is obfuscated, so it doesn't reveal the USB ID.
- Bluetooth was added in firmware V1.6 (2025-08-27; `Update Notes.txt` in the
  resource pack). It is **off by default**: *Settings → Others → Bluetooth*.
- **[HW] What the USB port actually does.** The EL15 is cabled to a USB hub
  on the RPi 5. Kernel log from 2026-09-24:
  ```
  17:06:37 usb 3-2.3: New USB device found, idVendor=2e3c, idProduct=5745, bcdDevice= 2.00
  17:06:37 usb 3-2.3: Product: ATK-PTEL15   Manufacturer: ALIENTEK   SerialNumber: 07EDC71158F0
  17:06:37 hid-generic 0003:2E3C:5745.0002: hiddev97,hidraw1: USB HID v1.10 Device [ALIENTEK ATK-PTEL15]
  17:06:40 usb 3-2.3: USB disconnect, device number 5
  ```
  - That device was present for 3 seconds, then gone.
  - **[HW] Conclusive test, 2026-09-24:** the unit was taken normal → DFU
    (*Settings → Others → DFU*) → off → on in normal mode, while the RPi's
    USB was watched (journal times):
    ```
    18:03:42.316 usb 3-2.3: New USB device found, idVendor=2e3c, idProduct=5745 ... Product: ATK-PTEL15
    18:03:42.408 hid-generic 0003:2E3C:5745.0008: hiddev97,hidraw1: USB HID v1.10 Device [ALIENTEK ATK-PTEL15]
    18:04:00.712 usb 3-2.3: USB disconnect, device number 28          <- powered off
    18:04:00 .. 18:05:44   no USB device at all                        <- normal mode
    ```
    **The USB-C port presents a device only in DFU mode.** It is the
    firmware-upgrade HID interface `2E3C:5745` "ATK-PTEL15", and it stays
    present for as long as DFU lasts. In normal operation there is no USB
    device. The 3-second appearance at 17:06 was that same DFU interface; what
    triggered it and ended it wasn't recorded. (An earlier guess, "bootloader
    at every power-up", is disproved: a plain power-up in normal mode showed
    nothing.)
  - VirtualHere picks up the DFU device (`Found … [2e3c:5745]`). That's
    harmless, and it would even let the updater run on a remote PC.
  - No normal-mode USB control exists to use. The bridge therefore stays on
    BLE.
- **Research on "EL15 USB support"** (2026-09-24). No source documents or
  implements USB control or logging in normal operation.
  - [rssdev10/el15](https://github.com/rssdev10/el15) (Rust, MIT, commit
    `b634290`, 2026-08-28) is where the GitHub mentions come from. Its USB
    feature is **firmware flashing only**: bootloader commands `0x10`–`0x15`,
    decoded from captures of the official tool.
    - Its `hid_flash.rs` says `2E3C:5745` is used "for both normal operation
      and firmware flashing". The test above **disproves** that for firmware
      1.8: in normal operation there is no USB device.
    - It documents two ways into DFU: *Settings > Others > DFU*, or holding
      the ⚙ button while connecting USB.
    - Its own SCPI server (DL3000-flavoured) drives the load over BLE.
  - The official download (en.alientek.com, package dated 2026-08-19) has no
    PC control software. None of the V1.1–V1.8 update notes mentions USB;
    V1.6 added "Bluetooth mobile app control".
  - openedv forum thread 351581:
    - wxzm2622, 2025-06-25: "说明书里只提到typec 用于供电和固件升级" ("the
      manual only says Type-C is for power and firmware upgrade"), asking
      for data output over USB. No ALIENTEK reply.
    - yk0yk, 2025-11-24: "没有PC端软件" ("there is no PC software").
  - ALIENTEK's blog (cnblogs.com/zdyz/p/19194381, 2025-11-05, marketing)
    mentions a "电脑上位机" (PC program) for plotting and export. It has not
    been found anywhere, and the post names no transport.
  - `EL15_SPP` (a Classic Bluetooth identity seen from the RPi) is not
    documented or used by any source found.

## GATT

| | UUID | Source |
|---|---|---|
| Service | `0000fff0-0000-1000-8000-00805f9b34fb` | S1 |
| Notify (device → host) | `0000fff1-…` | S1 |
| Write (host → device) | `0000fff3-…` | S1 |

**[HW]** The unit advertises the name `EL15_BLE` with service UUID `FFF0`,
and manufacturer data `73 25 F1 D2 55 7F`, which equals its own address. The
configured name reads back as `EL15`. `FFF3` is **write-without-response**.

S2 hard-codes no UUIDs. It walks the characteristics, taking one with notify
as RX and one with write as TX. The driver uses S1's UUIDs when present and
otherwise falls back to S2's rule. Writes longer than 20 bytes are split into
20-byte chunks (S2), though every EL15 command is 6–16 bytes.

## Frame (S2, corroborated by S1)

```
offset 0        1..2              3      4    5..4+N   5+N
       AF | DF  device id (LE)    func   N    data     check
```
- `AF` goes host → device and `DF` device → host.
- The device id is `0x0307`, sent as `07 03`. The broadcast id `0xFFFF` is
  used for identify.
- `check = (−sum(bytes 0 … 4+N)) & 0xFF`, so a whole frame sums to 0 mod 256.
  There is no CRC and no sequence number.
- Numbers are little-endian; values are IEEE-754 float32.
- Replies are matched by `func`. S2 waits up to 3 s, polling every 10 ms.
  Frames with `func ≥ 0xD3` are device-initiated, and the EL15 handler for
  them is empty.

## Opcodes (S2 `EL15Info`)

| Func | Request | Reply |
|---|---|---|
| `0x00` identify | none, **device id 0xFFFF** (`AF FF FF 00 00 53`, S1 verbatim) | u16 device type, `07 03` **[HW]** |
| `0x02` versions | none | boot, app, hw bytes; ÷10 → e.g. 1.8. **[HW]** app 1.8, hw 2.0, boot byte 0 |
| `0x03` mode | 1 byte = `(work << 3) \| meas`: CC `01`, CV `09`, CR `11`, CP `19`, CAP `02`, DCR `0A` | echo |
| `0x04` setpoint | float32 for the **active** basic mode (A / V / Ω / W) | echo |
| `0x05` / `0x0A` | set / get the CAP discharge current, float32 A | echo / float32 |
| `0x06` / `0x07` | set / get the BLE name, 10 bytes ASCII, NUL-padded, ≤ 9 characters | echo / ASCII |
| `0x08` real-time | none (`AF 07 03 08 00 3F`, S1 verbatim) | 22 bytes, below |
| `0x09` control | 1 absolute byte: bit 0 panel lock, bit 1 clear alarm, bit 2 load ON | echo |

**[HW]** `0x03`, `0x04` and `0x09` are all answered with an echo. Mode bytes
01/09/11/19/02/0A read back in the state word exactly as listed. Load-on sets
state bit 9 and lock sets bit 10, and neither disturbs the other.

Because the control byte is absolute, the driver takes the lock and load bits
from the latest real-time reading and changes only the bit asked for.

**Not in the protocol**, per both S1 and S2:
- OVP/OCP/OPP/OTP levels;
- UVP and the turn-on voltage;
- the timer;
- the CAP cut-off;
- DCR I1/I2/time;
- DT/AUTO/LIST/SCAN parameters and entering those modes;
- system settings.

**[INFERENCE]** The firmware may have undocumented opcodes above `0x0A`.
They are untested, and the driver sends none.

## Real-time block (reply to 0x08, 22 bytes)

| Payload bytes | Type | Field |
|---|---|---|
| 0–1 | u16 | state word (below) |
| 2–5 | float32 | voltage, V |
| 6–9 | float32 | current, A. Power is not transmitted; the bridge computes V × I, as S2 does. |
| 10–13 | int32 / float32 | basic & CAP: run time, s (int32). DCR: I1, A |
| 14–17 | float32 / int32 | basic, timer off: temperature, °C. Basic, timer on: time remaining, s (int32). CAP: mWh. DCR: I2, A |
| 18–21 | float32 | basic: setpoint of the active mode. CAP: mAh. DCR: resistance, mΩ |

### State word

| Bits | Field | Values |
|---|---|---|
| 0–2 | measurement mode | 1 basic, 2 battery. 3/4/5 are panel modes as observed by S1: 3 DT/AUTO, 4 LIST/SCAN, 5 report. |
| 3–5 | work mode | basic: 0 CC, 1 CV, 2 CR, 3 CP. Battery: 0 CAP, 1 DCR |
| 6–8 | fan | 0–5 |
| 9 | load on | |
| 10 | panel lock | |
| 11 | timer enabled | changes what bytes 14–17 carry |
| 12–15 | alarm | 0 OK, 1 OVP, 2 OCP, 3 OPP, 4 OTP, 5 leakage, 6 reverse, 7 timer done, 8 loop done, 9 UVP, 10 custom |

**[HW]**
- In a menu (for example About) the state word is `0x0000` (measurement
  mode 0), and bytes 10–21 carry nothing useful.
- Values are float32, so a 0.1 A setpoint reads back as 0.10000099986.
- The EL15 keeps a separate setpoint per basic mode; switching back to a
  mode restores its last value.

S1 also reports that, while a protection is tripped, bits 1 and 2 are both
set in the measurement-mode field. S2 doesn't use this. The driver reports
such a state as `M6W0`-style raw mode names rather than guessing.

## Timing (S2)

- The poll loop sends `0x08`, waits 800 ms and repeats, so about 1 Hz.
  After an error it retries after 100 ms.
- **Two consecutive failures mark the link as down.**
- Commands run one at a time, and each set command waits for any in-flight
  poll.
- There is no "enter remote" command. The front panel stays live, and the
  lock bit is the only panel lock.

**[HW]** One `0x08` round trip takes 54 ms (Windows, 5-poll mean), so
polling well above 1 Hz is possible. The bridge keeps the official 1 Hz
anyway, to leave BLE airtime for commands.

The bridge follows all of these:
- a 1 s watchdog poll;
- link down after two failures;
- one lock around every exchange;
- a 50 ms minimum gap between frames.

## Specifications (manual V1.3)

| Item | Value |
|---|---|
| Input | 0.1–60 V, 0–12 A, 150 W max |
| CC / CV / CR / CP ranges | 0–12 A / 0.1–60 V / 0.1–7500 Ω / 0–150 W |
| Readback | V 1 mV, ±(0.05 % + 0.1 % FS); I 0.1 mA, ±(0.025 % + 0.025 % FS) |
| CC accuracy | ±(0.025 % + 0.025 % FS) |
| Protections | OVP 0.5–62 V, OCP 0.1–12.4 A (spec table) **or** 12.5 A (settings table; the manual contradicts itself), OPP 0.5–153 W, OTP 50–90 °C, UVP 0.1–60 V, reverse polarity |
| Connectors | 4 mm banana, plus XT30 for remote sense (selected in Settings) |
| Supply | USB-C 5 V ⎓ 2 A. Shows "insufficient supply" and refuses to load on a weak supply. The load and the DUT must not share a supply. |
| Sample rate | not specified anywhere |
