#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""telos-read-loop / telos-read-loop-stop (telosread.py and analogrun's shared Tap) against a fake
unit that answers Ping and TELOS READ: no MIDI device is opened."""
from pathlib import Path
import os
import struct
import sys
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
sys.path.insert(0, str(ROOT / 'tests'))
os.environ.setdefault('ANALOGHEALTH_POLICY', '')
import analogrun
import telosread
from test_driveput import SampleUnit


class TelosUnit(SampleUnit):
    """SampleUnit plus TELOS READ of a few files. `status`: a READ status to answer instead of OK
    (for `bad_after` whole reads OK first); `busy_for`: seconds of BUSY from the first READ;
    `grow`: .status grows by a line at every part asked (a file rewritten under the read);
    `silent`: no TELOS answer at all."""

    def __init__(self, files=None, status=None, bad_after=0, busy_for=0.0, grow=False, silent=False, **kw):
        super().__init__(**kw)
        self.tfiles = dict(files or {'.status': b'drive-loader route\nmoved from ekFS: done (7 files)\n' * 30})
        self.status, self.bad_after, self.busy_for, self.grow, self.silent = status, bad_after, busy_for, grow, silent
        self.reads = 0
        self.first = None

    def send(self, data):
        r = bytes(data)
        if r[:4] != telosread.HDR:
            return super().send(data)
        cmd, seq = r[4], r[5]
        body = telosread.unpack7(r[6:-1])
        off, = struct.unpack_from('>I', body)
        name = body[4:4 + telosread.NAME].split(b'\0')[0].decode('latin-1')
        with self.lock:
            if self.silent or cmd != telosread.READ:
                return
            now = time.monotonic()
            self.first = self.first or now
            if now - self.first < self.busy_for:
                st, out = telosread.BUSY, b''
            elif self.status is not None and self.reads >= self.bad_after:
                st, out = self.status, b''
            elif name not in self.tfiles:
                st, out = 10, b''                       # NOT_FOUND
            else:
                if self.grow:
                    self.tfiles[name] += b'x\n'
                f = self.tfiles[name]
                part = f[off:off + 512]
                if off + len(part) >= len(f):
                    self.reads += 1
                st, out = telosread.OK, struct.pack('>II', len(f), off) + part
            plain = bytes([st]) + out
            reply = telosread.HDR + bytes((cmd | 0x40, seq)) + telosread.pack7(plain) + b'\xf7'
            self.queue.append((time.monotonic() + self.delay, reply))


class TelosReadLoopTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.saved = {}

    def tearDown(self):
        for k, v in self.saved.items():
            setattr(telosread, k, v)
        self.tmp.cleanup()

    def patch(self, name, value):
        self.saved.setdefault(name, getattr(telosread, name))
        setattr(telosread, name, value)

    def session(self, unit):
        return analogrun.Session(unit, self.tmp.name)

    def test_reads_while_other_steps_use_the_port(self):
        unit = TelosUnit(delay=0.002)
        s = self.session(unit)
        s.step('telos-read-loop .status every=0')
        self.assertTrue(s.port.shared)
        for _ in range(10):
            s.step('ping')
        time.sleep(0.2)
        s.step('telos-read-loop-stop min=2 max-gap=5')
        self.assertFalse(s.port.shared)
        self.assertIsNone(s.readloop)
        self.assertEqual(unit.pings, 10)
        self.assertGreaterEqual(unit.reads, 2)

    def test_a_refused_read_fails_the_stop(self):
        unit = TelosUnit(status=2, bad_after=1)          # BAD after one good read
        s = self.session(unit)
        s.step('telos-read-loop .status every=0')
        time.sleep(0.3)
        with self.assertRaisesRegex(AssertionError, 'READ errors.*BAD'):
            s.step('telos-read-loop-stop')

    def test_a_missing_name_fails(self):
        s = self.session(TelosUnit())
        s.step('telos-read-loop active every=0')
        time.sleep(0.2)
        with self.assertRaisesRegex(AssertionError, 'NOT_FOUND'):
            s.step('telos-read-loop-stop')

    def test_no_reply_is_an_error(self):
        s = self.session(TelosUnit(silent=True))
        self.patch('TIMEOUT', 0.2)
        s.step('telos-read-loop .status every=0')
        time.sleep(0.5)
        with self.assertRaisesRegex(AssertionError, 'no reply'):
            s.step('telos-read-loop-stop')

    def test_no_whole_read_fails(self):
        s = self.session(TelosUnit(busy_for=60))
        self.patch('BUSY_WAIT', 0.1)
        s.step('telos-read-loop .status every=0')
        time.sleep(0.4)
        with self.assertRaisesRegex(AssertionError, 'fewer than 1'):
            s.step('telos-read-loop-stop')

    def test_busy_then_reads_counts_busy_not_an_error(self):
        unit = TelosUnit(busy_for=0.3)
        s = self.session(unit)
        self.patch('BUSY_WAIT', 0.1)
        s.step('telos-read-loop .status every=0')
        time.sleep(0.8)
        lp = s.readloop
        s.step('telos-read-loop-stop')
        self.assertGreater(lp.busies, 0)
        self.assertGreater(lp.reads, 0)
        self.assertFalse(lp.errors)

    def test_a_long_gap_fails_when_asked(self):
        s = self.session(TelosUnit(busy_for=0.6))
        self.patch('BUSY_WAIT', 5)
        s.step('telos-read-loop .status every=0')
        time.sleep(1.0)
        with self.assertRaisesRegex(AssertionError, 'gap of'):
            s.step('telos-read-loop-stop max-gap=0.3')

    def test_a_file_that_changes_under_the_read_is_not_an_error(self):
        unit = TelosUnit(grow=True)                       # every part sees a new size
        s = self.session(unit)
        s.step('telos-read-loop .status every=0')
        time.sleep(0.3)
        lp = s.readloop
        with self.assertRaisesRegex(AssertionError, 'fewer than 1'):
            s.step('telos-read-loop-stop')
        self.assertGreater(lp.changed, 0)
        self.assertFalse(lp.errors)

    def test_the_steps_end_stops_it(self):
        s = self.session(TelosUnit())
        s.step('telos-read-loop .status every=0')
        lp = s.readloop
        s.close()
        self.assertFalse(lp.is_alive())
        self.assertIsNone(s.readloop)
        self.assertFalse(s.port.shared)

    def test_bad_steps(self):
        s = self.session(TelosUnit())
        for line in ('telos-read-loop', 'telos-read-loop /mods/.status', 'telos-read-loop foo.txt',
                     'telos-read-loop .status every=99999', 'telos-read-loop .status gap=1',
                     'telos-read-loop-stop'):
            with self.assertRaises(ValueError, msg=line):
                s.step(line)
        s.step('telos-read-loop .status')
        with self.assertRaisesRegex(ValueError, 'one at a time'):
            s.step('telos-read-loop .build')
        with self.assertRaises(ValueError):
            s.step('telos-read-loop-stop min=0')
        s.close()

    def test_request_layout(self):
        raw = telosread.request(5, 1024, '.status')
        self.assertEqual(raw[:6], bytes((0xF0, 0x7D, 0x54, 0x4C, 0x0B, 5)))
        body = telosread.unpack7(raw[6:-1])
        self.assertEqual(struct.unpack_from('>I', body)[0], 1024)
        self.assertEqual(body[4:4 + 32], b'.status' + bytes(25))


if __name__ == '__main__':
    unittest.main()
