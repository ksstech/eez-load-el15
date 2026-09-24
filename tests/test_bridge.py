"""Offline tests for alien_el15_bridge.py against a simulated EL15.
stdlib only:  python -m unittest discover -s tests
"""

import os
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
import alien_el15_bridge as br
from alien_el15_driver import El15Error, RANGES


class FakeEl15:
    """Semantics of the BLE protocol as documented: func 0x04 applies to the
    active mode only; the control byte is absolute; alarm cleared by bit 1."""

    def __init__(self):
        self.connected = True
        self.address = 'AA:BB:CC:DD:EE:FF'
        self.info = {'name': 'EL15', 'fw_ver': '1.8', 'hw_ver': '2.0', 'boot_ver': '1.0'}
        self.mode = 'CC'
        self.dev_levels = {'CC': 1.0, 'CV': 5.0, 'CR': 10.0, 'CP': 5.0}
        self.on = False
        self.lock = False
        self.fault = 'OK'
        self.cap_i = 0.5
        self.v_src = 12.0
        self.logging = False
        self.sent = []

    @property
    def is_connected(self):
        return self.connected

    def _chk(self):
        if not self.connected:
            raise El15Error('Not connected')

    def get_realtime(self):
        self._chk()
        i = min(self.dev_levels['CC'], 12.0) if self.on and self.mode == 'CC' else 0.0
        basic = self.mode in RANGES
        return {'mode': self.mode, 'meas': 1 if basic else 2, 'on': self.on, 'lock': self.lock,
                'fan': 1, 'fault': self.fault, 'timer': False,
                'v': self.v_src, 'i': i, 'p': self.v_src * i,
                'time_s': 42 if self.mode != 'DCR' else None,
                'temp': 31.5 if basic else None, 'timer_left_s': None,
                'setpoint': self.dev_levels.get(self.mode) if basic else None,
                'mah': 1234.0 if self.mode == 'CAP' else None,
                'mwh': 4567.0 if self.mode == 'CAP' else None,
                'dcr_i1': None, 'dcr_i2': None,
                'dcr_mohm': 45.0 if self.mode == 'DCR' else None}

    def set_mode(self, m):
        self._chk()
        self.sent.append(('mode', m))
        self.mode = m

    def set_setpoint(self, v, mode=None):
        self._chk()
        self.sent.append(('set', v))
        self.dev_levels[self.mode] = v

    def set_load(self, on):
        self._chk()
        self.on = on and self.fault == 'OK'

    def set_lock(self, on):
        self.lock = on

    def clear_alarm(self):
        self.fault = 'OK'

    def get_cap_current(self):
        return self.cap_i

    def set_cap_current(self, a):
        self.cap_i = a

    def get_name(self):
        return self.info['name']

    def set_name(self, n):
        self.info['name'] = n

    def _identify(self):
        self._chk()
        return 0x0307

    def stop_logging(self):
        pass

    def close(self):
        pass

    def disconnect(self):
        self.connected = False


class Bridge(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.NamedTemporaryFile(suffix='.json', delete=False)
        self.tmp.close()
        os.unlink(self.tmp.name)
        self.b = br.El15Bridge('auto', state_file=self.tmp.name)
        self.b.el.close()
        self.fake = FakeEl15()
        self.b.el = self.fake
        self.b._on_connected()

    def tearDown(self):
        if os.path.exists(self.tmp.name):
            os.unlink(self.tmp.name)

    def q(self, cmd):
        return self.b.dispatch(cmd)

    def err(self):
        return self.q('SYST:ERR?')

    def test_idn_uses_ble_address(self):
        self.assertEqual(self.q('*IDN?'), 'ALIENTEK,EL15,AABBCCDDEEFF,1.8')

    def test_cc_load(self):
        self.q('FUNC CURR;CURR 2.5;INP ON')
        self.assertEqual(self.err(), '+0,"No error"')
        self.assertEqual(self.q('MEAS:VOLT?;CURR?;POW?;:INP?'),
                         '+1.20000000E+01;+2.50000000E+00;+3.00000000E+01;1')
        self.assertEqual(self.q('MEAS:RES?'), '+4.80000000E+00')
        self.assertEqual(int(self.q('STAT:OPER:COND?')), br.OPER_CC | br.OPER_ON)

    def test_level_for_inactive_mode_is_held_until_func(self):
        self.q('VOLT 7.5')                             # in CC: must NOT reach the device
        self.assertNotIn(('set', 7.5), self.fake.sent)
        self.assertEqual(self.q('VOLT?'), '+7.50000000E+00')
        self.q('FUNC VOLT')
        self.assertEqual(self.fake.sent[-2:], [('mode', 'CV'), ('set', 7.5)])
        self.assertEqual(self.q('FUNC?;VOLT?'), 'VOLT;+7.50000000E+00')

    def test_ranges(self):
        self.q('CURR 12.5')
        self.assertTrue(self.err().startswith('-222,'))
        self.q('RES 1KOHM')
        self.assertEqual(self.err(), '+0,"No error"')
        self.assertEqual(self.q('RES?'), '+1.00000000E+03')
        self.assertEqual(self.q('VOLT? MIN;VOLT? MAX;POW? MAX'),
                         '+1.00000000E-01;+6.00000000E+01;+1.50000000E+02')

    def test_battery_mode(self):
        self.q('BATT:LEV 1')
        self.assertTrue(self.err().startswith('-221,'))
        self.q('FUNC:MODE BATT;:BATT:LEV 1.5')
        self.assertEqual(self.err(), '+0,"No error"')
        self.assertEqual(self.q('FUNC:MODE?;:BATT:LEV?'), 'BATT;+1.50000000E+00')
        self.assertEqual(self.q('FETC:AHO?;WHO?;ETIM?'), '+1.23400000E+00;+4.56700000E+00;+4.20000000E+01')
        self.assertEqual(self.q('SYST:MEAS:TEMP?'), br.NAN)       # not reported in CAP
        self.assertEqual(int(self.q('STAT:OPER:COND?')) & br.OPER_PROG, br.OPER_PROG)

    def test_dcr(self):
        self.q('FUNC:MODE DCR')
        self.assertEqual(self.q('MEAS:DCR?'), '+4.50000000E-02')
        self.assertEqual(self.q('MEAS:AHO?'), br.NAN)

    def test_fault_trip_and_clear(self):
        self.q('INP ON')
        self.fake.fault, self.fake.on = 'OCP', False
        self.assertEqual(self.q('CURR:PROT:TRIP?;:VOLT:PROT:TRIP?'), '1;0')
        self.assertEqual(int(self.q('STAT:QUES:COND?')), br.QUES_OC)
        self.q('INP:PROT:CLE')
        self.assertEqual(self.q('CURR:PROT:TRIP?'), '0')
        self.assertEqual(self.q('STAT:QUES?'), str(br.QUES_OC))   # latched until read

    def test_front_panel_only_is_undefined(self):
        for cmd in ('VOLT:PROT 30', 'CURR:PROT 5', 'INP:SHOR ON', 'CURR:SLEW 1'):
            self.q(cmd)
            self.assertTrue(self.err().startswith('-113,'), cmd)

    def test_link_down(self):
        self.fake.connected = False
        self.assertEqual(self.q('MEAS:VOLT?'), br.NAN)
        self.assertTrue(self.err().startswith('-241,'))
        self.assertEqual(int(self.q('STAT:QUES:COND?')) & br.QUES_LINK, br.QUES_LINK)
        self.assertEqual(self.q('*IDN?'), 'ALIENTEK,EL15,AABBCCDDEEFF,1.8')

    def test_fetch_stale(self):
        self.q('MEAS?')
        self.assertEqual(self.q('FETC:CURR?'), '+0.00000000E+00')
        self.b._fetch_t = time.monotonic() - 10
        self.assertEqual(self.q('FETC?'), br.NAN)
        self.assertTrue(self.err().startswith('-230,'))

    def test_sav_rcl_persist(self):
        self.q('FUNC RES;RES 22;*SAV 3;FUNC CURR;CURR 4')
        self.assertTrue(os.path.exists(self.tmp.name))
        self.q('*RCL 3')
        self.assertEqual(self.q('FUNC?;RES?'), 'RES;+2.20000000E+01')
        self.q('*RCL 7')
        self.assertTrue(self.err().startswith('-221,'))

    def test_rst(self):
        self.q('FUNC POW;POW 20;INP ON;*RST')
        self.assertEqual(self.q('FUNC?;CURR?;INP?'), 'CURR;+0.00000000E+00;0')
        self.assertEqual(self.q('POW?'), '+0.00000000E+00')

    def test_lock_and_name(self):
        self.q('SYST:RWL')
        self.assertTrue(self.fake.lock)
        self.q('SYST:LOC')
        self.assertFalse(self.fake.lock)
        self.q('SYST:COMM:BLE:NAME "BENCH1"')
        self.assertEqual(self.q('SYST:COMM:BLE:NAME?;ADDR?'), '"BENCH1";"AA:BB:CC:DD:EE:FF"')


if __name__ == '__main__':
    unittest.main()
