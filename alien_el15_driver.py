"""
alien_el15_driver.py  -  Driver for the ALIENTEK EL15 DC electronic load (Bluetooth LE)

  0.1-60 V / 0-12 A / 150 W; CC, CV, CR, CP, battery capacity (CAP) and
  DC internal resistance (DCR) remotely; DT/AUTO/LIST/SCAN front panel only.

Transport: Bluetooth LE ONLY.  The EL15's USB-C port is power input
("USB TYPE-C Power Input Port", manual V1.3 section 2) and carries data only
in firmware-upgrade (DFU) mode.  Bluetooth arrived with firmware V1.6 and is
OFF by default: enable it under Settings > Others > Bluetooth on the unit.

GATT (as used by maj113/DM40GUI; ALIENTEK's own app picks characteristics by
property, which this driver falls back to):
  service 0000fff0-...   notify 0000fff1-...   write 0000fff3-...

Frame (little-endian numbers, IEEE-754 float32):
  AF|DF  dev_lo dev_hi  func  len  data[len]  chk
  AF host->device, DF device->host; EL15 dev = 0x0307 (bytes 07 03);
  chk = (-(sum of all preceding bytes)) & 0xFF, so every frame sums to 0 mod 256.

  0x00 identify (sent with dev 0xFFFF)  -> u16 device type (0x0307)
  0x02 versions                         -> boot, app, hw bytes (/10)
  0x03 set mode   1 byte = (work << 3) | meas   CC 01 CV 09 CR 11 CP 19 CAP 02 DCR 0A
  0x04 setpoint of the ACTIVE basic mode, float32 (A / V / ohm / W)
  0x05 / 0x0A set / get CAP discharge current, float32 A
  0x06 / 0x07 set / get Bluetooth name (10 bytes ASCII, NUL padded, max 9 chars)
  0x08 real-time block (22 bytes, see decode_realtime)
  0x09 control byte: bit0 panel lock, bit1 clear alarm, bit2 load ON (absolute)

Sources (per-fact detail in docs/protocol.md): ALIENTEK atk-xtool app
(ATKMobileBLE.dll, decompiled for reference), maj113/DM40GUI (MIT), EL15
user manual V1.3.  Requires: bleak  (Linux: apt install python3-bleak).
"""

import asyncio
import concurrent.futures
import struct
import sys
import threading
import time

EL15_DEV   = 0x0307
BCAST_DEV  = 0xFFFF
_TX, _RX   = 0xAF, 0xDF

SERVICE_UUID = '0000fff0-0000-1000-8000-00805f9b34fb'
NOTIFY_UUID  = '0000fff1-0000-1000-8000-00805f9b34fb'
WRITE_UUID   = '0000fff3-0000-1000-8000-00805f9b34fb'

FN_IDENTIFY, FN_VERSION, FN_MODE, FN_SETPOINT = 0x00, 0x02, 0x03, 0x04
FN_CAP_SET, FN_NAME_SET, FN_NAME_GET, FN_REALTIME = 0x05, 0x06, 0x07, 0x08
FN_CONTROL, FN_CAP_GET = 0x09, 0x0A

CTRL_LOCK, CTRL_CLEAR, CTRL_LOAD = 0x01, 0x02, 0x04

# (measurement mode, work mode) -> name.  meas 1/2 from the official app;
# 3/4/5 as observed by DM40GUI (front-panel modes, not settable remotely).
MODES = {(1, 0): 'CC', (1, 1): 'CV', (1, 2): 'CR', (1, 3): 'CP',
         (2, 0): 'CAP', (2, 1): 'DCR',
         (3, 0): 'DT', (3, 1): 'AUTO', (4, 0): 'LIST', (4, 1): 'SCAN', (5, 1): 'REPORT'}
MODE_BYTE = {name: (work << 3) | meas for (meas, work), name in MODES.items()
             if meas in (1, 2)}                       # only these are settable
ALARMS = {0: 'OK', 1: 'OVP', 2: 'OCP', 3: 'OPP', 4: 'OTP', 5: 'LEAK', 6: 'REV',
          7: 'TIMER', 8: 'LOOP', 9: 'UVP', 10: 'CUSTOM'}

# Setpoint ranges (manual V1.3 section 3 tables)
RANGES = {'CC': (0.0, 12.0), 'CV': (0.1, 60.0), 'CR': (0.1, 7500.0), 'CP': (0.0, 150.0)}
UNITS = {'CC': 'A', 'CV': 'V', 'CR': 'OHM', 'CP': 'W'}
CAP_I_RANGE = (0.0, 12.0)
V_MAX, I_MAX, P_MAX = 60.0, 12.0, 150.0

_REPLY_TIMEOUT = 3.0        # s - the official app's per-command timeout
_MIN_DELAY     = 0.05       # s between frames (the app serialises one command at a time)
_SCAN_TIMEOUT  = 10.0


class El15Error(Exception):
    """Link down, timeout, or a malformed/unexpected frame."""


# ── Frame layer (pure functions, unit-tested without hardware) ─────────────────

def checksum(data: bytes) -> int:
    return (-sum(data)) & 0xFF


def build_frame(func: int, data: bytes = b'', dev: int = EL15_DEV) -> bytes:
    body = bytes([_TX]) + struct.pack('<H', dev) + bytes([func, len(data)]) + bytes(data)
    return body + bytes([checksum(body)])


class FrameParser:
    """Byte-stream reassembly: BLE notifications may split or join frames."""

    def __init__(self):
        self.buf = bytearray()

    def feed(self, data: bytes) -> list:
        self.buf += data
        frames = []
        while True:
            start = self.buf.find(bytes([_RX]))
            if start < 0:
                self.buf.clear()
                return frames
            del self.buf[:start]
            if len(self.buf) < 6:
                return frames
            n = self.buf[4]
            if len(self.buf) < 6 + n:
                return frames
            frame = bytes(self.buf[:6 + n])
            if sum(frame) & 0xFF == 0:
                dev = frame[1] | frame[2] << 8
                frames.append((dev, frame[3], frame[5:5 + n]))
                del self.buf[:6 + n]
            else:
                del self.buf[:1]            # resync on the next 0xDF


def decode_realtime(p: bytes) -> dict:
    """Decode the 22-byte payload of a 0x08 reply.

    Always: v, i, p (=v*i, not transmitted), mode, on, lock, timer, fan,
    alarm, fault.  Mode-dependent: time_s, temp, timer_left_s, setpoint,
    mwh, mah, dcr_i1, dcr_i2, dcr_mohm (None when not applicable)."""
    if len(p) < 22:
        raise El15Error(f'real-time block too short ({len(p)} bytes)')
    state, = struct.unpack_from('<H', p, 0)
    v, i = struct.unpack_from('<ff', p, 2)
    meas, work = state & 7, (state >> 3) & 7
    alarm = state >> 12
    d = {
        'state': state, 'meas': meas, 'work': work,
        'mode': MODES.get((meas, work), f'M{meas}W{work}'),
        'fan': (state >> 6) & 7, 'on': bool(state & 0x200), 'lock': bool(state & 0x400),
        'timer': bool(state & 0x800), 'alarm': alarm, 'fault': ALARMS.get(alarm, f'?{alarm}'),
        'v': v, 'i': i, 'p': v * i,
        'time_s': None, 'temp': None, 'timer_left_s': None, 'setpoint': None,
        'mwh': None, 'mah': None, 'dcr_i1': None, 'dcr_i2': None, 'dcr_mohm': None,
    }
    if meas == 1:
        d['time_s'], = struct.unpack_from('<i', p, 10)
        if d['timer']:
            d['timer_left_s'], = struct.unpack_from('<i', p, 14)
        else:
            d['temp'], = struct.unpack_from('<f', p, 14)
        d['setpoint'], = struct.unpack_from('<f', p, 18)
    elif meas == 2 and work == 0:
        d['time_s'], = struct.unpack_from('<i', p, 10)
        d['mwh'], d['mah'] = struct.unpack_from('<ff', p, 14)
    elif meas == 2 and work == 1:
        d['dcr_i1'], d['dcr_i2'], d['dcr_mohm'] = struct.unpack_from('<fff', p, 10)
    return d


# ── Driver ────────────────────────────────────────────────────────────────────

class AlienEl15:
    """
    Driver for the ALIENTEK EL15 over Bluetooth LE.

        with AlienEl15() as el:                 # scan for a name starting 'EL15'
            el.set_mode('CC'); el.set_setpoint(1.0); el.set_load(True)
            print(el.get_realtime())

    bleak is asyncio-based; this class runs its own event loop on a private
    thread and exposes a plain blocking, thread-safe API (same shape as the
    eez-ea-ps2k and eez-alien-dp100 drivers).  After a lost link
    is_connected turns False and connect() can be called again.
    """

    def __init__(self, address: str = 'auto', name_prefix: str = 'EL15',
                 scan_timeout: float = _SCAN_TIMEOUT):
        """address : BLE address (AA:BB:CC:DD:EE:FF; on macOS a UUID), or 'auto'
                     to scan for an advertiser whose name starts with name_prefix."""
        self.address_arg = address
        self.name_prefix = name_prefix
        self.scan_timeout = scan_timeout
        self.address: str | None = None
        self.info: dict = {}
        self._client = None
        self._wr = None
        self._wr_response = True
        self._parser = FrameParser()
        self._waiters: dict = {}
        self._lock = threading.RLock()
        self._last_tx = 0.0
        self._lost = False
        self._last_ctrl = 0
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self._loop.run_forever, name='El15Ble', daemon=True)
        self._thread.start()

    # ── loop plumbing ─────────────────────────────────────────────────────────

    def _run(self, coro, timeout: float):
        fut = asyncio.run_coroutine_threadsafe(coro, self._loop)
        try:
            return fut.result(timeout)
        except concurrent.futures.TimeoutError:
            fut.cancel()
            raise El15Error('BLE operation timed out')

    # ── connection ────────────────────────────────────────────────────────────

    @staticmethod
    def scan(timeout: float = _SCAN_TIMEOUT) -> list:
        """[(address, name, rssi, has_fff0)] for every advertiser, strongest first."""
        from bleak import BleakScanner

        async def go():
            found = await BleakScanner.discover(timeout=timeout, return_adv=True)
            out = []
            for addr, (dev, adv) in found.items():
                name = adv.local_name or dev.name or ''
                has = SERVICE_UUID in [u.lower() for u in (adv.service_uuids or [])]
                out.append((addr, name, adv.rssi, has))
            return sorted(out, key=lambda t: t[2], reverse=True)
        return asyncio.run(go())

    def _drop_stale_links(self):
        """Linux/BlueZ only: disconnect EL15 links this process does not own.

        Seen on the RPi (2026-09-24): an attempt that gave up while BlueZ was
        still connecting left the controller linked to the EL15 with no owner.
        A connected BLE peripheral stops advertising, so every later scan
        reported 'not found' until the link was dropped by hand.  This runs
        only while we hold no client, so it can never cut our own link."""
        if not sys.platform.startswith('linux') or self._client is not None:
            return
        import subprocess
        try:
            out = subprocess.run(['bluetoothctl', 'devices', 'Connected'], capture_output=True,
                                 text=True, timeout=5).stdout
        except (OSError, subprocess.SubprocessError):
            return
        for line in out.splitlines():
            parts = line.split(maxsplit=2)             # "Device AA:BB:.. NAME"
            if len(parts) < 2 or parts[0] != 'Device':
                continue
            addr, name = parts[1], parts[2] if len(parts) > 2 else ''
            ours = (addr.upper() in {a.upper() for a in (self.address_arg, self.address or '')}
                    or (self.address_arg == 'auto' and name.upper().startswith(self.name_prefix.upper())))
            if ours:
                print(f'[Driver] Dropping stale BLE link to {addr} ({name}) - not owned by this process',
                      flush=True)
                try:
                    subprocess.run(['bluetoothctl', 'disconnect', addr], capture_output=True, timeout=10)
                except (OSError, subprocess.SubprocessError):
                    pass
                time.sleep(1.0)                        # let the EL15 resume advertising

    def connect(self) -> 'AlienEl15':
        with self._lock:
            self._drop_stale_links()
            self._run(self._connect(), self.scan_timeout + 30)
            try:
                t = self._identify()
                if t != EL15_DEV:
                    raise El15Error(f'device type 0x{t:04X} is not an EL15 (0x0307)')
                self.info = self.get_info()
                self._last_ctrl = self._ctrl_from(self.get_realtime())
            except Exception:
                self.disconnect()
                raise
        return self

    async def _connect(self):
        from bleak import BleakClient, BleakScanner
        target = self.address_arg
        if target == 'auto' and self.address:
            # Reconnect: try the unit found last time first (no 10 s scan);
            # fall back to scanning if it has moved or been replaced.
            try:
                return await self._open(BleakClient, self.address)
            except Exception:
                pass
        if target == 'auto':
            found = await BleakScanner.discover(timeout=self.scan_timeout, return_adv=True)
            cands = [(adv.rssi, dev) for dev, adv in found.values()
                     if (adv.local_name or dev.name or '').upper().startswith(self.name_prefix.upper())]
            if not cands:
                raise El15Error(f"no BLE advertiser named '{self.name_prefix}*' found - is Bluetooth "
                                'enabled on the EL15 (Settings > Others > Bluetooth)?')
            target = max(cands, key=lambda c: c[0])[1]
        await self._open(BleakClient, target)

    async def _open(self, BleakClient, target):
        client = BleakClient(target, disconnected_callback=self._on_disconnect)
        await client.connect()
        notify, write = None, None
        chars = [c for s in client.services for c in s.characteristics]
        by_uuid = {c.uuid.lower(): c for c in chars}
        if NOTIFY_UUID in by_uuid and WRITE_UUID in by_uuid:
            notify, write = by_uuid[NOTIFY_UUID], by_uuid[WRITE_UUID]
        else:          # the official app's rule: pick by properties
            for c in chars:
                props = set(c.properties)
                if notify is None and 'notify' in props:
                    notify = c
                if write is None and props & {'write', 'write-without-response'}:
                    write = c
        if notify is None or write is None:
            await client.disconnect()
            raise El15Error('no notify/write characteristic pair found on the device')
        self._parser = FrameParser()
        self._waiters.clear()
        await client.start_notify(notify, self._on_notify)
        self._client, self._wr = client, write
        self._wr_response = 'write' in write.properties
        self.address = client.address
        self._lost = False

    def _on_disconnect(self, client):
        # Ignore a late callback from a previous connection's client object
        if client is self._client:
            self._lost = True

    def disconnect(self):
        with self._lock:
            if self._client is not None:
                try:
                    self._run(self._client.disconnect(), 10)
                except Exception:
                    pass
            self._client = None
            self._lost = True

    def close(self):
        """disconnect() and stop the private event loop (end of process)."""
        self.stop_logging()
        self.disconnect()
        self._loop.call_soon_threadsafe(self._loop.stop)
        self._thread.join(timeout=5)
        if not self._loop.is_running():
            self._loop.close()

    def __enter__(self) -> 'AlienEl15':
        return self.connect()

    def __exit__(self, *_):
        self.close()

    @property
    def is_connected(self) -> bool:
        return self._client is not None and not self._lost and self._client.is_connected

    # ── frame exchange ────────────────────────────────────────────────────────

    def _on_notify(self, _sender, data: bytearray):
        for dev, func, payload in self._parser.feed(bytes(data)):
            fut = self._waiters.pop(func, None)
            if fut is not None and not fut.done():
                fut.set_result(payload)

    async def _xfer(self, frame: bytes, func: int, timeout: float) -> bytes:
        fut = self._loop.create_future()
        self._waiters[func] = fut
        try:
            for k in range(0, len(frame), 20):          # 20-byte chunks, as the official app
                await self._client.write_gatt_char(self._wr, frame[k:k + 20],
                                                   response=self._wr_response)
            return await asyncio.wait_for(fut, timeout)
        finally:
            self._waiters.pop(func, None)

    def transfer(self, func: int, data: bytes = b'', dev: int = EL15_DEV,
                 timeout: float = _REPLY_TIMEOUT) -> bytes:
        """Send one command, return the payload of the reply with the same func."""
        with self._lock:
            if not self.is_connected:
                raise El15Error('Not connected')
            wait = _MIN_DELAY - (time.monotonic() - self._last_tx)
            if wait > 0:
                time.sleep(wait)
            self._last_tx = time.monotonic()
            try:
                return self._run(self._xfer(build_frame(func, data, dev), func, timeout), timeout + 2)
            except (asyncio.TimeoutError, El15Error) as exc:
                raise El15Error(f'0x{func:02X}: no reply within {timeout:.0f} s') from exc
            except Exception as exc:                     # bleak / OS BLE errors
                self._lost = True
                raise El15Error(f'BLE error: {exc}') from exc

    # ── identification ────────────────────────────────────────────────────────

    def _identify(self) -> int:
        p = self.transfer(FN_IDENTIFY, dev=BCAST_DEV)
        if len(p) < 2:
            raise El15Error(f'identify reply too short: {p.hex(" ")}')
        return p[0] | p[1] << 8

    def get_info(self) -> dict:
        p = self.transfer(FN_VERSION)
        if len(p) < 3:
            raise El15Error(f'version reply too short: {p.hex(" ")}')
        return {'model': 'EL15', 'boot_ver': f'{p[0] / 10:.1f}', 'fw_ver': f'{p[1] / 10:.1f}',
                'hw_ver': f'{p[2] / 10:.1f}', 'name': self.get_name(), 'address': self.address}

    def get_name(self) -> str:
        return self.transfer(FN_NAME_GET).split(b'\x00', 1)[0].decode('ascii', 'replace')

    def set_name(self, name: str):
        raw = name.encode('ascii')
        if not 1 <= len(raw) <= 9:
            raise ValueError('Bluetooth name must be 1-9 ASCII characters')
        self.transfer(FN_NAME_SET, raw.ljust(10, b'\x00'))

    # ── readback ──────────────────────────────────────────────────────────────

    def get_realtime(self) -> dict:
        d = decode_realtime(self.transfer(FN_REALTIME))
        self._last_ctrl = self._ctrl_from(d)
        return d

    def get_cap_current(self) -> float:
        return struct.unpack('<f', self.transfer(FN_CAP_GET)[:4])[0]

    # ── settings ──────────────────────────────────────────────────────────────

    def set_mode(self, mode: str):
        """'CC' | 'CV' | 'CR' | 'CP' | 'CAP' | 'DCR'."""
        if mode not in MODE_BYTE:
            raise ValueError(f'mode must be one of {", ".join(MODE_BYTE)}')
        self.transfer(FN_MODE, bytes([MODE_BYTE[mode]]))

    def set_setpoint(self, value: float, mode: str | None = None):
        """Setpoint of the ACTIVE basic mode (func 0x04 has no mode argument).
        Pass mode to have the range checked against it."""
        if mode is not None:
            lo, hi = RANGES[mode]
            if not lo <= value <= hi:
                raise ValueError(f'{mode} setpoint {value:g} out of range {lo:g}..{hi:g}')
        self.transfer(FN_SETPOINT, struct.pack('<f', value))

    def set_cap_current(self, amps: float):
        if not CAP_I_RANGE[0] <= amps <= CAP_I_RANGE[1]:
            raise ValueError(f'CAP current {amps:g} out of range 0..12')
        self.transfer(FN_CAP_SET, struct.pack('<f', amps))

    @staticmethod
    def _ctrl_from(d: dict) -> int:
        return (CTRL_LOCK if d['lock'] else 0) | (CTRL_LOAD if d['on'] else 0)

    def control(self, load: bool | None = None, lock: bool | None = None, clear: bool = False):
        """func 0x09.  The control byte is absolute, so unspecified bits are
        taken from the last real-time reading (lock and load preserved)."""
        with self._lock:
            cur = self._last_ctrl
            byte = cur
            if load is not None:
                byte = (byte & ~CTRL_LOAD) | (CTRL_LOAD if load else 0)
            if lock is not None:
                byte = (byte & ~CTRL_LOCK) | (CTRL_LOCK if lock else 0)
            if clear:
                byte |= CTRL_CLEAR
            self.transfer(FN_CONTROL, bytes([byte]))
            self._last_ctrl = byte & ~CTRL_CLEAR

    def set_load(self, on: bool):
        self.control(load=on)

    def set_lock(self, on: bool):
        self.control(lock=on)

    def clear_alarm(self):
        self.control(clear=True)

    # ── CSV logging (same model as eez-ea-ps2k / eez-alien-dp100) ───────────────

    _log_thread = None
    _log_fd = None

    def start_logging(self, filepath: str, interval: float = 1.0, duration: float | None = None):
        """Background CSV log of real-time readings.  BLE round trips make
        ~0.5 s the practical minimum interval (the official app polls at ~1 Hz)."""
        import csv
        import os
        if self.logging:
            raise RuntimeError('Logging already running - stop it first')
        interval = max(interval, 0.5)
        filepath = os.path.normpath(filepath)
        header = not os.path.exists(filepath)
        self._log_fd = open(filepath, 'a', newline='', encoding='utf-8')
        self._log_writer = csv.writer(self._log_fd)
        if header:
            self._log_writer.writerow(['timestamp', 'elapsed_s', 'mode', 'on', 'v', 'i', 'p',
                                       'setpoint', 'temp', 'time_s', 'mah', 'mwh', 'dcr_mohm', 'fault'])
            self._log_fd.flush()
        self._log_stop = threading.Event()
        self._log_thread = threading.Thread(target=self._log_worker, args=(interval, duration),
                                            daemon=True, name='El15Logger')
        self._log_thread.start()
        print(f'[EL15 Logger] Started -> {filepath}  interval={interval:.2f}s'
              + (f'  duration={duration:g}s' if duration else '  (manual stop)'), flush=True)

    def stop_logging(self):
        if self.logging:
            self._log_stop.set()
            self._log_thread.join(timeout=10.0)
        self._log_thread = None

    @property
    def logging(self) -> bool:
        return bool(self._log_thread and self._log_thread.is_alive())

    def _log_worker(self, interval: float, duration: float | None):
        from datetime import datetime

        def g(v, fmt):
            return '' if v is None else format(v, fmt)
        t0 = time.monotonic()
        try:
            while not self._log_stop.is_set():
                elapsed = time.monotonic() - t0
                if duration is not None and elapsed >= duration:
                    break
                row = [datetime.now().isoformat(timespec='milliseconds'), f'{elapsed:.3f}']
                try:
                    d = self.get_realtime()
                    row += [d['mode'], int(d['on']), f'{d["v"]:.4f}', f'{d["i"]:.4f}', f'{d["p"]:.4f}',
                            g(d['setpoint'], '.4f'), g(d['temp'], '.1f'), g(d['time_s'], 'd'),
                            g(d['mah'], '.3f'), g(d['mwh'], '.3f'), g(d['dcr_mohm'], '.2f'), d['fault']]
                except Exception as exc:
                    row += ['ERR'] + [''] * 10 + [str(exc)[:40]]
                self._log_writer.writerow(row)
                self._log_fd.flush()
                self._log_stop.wait(max(0.0, t0 + elapsed + interval - time.monotonic()))
        except Exception as exc:
            print(f'[EL15 Logger] Fatal error: {exc}', flush=True)
        finally:
            try:
                self._log_fd.close()
            except Exception:
                pass
            self._log_fd = None
            print('[EL15 Logger] Stopped', flush=True)


if __name__ == '__main__':
    # python alien_el15_driver.py --scan        list BLE advertisers
    # python alien_el15_driver.py [address]     read-only smoke test
    if len(sys.argv) > 1 and sys.argv[1] == '--scan':
        for addr, name, rssi, has in AlienEl15.scan():
            print(f'{addr}  {rssi:4d} dBm  {"FFF0 " if has else "     "} {name}')
        sys.exit(0)
    with AlienEl15(sys.argv[1] if len(sys.argv) > 1 else 'auto') as el:
        print('address :', el.address)
        print('info    :', el.info)
        print('realtime:', el.get_realtime())
        print('CAP I   :', el.get_cap_current())
