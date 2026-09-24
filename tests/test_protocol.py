"""EL15 frame layer tests - no Bluetooth needed.  python -m unittest discover -s tests

Reference vectors: POLL and DISCOVERY frames appear verbatim in maj113/DM40GUI
(el15/protocol_constants.py, shared/ble_worker.py); the others are computed
from the frame rule and cross-checked against DM40GUI's own builder and
parser during development (3000 random packets, all equal).
"""

import os
import struct
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
import alien_el15_driver as d


def reply(func: int, payload: bytes, dev: int = d.EL15_DEV) -> bytes:
    body = bytes([0xDF]) + struct.pack('<H', dev) + bytes([func, len(payload)]) + payload
    return body + bytes([(-sum(body)) & 0xFF])


def rt(state: int, v: float, i: float, tail: bytes) -> bytes:
    return struct.pack('<Hff', state, v, i) + tail


class Frames(unittest.TestCase):
    def test_verbatim_dm40gui(self):
        self.assertEqual(d.build_frame(d.FN_REALTIME).hex(), 'af070308003f')
        self.assertEqual(d.build_frame(d.FN_IDENTIFY, dev=d.BCAST_DEV).hex(), 'afffff000053')

    def test_computed(self):
        self.assertEqual(d.build_frame(d.FN_CONTROL, b'\x04').hex(), 'af0703090104' + '39')
        self.assertEqual(d.build_frame(d.FN_MODE, bytes([d.MODE_BYTE['CV']])).hex(), 'af070303010' + '93a')
        self.assertEqual(d.build_frame(d.FN_SETPOINT, struct.pack('<f', 1.5)).hex(), 'af0703040400' + '00c03f40')
        for mode, byte in (('CC', 1), ('CV', 9), ('CR', 0x11), ('CP', 0x19), ('CAP', 2), ('DCR', 0x0A)):
            self.assertEqual(d.MODE_BYTE[mode], byte)

    def test_every_frame_sums_to_zero(self):
        for f in (d.build_frame(0x08), d.build_frame(0x06, b'EL15TEST\x00\x00')):
            self.assertEqual(sum(f) & 0xFF, 0)


class Parser(unittest.TestCase):
    def test_fragmented_and_joined(self):
        a = reply(0x08, rt(0x0201, 5.0, 1.0, bytes(12)))
        b = reply(0x02, bytes([10, 18, 20]))
        p = d.FrameParser()
        out = []
        stream = b'\x00\x13' + a + b                  # leading junk, then two frames
        for k in range(0, len(stream), 7):            # 7-byte notifications
            out += p.feed(stream[k:k + 7])
        self.assertEqual([f for _, f, _ in out], [0x08, 0x02])
        self.assertEqual(out[1][2], bytes([10, 18, 20]))

    def test_bad_checksum_resyncs(self):
        good = reply(0x07, b'EL15\x00')
        bad = bytearray(good)
        bad[-1] ^= 0xFF
        out = d.FrameParser().feed(bytes(bad) + good)
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0][2], b'EL15\x00')


class Decode(unittest.TestCase):
    def test_basic_cc(self):
        # research doc synthetic frame: CC, fan 2, load ON, 5 V, 1 A, 60 s, 30.5 C, set 1 A
        frame = bytes.fromhex('DF0703081681020000A0400000803F3C0000000000F4410000803FA7')
        (_, func, p), = d.FrameParser().feed(frame)
        r = d.decode_realtime(p)
        self.assertEqual((func, r['mode'], r['fan'], r['on'], r['lock']), (8, 'CC', 2, True, False))
        self.assertEqual((r['v'], r['i'], r['p'], r['time_s'], r['temp'], r['setpoint']),
                         (5.0, 1.0, 5.0, 60, 30.5, 1.0))
        self.assertEqual(r['fault'], 'OK')

    def test_timer_replaces_temperature(self):
        state = 0x0009 | 0x0800                        # CV, timer on
        r = d.decode_realtime(rt(state, 12.0, 0.5, struct.pack('<iif', 10, 290, 12.0)))
        self.assertEqual((r['mode'], r['timer'], r['temp'], r['timer_left_s']), ('CV', True, None, 290))

    def test_cap(self):
        r = d.decode_realtime(rt(0x0202, 3.7, 1.0, struct.pack('<iff', 3600, 3700.0, 1000.0)))
        self.assertEqual((r['mode'], r['time_s'], r['mwh'], r['mah'], r['setpoint']),
                         ('CAP', 3600, 3700.0, 1000.0, None))

    def test_dcr(self):
        r = d.decode_realtime(rt(0x000A, 3.9, 0.0, struct.pack('<fff', 0.025, 1.0, 45.5)))
        self.assertEqual((r['mode'], r['dcr_i1'], r['dcr_i2'], r['dcr_mohm']), ('DCR', 0.02500000037252903, 1.0, 45.5))

    def test_alarm_and_panel_modes(self):
        r = d.decode_realtime(rt(0x9001 | 0x400, 0.0, 0.0, bytes(12)))    # UVP, locked
        self.assertEqual((r['fault'], r['lock'], r['on']), ('UVP', True, False))
        self.assertEqual(d.decode_realtime(rt(0x0004, 1, 1, bytes(12)))['mode'], 'LIST')
        self.assertEqual(d.decode_realtime(rt(0x0006, 1, 1, bytes(12)))['mode'], 'M6W0')

    def test_short_payload(self):
        with self.assertRaises(d.El15Error):
            d.decode_realtime(bytes(21))


if __name__ == '__main__':
    unittest.main()
