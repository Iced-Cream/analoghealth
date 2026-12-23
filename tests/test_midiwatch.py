#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""midiwatch.py and the watchdog on winmidi.py's winmm calls, with a fake winmm so
that it runs on any OS."""
from pathlib import Path
from unittest import mock
import ctypes
import importlib
import subprocess
import sys
import threading
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
import midiwatch


class FakeDLL:
    """winmm stand-in: every function returns 0 unless `hang` names it, which then
    blocks until `release` is set, or `results[name]` holds codes to answer first (one per
    call). midiOutLongMsg marks the header done, as a finished send does."""

    def __init__(self):
        self.hang, self.calls, self.release = set(), [], threading.Event()
        self.results = {}

    def __getattr__(self, name):
        if name.startswith('__'):
            raise AttributeError(name)

        def fn(*args):
            self.calls.append(name)
            if name in self.hang:
                self.release.wait()
            codes = self.results.get(name)
            if codes:
                return codes.pop(0)
            if name == 'midiOutLongMsg':
                args[1]._obj.dwFlags |= 0x1     # MHDR_DONE
            return 0
        object.__setattr__(self, name, fn)
        return fn


class WatchdogTest(unittest.TestCase):
    def test_returns_and_raises_like_the_call(self):
        w = midiwatch.Watchdog(1.0)
        self.assertEqual(w.call('add', lambda a, b: a + b, 2, 3), 5)
        with self.assertRaises(KeyError):
            w.call('get', {}.__getitem__, 'x')
        self.assertIsNone(w.stuck)

    def test_a_hung_call_fails_in_time_and_blocks_the_rest(self):
        w, never = midiwatch.Watchdog(0.2), threading.Event()
        t0 = time.monotonic()
        with self.assertRaises(midiwatch.Stuck) as e:
            w.call('midiInOpen', never.wait)
        self.assertLess(time.monotonic() - t0, 1.0)
        self.assertIsInstance(e.exception, OSError)      # analogrun's OSError paths see it
        self.assertEqual(w.stuck, 'midiInOpen')
        ran = []
        with self.assertRaises(midiwatch.Stuck):
            w.call('midiOutClose', ran.append, 1)
        self.assertEqual(ran, [])
        never.set()


class WinmidiTest(unittest.TestCase):
    def setUp(self):
        self.fake = FakeDLL()
        # off Windows there is no WinDLL or WINFUNCTYPE: the fake DLL and CFUNCTYPE stand in
        with mock.patch.object(ctypes, 'WinDLL', lambda name, **kw: self.fake, create=True), \
                mock.patch.object(ctypes, 'WINFUNCTYPE', getattr(ctypes, 'WINFUNCTYPE', ctypes.CFUNCTYPE),
                                  create=True):
            sys.modules.pop('winmidi', None)
            self.winmidi = importlib.import_module('winmidi')
        self.saved = midiwatch.WATCHDOG
        midiwatch.WATCHDOG = midiwatch.Watchdog(0.2)
        # the fake has no ports: name one pair
        self.find = mock.patch.object(self.winmidi, 'find', lambda name=None: (0, 0))
        self.find.start()

    def tearDown(self):
        self.find.stop()
        self.fake.release.set()
        midiwatch.WATCHDOG = self.saved
        sys.modules.pop('winmidi', None)

    def test_open_that_hangs(self):
        self.fake.hang.add('midiOutOpen')
        t0 = time.monotonic()
        with self.assertRaises(midiwatch.Stuck) as e:
            self.winmidi.Port('Analog Rytm')
        self.assertLess(time.monotonic() - t0, 0.2 * self.winmidi.OPEN_FACTOR + 0.5)
        self.assertEqual(e.exception.call, 'midiOutOpen')
        self.assertNotIn('midiInClose', self.fake.calls)     # nothing more after a hung call

    def opened(self):
        p = self.winmidi.Port('Analog Rytm')
        p.hin, p.hout = self.winmidi.wintypes.HANDLE(1), self.winmidi.wintypes.HANDLE(2)
        return p          # the fake opens write no handle

    def test_short_open_that_hangs(self):
        self.fake.hang.add('midiInOpen')
        with self.assertRaises(midiwatch.Stuck) as e:
            self.winmidi.Port('Analog Rytm', short=True)
        self.assertEqual(e.exception.call, 'midiInOpen')

    def test_clean_close(self):
        self.opened().close()
        self.assertIn('midiInClose', self.fake.calls)
        self.assertIn('midiOutClose', self.fake.calls)

    def test_send_that_hangs_then_close(self):
        p = self.opened()
        self.fake.hang.add('midiOutLongMsg')
        with self.assertRaises(midiwatch.Stuck):
            p.send(b'\xf0\x7e\x7f\x06\x01\xf7')
        p.close()
        self.assertNotIn('midiOutClose', self.fake.calls)

    def sends(self):
        return [c for c in self.fake.calls if c.startswith('midiOut') and 'Header' in c
                or c == 'midiOutLongMsg']

    def test_send_prepares_sends_and_unprepares(self):
        self.opened().send(b'\xf0\x7e\x7f\x06\x01\xf7')
        self.assertEqual(self.sends(), ['midiOutPrepareHeader', 'midiOutLongMsg',
                                        'midiOutUnprepareHeader'])

    def test_unprepared_header_is_tried_again(self):
        # A4 run r-b192e8 (2026-12-09): midiOutLongMsg failed: 64 mid-run
        p = self.opened()
        self.fake.results['midiOutLongMsg'] = [self.winmidi.MIDIERR_UNPREPARED]
        with mock.patch('sys.stderr') as err:
            p.send(b'\xf0\x7e\x7f\x06\x01\xf7')
        self.assertEqual(self.fake.calls.count('midiOutLongMsg'), 2)
        self.assertEqual(self.fake.calls.count('midiOutUnprepareHeader'), 2)
        logged = ''.join(c.args[0] for c in err.write.call_args_list)
        self.assertIn('midiOutLongMsg 64', logged)
        self.assertIn('sent on try 2', logged)

    def test_failed_prepare_sends_nothing_and_is_tried_again(self):
        p = self.opened()
        self.fake.results['midiOutPrepareHeader'] = [7]          # MMSYSERR_NOMEM
        with mock.patch('sys.stderr'):
            p.send(b'\xf0\x7e\x7f\x06\x01\xf7')
        self.assertEqual(self.sends(), ['midiOutPrepareHeader', 'midiOutPrepareHeader',
                                        'midiOutLongMsg', 'midiOutUnprepareHeader'])

    def test_send_that_keeps_failing_raises_with_every_code(self):
        p = self.opened()
        self.fake.results['midiOutLongMsg'] = [64] * self.winmidi.SEND_TRIES
        with mock.patch('sys.stderr'), mock.patch.object(self.winmidi, 'SEND_PAUSES', (0, 0, 0)):
            with self.assertRaises(OSError) as e:
                p.send(b'\xf0\x7e\x7f\x06\x01\xf7')
        self.assertEqual(self.fake.calls.count('midiOutLongMsg'), self.winmidi.SEND_TRIES)
        self.assertTrue(str(e.exception).startswith('midiOutLongMsg failed: 64 ('))

    def test_driver_error_is_not_tried_again(self):
        # "midiOutLongMsg failed: 1" after a unit stopped (T290): analogrun gives the port up
        p = self.opened()
        self.fake.results['midiOutLongMsg'] = [1]
        with mock.patch('sys.stderr'), self.assertRaises(OSError) as e:
            p.send(b'\xf0\x7e\x7f\x06\x01\xf7')
        self.assertEqual(self.fake.calls.count('midiOutLongMsg'), 1)
        self.assertTrue(str(e.exception).startswith('midiOutLongMsg failed: 1 ('))

    def test_port_gone_at_prepare_is_not_tried_again(self):
        p = self.opened()
        self.fake.results['midiOutPrepareHeader'] = [self.winmidi.MMSYSERR_INVALHANDLE]
        with mock.patch('sys.stderr'), self.assertRaises(OSError) as e:
            p.send(b'\xf0\x7e\x7f\x06\x01\xf7')
        self.assertNotIn('midiOutLongMsg', self.fake.calls)
        self.assertTrue(str(e.exception).startswith('midiOutPrepareHeader failed: 5'))

    def test_abandon_then_close_calls_nothing(self):
        p = self.opened()
        saved = midiwatch.WATCHDOG
        p.abandon('OSError: midiOutLongMsg failed: 1')
        self.assertEqual(midiwatch.WATCHDOG.abandoned, 'OSError: midiOutLongMsg failed: 1')
        self.assertIs(midiwatch.WATCHDOG, saved)
        p.close()
        for call in ('midiOutReset', 'midiOutClose', 'midiInStop', 'midiInClose'):
            self.assertNotIn(call, self.fake.calls)

    def test_listing_that_hangs(self):
        self.find.stop()
        self.fake.hang.add('midiInGetNumDevs')
        with self.assertRaises(midiwatch.Stuck):
            self.winmidi.find('Analog Rytm')
        self.find.start()


class ExitTest(unittest.TestCase):
    def test_an_abandoned_port_keeps_the_runs_code(self):
        # given up after the fault key, with a hung call behind it: the run's own code, at once
        code = ('import sys, threading; sys.path.insert(0, %r); import midiwatch\n'
                'threading.Thread(target=threading.Event().wait).start()\n'
                'w = midiwatch.WATCHDOG = midiwatch.Watchdog(0.1)\n'
                'try:\n    w.call("midiOutLongMsg", threading.Event().wait)\n'
                'except midiwatch.Stuck as e:\n    print(e)\n'
                'midiwatch.abandon("Stuck: after the key")\n'
                'sys.exit(midiwatch.exit_if_stuck(0))\n' % str(ROOT / 'tools'))
        r = subprocess.run([sys.executable, '-c', code], capture_output=True, text=True, timeout=20)
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_abandoned_without_a_hung_call_ends_at_once(self):
        code = ('import sys, threading; sys.path.insert(0, %r); import midiwatch\n'
                'threading.Thread(target=threading.Event().wait).start()\n'
                'midiwatch.abandon("OSError: midiOutLongMsg failed: 1")\n'
                'sys.exit(midiwatch.exit_if_stuck(1))\n' % str(ROOT / 'tools'))
        r = subprocess.run([sys.executable, '-c', code], capture_output=True, text=True, timeout=20)
        self.assertEqual(r.returncode, 1, r.stderr)

    def test_a_stuck_process_ends_with_exit_code_4(self):
        # a non-daemon thread would keep a normal exit waiting; hard_exit does not wait
        code = ('import sys, threading; sys.path.insert(0, %r); import midiwatch\n'
                'threading.Thread(target=threading.Event().wait).start()\n'
                'w = midiwatch.WATCHDOG = midiwatch.Watchdog(0.1)\n'
                'try:\n    w.call("midiInOpen", threading.Event().wait)\n'
                'except midiwatch.Stuck as e:\n    print(e)\n'
                'sys.exit(midiwatch.exit_if_stuck(0))\n' % str(ROOT / 'tools'))
        r = subprocess.run([sys.executable, '-c', code], capture_output=True, text=True, timeout=20)
        self.assertEqual(r.returncode, midiwatch.STUCK_EXIT, r.stderr)
        self.assertIn('did not return from midiInOpen', r.stdout)


if __name__ == '__main__':
    unittest.main()
