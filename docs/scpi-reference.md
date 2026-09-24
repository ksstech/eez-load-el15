# EL15 bridge — SCPI command reference

Every command `alien_el15_bridge.py` implements, what it maps to on the
EL15, and why. The command catalogue EEZ Studio shows
(`eezstudio/alien_el15.sdl`) is generated from the same table.

Transport, number formats, booleans, error handling and the NaN rule are the
same as in the DP100 bridge; see eez-alien-dp100 `docs/scpi-reference.md`,
*Conventions*. The port here is **5027**.

## Why this command set

**Primary model: Keysight EL30000** (Programming Guide EL34243-90007, Ed. 1,
Sep 2021). It was chosen because:
- mode queries return the short form (`CURR`, `VOLT` …);
- every level accepts `MIN|MAX|DEF`;
- it has the full SCPI-99 status model and error queue.

The alternatives fall short:
- **Rigol DL3000** returns `CC/CV/CR/CP` and has no `*SAV`/`*RCL`,
  protection or remote/local commands.
- **Siglent SDL1000X** has no error queue or status registers.
- Several of their mnemonics break SCPI's length rules.

Gaps are filled from SCPI-99 and other vendors:

| Topic | Form | Precedent |
|---|---|---|
| Protection trip / clear | `[SOURce:]…:PROTection:TRIPped?` / `:CLEar`, `INPut:PROTection:CLEar` | SCPI-99; EL30000; N3300A |
| Battery test | `FUNCtion:MODE FIXed\|BATTery` | Rigol DL3000. The `DCR` token is this bridge's extension; no vendor has one. |
| CAP current | `BATTery:LEVel` | Siglent |
| Ah / Wh | `FETCh:AHOur?`, `FETCh:WHOur?` | Keysight N6900/N7900 |
| Elapsed time | `FETCh:ETIMe?` | SCPI-99 phrase rule ("Elapsed TIMe"); no conforming vendor form exists |
| Internal resistance | `FETCh:DCResistance?` | bridge extension |
| Temperature | `SYSTem:MEASure:TEMPerature?` | EEZ BB3; the **same command as the DP100 bridge**, by design |

Every EL15 feature is in one of three tiers:
- **A — the BLE protocol supports it.** Implemented.
- **B — no device support, so the bridge provides it.** `*SAV`/`*RCL`,
  power and resistance readback.
- **R — front panel only.** Not implemented, so it returns
  `-113 Undefined header`. The bridge never fakes a setting the EL15 can't
  take.

## Commands

### IEEE 488.2 common

| Command | Behaviour |
|---|---|
| `*IDN?` | `ALIENTEK,EL15,<BLE address without colons>,<firmware>`. The protocol has no serial number, and the BLE address is unique and stable. Before the first connection the reply is `ALIENTEK,EL15,0,0.0`. |
| `*RST` | Input OFF, `FUNC CURR`, `CURR 0`. Every mode's level goes to its *DEF: CC 0 A, CV 60 V, CR 7500 Ω, CP 0 W (the least-load end). |
| `*CLS`, `*ESE`, `*ESR?`, `*SRE`, `*STB?`, `*OPC`, `*OPC?`, `*WAI` | Standard |
| `*TST?` | `0` if the identify frame returns the EL15 device type, else `1` plus `-330` |
| `*SAV <0-9>` / `*RCL <0-9>` | **Bridge-side** (tier B): function, the four mode levels and the CAP current. Stored in `el15-states.json` next to the bridge. `*RCL` of an empty slot → `-221`. |
| `*OPT?` | `0` |

### Function and levels (tier A)

| Command | Maps to | Range | Notes |
|---|---|---|---|
| `[SOURce:]FUNCtion CURRent\|VOLTage\|RESistance\|POWer` / `?` | `0x03` mode | | The query returns `CURR\|VOLT\|RES\|POW` |
| `[SOURce:]FUNCtion:MODE FIXed\|BATTery\|DCR` / `?` | `0x03` (`02` CAP, `0A` DCR) | | The query also returns `DT\|AUTO\|LIST\|SCAN` when those are selected on the panel |
| `[SOURce:]CURRent[:LEVel][:IMMediate][:AMPLitude] <A>` | `0x04` | 0–12 | |
| `[SOURce:]VOLTage[:LEVel]… <V>` | `0x04` | 0.1–60 | |
| `[SOURce:]RESistance[:LEVel]… <Ω>` | `0x04` | 0.1–7500 | suffix `OHM`/`KOHM` accepted |
| `[SOURce:]POWer[:LEVel]… <W>` | `0x04` | 0–150 | |
| `[SOURce:]BATTery:LEVel <A>` / `?` | `0x05` / `0x0A` | 0–12 | Only in `FUNC:MODE BATT` (`-221` otherwise) |

**Mode coupling.** The EL15's `0x04` sets only the *active* mode. Setting a
level for another mode is therefore stored in the bridge and sent when
`FUNCtion` selects that mode. This is the behaviour an EL30000 has natively.
A level query returns the device's own setpoint when that mode is active,
the stored value otherwise, and `9.91E+37` if the level was never known.

### Input and protection

| Command | Tier | Maps to |
|---|---|---|
| `INPut[:STATe] ON\|OFF` / `?` (alias `OUTPut`) | A | `0x09` bit 2, lock bit preserved |
| `INPut:PROTection:CLEar` (alias `OUTPut:…`, `[SOURce:]{VOLT\|CURR\|POW}:PROT:CLE`) | A | `0x09` bit 1 |
| `[SOURce:]VOLTage\|CURRent\|POWer:PROTection:TRIPped?` | A | alarm code 1 / 2 / 3 |
| `SYSTem:TEMPerature:PROTection:TRIPped?` | A | alarm code 4 |
| `…:PROTection[:LEVel]`, `VOLTage:ON`, `VOLTage:OFF`, `INPut:TIMer`, `LIST:…`, `TRANsient:…` | R | front panel only → `-113` |
| `[SOURce:]VOLTage:SENSe[:SOURce] INTernal\|EXTernal` | R | EL15 *Settings → Connection → Local / Remote*. This is **remote sense** (4-wire via the XT30 connector), not remote control. Front panel only, and not reported in the state word → `-113`. With Local (default), `MEAS:VOLT?` is the voltage at the load's banana terminals, including the lead drop. |
| `INPut:SHORt`, `CURRent:SLEW`, `CURRent:RANGe` | — | The EL15 has no such function → `-113` |

### Measurement (tier A; `MEASure` = fresh BLE poll, `FETCh` = watchdog cache)

| Command | Unit | Notes |
|---|---|---|
| `MEASure\|FETCh[:SCALar][:VOLTage][:DC]?` | V | |
| `MEASure\|FETCh[:SCALar]:CURRent[:DC]?` | A | |
| `MEASure\|FETCh[:SCALar]:POWer[:DC]?` | W | V × I (tier B) |
| `MEASure\|FETCh[:SCALar]:RESistance[:DC]?` | Ω | V / I (tier B); NaN when I < 0.1 mA |
| `MEASure\|FETCh:AHOur?`, `:WHOur?` | Ah, Wh | CAP only, else NaN |
| `MEASure\|FETCh:ETIMe?` | s | basic and CAP modes |
| `MEASure\|FETCh:DCResistance?` | Ω | DCR only, else NaN |
| `SYSTem:MEASure[:SCALar]:TEMPerature[:THERmistor][:DC]?` | °C | basic mode with the timer off, else NaN (the EL15 sends time remaining instead) |
| `SYSTem:FAN:SPEed?` | 0–5 | |

`FETCh` data older than 3 s → NaN plus `-230` (the link has stalled).

### System and status

| Command | Notes |
|---|---|
| `SYSTem:REMote`, `SYSTem:RWLock` | Set the panel lock (`0x09` bit 0). A long press on the EL15 can still unlock it, so RWL = REM on this unit. |
| `SYSTem:LOCal` | Clear the panel lock |
| `SYSTem:COMMunicate:BLE:NAME "<≤9 chars>"` / `?` | BLE advertising name (`0x06`/`0x07`) |
| `SYSTem:COMMunicate:BLE:ADDRess?` | address of the connected EL15 |
| `SYSTem:ERRor…`, `SYSTem:VERSion?`, `MEMory:NSTates?` (= 10), `STATus:…` | as in the DP100 bridge |
| `LOG:STARt "<path>"[,<interval ≥ 0.5 s>[,<duration>]]`, `LOG:STOP`, `LOG:STATe?` | CSV on the bridge host |

| Register | Bit | Value | Meaning |
|---|---|---|---|
| QUES | 0 | 1 | OVP (alarm 1) |
| QUES | 1 | 2 | OCP (alarm 2) |
| QUES | 3 | 8 | OPP (alarm 3) |
| QUES | 4 | 16 | OTP (alarm 4) |
| QUES | 9 | 512 | UVP (alarm 9) |
| QUES | 10 | 1024 | reverse polarity (alarm 6) |
| QUES | 11 | 2048 | leakage (alarm 5) |
| QUES | 12 | 4096 | BLE link down or data stale |
| OPER | 8 | 256 | CV |
| OPER | 9 | 512 | CR |
| OPER | 10 | 1024 | CC |
| OPER | 11 | 2048 | CP |
| OPER | 12 | 4096 | input ON |
| OPER | 14 | 16384 | test program: CAP / DCR / panel DT/LIST/SCAN |

This map is shared with the DP100 bridge: QUES 0/1/3/4/9/10/12 and OPER 8/10
mean the same thing on both. Alarm codes 7, 8 and 10 (timer done, loop done,
custom) are events, not faults, so they don't appear in QUES.

## Errors

As for the DP100 bridge, plus:
- `-241`: BLE link down.
- `-240`: no reply within 3 s (the official app's timeout).
- `-221`: `BATT:LEV` outside battery mode, or `*RCL` of an empty slot.
