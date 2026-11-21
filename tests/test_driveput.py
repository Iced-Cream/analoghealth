#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""drive-put / drive-put-wait (driveput.py and analogrun's shared Tap) against a fake unit that
answers Elektron's sample-store RPC from another thread's point of view: no MIDI device is opened."""
from pathlib import Path
import os
import struct
import sys
import tempfile
import threading
import time
import unittest
import wave

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
os.environ.setdefault('ANALOGHEALTH_POLICY', '')    # no local write policy unless a test sets one
import elkrpc
import analogrun
import driveput
import writepolicy
from analogusb import pack7, unpack7


class SampleUnit:
    """Answers Ping and the sample store's open/write/close, each reply `delay` s after its request,
    from a list that both of the session's threads read through the Tap. `dies_after`: no answer to
    anything after that many blocks (a reboot)."""

    def __init__(self, delay=0.0, dies_after=None, refuse_open=False):
        self.lock = threading.Lock()
        self.queue = []                       # (due time, message)
        self.delay, self.dies_after, self.refuse_open = delay, dies_after, refuse_open
        self.files, self.writers, self.blocks, self.seq = {}, {}, 0, 0x4000
        self.pings = 0

    def send(self, data):
        r = elkrpc.parse(bytes(data))
        if r is None:
            return
        msg = unpack7(bytes(data)[6:-1])
        seq, _, cmd = struct.unpack_from('>HHB', msg)
        a = msg[5:]
        with self.lock:
            if self.dies_after is not None and self.blocks >= self.dies_after:
                return
            out = self.answer(cmd, a)
            if out is None:
                return
            self.seq += 1
            reply = elkrpc.HEADER + pack7(struct.pack('>HHB', self.seq, seq, cmd | 0x80) + out) + b'\xF7'
            self.queue.append((time.monotonic() + self.delay, reply))

    def answer(self, cmd, a):
        if cmd == elkrpc.PING:
            self.pings += 1
            return bytes([0x10, 2, 0x01, 0x04]) + b'Analog Rytm MKII\0'
        if cmd == elkrpc.VERSION:
            return b'0174\x00SLR1\x00'
        if cmd == driveput.OPEN_W:
            if self.refuse_open:
                return b'\x00no such folder\0'
            size, = struct.unpack_from('>I', a)
            path = a[4:a.index(0, 4)].decode('cp1252')
            self.writers[0x1E] = (path, size, bytearray())
            return b'\x01' + struct.pack('>I', 0x1E)
        if cmd == driveput.WRITE:
            job, n, at = struct.unpack_from('>III', a)
            path, size, buf = self.writers[job]
            if at != len(buf):
                return b'\x00bad offset\0'
            buf += a[12:12 + n]
            self.blocks += 1
            return b'\x01' + struct.pack('>I', job)
        if cmd == driveput.CLOSE_W:
            job, n = struct.unpack('>II', a)
            path, size, buf = self.writers.pop(job)
            self.files[path] = bytes(buf)
            return b'\x01' + struct.pack('>I', job)
        return None

    def send_short(self, *data):
        pass

    def receive(self, seconds=1.0, until=None):
        end = time.monotonic() + seconds
        while True:
            with self.lock:
                now = time.monotonic()
                due = [m for t, m in self.queue if t <= now]
                self.queue = [(t, m) for t, m in self.queue if t > now]
            if due or time.monotonic() >= end:
                if until:
                    until(due)
                return due
            time.sleep(0.001)

    def close(self):
        pass


def wav(path, frames, ch=1, rate=48000):
    with wave.open(str(path), 'wb') as w:
        w.setnchannels(ch)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(b''.join(struct.pack('<h', (i * 37) % 30000 - 15000) for i in range(frames * ch)))


class DrivePutTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        wav(self.dir / 'big.wav', 48000)          # 96 KB of PCM: 12 blocks with the header
        self.policy = None
        writepolicy._loaded.clear()

    def tearDown(self):
        writepolicy._loaded.clear()
        os.environ['ANALOGHEALTH_POLICY'] = ''
        self.tmp.cleanup()

    def session(self, unit):
        return analogrun.Session(unit, str(self.dir))

    def use_policy(self, text):
        p = self.dir / 'policy.py'
        p.write_text(text)
        os.environ['ANALOGHEALTH_POLICY'] = str(p)
        writepolicy._loaded.clear()

    def test_completes_while_other_steps_use_the_port(self):
        unit = SampleUnit(delay=0.005)
        s = self.session(unit)
        s.step('drive-put big.wav "/~T DIR/~T BIG" gap=5')
        self.assertTrue(s.port.shared)
        for _ in range(10):                        # the plan's own RPC goes on meanwhile
            s.step('ping')
        s.step('drive-put-wait 10')
        self.assertFalse(s.port.shared)
        self.assertIsNone(s.upload)
        body = driveput.body_of(str(self.dir / 'big.wav'))
        self.assertEqual(unit.files['/~T DIR/~T BIG'], body)
        self.assertEqual(unit.pings, 10)
        self.assertEqual(body[:2], b'\x00\x00')    # mono, as samplegate's header

    def test_a_unit_that_goes_away_cuts_it(self):
        unit = SampleUnit(dies_after=3)
        s = self.session(unit)
        s.step('drive-put big.wav "/~T DIR/~T BIG" gap=0')
        up = s.upload
        s.step('drive-put-wait 30 cut')
        self.assertEqual(up.outcome, 'cut')
        self.assertEqual(up.acked, 3)
        self.assertIn('block 4', up.why)
        self.assertNotIn('/~T DIR/~T BIG', unit.files)

    def test_wait_fails_when_the_outcome_differs(self):
        unit = SampleUnit(dies_after=2)
        s = self.session(unit)
        s.step('drive-put big.wav "/~T DIR/~T BIG" gap=0')
        with self.assertRaises(AssertionError) as e:
            s.step('drive-put-wait 30')
        self.assertIn('cut, not completed', str(e.exception))
        self.assertIsNone(s.upload)

    def test_a_refused_open_is_an_error(self):
        s = self.session(SampleUnit(refuse_open=True))
        s.step('drive-put big.wav "/~T NONE/~T BIG"')
        s.step('drive-put-wait 10 error')

    def test_still_running_after_the_wait_is_cut_short(self):
        unit = SampleUnit()
        s = self.session(unit)
        s.step('drive-put big.wav "/~T DIR/~T BIG" gap=500')
        t = time.monotonic()
        s.step('drive-put-wait 0.3 cut')
        self.assertLess(time.monotonic() - t, 3)
        self.assertNotIn('/~T DIR/~T BIG', unit.files)

    def test_the_steps_end_stops_a_running_upload(self):
        unit = SampleUnit()
        s = self.session(unit)
        s.step('drive-put big.wav "/~T DIR/~T BIG" gap=500')
        up = s.upload
        s.close()
        self.assertFalse(up.is_alive())
        self.assertEqual(up.outcome, 'cut')
        self.assertIn('the plan ended', up.why)
        self.assertFalse(s.port.shared)

    def test_one_at_a_time_and_a_wait_needs_one(self):
        s = self.session(SampleUnit())
        with self.assertRaises(ValueError):
            s.step('drive-put-wait 1')
        s.step('drive-put big.wav "/~T DIR/~T A" gap=200')
        with self.assertRaises(ValueError):
            s.step('drive-put big.wav "/~T DIR/~T B"')
        s.close()

    def test_arguments(self):
        s = self.session(SampleUnit())
        for bad in ('drive-put big.wav', 'drive-put big.wav "/~T A" speed=3', 'drive-put big.wav "~T A"',
                    'drive-put big.wav "/~T A/../B"', 'drive-put-wait 1 done'):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                s.step(bad)
        wav(self.dir / 'slow.wav', 100, rate=44100)
        with self.assertRaises(ValueError):
            s.step('drive-put slow.wav "/~T DIR/~T SLOW"')

    def test_the_write_policy_is_asked(self):
        self.use_policy('import writepolicy\n'
                        'def check_sample_path(p):\n'
                        '    if not all(x.startswith("~T ") for x in p.strip("/").split("/")):\n'
                        '        raise writepolicy.Refused("not a ~T path: " + p)\n')
        unit = SampleUnit()
        s = self.session(unit)
        with self.assertRaises(writepolicy.Refused):
            s.step('drive-put big.wav "/MINE/~T BIG"')
        self.assertIsNone(s.upload)
        s.step('drive-put big.wav "/~T DIR/~T BIG" gap=0')
        s.step('drive-put-wait 10')
        self.assertIn('/~T DIR/~T BIG', unit.files)

    def test_a_policy_without_the_sample_rule_refuses(self):
        self.use_policy('def check_write(rpc, path, new_name=None):\n    return new_name\n')
        s = self.session(SampleUnit())
        with self.assertRaises(writepolicy.Refused):
            s.step('drive-put big.wav "/~T DIR/~T BIG"')

    def test_shared_receive_hands_each_thread_its_reply(self):
        """Replies the other thread reads off the port still reach the caller that waits for them."""
        unit = SampleUnit(delay=0.01)
        tap = analogrun.Tap(unit)
        tap.share(True)
        rpcs = [elkrpc.Rpc(tap) for _ in range(2)]
        rpcs[1].seq = 0x3000
        got, errors = [], []

        def worker(r):
            try:
                for _ in range(20):
                    got.append(r.ping(timeout=2.0))
            except Exception as e:      # noqa: BLE001
                errors.append(e)
        ts = [threading.Thread(target=worker, args=(r,)) for r in rpcs]
        for t in ts:
            t.start()
        for t in ts:
            t.join(30)
        tap.share(False)
        self.assertEqual(errors, [])
        self.assertEqual(len(got), 40)
        self.assertEqual(tap.shared, 0)


if __name__ == '__main__':
    unittest.main()
