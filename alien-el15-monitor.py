#!/usr/bin/env python3
"""
alien-el15-monitor.py  —  Health check for the ALIENTEK EL15 bridge stack

Tests the stack end to end and logs pass/fail per stage (syslog on Linux,
console everywhere).  Stops at the first failure.

  1. tcp      — TCP connect to the bridge
  2. idn      — *IDN? starts with ALIENTEK,EL15
  3. link     — STATus:QUEStionable:CONDition? bit 12 clear (BLE link up, data fresh)
  4. reading  — MEAS:VOLT?;CURR?;:STAT:OPER:COND? returns numbers (not 9.91E+37)
  5. errors   — this check added nothing to the error queue.  The queue is
                 shared by all clients, so the monitor compares SYST:ERR:COUNt?
                 before and after instead of reading (and stealing) entries.

Only queries that always answer are used: a settings query such as FUNC?
correctly returns nothing while the BLE link is down, which would shift the
reply fields.

Usage:
  python3 alien-el15-monitor.py                       # bridge on this host, port 5027
  python3 alien-el15-monitor.py --host 192.168.1.6    # remote bridge
  python3 alien-el15-monitor.py --quiet               # syslog only (systemd timer)
Exit code 0 = all stages passed, 1 = a stage failed.
"""

import argparse
import socket
import sys
import time

TAG = 'alien-el15-monitor'
QUES_LINK = 0x1000

try:
    import syslog
except ImportError:              # Windows
    syslog = None

_quiet = False


def _log(ok: bool, msg: str):
    if syslog:
        syslog.syslog(syslog.LOG_NOTICE if ok else syslog.LOG_ERR, msg)
    if not _quiet:
        print(f'[{TAG}] {"OK   " if ok else "ERROR"} {msg}', flush=True)


def _query(sock: socket.socket, cmd: str, timeout: float) -> str:
    sock.sendall(cmd.encode('ascii') + b'\n')
    buf, deadline = b'', time.monotonic() + timeout
    while b'\n' not in buf:
        if time.monotonic() > deadline:
            raise TimeoutError(f'no reply to {cmd!r} within {timeout:.0f}s')
        chunk = sock.recv(1024)
        if not chunk:
            raise ConnectionError('bridge closed the connection')
        buf += chunk
    return buf.split(b'\n', 1)[0].decode('ascii', 'replace').strip()


def run_check(host: str, port: int, timeout: float) -> bool:
    if syslog:
        syslog.openlog(TAG, syslog.LOG_PID, syslog.LOG_DAEMON)
    try:
        sock = socket.create_connection((host, port), timeout=timeout)
    except OSError as exc:
        _log(False, f'FAIL stage=tcp reason=cannot connect to {host}:{port}: {exc}')
        return False
    stage = 'idn'
    try:
        _log(True, f'PASS stage=tcp {host}:{port}')
        idn = _query(sock, '*IDN?', timeout)
        if not idn.startswith('ALIENTEK,EL15'):
            _log(False, f'FAIL stage=idn reason=unexpected {idn!r}')
            return False
        _log(True, f'PASS stage=idn {idn}')
        stage = 'link'
        before = int(_query(sock, 'SYST:ERR:COUN?', timeout))
        ques = int(_query(sock, 'STAT:QUES:COND?', timeout))
        if ques & QUES_LINK:
            _log(False, 'FAIL stage=link reason=EL15 not connected over Bluetooth (powered? '
                        'Bluetooth enabled in Settings > Others? in range?)')
            return False
        _log(True, 'PASS stage=link BLE connected')
        stage = 'reading'
        r = _query(sock, 'MEAS:VOLT?;CURR?;:STAT:OPER:COND?', timeout).split(';')
        v, i, oper = float(r[0]), float(r[1]), int(r[2])
        if max(v, i) > 9e37:
            _log(False, f'FAIL stage=reading reason=EL15 not answering ({";".join(r)})')
            return False
        mode = {0x100: 'CV', 0x200: 'CR', 0x400: 'CC', 0x800: 'CP'}
        m = next((n for b, n in mode.items() if oper & b),
                 'test program' if oper & 0x4000 else 'menu screen')
        _log(True, f'PASS stage=reading {v:.3f} V  {i:.4f} A  {m}  input {"ON" if oper & 0x1000 else "OFF"}')
        stage = 'errors'
        after = int(_query(sock, 'SYST:ERR:COUN?', timeout))
        if after > before:
            _log(False, f'FAIL stage=errors reason=check queued {after - before} error(s)')
            return False
        _log(True, f'PASS stage=errors none added ({after} queued by other clients)' if after
             else 'PASS stage=errors none added')
    except (OSError, TimeoutError, ConnectionError, ValueError, IndexError) as exc:
        _log(False, f'FAIL stage={stage} reason={exc}')
        return False
    finally:
        sock.close()
    _log(True, 'Health check PASSED')
    return True


def main():
    global _quiet
    p = argparse.ArgumentParser(description='ALIENTEK EL15 bridge health check',
                                formatter_class=argparse.ArgumentDefaultsHelpFormatter)
    p.add_argument('--host', default='127.0.0.1')
    p.add_argument('--port', type=int, default=5027)
    p.add_argument('--timeout', type=float, default=8.0)
    p.add_argument('--quiet', '-q', action='store_true', help='syslog only')
    a = p.parse_args()
    _quiet = a.quiet
    sys.exit(0 if run_check(a.host, a.port, a.timeout) else 1)


if __name__ == '__main__':
    main()
