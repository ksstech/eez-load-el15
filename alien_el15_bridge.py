"""
alien_el15_bridge.py  -  SCPI-over-TCP bridge for the ALIENTEK EL15 electronic load

The EL15's only control link is Bluetooth LE (its USB-C port is power input),
so this bridge runs on a host with a BLE adapter - the RPi's built-in one, or
the workstation's - and exposes a standard raw-socket SCPI server.

Deployment modes
────────────────
  Workstation (Windows), EL15 in Bluetooth range of this PC:
      python alien_el15_bridge.py --host 127.0.0.1
  LAN server (RPi):
      python3 alien_el15_bridge.py --address AA:BB:CC:DD:EE:FF --host 0.0.0.0 --tcp-port 5027

Command set
───────────
Modelled on the Keysight EL30000 (standard SCPI electronic load), with
SCPI-99 forms where it is silent, split by what the EL15's BLE protocol
allows.  Functions the EL15 has only on its front panel (protection
levels, Von/UVP, timer, DT/LIST/SCAN parameters) are NOT implemented and
return -113 "Undefined header" - no fake emulation.  Full reference with
sources: docs/scpi-reference.md.  Summary (long form; short = capitals):

  *IDN? *RST *CLS *ESE[?] *ESR? *SRE[?] *STB? *OPC[?] *WAI *TST? *SAV *RCL
  [SOURce:]FUNCtion CURRent|VOLTage|RESistance|POWer   (and ?)
  [SOURce:]FUNCtion:MODE FIXed|BATTery|DCR   (? also DT|AUTO|LIST|SCAN when set on the panel)
  [SOURce:]CURRent|VOLTage|RESistance|POWer[:LEVel][:IMMediate][:AMPLitude] <NRf>|MIN|MAX|DEF (and ?)
  [SOURce:]BATTery:LEVel <A>|MIN|MAX|DEF (and ?)        CAP-test discharge current
  INPut[:STATe] ON|OFF (and ?)       alias OUTPut[:STATe]
  INPut:PROTection:CLEar             alias OUTPut:PROTection:CLEar, [SOURce:]{VOLT|CURR|POW}:PROT:CLE
  [SOURce:]{VOLTage|CURRent|POWer}:PROTection:TRIPped?    SYSTem:TEMPerature:PROTection:TRIPped?
  MEASure|FETCh[:SCALar]:{VOLTage|CURRent|POWer|RESistance}[:DC]?
  MEASure|FETCh:{AHOur|WHOur|ETIMe|DCResistance}?
  SYSTem:MEASure[:SCALar]:TEMPerature[:THERmistor][:DC]?   SYSTem:FAN:SPEed?
  SYSTem:REMote|RWLock (panel lock)  SYSTem:LOCal (unlock)
  SYSTem:COMMunicate:BLE:NAME "<name>" (and ?)   SYSTem:COMMunicate:BLE:ADDRess?
  SYSTem:ERRor[:NEXT]? :COUNt? :ALL?  SYSTem:VERSion?  MEMory:NSTates?  STATus:...
  LOG:STARt "<path>"[,<interval s>[,<duration s>]]  LOG:STOP  LOG:STATe?

Status registers (same layout as eez-alien-dp100):
  QUEStionable  bit0 OV  bit1 OC  bit3 OP  bit4 OT  bit9 UV  bit10 reverse
                bit11 leakage  bit12 BLE link down / data stale
  OPERation     bit8 CV  bit9 CR  bit10 CC  bit11 CP  bit12 input ON  bit14 test program
"""

__version__ = '1.0.0'

import argparse
import json
import os
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import alien_el15_driver as drv
from alien_el15_driver import AlienEl15, El15Error
from scpi_core import ScpiEngine, ScpiError, num, boolean, choice, string, nparams, serve_tcp

_RECONNECT_COOLDOWN = 10.0    # s - a BLE scan takes up to 10 s by itself
_POLL_INTERVAL      = 1.0     # s - the official app polls at ~1 Hz (800 ms + round trip)
_STALE_AFTER        = 3.0     # s - FETCh data older than this is reported stale
_LINK_FAILS         = 2       # consecutive failed polls = link down (official app rule)

MANUFACTURER = 'ALIENTEK'
NAN = '+9.91000000E+37'       # SCPI-99 vol.1 7.2.1.5 "not a number"

QUES_OV, QUES_OC, QUES_OP, QUES_OT = 0x01, 0x02, 0x08, 0x10
QUES_UV, QUES_REV, QUES_LEAK, QUES_LINK = 0x200, 0x400, 0x800, 0x1000
OPER_CV, OPER_CR, OPER_CC, OPER_CP, OPER_ON, OPER_PROG = 0x100, 0x200, 0x400, 0x800, 0x1000, 0x4000
_FAULT_BITS = {'OVP': QUES_OV, 'OCP': QUES_OC, 'OPP': QUES_OP, 'OTP': QUES_OT,
               'UVP': QUES_UV, 'REV': QUES_REV, 'LEAK': QUES_LEAK}
_MODE_BITS = {'CV': OPER_CV, 'CR': OPER_CR, 'CC': OPER_CC, 'CP': OPER_CP}

FUNCS = {'CURRent': 'CC', 'VOLTage': 'CV', 'RESistance': 'CR', 'POWer': 'CP'}
FUNC_SHORT = {'CC': 'CURR', 'CV': 'VOLT', 'CR': 'RES', 'CP': 'POW'}
DEFAULTS = {'CC': 0.0, 'CV': 60.0, 'CR': 7500.0, 'CP': 0.0}     # *RST / DEF: least load


def nr3(x: float) -> str:
    return f'{x:+.8E}'


class El15Bridge:
    def __init__(self, address: str, name_prefix: str = 'EL15', state_file: str | None = None):
        self.el = AlienEl15(address, name_prefix)
        self.lock = threading.Lock()
        self._idn = f'{MANUFACTURER},EL15,0,0.0'
        self._last_reconnect_attempt = 0.0
        self._snap: dict | None = None        # one BLE poll per program message
        self._fetch: dict | None = None       # last good poll (FETCh? and status)
        self._fetch_t = 0.0
        self._fails = 0
        # Per-mode setpoints: func 0x04 only sets the ACTIVE mode, so levels for
        # other modes are held here and sent when FUNCtion selects that mode
        # (SCPI-99 coupling; research doc 5.2).  None = not known yet.
        self.levels: dict = {m: None for m in FUNCS.values()}
        self.state_file = state_file
        self.eng = ScpiEngine(idn=lambda: self._idn, reset=self._rst, self_test=self._tst,
                              ques_condition=self._ques, oper_condition=self._oper)
        self.commands: list = []
        self._register()

    # ── Connection management ─────────────────────────────────────────────────

    def connect(self) -> bool:
        try:
            self.el.connect()
        except (El15Error, OSError, Exception) as exc:     # bleak raises its own types
            print(f'[Bridge] EL15 not available: {exc} - will retry', flush=True)
            return False
        self._on_connected()
        return True

    def _on_connected(self):
        i = self.el.info
        serial = (self.el.address or '0').replace(':', '').replace('-', '')
        self._idn = f'{MANUFACTURER},EL15,{serial},{i["fw_ver"]}'
        self._fails = 0
        print(f'[Bridge] Connected: EL15 "{i["name"]}"  {self.el.address}  FW {i["fw_ver"]}  '
              f'HW {i["hw_ver"]}  boot {i["boot_ver"]}', flush=True)
        try:
            d = self.el.get_realtime()
            self._store(d)
            if d['mode'] in self.levels and d['setpoint'] is not None:
                self.levels[d['mode']] = round(d['setpoint'], 5)
        except El15Error:
            pass

    def start_watchdog(self):
        threading.Thread(target=self._watchdog_loop, name='El15Watchdog', daemon=True).start()
        print(f'[Bridge] Watchdog started (poll {_POLL_INTERVAL:.0f}s)', flush=True)

    def _watchdog_loop(self):
        """Polls ~1 Hz like the official app: keeps the BLE link alive, the
        FETCh cache fresh and status latches current.  Reconnects OUTSIDE the
        client lock - a BLE scan can take 10 s and must not stall clients."""
        while True:
            time.sleep(_POLL_INTERVAL)
            if not self.el.is_connected:
                now = time.monotonic()
                if now - self._last_reconnect_attempt >= _RECONNECT_COOLDOWN:
                    self._last_reconnect_attempt = now
                    if self.connect():
                        with self.lock:
                            self.eng.sample_status()
                continue
            with self.lock:
                self._snap = None
                try:
                    self._snap = self.el.get_realtime()
                    self._store(self._snap)
                except El15Error as exc:
                    self._fails += 1
                    if self._fails >= _LINK_FAILS:
                        print(f'[Bridge] BLE link lost ({exc}) - reconnecting', flush=True)
                        self.el.disconnect()
                self.eng.sample_status()

    def _store(self, d: dict):
        self._fetch, self._fetch_t, self._fails = d, time.monotonic(), 0

    def disconnect(self):
        self.el.close()

    # ── Dispatch ───────────────────────────────────────────────────────────────

    def dispatch(self, line: str) -> str:
        self._snap = None
        return self.eng.execute(line)

    def _dev(self) -> AlienEl15:
        if not self.el.is_connected:
            raise ScpiError(-241, 'EL15 not connected over Bluetooth')
        return self.el

    def _reading(self) -> dict:
        if self._snap is None:
            try:
                self._snap = self._dev().get_realtime()
            except El15Error as exc:
                raise ScpiError(-240, str(exc))
            self._store(self._snap)
        return self._snap

    def _fetched(self) -> dict:
        if self._fetch is None:
            raise ScpiError(-230, 'Data corrupt or stale;no reading yet')
        if time.monotonic() - self._fetch_t > _STALE_AFTER:
            raise ScpiError(-230, 'Data corrupt or stale;BLE poll overdue')
        return self._fetch

    def _call(self, fn, *a, **kw):
        try:
            return fn(*a, **kw)
        except El15Error as exc:
            raise ScpiError(-240, str(exc))
        except ValueError as exc:
            raise ScpiError(-222, str(exc))

    # ── Status conditions ────────────────────────────────────────────────────────

    def _ques(self) -> int:
        link = not self.el.is_connected or self._fetch is None or \
            time.monotonic() - self._fetch_t > _STALE_AFTER
        try:
            d = self._reading() if self.el.is_connected else None
        except ScpiError:
            d = None
        bits = _FAULT_BITS.get(d['fault'], 0) if d else 0
        return bits | (QUES_LINK if link or d is None else 0)

    def _oper(self) -> int:
        d = self._reading()
        bits = _MODE_BITS.get(d['mode'], 0) | (OPER_ON if d['on'] else 0)
        # PROG = a battery test or a panel test program (meas 2-5); meas 0 is
        # just the unit sitting in a menu screen [HW], not a program.
        return bits | (OPER_PROG if d['meas'] >= 2 else 0)

    # ── Actions ──────────────────────────────────────────────────────────────────

    def _set_func(self, mode: str):
        el = self._dev()
        self._call(el.set_mode, mode)
        if mode in self.levels and self.levels[mode] is not None:
            self._call(el.set_setpoint, self.levels[mode], mode)
        self._snap = None

    def _set_level(self, mode: str, value: float):
        self.levels[mode] = value
        d = self._reading()
        if d['mode'] == mode:                    # active: send now; else held until FUNC
            self._call(self._dev().set_setpoint, value, mode)
            self._snap = None

    def _level(self, mode: str) -> float | None:
        d = self._reading()
        if d['mode'] == mode and d['setpoint'] is not None:
            # float32 on the wire: 0.1 A reads back as 0.10000099986 [HW].
            # 5 decimals is finer than any EL15 resolution (1 mA/1 mV/0.1 ohm/10 mW).
            self.levels[mode] = round(d['setpoint'], 5)
        return self.levels[mode]

    def _rst(self):
        # EL30000-style *RST: input OFF, FUNCtion CURRent, CURRent MIN.
        self._call(self._dev().set_load, False)
        self.levels = dict(DEFAULTS)
        self._set_func('CC')

    def _tst(self) -> int:
        try:
            ok = self._dev()._identify() == drv.EL15_DEV
        except (El15Error, ScpiError):
            ok = False
        if not ok:
            self.eng.push_error(-330, 'Self-test failed;EL15 not answering over BLE')
        return 0 if ok else 1

    # ── *SAV / *RCL: bridge-side store (the EL15 protocol has no presets) ────────

    def _states(self) -> dict:
        if self.state_file and os.path.exists(self.state_file):
            try:
                with open(self.state_file, encoding='utf-8') as f:
                    return json.load(f)
            except (OSError, ValueError):
                pass
        return getattr(self, '_mem_states', {})

    def _save_states(self, states: dict):
        self._mem_states = states
        if self.state_file:
            try:
                with open(self.state_file, 'w', encoding='utf-8') as f:
                    json.dump(states, f, indent=1)
            except OSError as exc:
                raise ScpiError(-200, f'cannot write {self.state_file}: {exc}')

    def _sav(self, p):
        nparams(p, 1)
        n = str(int(num(p[0], 0, 9)))
        d = self._reading()
        func = d['mode'] if d['mode'] in self.levels else 'CC'
        cap = self._call(self._dev().get_cap_current)
        states = self._states()
        states[n] = {'func': func, 'levels': self.levels, 'cap_current': cap}
        self._save_states(states)

    def _rcl(self, p):
        nparams(p, 1)
        n = str(int(num(p[0], 0, 9)))
        s = self._states().get(n)
        if s is None:
            raise ScpiError(-221, f'state {n} is empty')
        self.levels.update(s['levels'])
        self._set_func(s['func'])

    # ── Command table ──────────────────────────────────────────────────────────────

    def _add(self, pattern, set=None, query=None):
        self.eng.add(pattern, set=set, query=query)
        self.commands.append((pattern, set is not None, query is not None))

    def _register(self):
        a = self._add

        def nanq(fn):
            """Measurement query: NaN + queued error instead of no reply."""
            def q(p):
                try:
                    v = fn(p)
                except ScpiError as e:
                    self.eng.push_error(e.code, e.text)
                    return NAN
                return NAN if v is None else nr3(v)
            return q

        # ── Function / mode ──
        a('[SOURce:]FUNCtion', set=lambda p: (nparams(p, 1), self._set_func(choice(p[0], FUNCS))),
          query=lambda p: FUNC_SHORT.get(self._reading()['mode'], 'CURR'))

        def func_mode_set(p):
            nparams(p, 1)
            m = choice(p[0], {'FIXed': 'FIX', 'BATTery': 'CAP', 'DCR': 'DCR'})
            if m == 'FIX':
                d = self._reading()
                self._set_func(d['mode'] if d['mode'] in self.levels else 'CC')
            else:
                self._set_func(m)

        def func_mode_query(p):
            m = self._reading()['mode']
            return 'FIX' if m in self.levels else {'CAP': 'BATT'}.get(m, m)
        a('[SOURce:]FUNCtion:MODE', set=func_mode_set, query=func_mode_query)

        # ── Levels ──
        for word, mode in FUNCS.items():
            lo, hi = drv.RANGES[mode]
            unit = drv.UNITS[mode]

            def lset(p, mode=mode, lo=lo, hi=hi, unit=unit):
                nparams(p, 1)
                self._set_level(mode, num(p[0], lo, hi, DEFAULTS[mode], unit))

            def lquery(p, mode=mode, lo=lo, hi=hi):
                nparams(p, 0, 1)
                if p:
                    return nr3(num(p[0], lo, hi, DEFAULTS[mode]))
                v = self._level(mode)
                return NAN if v is None else nr3(v)
            a(f'[SOURce:]{word}[:LEVel][:IMMediate][:AMPLitude]', set=lset, query=lquery)

        def batt_set(p):
            nparams(p, 1)
            if self._reading()['mode'] != 'CAP':
                raise ScpiError(-221, 'BATTery:LEVel needs FUNCtion:MODE BATTery')
            self._call(self._dev().set_cap_current, num(p[0], *drv.CAP_I_RANGE, 0.0, 'A'))

        def batt_query(p):
            nparams(p, 0, 1)
            if p:
                return nr3(num(p[0], *drv.CAP_I_RANGE, 0.0))
            return nr3(self._call(self._dev().get_cap_current))
        a('[SOURce:]BATTery:LEVel', set=batt_set, query=batt_query)

        # ── Input ──
        for root in ('INPut', 'OUTPut'):
            a(f'{root}[:STATe]', set=lambda p: (nparams(p, 1), self._call(self._dev().set_load, boolean(p[0]))),
              query=lambda p: str(int(self._reading()['on'])))
            a(f'{root}:PROTection:CLEar', set=lambda p: (nparams(p, 0), self._call(self._dev().clear_alarm)))

        # ── Protection trip state (levels are front-panel only -> not implemented) ──
        for word, fault in (('VOLTage', 'OVP'), ('CURRent', 'OCP'), ('POWer', 'OPP')):
            a(f'[SOURce:]{word}:PROTection:TRIPped',
              query=lambda p, f=fault: str(int(self._reading()['fault'] == f)))
            a(f'[SOURce:]{word}:PROTection:CLEar',
              set=lambda p: (nparams(p, 0), self._call(self._dev().clear_alarm)))
        a('SYSTem:TEMPerature:PROTection:TRIPped',
          query=lambda p: str(int(self._reading()['fault'] == 'OTP')))

        # ── Measurements ──
        def resistance(d):
            return d['v'] / d['i'] if abs(d['i']) > 1e-4 else None

        def scaled(key, k):
            return lambda d: None if d[key] is None else d[key] * k

        for root, src in (('MEASure', self._reading), ('FETCh', self._fetched)):
            for word, fn in (('[:VOLTage]', lambda d: d['v']), (':CURRent', lambda d: d['i']),
                             (':POWer', lambda d: d['p']), (':RESistance', resistance)):
                a(f'{root}[:SCALar]{word}[:DC]', query=nanq(lambda p, s=src, f=fn: f(s())))
            for word, fn in (('AHOur', scaled('mah', 1e-3)), ('WHOur', scaled('mwh', 1e-3)),
                             ('ETIMe', lambda d: d['time_s']), ('DCResistance', scaled('dcr_mohm', 1e-3))):
                a(f'{root}:{word}', query=nanq(lambda p, s=src, f=fn: f(s())))

        # ── System ──
        a('SYSTem:MEASure[:SCALar]:TEMPerature[:THERmistor][:DC]',
          query=nanq(lambda p: self._reading()['temp']))
        a('SYSTem:FAN:SPEed', query=lambda p: str(self._reading()['fan']))
        for word, lock in (('REMote', True), ('RWLock', True), ('LOCal', False)):
            a(f'SYSTem:{word}', set=lambda p, l=lock: (nparams(p, 0), self._call(self._dev().set_lock, l)))
        a('SYSTem:COMMunicate:BLE:NAME',
          set=lambda p: (nparams(p, 1), self._call(self._dev().set_name, string(p[0]))),
          query=lambda p: '"' + self._call(self._dev().get_name) + '"')
        a('SYSTem:COMMunicate:BLE:ADDRess', query=lambda p: '"' + (self.el.address or '') + '"')
        a('MEMory:NSTates', query=lambda p: '10')

        # ── Bridge-side CSV logging ──
        def log_start(p):
            nparams(p, 1, 3)
            interval = num(p[1], 0.5, 3600, 1.0, 'S') if len(p) > 1 else 1.0
            duration = num(p[2], 0, 1e7, 0, 'S') if len(p) > 2 else 0
            self._dev()
            try:
                self.el.start_logging(string(p[0]), interval, duration or None)
            except (RuntimeError, OSError) as exc:
                raise ScpiError(-221, str(exc))
        a('LOG:STARt', set=log_start)
        a('LOG:STOP', set=lambda p: self.el.stop_logging())
        a('LOG:STATe', query=lambda p: str(int(self.el.logging)))

        self.eng.add_common('*SAV', self._sav)
        self.eng.add_common('*RCL', self._rcl)
        self.eng.add_common('*OPT?', lambda p: '0')


# ── SDL generation (EEZ Studio command catalogue) ─────────────────────────────

def write_sdl(bridge: El15Bridge, path: str, friendly: str):
    from xml.sax.saxutils import quoteattr
    lines = ['<?xml version="1.0" encoding="utf-8"?>',
             '<ScpiDefinition xmlns="http://www.agilent.com/schemas/SCPIDL/2008" documentVersion="1.0" '
             f'friendlyName={quoteattr(friendly)} schemaVersion="1.2" '
             'xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" '
             'xsi:schemaLocation="http://www.agilent.com/schemas/SCPIDL/2008 ScpiDefinitionLanguage.xsd">',
             '    <SubsystemNode mnemonic="*">']
    for m in ('IDN?', 'RST', 'CLS', 'ESE', 'ESE?', 'ESR?', 'SRE', 'SRE?', 'STB?', 'OPC', 'OPC?',
              'WAI', 'TST?', 'SAV', 'RCL', 'OPT?'):
        q = m.endswith('?')
        lines.append(f'        <CommandNode mnemonic="{m.rstrip("?")}"' + (' isQuery="true"/>' if q else '/>'))
    lines.append('    </SubsystemNode>')
    for pattern, has_set, has_query in bridge.commands:
        if has_set:
            lines.append(f'    <CommandNode mnemonic={quoteattr(pattern)}/>')
        if has_query:
            lines.append(f'    <QueryNode mnemonic={quoteattr(pattern)}/>')
    lines.append('</ScpiDefinition>')
    with open(path, 'w', encoding='utf-8', newline='\n') as f:
        f.write('\n'.join(lines) + '\n')
    print(f'Wrote {path} ({len(bridge.commands)} command patterns)')


def main():
    parser = argparse.ArgumentParser(description='SCPI-over-TCP bridge for the ALIENTEK EL15 (BLE)',
                                     formatter_class=argparse.ArgumentDefaultsHelpFormatter)
    parser.add_argument('--address', '-a', default='auto', metavar='BLE',
                        help="EL15 Bluetooth address, or 'auto' to scan for --name")
    parser.add_argument('--name', default='EL15', metavar='PREFIX',
                        help='Bluetooth name prefix to look for when --address auto')
    parser.add_argument('--tcp-port', '-p', type=int, default=5027, metavar='PORT')
    parser.add_argument('--host', default='0.0.0.0', metavar='ADDR',
                        help='Bind address (0.0.0.0 = all interfaces, 127.0.0.1 = local only)')
    parser.add_argument('--state-file', default=os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                                             'el15-states.json'),
                        help='Where *SAV/*RCL states are kept')
    parser.add_argument('--write-sdl', metavar='FILE', help='Write the EEZ Studio .sdl and exit')
    args = parser.parse_args()

    bridge = El15Bridge(args.address, args.name, args.state_file)
    if args.write_sdl:
        write_sdl(bridge, args.write_sdl, 'ALIENTEK EL15')
        bridge.el.close()
        return

    print(f'[Bridge] ALIENTEK EL15 SCPI bridge  v{__version__}')
    print(f'[Bridge] BLE address  : {args.address}' + (f' (name {args.name}*)' if args.address == 'auto' else ''))
    print(f'[Bridge] TCP address  : {args.host}:{args.tcp_port}\n', flush=True)
    # Connect in the background: a BLE scan + connect can take 10-20 s, and the
    # SCPI port must answer (*IDN?, status, NaN readings) from the first second.
    # The watchdog's first reconnect attempt fires after one poll interval.
    bridge.start_watchdog()
    serve_tcp(bridge, args.host, args.tcp_port)


if __name__ == '__main__':
    main()
