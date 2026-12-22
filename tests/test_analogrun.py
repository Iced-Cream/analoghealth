#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""analogrun.py and elkrpc.py against a fake unit that answers Elektron's RPC
(Ping, SoftwareVersion, Screenshot, the data store) and sends a dump when
asked: no MIDI device is opened, and no key session (that is test_keys.py)."""
from pathlib import Path
import contextlib
import hashlib
import io
import json
import os
import struct
import sys
import tempfile
import time
import unittest
import unittest.mock
import zlib

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
os.environ.setdefault('ANALOGHEALTH_POLICY', '')    # no local write policy unless a test sets one
import elkrpc
import analogrun
import unitdata
import writepolicy
from analogusb import pack7, unpack7

DUMP_REQUEST = analogrun.dump_request(analogrun.KIT_REQUEST, 0)


def make_kit(name, number=0):
    """A kit dump: its body holds the name at bytes 4-19."""
    body = bytes(4) + name.encode().ljust(16, b'\0') + bytes(range(40))
    return (bytes([0xF0, 0x00, 0x20, 0x3C, 0x07, 0x00, 0x52, 0x01, 0x01, number]) + pack7(body)
            + bytes([0x00, 0x00, 0x00, 0x05, 0xF7]))


KIT = [make_kit('KIT 1')]


class FakeUnit:
    """Replies to each request when the port is next read."""

    def __init__(self, block=0x2000):
        self.pending, self.short, self.seq = [], [], 0x4000
        self.store = {'/projects/1': bytes(range(256)) * 50}
        self.names = {'/projects/1': 'MY SONG'}
        self.jobs = {}
        self.block = block
        self.mangle = False
        w, h = 128, 64
        cols = [(1 << 63) | (x & 1) for x in range(w)]     # row 0 = LSB, row 63 = top bit
        self.pixels = b''.join(c.to_bytes(8, 'big') for c in cols)

    # --- the port interface ---------------------------------------------------
    def send(self, data):
        data = bytes(data)
        if data == DUMP_REQUEST:
            self.pending += [bytes(m) for m in getattr(self, 'kit', KIT)]
            return
        r = elkrpc.parse(data)
        if r is None:
            if data[:7] == KIT[0][:7]:              # a kit dump: stored at once
                kit = getattr(self, 'incoming', []) + [data]
                self.incoming = kit if len(kit) < len(KIT) else []
                if len(kit) == len(KIT):
                    self.kit = [kit[0][:-2] + b'\x7F\xF7'] + kit[1:] if self.mangle else kit
                    self.received_kits = getattr(self, 'received_kits', 0) + 1
            return
        msg = unpack7(data[6:-1])
        seq, _, cmd = struct.unpack_from('>HHB', msg)
        args = self.answer(cmd, msg[5:])
        self.seq += 1
        self.pending.append(elkrpc.HEADER + pack7(struct.pack('>HHB', self.seq, seq, cmd | 0x80)
                                                  + args) + b'\xF7')

    def send_short(self, *data):
        self.short.append(data)

    def receive(self, seconds=1.0, until=None):
        msgs, self.pending = self.pending, []
        if until:
            until(msgs)
        return msgs

    def close(self):
        pass

    # --- the device -----------------------------------------------------------
    def answer(self, cmd, a):
        if cmd == elkrpc.PING:
            return bytes([0x10, 2, 0x01, 0x04]) + b'Analog Rytm MKII\0'
        if cmd == elkrpc.VERSION:
            return b'0174\x001.74\x00'
        if cmd == elkrpc.SCREENSHOT:
            return struct.pack('>BHHI', 1, 128, 64, len(self.pixels)) + self.pixels
        if cmd == elkrpc.DATA_LIST:
            path = a[:a.index(0)].decode()
            out = b'\x01' + bytes(12)
            for name, data in sorted(self.store.items()):
                if name.startswith(path + '/'):
                    out += (self.names.get(name, 'NEW').encode() + b'\0' + bytes([0, 2])
                            + struct.pack('>iIHBB', int(name.rsplit('/', 1)[1]), len(data), 7, 1, 0))
            return out
        if cmd == elkrpc.DATA_READ_OPEN:
            path = a[:a.index(0)].decode()
            if path not in self.store:
                return b'\x00no such object\0'
            job = len(self.jobs) + 1
            self.jobs[job] = ('r', path)
            return b'\x01' + struct.pack('>IIB', job, self.block, 1)
        if cmd == elkrpc.DATA_READ_PARTIAL:
            job, seq = struct.unpack('>II', a)
            data = self.store[self.jobs[job][1]]
            part = data[seq * self.block:(seq + 1) * self.block]
            last = (seq + 1) * self.block >= len(data)
            return b'\x01' + struct.pack('>IIIBII', job, seq, 1000 * min(len(data), (seq + 1) * self.block)
                                         // len(data), last, 0, len(part)) + part
        if cmd in (elkrpc.DATA_READ_CLOSE,):
            job, = struct.unpack('>I', a)
            return b'\x01' + struct.pack('>II', job, 0)
        if cmd == elkrpc.DATA_WRITE_OPEN:
            size, = struct.unpack_from('>I', a)
            path = a[4:a.index(0, 4)].decode()
            job = len(self.jobs) + 1
            self.jobs[job] = ('w', path, bytearray(), size)
            return b'\x01' + struct.pack('>I', job)
        if cmd == elkrpc.DATA_WRITE_PARTIAL:
            job, seq, crc, n = struct.unpack_from('>IIII', a)
            block = a[16:16 + n]
            if crc != zlib.crc32(block, 0xFFFFFFFF) & 0xFFFFFFFF:
                return b'\x00bad crc\0'
            buf = self.jobs[job][2]
            buf += block
            return b'\x01' + struct.pack('>III', job, seq, len(buf))
        if cmd == unitdata.DATA_RENAME:
            path, name = a.split(b'\0')[:2]
            if path.decode() not in self.store:
                return bytes([0]) + b'Rename: Not a saved project\0'
            self.names[path.decode()] = name.decode()
            return bytes([1])
        if cmd == elkrpc.DATA_CLEAR:
            path = a[:a.index(0)].decode()
            self.names.pop(path, None)
            if self.store.pop(path, None) is None:
                return b'\0empty\0'
            return bytes([1])
        if cmd == elkrpc.DATA_WRITE_CLOSE:
            job, size = struct.unpack('>II', a)
            _, path, buf, _ = self.jobs[job]
            self.store[path] = bytes(buf[:-1] + b'\xEE') if self.mangle else bytes(buf)
            return b'\x01' + struct.pack('>II', job, len(buf))
        return b''


class FakeDin:
    """The unit's DIN MIDI ports through an interface: no RPC there, but it answers a dump
    request with the kit, as the OS does on any port."""

    def __init__(self):
        self.pending, self.got, self.closed = [], [], False

    def send(self, data):
        data = bytes(data)
        self.got.append(data)
        if data == DUMP_REQUEST:
            self.pending += KIT

    def send_short(self, *data):
        self.got.append(bytes(data))

    def receive(self, seconds=1.0, until=None):
        msgs, self.pending = self.pending, []
        if until:
            until(msgs)
        return msgs

    def close(self):
        self.closed = True


def ports(usb, din):
    """An open_port that gives the fake DIN port for names starting 'din', else the unit."""
    return lambda name='Analog Rytm': din if name.lower().startswith('din') else usb


class RpcTest(unittest.TestCase):
    def setUp(self):
        self.unit = FakeUnit()
        self.rpc = elkrpc.Rpc(self.unit)

    def test_identity(self):
        self.assertEqual(self.rpc.ping(), (0x10, 'Analog Rytm MKII'))
        self.assertEqual(self.rpc.version(), '1.74')

    def test_screenshot_orientation_and_png(self):
        s = self.rpc.screenshot()
        rows = s.rows()
        self.assertEqual((s.w, s.h), (128, 64))
        self.assertEqual(rows[0][:4], [0, 1, 0, 1])          # LSB of each column is row 0
        self.assertEqual(rows[63], [1] * 128)                # the top bit is the last row
        self.assertEqual(s.lit(), 128 + 64)
        png = s.png(2)
        self.assertTrue(png.startswith(b'\x89PNG\r\n\x1a\n'))
        self.assertEqual(struct.unpack('>II', png[16:24]), (256, 128))

    def test_data_store_read_write(self):
        self.assertEqual([e['id'] for e in self.rpc.data_list('/projects')], [1])
        data = self.rpc.data_read('/projects/1')
        self.assertEqual(data, self.unit.store['/projects/1'])
        self.rpc.data_write('/projects/2', data[::-1])
        self.assertEqual(self.unit.store['/projects/2'], data[::-1])
        with self.assertRaises(elkrpc.RpcError):
            self.rpc.data_read('/projects/9')

    def test_ignores_other_traffic(self):
        self.unit.pending.append(KIT[0])
        self.assertEqual(self.rpc.version(), '1.74')


class SessionTest(unittest.TestCase):
    """Steps and commands against the fake unit, with no write policy."""

    def setUp(self):
        self.unit = FakeUnit()
        self.tmp = tempfile.TemporaryDirectory()
        self.s = analogrun.Session(self.unit, self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_steps_without_keys(self):
        self.s.run('cc 10 74 64; nrpn 1 1 2 300\nnote 2 36 100 1  # kick\nshot a.png; shot a.bin\n'
                   'expect-screen a.bin; say ok')
        self.assertEqual(self.unit.short[:5], [(0xB9, 74, 64), (0xB0, 99, 1), (0xB0, 98, 2),
                                               (0xB0, 6, 2), (0xB0, 38, 44)])
        self.assertEqual(self.unit.short[5:], [(0x91, 36, 100), (0x81, 36, 0)])
        self.assertTrue(Path(self.tmp.name, 'a.png').read_bytes().startswith(b'\x89PNG'))
        self.unit.pixels = bytes(len(self.unit.pixels))
        with self.assertRaises(AssertionError):
            self.s.step('expect-screen a.bin')
        self.assertTrue(Path(self.tmp.name, 'a-got.png').exists())

    def test_listen_waits_for_the_host(self):
        import threading
        flag = os.path.join(self.tmp.name, 'listen.json')
        seen = []

        def host():                       # the person finishes after a while
            while not os.path.exists(flag):
                time.sleep(0.05)
            with open(flag, encoding='utf-8') as fh:
                seen.append(json.load(fh)['what'])
            seen.append(len(self.unit.short))
            time.sleep(0.3)
            os.remove(flag)
        t = threading.Thread(target=host)
        t.start()
        os.environ['ANALOGRUN_LISTEN_FILE'] = flag
        try:
            t0 = time.monotonic()
            with contextlib.redirect_stdout(io.StringIO()):
                self.s.run('listen the kick on T1; cc 1 7 100')
        finally:
            del os.environ['ANALOGRUN_LISTEN_FILE']
            t.join()
        self.assertGreater(time.monotonic() - t0, 0.25)
        self.assertEqual(seen, ['the kick on T1', 0])      # nothing sent while listening
        self.assertEqual(self.unit.short, [(0xB0, 7, 100)])

    def test_screenshot_inside_a_hold(self):
        events = []
        unit = self.unit

        class Keys:
            def press(self, key, ms=None):
                events.append(('press', key, ms))

            def release(self, key):
                events.append(('release', key))

            def tap(self, key, ms=None):
                events.append(('tap', key))

            def cancel(self):
                events.append(('cancel',))
        send = unit.send
        unit.send = lambda d: (events.append(('rpc',)) if elkrpc.parse(d) else None, send(d))
        self.s._keys = Keys()
        self.s.run('hold SRC 1500; shot held.png; release SRC; keys FUNC(PLAY)')
        self.s.close()
        self.assertEqual(events, [('press', 'SRC', 1500), ('rpc',), ('release', 'SRC'),
                                  ('press', 'FUNC', None), ('tap', 'PLAY'), ('release', 'FUNC'),
                                  ('cancel',)])

    def test_unknown_step(self):
        with self.assertRaises(ValueError):
            self.s.step('jump 3')

    def test_dump_capture_keeps_messages_seen_during_other_requests(self):
        msgs = self.s.capture(request=DUMP_REQUEST, quiet=0.05)
        self.assertEqual(msgs, KIT)

    def test_dump_request_layout(self):
        self.assertEqual(analogrun.dump_request(0x62, 5).hex(' '),
                         'f0 00 20 3c 07 00 62 01 01 05 00 00 00 05 f7')
        with self.assertRaises(ValueError):
            analogrun.dump_request(0x62, 128)

    def test_dump_device_from_ping(self):
        # The fake Rytm answers product 0x10: device byte 07.
        self.assertEqual(self.s.dump_request(0x62, 5)[4], 0x07)
        # An A4 MKII (0x0E) gets 06, whatever its name; other units have no dumps here.
        s = analogrun.Session(self.unit, self.tmp.name)
        s.rpc.ping = lambda: (0x0E, 'Analog Keys')
        self.assertEqual(s.dump_request(0x68).hex(' '),
                         'f0 00 20 3c 06 00 68 01 01 00 00 00 00 05 f7')
        s = analogrun.Session(self.unit, self.tmp.name)
        s.rpc.ping = lambda: (0x14, 'Digitone')
        with self.assertRaises(ValueError):
            s.dump_request(0x62)
        a4_kit = make_kit('KIT 1')
        a4_kit = a4_kit[:4] + b'\x06' + a4_kit[5:]
        self.assertEqual(unitdata.kit_name(a4_kit), 'KIT 1')
        self.assertTrue(unitdata.is_kit_dump(a4_kit))

    def test_kit_roundtrip_command(self):
        unit = self.unit

        class Port(FakeUnit):
            def __new__(cls, *_name):
                return unit
        saved, analogrun.open_port = analogrun.open_port, Port
        self.addCleanup(setattr, analogrun, 'open_port', saved)
        out = Path(self.tmp.name, 'kit')
        self.assertEqual(analogrun.main(['kit-roundtrip', str(out), '--kit', '0', '--settle', '0']), 0)
        self.assertEqual(analogrun.load_syx(out / 'kit-back.syx'), KIT)
        unit.mangle = True
        self.assertEqual(analogrun.main(['kit-roundtrip', str(out), '--kit', '0', '--settle', '0']), 1)
        with self.assertRaises(SystemExit):
            analogrun.main(['kit-roundtrip', str(out)])

    def test_active_command(self):
        import contextlib, io
        unit = self.unit

        class Port(FakeUnit):
            def __new__(cls, *_name):
                return unit
        saved, analogrun.open_port = analogrun.open_port, Port
        self.addCleanup(setattr, analogrun, 'open_port', saved)
        unit.kit = [make_kit('KIT A')]
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(analogrun.main(['active']), 0)
        self.assertIn("active project: kit 1 is 'KIT A'", out.getvalue())

    def test_shot_command_writes_the_file_named(self):
        unit = self.unit

        class Port(FakeUnit):
            def __new__(cls, *_name):
                return unit
        saved, analogrun.open_port = analogrun.open_port, Port
        self.addCleanup(setattr, analogrun, 'open_port', saved)
        here = os.getcwd()
        os.chdir(self.tmp.name)
        try:
            self.assertEqual(analogrun.main(['shot', 's.png']), 0)
        finally:
            os.chdir(here)
        self.assertTrue(Path(self.tmp.name, 's.png').read_bytes().startswith(b'\x89PNG'))

    def test_send_step(self):
        path = Path(self.tmp.name, 'k.syx')
        analogrun.save_syx(path, [make_kit('KIT 6', 5)])
        self.s.step('send k.syx')
        self.assertEqual(self.unit.received_kits, 1)

    def test_capture_step_keeps_the_replies_to_a_send(self):
        Path(self.tmp.name, 'req.syx').write_bytes(DUMP_REQUEST)
        self.s.run('send req.syx; shot a.png; capture reply.syx 0.1 any')
        self.assertEqual(analogrun.load_syx(Path(self.tmp.name, 'reply.syx')), KIT)  # no RPC
        with self.assertRaises(AssertionError):                    # nothing more came
            self.s.step('capture again.syx 0.1 any')
        self.assertEqual(Path(self.tmp.name, 'again.syx').read_bytes(), b'')
        self.s.step('capture quiet.syx 0.1 none')
        self.s.step('send req.syx')
        with self.assertRaises(AssertionError):
            self.s.step('capture loud.syx 0.1 none')
        with self.assertRaises(ValueError):
            self.s.step('capture x.syx 1 some')

    def test_din_send_and_capture(self):
        din = FakeDin()
        s = analogrun.Session(self.unit, self.tmp.name, din)
        Path(self.tmp.name, 'req.syx').write_bytes(DUMP_REQUEST)
        s.run('send req.syx din; capture d.syx 0.1 any din')
        self.assertEqual(din.got, [DUMP_REQUEST])
        self.assertEqual(analogrun.load_syx(Path(self.tmp.name, 'd.syx')), KIT)
        self.assertEqual(self.unit.pending, [])          # nothing went over USB
        s.step('capture u.syx 0.1 none')                  # and nothing came back there
        # each port keeps its own `since`: a DIN send does not drop USB replies, nor the reverse
        s.run('send req.syx; send req.syx din; shot a.png; capture u.syx 0.1 any; capture d.syx 0.1 any din')
        self.assertEqual(analogrun.load_syx(Path(self.tmp.name, 'u.syx')), KIT)
        self.assertEqual(analogrun.load_syx(Path(self.tmp.name, 'd.syx')), KIT)
        s.step('capture d.syx 0.1 none din')
        with self.assertRaisesRegex(ValueError, r'\[din\]'):
            s.step('capture x.syx 0.1 any some din')

    def test_bend_and_aftertouch(self):
        self.s.run('bend 1 0; bend 3 -8192; bend 16 8191; at 2 90; at 4 60 33')
        self.assertEqual(self.unit.short, [(0xE0, 0, 64), (0xE2, 0, 0), (0xEF, 127, 127),
                                           (0xD1, 90), (0xA3, 60, 33)])
        for bad in ('bend 1 8192', 'bend 0 0', 'at 1 128', 'at 1', 'cc 17 1 1', 'cc 1 1 128',
                    'nrpn 1 1 2 16384', 'cc 1 2', 'note 1 2 3 4 5'):
            with self.assertRaises(ValueError, msg=bad):
                self.s.step(bad)

    def test_program_change(self):
        self.s.run('pc 1 0; pc 16 127; pc 3 5')
        self.assertEqual(self.unit.short, [(0xC0, 0), (0xCF, 127), (0xC2, 5)])
        for bad in ('pc 1 128', 'pc 0 1', 'pc 17 1', 'pc 1', 'pc 1 2 3'):
            with self.assertRaises(ValueError, msg=bad):
                self.s.step(bad)
        din = FakeDin()
        s = analogrun.Session(self.unit, self.tmp.name, din)
        s.run('pc 2 9 din')
        self.assertEqual(din.got, [bytes((0xC1, 9))])
        self.assertEqual(self.unit.short, [(0xC0, 0), (0xCF, 127), (0xC2, 5)])

    def test_song_position_pointer(self):
        self.s.run('spp 0; spp 1; spp 127; spp 128; spp 16383; spp 0x80')
        self.assertEqual(self.unit.short, [(0xF2, 0, 0), (0xF2, 1, 0), (0xF2, 0x7F, 0), (0xF2, 0, 1),
                                           (0xF2, 0x7F, 0x7F), (0xF2, 0, 1)])
        for bad in ('spp -1', 'spp 16384', 'spp 1.5', 'spp x', 'spp', 'spp 1 2', 'spp 1 din'):
            with self.assertRaises(ValueError, msg=bad):
                self.s.step(bad)
        self.assertEqual(len(self.unit.short), 6)        # nothing sent for a bad one
        din = FakeDin()
        s = analogrun.Session(self.unit, self.tmp.name, din)
        with self.assertRaises(ValueError):
            s.step('spp 4 din')                          # USB only
        self.assertEqual(din.got, [])

    def test_spp_beats_matches_bytes(self):
        for beats, want in ((0, (0, 0)), (1, (1, 0)), (127, (0x7F, 0)), (128, (0, 1)), (16383, (0x7F, 0x7F))):
            self.assertEqual(analogrun.spp_beats([str(beats)]), beats)
            self.assertEqual((beats & 0x7F, beats >> 7), want)

    def test_spp_over_the_emulator_socket(self):
        """spp reaches an analog-emu style --usb-midi-tcp server (midisock) as the 3 bytes F2 lsb msb."""
        import socket
        import midisock
        srv = socket.socket()
        srv.bind(('127.0.0.1', 0))
        srv.listen(1)
        self.addCleanup(srv.close)
        port = midisock.Port('tcp:127.0.0.1:%d' % srv.getsockname()[1])
        self.addCleanup(port.close)
        conn, _ = srv.accept()
        self.addCleanup(conn.close)
        analogrun.Session(port, self.tmp.name).run('spp 0; spp 128; spp 16383')
        conn.settimeout(5)
        got = b''
        while len(got) < 9:
            got += conn.recv(64)
        self.assertEqual(got, bytes([0xF2, 0, 0, 0xF2, 0, 1, 0xF2, 0x7F, 0x7F]))

    def test_din_short_messages(self):
        din = FakeDin()
        s = analogrun.Session(self.unit, self.tmp.name, din)
        s.run('cc 6 35 66 din; nrpn 1 0 112 9856 din; note 2 36 100 1 din; bend 1 4096 din; '
              'at 1 70 din; at 1 60 20 din')
        self.assertEqual(din.got, [bytes(m) for m in (
            (0xB5, 35, 66), (0xB0, 99, 0), (0xB0, 98, 112), (0xB0, 6, 77), (0xB0, 38, 0),
            (0x91, 36, 100), (0x81, 36, 0), (0xE0, 0, 96), (0xD0, 70), (0xA0, 60, 20))])
        self.assertEqual(self.unit.short, [])            # nothing went over USB
        with self.assertRaisesRegex(ValueError, 'no DIN MIDI port'):
            self.s.step('cc 1 7 100 din')

    def test_din_needs_a_din_port(self):
        Path(self.tmp.name, 'req.syx').write_bytes(DUMP_REQUEST)
        with self.assertRaisesRegex(ValueError, 'no DIN MIDI port'):
            self.s.step('send req.syx din')
        with self.assertRaisesRegex(ValueError, 'no DIN MIDI port'):
            self.s.step('capture x.syx 0.1 din')
        Path(self.tmp.name, 'din').write_bytes(DUMP_REQUEST)
        self.s.run('send din; capture x.syx 0.1 any')     # a file named din is a file

    def test_din_option(self):
        din = FakeDin()
        saved, analogrun.open_port = analogrun.open_port, ports(self.unit, din)
        self.addCleanup(setattr, analogrun, 'open_port', saved)
        Path(self.tmp.name, 'req.syx').write_bytes(DUMP_REQUEST)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = analogrun.main(['--din', 'din-port', '--quiet', 'do',
                                 'send req.syx din; capture d.syx 0.1 any din', '--out', self.tmp.name])
        self.assertEqual((rc, out.getvalue().strip()), (0, 'ok'))
        self.assertEqual(analogrun.load_syx(Path(self.tmp.name, 'd.syx')), KIT)
        self.assertTrue(din.closed)
        with contextlib.redirect_stdout(io.StringIO()) as out:
            rc = analogrun.main(['--quiet', 'do', 'send req.syx din', '--out', self.tmp.name])
        self.assertEqual(rc, 1)
        self.assertIn('no DIN MIDI port (give --din PORT)', out.getvalue())

    def test_ping_step(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.s.step('ping')
        self.assertIn("ping: product 0x10 'Analog Rytm MKII', OS 1.74", out.getvalue())

    def test_try_readouts_on_a_unit_that_answers(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.s.run('try ping; try shot t.png')
        self.assertIn("ping: product 0x10 'Analog Rytm MKII'", out.getvalue())
        self.assertNotIn('no answer', out.getvalue())
        self.assertTrue(Path(self.tmp.name, 't.png').exists())

    def test_try_is_for_readouts_only(self):
        for bad in ('try', 'try tap NO', 'try cc 1 7 100', 'try try ping', 'try send x.syx'):
            with self.assertRaisesRegex(ValueError, 'try'):
                self.s.step(bad)
        self.assertEqual(self.unit.short, [])
        with self.assertRaisesRegex(ValueError, r'tap-noreply KEY \[MS\]'):
            self.s.step('tap-noreply')

    def test_syx_files_and_compare(self):
        two = [KIT[0], make_kit('X', 1)]
        path = Path(self.tmp.name, 'k.syx')
        analogrun.save_syx(path, two)
        self.assertEqual(analogrun.load_syx(path), two)
        self.assertEqual(analogrun.compare(two, two), [])
        self.assertEqual(analogrun.compare(two, [two[0], two[1][:-2] + b'\x06\xF7']),
                         [(1, len(two[1]) - 2)])

    def test_data_roundtrip_command(self):
        unit = self.unit

        class Port(FakeUnit):
            def __new__(cls, *_name):
                return unit
        saved, analogrun.open_port = analogrun.open_port, Port
        self.addCleanup(setattr, analogrun, 'open_port', saved)
        out = Path(self.tmp.name, 'rt')
        run = lambda *a: analogrun.main(['data', *a])
        self.assertEqual(run('roundtrip', '/projects/1', str(out), '--to', '/projects/5',
                             '--name', 'copy', '--yes'), 0)
        self.assertEqual(unit.store['/projects/5'], unit.store['/projects/1'])
        self.assertEqual(unit.names['/projects/5'], 'COPY')
        unit.mangle = True
        self.assertEqual(run('roundtrip', '/projects/1', str(out), '--to', '/projects/6', '--yes'), 1)
        unit.mangle = False
        with self.assertRaises(SystemExit):
            run('put', '/projects/5', 'x.bin')
        src = Path(self.tmp.name, 'p.bin')
        src.write_bytes(bytes(100))
        self.assertEqual(run('put', '/projects/5', str(src), '--yes'), 0)
        self.assertEqual((unit.store['/projects/5'], unit.names['/projects/5']), (bytes(100), 'COPY'))
        backup = Path(self.tmp.name, 'p5.bin')
        self.assertEqual(run('clear', '/projects/5', str(backup), '--yes'), 0)
        self.assertNotIn('/projects/5', unit.store)
        self.assertEqual(backup.read_bytes(), bytes(100))
        with self.assertRaises(SystemExit):
            run('clear', '/projects/1', str(backup))


class DeadUnit(FakeUnit):
    """A unit whose firmware has stopped: every request is sent, nothing ever answers."""

    def __init__(self):
        super().__init__()
        self.sent = []

    def send(self, data):
        self.sent.append(bytes(data))

    def receive(self, seconds=1.0, until=None):
        if until:
            until([])
        return []


class DeadKeys:
    """A key session whose tap is sent and never answered, nor its cancel."""

    def __init__(self, events, answers=False):
        self.events, self.answers = events, answers

    def tap(self, key, ms=None):
        self.events.append(('tap', key, ms))
        if not self.answers:
            raise TimeoutError('key cleanup or action still pending; not replayed')

    def cancel(self):
        self.events.append(('cancel',))
        if not self.answers:
            raise TimeoutError('cancel delivery unknown; not replayed, hold lease remains in force')


class NoReplyTest(unittest.TestCase):
    """tap-noreply and try against a unit that never answers (a firmware stopped by the key)."""

    def setUp(self):
        self.unit = DeadUnit()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.s = analogrun.Session(self.unit, self.tmp.name)
        self.events = []

    def run_steps(self, text):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.s.run(text)
        return out.getvalue()

    def test_tap_noreply_without_an_answer(self):
        self.s._keys = DeadKeys(self.events)
        out = self.run_steps('tap-noreply YES 120')
        self.assertIn('tap-noreply YES: no answer (expected)', out)
        self.assertIn('key session not cancelled', out)
        self.assertEqual(self.events, [('tap', 'YES', 120), ('cancel',)])   # a cancel was tried
        self.assertIsNone(self.s._keys)               # given up: close() waits on nothing
        self.s.close()
        self.assertEqual(self.events, [('tap', 'YES', 120), ('cancel',)])

    def test_tap_noreply_that_is_answered(self):
        self.s._keys = DeadKeys(self.events, answers=True)
        out = self.run_steps('tap-noreply DOWN')
        self.assertIn('tap-noreply DOWN: the unit answered', out)
        self.assertEqual(self.events, [('tap', 'DOWN', None)])
        self.assertIsNotNone(self.s._keys)

    def test_tap_noreply_opening_the_key_session_gets_no_answer(self):
        # no key session yet: opening one (RemoteKeys, its caps request) times out on the dead unit
        out = self.run_steps('tap-noreply YES')
        self.assertIn('tap-noreply YES: no answer (expected)', out)
        self.assertTrue(self.unit.sent)               # the request went out
        self.assertIsNone(self.s._keys)

    def test_try_readouts_get_no_answer_and_the_run_goes_on(self):
        self.s._keys = DeadKeys(self.events)
        out = self.run_steps('tap-noreply YES\ntry ping\ntry dump 0x4565f368 252 k1.bin\n'
                             'try stats\ntry shot dead.png\nsay still here')
        self.assertIn('try: no answer: ping', out)
        self.assertIn('try: no answer: dump 0x4565f368 252 k1.bin', out)
        self.assertIn('try: no answer: stats', out)
        self.assertIn('try: no answer: shot dead.png', out)
        self.assertIn('still here', out)
        self.assertFalse(Path(self.tmp.name, 'k1.bin').exists())     # nothing read, nothing written
        self.assertFalse(Path(self.tmp.name, 'dead.png').exists())

    def test_a_plain_readout_still_fails(self):
        with self.assertRaises(TimeoutError):
            self.s.step('ping')
        with self.assertRaises(TimeoutError):
            self.s.step('dump 0x4565f368 252 k1.bin')

    def test_try_keeps_other_errors(self):
        with self.assertRaises(ValueError):           # a bad address is the plan's mistake, not silence
            self.s.step('try dump 0x10 4 x.bin')

    def test_plan_passes_with_no_answers(self):
        events, unit = self.events, self.unit

        class Port(FakeUnit):
            def __new__(cls, *_name):
                return unit
        saved = analogrun.open_port, analogrun.RemoteKeys
        analogrun.open_port = Port
        analogrun.RemoteKeys = lambda diag: DeadKeys(events)
        self.addCleanup(lambda: (setattr(analogrun, 'open_port', saved[0]),
                                 setattr(analogrun, 'RemoteKeys', saved[1])))
        plan = Path(self.tmp.name, 'crash.txt')
        plan.write_text('name = crash\nemulator = yes\n[crash]\ntap-noreply YES\n'
                        'try ping\ntry dump 0x4565f368 252 k1.bin\n')
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = analogrun.main(['--quiet', 'run', str(plan)])
        self.assertEqual(rc, 0, out.getvalue())
        self.assertIn('crash on the emulator: PASS', out.getvalue())
        run = sorted(Path(self.tmp.name, 'runs').iterdir())[-1]
        log = (run / 'log.txt').read_text()
        self.assertIn('no answer (expected)', log)
        self.assertIn('try: no answer: ping', log)
        self.assertIn('try: no answer: dump', log)

    def test_try_in_an_on_fail_section(self):
        import testplan
        path = Path(self.tmp.name, 'p.txt')
        path.write_text('[a]\nwait 0\n[on fail]\ntry ping\ntry dump 0x40000000 4 a.bin\n')
        self.assertEqual(len(testplan.parse(str(path))[1]), 2)


class DriverErrorUnit(DeadUnit):
    """A stopped unit whose MIDI driver fails once the key went out (T290 on Windows:
    "midiOutLongMsg failed: 1"), with winmidi's abandon and close recorded."""

    def __init__(self, fail_after=0):
        super().__init__()
        self.fail_after, self.abandoned, self.closed = fail_after, [], 0

    def send(self, data):
        if len(self.sent) >= self.fail_after:
            raise OSError('midiOutLongMsg failed: 1')
        super().send(data)

    def abandon(self, reason):
        self.abandoned.append(reason)

    def close(self):
        self.closed += 1


class DriverErrorKeys(DeadKeys):
    """A key session whose tap goes out and whose next request fails in the driver."""

    def tap(self, key, ms=None):
        self.events.append(('tap', key, ms))
        raise OSError('midiOutLongMsg failed: 1')


class DriverErrorTest(unittest.TestCase):
    """tap-noreply and try when the MIDI driver fails after the key (an OSError, not a timeout)."""

    def setUp(self):
        self.unit = DriverErrorUnit()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.s = analogrun.Session(self.unit, self.tmp.name)
        self.events = []

    def run_steps(self, text):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.s.run(text)
        return out.getvalue()

    def test_a_driver_error_after_the_key_is_no_answer(self):
        self.s._keys = DriverErrorKeys(self.events)
        out = self.run_steps('tap-noreply YES 120')
        self.assertIn('tap-noreply YES: no answer (expected; MIDI driver error): midiOutLongMsg failed: 1', out)
        self.assertEqual(self.events, [('tap', 'YES', 120)])   # no cancel sent into a failed driver
        self.assertIsNone(self.s._keys)
        self.assertEqual(len(self.unit.abandoned), 1)
        self.assertIn('midiOutLongMsg failed: 1', self.s.port_gone)
        self.s.close()                                    # waits on nothing, sends nothing
        self.assertEqual(self.events, [('tap', 'YES', 120)])

    def test_the_try_steps_after_it_send_nothing(self):
        self.s._keys = DriverErrorKeys(self.events)
        out = self.run_steps('tap-noreply YES\ntry shot dead.png\ntry ping\n'
                             'try dump 0x4565f368 252 k1.bin\nsay still here')
        for step in ('shot dead.png', 'ping', 'dump 0x4565f368 252 k1.bin'):
            self.assertIn('try: no answer: %s (not sent: the port was given up' % step, out)
        self.assertIn('still here', out)
        self.assertEqual(self.unit.sent, [])
        self.assertEqual(len(self.unit.abandoned), 1)
        self.assertFalse(Path(self.tmp.name, 'k1.bin').exists())

    def test_a_driver_error_in_a_try_step_is_no_answer(self):
        # tap-noreply timed out (the old case); the first try's request then fails in the driver
        self.s._keys = DeadKeys(self.events)
        out = self.run_steps('tap-noreply YES\ntry ping\ntry dump 0x4565f368 252 k1.bin')
        self.assertIn('tap-noreply YES: no answer (expected)', out)
        self.assertIn('try: no answer: ping (MIDI driver error: midiOutLongMsg failed: 1)', out)
        self.assertIn('try: no answer: dump 0x4565f368 252 k1.bin (not sent', out)
        self.assertEqual(len(self.unit.abandoned), 1)

    def test_a_driver_error_on_the_cancel(self):
        class CancelFails(DeadKeys):
            def cancel(self):
                self.events.append(('cancel',))
                raise OSError('midiOutLongMsg failed: 1')
        self.s._keys = CancelFails(self.events)
        out = self.run_steps('tap-noreply YES')
        self.assertIn('key session not cancelled (MIDI driver error)', out)
        self.assertEqual(len(self.unit.abandoned), 1)

    def test_a_hung_call_after_the_key_is_no_answer(self):
        import midiwatch

        class HungKeys(DeadKeys):
            def tap(self, key, ms=None):
                self.events.append(('tap', key, ms))
                raise midiwatch.Stuck('midiOutLongMsg', 10, 'Windows MIDI did not return from midiOutLongMsg')
        self.s._keys = HungKeys(self.events)
        out = self.run_steps('tap-noreply YES\ntry ping')
        self.assertIn('no answer (expected; MIDI driver error)', out)
        self.assertIn('Stuck', self.s.port_gone)
        self.assertIn('try: no answer: ping (not sent', out)

    def test_c1s_hand_steps_after_it_send_nothing(self):
        # C1's check f: the key, the tried reads, a wait, then the person's listen step (hardware
        # path: a host removes the flag file when they have finished). listen closes the session
        # first, which must not touch the given-up port.
        import threading
        self.s._keys = DriverErrorKeys(self.events)
        flag = Path(self.tmp.name, 'listen.flag')

        def finish():
            for _ in range(200):
                if flag.exists():
                    flag.unlink()
                    return
                time.sleep(0.01)
        t = threading.Thread(target=finish)
        t.start()
        saved = os.environ.get('ANALOGRUN_LISTEN_FILE')
        os.environ['ANALOGRUN_LISTEN_FILE'] = str(flag)
        try:
            out = self.run_steps('tap-noreply YES\ntry shot f.png\ntry ping\ntry dump 0x45660130 348 k1.bin\n'
                                 'wait 0\nlisten the A4 screen after UI CRASH. allowed: look only. needs: the key.\n'
                                 'say section done')
        finally:
            t.join(5)
            if saved is None:
                os.environ.pop('ANALOGRUN_LISTEN_FILE', None)
            else:
                os.environ['ANALOGRUN_LISTEN_FILE'] = saved
        self.assertIn('finished listening', out)
        self.assertIn('section done', out)
        self.assertEqual(self.unit.sent, [])
        self.assertEqual(self.events, [('tap', 'YES', None)])

    def test_a_plain_step_after_it_still_fails(self):
        self.s._keys = DriverErrorKeys(self.events)
        self.run_steps('tap-noreply YES')
        with self.assertRaises(OSError):
            self.s.step('ping')                           # only try is forgiven
        with self.assertRaisesRegex(RuntimeError, 'given up'):
            self.s.step('tap-noreply YES')

    def test_plan_passes_and_the_port_is_not_closed(self):
        events, unit = self.events, self.unit

        class Port(FakeUnit):
            def __new__(cls, *_name):
                return unit
        saved = analogrun.open_port, analogrun.RemoteKeys
        analogrun.open_port = Port
        analogrun.RemoteKeys = lambda diag: DriverErrorKeys(events)
        self.addCleanup(lambda: (setattr(analogrun, 'open_port', saved[0]),
                                 setattr(analogrun, 'RemoteKeys', saved[1])))
        plan = Path(self.tmp.name, 'crash.txt')
        plan.write_text('name = crash\nemulator = yes\n[crash]\ntap-noreply YES\n'
                        'try shot k1.png\ntry ping\ntry dump 0x4565f368 252 k1.bin\n')
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = analogrun.main(['--quiet', 'run', str(plan)])
        self.assertEqual(rc, 0, out.getvalue())
        self.assertIn('crash on the emulator: PASS', out.getvalue())
        self.assertEqual(len(unit.abandoned), 1)
        self.assertEqual(unit.sent, [])
        log = (sorted(Path(self.tmp.name, 'runs').iterdir())[-1] / 'log.txt').read_text()
        self.assertIn('MIDI driver error', log)
        self.assertIn('try: no answer: ping (not sent', log)
        self.assertNotIn('closing the key session', log)


class ReopenTest(unittest.TestCase):
    """reopen: after a restart the old port's handles fail; the port is opened again by name."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.abandoned, self.opens = [], []
        test = self

        class Stale(FakeUnit):
            opened_as = {'name': 'Analog Four', 'short': False, 'realtime': False}

            def send(self, data):
                raise OSError('midiOutLongMsg failed: 64')

            def abandon(self, reason='given up'):
                test.abandoned.append(reason)

        self.old = Stale()
        self.s = analogrun.Session(self.old, self.tmp.name)
        self.fresh = FakeUnit()
        self.fresh.opened_as = Stale.opened_as
        self.fresh.abandon = lambda reason='': test.abandoned.append(reason)
        self.away = 2                                   # the unit's port is missing this many opens

        def opener(name, short=False, realtime=False):
            self.opens.append((name, short, realtime))
            if self.away:
                self.away -= 1
                raise OSError('expected one Analog Four MIDI port pair (ports: none)')
            return self.fresh
        saved = analogrun.open_port
        analogrun.open_port = opener
        self.addCleanup(setattr, analogrun, 'open_port', saved)
        saved_sleep = analogrun.time.sleep
        analogrun.time.sleep = lambda s: None
        self.addCleanup(setattr, analogrun.time, 'sleep', saved_sleep)

    def test_a_plain_ping_on_the_stale_port_fails(self):
        with self.assertRaisesRegex(OSError, 'failed: 64'):
            self.s.step('ping')

    def test_reopen_opens_the_port_again_and_pings(self):
        self.s._keys = object()
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.s.run('reopen 10; ping')
        self.assertEqual(self.abandoned, ['reopen: the unit restarted'])
        self.assertEqual(self.opens, [('Analog Four', False, False)] * 3)
        self.assertIs(self.s.port.port, self.fresh)
        self.assertIsNone(self.s._keys)
        self.assertIn("reopen: port opened 1 time(s); ping: product 0x10 'Analog Rytm MKII'", out.getvalue())

    def test_reopen_gives_up_after_seconds(self):
        self.away = 10 ** 6
        with self.assertRaisesRegex(TimeoutError, 'reopen: no answer within 0.01 s'):
            self.s.step('reopen 0.01')

    def test_a_port_without_opened_as_is_kept(self):
        unit = FakeUnit()                               # the emulator's TCP port
        s = analogrun.Session(unit, self.tmp.name)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            s.step('reopen')
        self.assertIs(s.port.port, unit)
        self.assertEqual(self.opens, [])
        self.assertIn('port opened 0 time(s)', out.getvalue())

    def test_reopen_words(self):
        with self.assertRaisesRegex(ValueError, r'reopen \[SECONDS\]'):
            self.s.step('reopen 1 2')


class StallMarkTest(unittest.TestCase):
    def test_port_of_a_stalled_unit_is_refused(self):
        import stallmark
        with tempfile.TemporaryDirectory() as d:
            saved = os.environ.get('ELKLOCK_DIR')
            os.environ['ELKLOCK_DIR'] = d
            try:
                stallmark.refuse_if_stalled('Elektron Analog Four mkII')
                Path(d, 'a4.stalled.json').write_text(json.dumps({'why': 'test'}))
                with self.assertRaises(stallmark.Stalled):
                    stallmark.refuse_if_stalled('Elektron Analog Four mkII')
                stallmark.refuse_if_stalled('Elektron Analog Rytm MKII')
                Path(d, 'rytm.stalled.json').write_text(json.dumps({'why': 'test'}))
                with self.assertRaises(stallmark.Stalled):
                    stallmark.refuse_if_stalled('Sidecar | Expander (Pi)')
                stallmark.refuse_if_stalled('tcp:127.0.0.1:7311')
            finally:
                if saved is None:
                    os.environ.pop('ELKLOCK_DIR', None)
                else:
                    os.environ['ELKLOCK_DIR'] = saved


class PlanTest(unittest.TestCase):
    """analogrun run PLAN against the fake unit: one verdict, a run folder."""

    def setUp(self):
        import testplan
        self.testplan = testplan
        self.unit = unit = FakeUnit()

        class Port(FakeUnit):
            def __new__(cls, *_name):
                return unit
        saved, analogrun.open_port = analogrun.open_port, Port
        self.addCleanup(setattr, analogrun, 'open_port', saved)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def plan(self, text):
        path = Path(self.tmp.name, 'p.txt')
        path.write_text(text)
        return str(path)

    def run_plan(self, text, quiet=True):
        import contextlib, io
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = analogrun.main((['--quiet'] if quiet else []) + ['run', self.plan(text)])
        return rc, out.getvalue()

    def test_emulator_plan_skips_listen(self):
        rc, out = self.run_plan('name = l\nemulator = yes\n[play]\ncc 1 7 100\nlisten the kick\ncc 1 7 90\n')
        self.assertEqual(rc, 0, out)
        self.assertEqual(self.unit.short, [(0xB0, 7, 100), (0xB0, 7, 90)])

    def test_plan_with_spp(self):
        rc, out = self.run_plan('name = s\nemulator = yes\n[pos]\nspp 0\nspp 128\nspp 16383\n')
        self.assertEqual(rc, 0, out)
        self.assertEqual(self.unit.short, [(0xF2, 0, 0), (0xF2, 0, 1), (0xF2, 0x7F, 0x7F)])
        rc, out = self.run_plan('name = s\nemulator = yes\n[pos]\nspp 16384\n')
        self.assertNotEqual(rc, 0, out)
        self.assertEqual(len(self.unit.short), 3)           # the bad one sent nothing

    def test_record_then_compare(self):
        head = 'name = home check\nemulator = yes\nrefs = refs\n'
        rc, out = self.run_plan(head + 'record-refs = yes\n[boot]\nexpect-screen home\n[midi]\ncc 10 74 64\n')
        self.assertEqual(rc, 0, out)
        self.assertTrue(Path(self.tmp.name, 'refs', 'home.bin').exists())
        rc, out = self.run_plan(head + '[boot]\nexpect-screen home\n[midi]\ncc 10 74 64\n')
        self.assertEqual((rc, out.count('\n')), (0, 1), out)      # quiet: one line on success
        self.assertIn('home check on the emulator: PASS (2 steps', out)
        run = sorted(Path(self.tmp.name, 'runs').iterdir())[-1]
        (w,) = json.loads((run / 'summary.json').read_text())['screen_waits']
        self.assertEqual((w['step'], w['ref']), ('boot', 'home.bin'))
        self.assertTrue(0 <= w['ms'] < 1000 and w['since_step_before_ms'] is None, w)  # the plan's first step
        self.assertIn('matched home.bin after %d ms' % w['ms'], (run / 'log.txt').read_text())
        self.unit.pixels = bytes(len(self.unit.pixels))
        rc, out = self.run_plan(head + '[boot]\nexpect-screen home\n[midi]\ncc 10 74 64\n')
        self.assertEqual(rc, 1)
        self.assertIn('FAIL boot', out)
        self.assertIn('skip midi', out)
        self.assertIn('first failure, boot: AssertionError: screen differs from home.bin: 192 pixels '
                      'differ in rows 0-63, columns 0-127', out)
        runs = sorted(Path(self.tmp.name, 'runs').iterdir())
        self.assertTrue(any(f.name == 'home-got.png' for f in runs[-1].iterdir()))
        summary = json.loads((runs[-1] / 'summary.json').read_text())
        self.assertEqual((summary['pass'], summary['steps'][1]['result']), (False, 'skip'))

    def test_hardware_flash_needs_an_emulator_run(self):
        image = Path(self.tmp.name, 'os.syx')
        image.write_bytes(b'\xF0\xF7')
        rc, out = self.run_plan('unit = rytm\nflash = os.syx\n[boot]\nwait 0\n')
        self.assertEqual(rc, 1)
        self.assertIn('first failure, flash: a hardware flash needs emulator-run', out)
        emu = Path(self.tmp.name, 'runs', 'emu-ok')
        emu.mkdir(parents=True)
        (emu / 'summary.json').write_text(json.dumps({'emulator': True, 'pass': True,
                                                     'flash_sha256': 'other'}))
        rc, out = self.run_plan('unit = rytm\nflash = os.syx\nemulator-run = runs/emu-ok\n[boot]\nwait 0\n')
        self.assertIn('flashed a different OS file', out)

    def stall_setup(self, usb_cycle_rc=0):
        """A fake elkflash whose upgrade stalls (exit 5), and a passing emulator run of the plan."""
        image = Path(self.tmp.name, 'os.syx')
        image.write_bytes(b'\xF0\xF7')
        pkg = Path(self.tmp.name, 'fakeflash', 'elkflash')
        pkg.mkdir(parents=True)
        (pkg / '__init__.py').write_text('')
        (pkg / '__main__.py').write_text(
            'import sys\n'
            'with open(__file__ + ".calls", "a") as fh:\n'
            '    fh.write(" ".join(sys.argv[1:]) + "\\n")\n'
            'if sys.argv[1] == "upgrade":\n'
            '    print("stalled: still on USB 45 s after the commit"); sys.exit(5)\n'
            'if sys.argv[1] == "usb-cycle":\n'
            '    print("power-cycled: left USB at 3.0 s, back at 8.0 s"); sys.exit(%d)\n'
            'print("back after 2 s: Analog Four MKII, OS 1.56")\n' % usb_cycle_rc)
        emu = Path(self.tmp.name, 'runs', 'emu-ok')
        emu.mkdir(parents=True)
        (emu / 'summary.json').write_text(json.dumps({'emulator': True, 'pass': True,
                                                     'flash_sha256': self.testplan.sha256(str(image))}))
        flag = Path(self.tmp.name, 'listen.json')
        os.environ['ANALOGRUN_LISTEN_FILE'] = str(flag)
        self.addCleanup(os.environ.pop, 'ANALOGRUN_LISTEN_FILE', None)
        said = []

        def person():                        # says "done" once the run asks for the power cycle
            for _ in range(200):
                if flag.exists():
                    said.append(json.loads(flag.read_text()))
                    flag.unlink()
                    return
                time.sleep(0.05)
        import threading
        threading.Thread(target=person, daemon=True).start()
        head = ('name = st\nunit = a4\nport = Analog Four\nflash = os.syx\nemulator-run = runs/emu-ok\n'
                'elkflash = %s\n' % pkg.parent)
        return head, said, Path(str(pkg / '__main__.py') + '.calls')

    def test_stalled_flash_takes_the_stall_branch(self):
        head, said, calls = self.stall_setup()
        rc, out = self.run_plan(head + '[boot]\nwait 0\n')
        self.assertEqual(rc, 0, out)
        self.assertIn('STALL: the flash stalled on its restart (new OS written; no reflash): power cycled', out)
        self.assertTrue(said and said[0]['power_cycle'])
        self.assertIn('read its screen', said[0]['what'])
        ops = [l.split()[0] for l in calls.read_text().splitlines()]
        self.assertEqual(ops, ['upgrade', 'usb-cycle', 'wait'])          # no second upgrade
        run = sorted(p for p in Path(self.tmp.name, 'runs').iterdir() if p.name != 'emu-ok')[-1]
        summary = json.loads((run / 'summary.json').read_text())
        self.assertEqual(summary['stall']['cycled'], True)
        self.assertEqual([s['step'] for s in summary['steps']], ['flash', 'stall readback', 'boot'])
        self.assertTrue((run / 'stall-readback.png').exists() or 'shot' in (run / 'log.txt').read_text())

    def test_stall_not_seen_power_cycled_opens_no_port(self):
        head, said, calls = self.stall_setup(usb_cycle_rc=5)
        opened = []
        analogrun.open_port = lambda *a, **k: opened.append(a) or self.fail('opened a port')
        rc, out = self.run_plan(head + '[boot]\nwait 0\n')
        self.assertEqual(rc, 1, out)
        self.assertIn('not seen power-cycled', out)
        self.assertIn('first failure, flash: stalled on its restart, new OS written: the power cycle was not '
                      'seen on USB', out)
        self.assertEqual(opened, [])
        ops = [l.split()[0] for l in calls.read_text().splitlines()]
        self.assertEqual(ops, ['upgrade', 'usb-cycle'])

    def test_digitone_plan_runs_digirun_in_its_own_process(self):
        fake = Path(self.tmp.name, 'fake')
        fake.mkdir()
        (fake / 'digirun.py').write_text(
            'import os, sys\n'
            'assert "analogrun" not in sys.modules\n'
            'def open_port(name):\n'
            '    return type("P", (), {"close": lambda self: None, "name": name})()\n'
            'class Session:\n'
            '    def __init__(self, port, out):\n'
            '        self.port, self.out = port, out\n'
            '    def step(self, line):\n'
            '        print("  did", line)\n'
            '        with open(os.path.join(self.out, "steps.txt"), "a") as fh:\n'
            '            fh.write("%s %s\\n" % (self.port.name, line))\n'
            '        if line == "fail":\n'
            '            raise AssertionError("asked to")\n'
            '    def close(self):\n'
            '        pass\n')
        head = 'name = dn\nunit = digitone\nemulator = yes\nport = tcp:127.0.0.1:7311\ndigirun = fake\n'
        rc, out = self.run_plan(head + '[keys]\ntap SETTINGS\nwait 0\n[back]\ntap NO\n')
        self.assertEqual(rc, 0, out)
        self.assertIn('dn on the emulator: PASS (2 steps', out)
        run = sorted(Path(self.tmp.name, 'runs').iterdir())[-1]
        self.assertEqual((run / 'steps.txt').read_text().splitlines(),
                         ['tcp:127.0.0.1:7311 tap SETTINGS', 'tcp:127.0.0.1:7311 wait 0',
                          'tcp:127.0.0.1:7311 tap NO'])
        self.assertIn('did tap NO', (run / 'log.txt').read_text())        # its prints go to the log
        rc, out = self.run_plan(head + '[keys]\nfail\n[back]\ntap NO\n')
        self.assertEqual(rc, 1)
        self.assertIn('first failure, keys: AssertionError: asked to', out)

    def fake_runner(self):
        fake = Path(self.tmp.name, 'fake')
        fake.mkdir(exist_ok=True)
        (fake / 'digirun.py').write_text(
            'import os\n'
            'def open_port(name):\n'
            '    return type("P", (), {"close": lambda self: None, "name": name})()\n'
            'class Session:\n'
            '    def __init__(self, port, out):\n'
            '        self.port, self.out = port, out\n'
            '    def step(self, line):\n'
            '        with open(os.path.join(self.out, "steps.txt"), "a") as fh:\n'
            '            fh.write(line + "\\n")\n'
            '        if line.startswith("fail") or line == "shot broken.png":\n'
            '            raise TimeoutError("asked to")\n'
            '    def close(self):\n'
            '        pass\n')
        return 'name = of\nunit = digitone\nemulator = yes\nport = tcp:127.0.0.1:7311\ndigirun = fake\n'

    def test_on_fail_runs_only_after_a_failure(self):
        head = self.fake_runner()
        tail = '[on fail: readout]\ndump 0x40000000 4 a.bin\nshot broken.png\nstats\n'
        rc, out = self.run_plan(head + '[a]\nwait 0\n[b]\nfail now\n[c]\ntap NO\n' + tail, quiet=False)
        self.assertEqual(rc, 1, out)
        self.assertIn('first failure, b: TimeoutError: asked to', out)     # the verdict is the failure's
        run = sorted(Path(self.tmp.name, 'runs').iterdir())[-1]
        # c is skipped; every readout line runs, the broken shot too, and the one after it
        self.assertEqual((run / 'steps.txt').read_text().splitlines(),
                         ['wait 0', 'fail now', 'dump 0x40000000 4 a.bin', 'shot broken.png', 'stats'])
        steps = {s['step']: s for s in json.loads((run / 'summary.json').read_text())['steps']}
        self.assertEqual(steps['c']['result'], 'skip')
        self.assertEqual(steps['on fail: readout']['result'], 'readout')
        self.assertIn('2 of 3 step(s) done; shot: TimeoutError', steps['on fail: readout']['detail'])
        rc, out = self.run_plan(head + '[a]\nwait 0\n' + tail, quiet=False)
        self.assertEqual(rc, 0, out)                                       # nothing failed: skipped
        run = sorted(Path(self.tmp.name, 'runs').iterdir())[-1]
        self.assertEqual((run / 'steps.txt').read_text().splitlines(), ['wait 0'])

    def test_a_flash_done_before_the_run(self):
        """ANALOGRUN_FLASH_DONE: the flash step passes and sends nothing, the steps run, the summary names the file."""
        img = Path(self.tmp.name, 'X.syx')
        img.write_bytes(b'abc')
        digest = hashlib.sha256(b'abc').hexdigest()
        head = self.fake_runner() + 'flash = X.syx\nelkflash = no-such-folder\n'
        with unittest.mock.patch.dict(os.environ, {'ANALOGRUN_FLASH_DONE': digest + ' OS X read twice'}):
            rc, out = self.run_plan(head + '[a]\nwait 0\n', quiet=False)
        self.assertEqual(rc, 0, out)
        run = sorted(Path(self.tmp.name, 'runs').iterdir())[-1]
        summ = json.loads((run / 'summary.json').read_text())
        flash = next(s for s in summ['steps'] if s['step'] == 'flash')
        self.assertEqual((summ['pass'], summ['flash_sha256'], flash['result']), (True, digest, 'ok'))
        self.assertIn('OS X read twice', flash['detail'])
        self.assertEqual((run / 'steps.txt').read_text().splitlines(), ['wait 0'])

    def test_on_fail_is_last_and_reads_only(self):
        with self.assertRaisesRegex(ValueError, r'comes after an \[on fail\] section'):
            self.testplan.parse(self.plan('[a]\nwait 0\n[on fail]\nstats\n[b]\nwait 0\n'))
        with self.assertRaisesRegex(ValueError, r"has 'tap': an \[on fail\] section reads only"):
            self.testplan.parse(self.plan('[a]\nwait 0\n[on fail: x]\ntap NO\n'))
        self.assertEqual(len(self.testplan.parse(self.plan('[a]\nwait 0\n[On fail]\nping\n'))[1]), 2)

    def test_din_plan(self):
        din = FakeDin()
        analogrun.open_port = ports(self.unit, din)       # setUp's cleanup puts it back
        req = Path(self.tmp.name, 'req.syx')
        req.write_bytes(DUMP_REQUEST)
        body = '[kit over din]\nsend %s din\ncapture k.syx 0.1 any din\n' % req.as_posix()
        rc, out = self.run_plan('name = d\nemulator = yes\n' + body)
        self.assertEqual(rc, 1)
        self.assertIn('no DIN MIDI port', out)
        import contextlib, io
        with contextlib.redirect_stdout(io.StringIO()) as out:
            rc = analogrun.main(['--din', 'din-port', '--quiet', 'run', self.plan('name = d\nemulator = yes\n' + body)])
        self.assertEqual(rc, 0, out.getvalue())
        run = sorted(Path(self.tmp.name, 'runs').iterdir())[-1]
        self.assertEqual(analogrun.load_syx(run / 'k.syx'), KIT)
        self.assertTrue(din.closed)
        rc, out = self.run_plan('name = d\nemulator = yes\ndin = din-port\n' + body)    # or the setting
        self.assertEqual(rc, 0, out)

    def test_din_plan_short_steps(self):
        din = FakeDin()
        analogrun.open_port = ports(self.unit, din)       # setUp's cleanup puts it back
        rc, out = self.run_plan('name = d\nemulator = yes\ndin = din-port\n[midi]\ncc 1 7 100 din\nbend 1 0 din\n')
        self.assertEqual(rc, 0, out)
        self.assertEqual(din.got, [bytes((0xB0, 7, 100)), bytes((0xE0, 0, 64))])
        steps = [('x', ['nrpn 1 0 112 9856 din'])]
        self.assertTrue(self.testplan.uses_din(steps))
        self.assertTrue(self.testplan.uses_din([('x', ['at 1 70 din'])]))
        self.assertFalse(self.testplan.uses_din([('x', ['cc 1 7 100'])]))

    def test_din_setting_opens_only_for_din_steps(self):
        def no_din(name='Analog Rytm'):
            if name.lower().startswith('din'):
                raise OSError('the DIN port should stay closed')
            return self.unit
        analogrun.open_port = no_din                       # setUp's cleanup puts it back
        rc, out = self.run_plan('name = d\nemulator = yes\ndin = din-port\n[midi]\ncc 1 7 100\n')
        self.assertEqual(rc, 0, out)
        import contextlib, io
        with contextlib.redirect_stdout(io.StringIO()) as out:
            rc = analogrun.main(['--din', 'din-port', '--quiet', 'run',
                                 self.plan('name = d\nemulator = yes\n[midi]\ncc 1 7 100\n')])
        self.assertEqual(rc, 0, out.getvalue())

    def test_din_plan_on_the_digitone(self):
        fake = Path(self.tmp.name, 'fake')
        fake.mkdir()
        session = ('class Session:\n'
                   '    def __init__(self, port, out%s):\n'
                   '        self.out, self.din = out, %s\n'
                   '    def step(self, line):\n'
                   '        with open(os.path.join(self.out, "steps.txt"), "a") as fh:\n'
                   '            fh.write("%%s %%s\\n" %% (self.din, line))\n'
                   '    def close(self):\n'
                   '        pass\n')
        head = ('import os\n'
                'def open_port(name):\n'
                '    return type("P", (), {"close": lambda self: None, "name": name})()\n')
        plan = ('name = dn\nunit = digitone\nemulator = yes\nport = tcp:127.0.0.1:7311\ndigirun = fake\n'
                'din = tcp:127.0.0.1:7322\n[a]\nsend k.syx din\n')
        (fake / 'digirun.py').write_text(head + session % ('', 'None'))
        rc, out = self.run_plan(plan)                  # a digirun without DIN legs
        self.assertEqual(rc, 1)
        self.assertIn('first failure, din: this digirun.py has no DIN legs', out)
        (fake / 'digirun.py').write_text(head + session % (', din=None', 'din.name'))
        rc, out = self.run_plan(plan)
        self.assertEqual(rc, 0, out)
        run = sorted(Path(self.tmp.name, 'runs').iterdir())[-1]
        self.assertEqual((run / 'steps.txt').read_text().splitlines(), ['tcp:127.0.0.1:7322 send k.syx din'])

    def test_plain_steps_file_is_not_a_plan(self):
        self.assertFalse(self.testplan.is_plan(self.plan('cc 1 2 3\nwait 0\n')))
        self.assertTrue(self.testplan.is_plan(self.plan('[a]\nwait 0\n')))

    def test_screen_diff_text(self):
        w, h = 128, 64
        blank = bytes(w * 8)
        cols = [0] * w
        cols[5] = 1 << 3                       # row 3 lit in column 5
        lit = b''.join(c.to_bytes(8, 'big') for c in cols)
        diff, text = analogrun.screen_diff(lit, blank, w, h)
        self.assertEqual(diff, [(3, 5)])
        self.assertTrue(text.startswith('1 pixels differ in rows 3-3, columns 5-5'))
        self.assertIn('\n    +', text)
        # rows=: only those rows are compared and reported
        self.assertEqual(analogrun.screen_diff(lit, blank, w, h, (4, 63)), ([], 'identical'))
        diff, text = analogrun.screen_diff(lit, blank, w, h, (0, 5))
        self.assertEqual(diff, [(3, 5)])
        self.assertIn('(comparing rows 0-5)', text)

    def test_expect_screen_rows_option(self):
        w = 128
        cols = [0] * w
        cols[5] = 1 << 3
        lit = b''.join(c.to_bytes(8, 'big') for c in cols)
        d = tempfile.mkdtemp()
        with open(os.path.join(d, 'r.bin'), 'wb') as fh:
            fh.write(bytes(w * 8))

        class Rpc:
            def screenshot(self):
                return analogrun.elkrpc.Screen(w, 64, lit)
        s = analogrun.Session.__new__(analogrun.Session)
        s.out, s.refs, s.record_refs, s.rpc = d, d, False, Rpc()
        s.step('expect-screen r rows=4-63')            # before the wait, too
        s.step('expect-screen r 0 rows=10-20')
        with self.assertRaisesRegex(AssertionError, r'rows 3-3.*comparing rows 0-5'):
            s.step('expect-screen r rows=0-5 0')
        self.assertEqual(sorted(os.listdir(d)), ['r-diff.png', 'r-got.png', 'r.bin'])
        with self.assertRaisesRegex(ValueError, 'rows=A-B'):
            s.step('expect-screen r rows=9-2')

    def test_expect_screen_logs_its_wait(self):
        d = tempfile.mkdtemp()
        with open(os.path.join(d, 'r.bin'), 'wb') as fh:
            fh.write(bytes(128 * 8))
        lit = bytes([1]) + bytes(128 * 8 - 1)
        calls = []

        class Rpc:
            def screenshot(self):
                calls.append(1)                        # the reference shows from the 4th shot on
                return analogrun.elkrpc.Screen(128, 64, lit if len(calls) < 4 else bytes(128 * 8))
        s = analogrun.Session.__new__(analogrun.Session)
        s.out, s.refs, s.record_refs, s.rpc = d, d, False, Rpc()
        out = io.StringIO()
        with unittest.mock.patch.object(analogrun, 'OUT', out):
            s.step('wait 0.1')
            s.step('expect-screen r 5')
        (ref, ms, since), = s.screen_waits
        self.assertEqual(ref, 'r.bin')
        self.assertTrue(500 <= ms < 2000, ms)          # three misses, about 0.2 s apart
        self.assertGreaterEqual(since, ms)
        self.assertRegex(out.getvalue(), r'matched r\.bin after %d ms \(%d ms after the step before ended\)'
                         % (ms, since))
        calls.clear()
        with self.assertRaises(AssertionError):        # a miss is not timed
            s.step('expect-screen r 0')
        self.assertEqual(len(s.screen_waits), 1)

    def test_expect_screen_cols_option(self):
        w = 128
        cols = [0] * w
        cols[5] = 1 << 3                               # one lit pixel: row 3, column 5
        lit = b''.join(c.to_bytes(8, 'big') for c in cols)
        d = tempfile.mkdtemp()
        with open(os.path.join(d, 'r.bin'), 'wb') as fh:
            fh.write(bytes(w * 8))

        class Rpc:
            def screenshot(self):
                return analogrun.elkrpc.Screen(w, 64, lit)
        s = analogrun.Session.__new__(analogrun.Session)
        s.out, s.refs, s.record_refs, s.rpc = d, d, False, Rpc()
        s.step('expect-screen r cols=6-127')           # column 5 left out: a match
        s.step('expect-screen r 0 rows=0-10 cols=10-20')
        with self.assertRaisesRegex(AssertionError, r'columns 5-5.*comparing rows 0-5, columns 0-9'):
            s.step('expect-screen r rows=0-5 cols=0-9 0')
        with self.assertRaisesRegex(ValueError, 'cols=A-B'):
            s.step('expect-screen r cols=20-128')
        self.assertEqual(analogrun.screen_diff(lit, bytes(w * 8), w, 64, None, (6, 127)), ([], 'identical'))

    def test_merge_wait_keeps_rows_and_cols(self):
        tp = self.testplan
        out = tp.merge_wait('wait 1', ['expect-screen r 2 rows=3-4 cols=5-6'])
        self.assertEqual(out, ['expect-screen r 3 settle rows=3-4 cols=5-6'])

    def test_expect_screen_else_tap(self):
        # A page key that toggles between two subpages (the Rytm's TRIG): the screen is the other
        # subpage until KEY is tapped once; else-tap taps it, then the check matches.
        w = 128
        cols = [0] * w
        cols[5] = 1 << 3
        other, want = b''.join(c.to_bytes(8, 'big') for c in cols), bytes(w * 8)
        d = tempfile.mkdtemp()
        with open(os.path.join(d, 'r.bin'), 'wb') as fh:
            fh.write(want)
        state = {'page': 1, 'taps': [], 'stuck': False}

        class Rpc:
            def screenshot(self):
                return analogrun.elkrpc.Screen(w, 64, want if state['page'] == 0 else other)

        class Keys:
            def tap(self, key, ms=None):
                state['taps'].append(key)
                if not state['stuck']:
                    state['page'] ^= 1
        s = analogrun.Session.__new__(analogrun.Session)
        s.out, s.refs, s.record_refs, s.rpc, s._keys = d, d, False, Rpc(), Keys()
        s.step('expect-screen r 0 else-tap=TRIG tries=1')
        self.assertEqual(state['taps'], ['TRIG'])
        s.step('expect-screen r 0 else-tap=TRIG')        # already a match: no tap
        self.assertEqual(state['taps'], ['TRIG'])
        state['page'], state['stuck'] = 1, True                  # a key the unit does not take
        with self.assertRaisesRegex(AssertionError, 'screen differs'):
            s.step('expect-screen r 0 cols=0-9 else-tap=TRIG tries=2')   # 2 taps, then it fails as usual
        self.assertEqual(state['taps'], ['TRIG', 'TRIG', 'TRIG'])
        with self.assertRaisesRegex(ValueError, 'tries= goes with else-tap'):
            s.step('expect-screen r tries=2')
        with self.assertRaisesRegex(ValueError, 'tries=N'):
            s.step('expect-screen r else-tap=TRIG tries=9')

    def test_merge_wait_keeps_else_tap(self):
        out = self.testplan.merge_wait('wait 0.8', ['expect-screen r 2 rows=12-52 else-tap=TRIG tries=1'])
        self.assertEqual(out, ['expect-screen r 2.8 settle rows=12-52 else-tap=TRIG tries=1'])


class NoPolicyTest(unittest.TestCase):
    """Without a write policy the runner writes wherever it is told."""

    def setUp(self):
        self.unit = unit = FakeUnit()

        class Port(FakeUnit):
            def __new__(cls, *_name):
                return unit
        saved_port, analogrun.open_port = analogrun.open_port, Port
        self.addCleanup(setattr, analogrun, 'open_port', saved_port)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def test_writes_anywhere_and_names_only_on_request(self):
        self.assertFalse(writepolicy.installed())
        out = Path(self.tmp.name, 'rt')
        self.assertEqual(analogrun.main(['data', 'roundtrip', '/projects/1', str(out),
                                         '--to', '/projects/5', '--yes']), 0)
        self.assertEqual(self.unit.store['/projects/5'], self.unit.store['/projects/1'])
        self.assertNotIn('/projects/5', self.unit.names)
        self.assertEqual(analogrun.main(['data', 'roundtrip', '/projects/1', str(out),
                                         '--to', '/projects/6', '--name', 'my copy', '--yes']), 0)
        self.assertEqual(self.unit.names['/projects/6'], 'MY COPY')
        self.unit.kit = [make_kit('KIT A')]
        self.assertEqual(analogrun.main(['kit-roundtrip', str(out), '--kit', '0', '--settle', '0']), 0)
        self.assertEqual(analogrun.main(['data', 'clear', '/projects/1', str(out / 'b.bin'), '--yes']), 0)

    def test_policy_path(self):
        saved = os.environ.pop('ANALOGHEALTH_POLICY')
        self.addCleanup(os.environ.__setitem__, 'ANALOGHEALTH_POLICY', saved)
        self.assertTrue(writepolicy.policy_path().endswith(os.path.join('analoghealth', 'policy.py')))
        os.environ['ANALOGHEALTH_POLICY'] = ''
        self.assertIsNone(writepolicy.policy_path())


class PolicyTest(unittest.TestCase):
    """A local policy file is asked before writes and dumps, and can refuse."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        policy = Path(self.tmp.name, 'policy.py')
        policy.write_text(
            'from writepolicy import Refused\n'
            'def check_write(rpc, path, new_name):\n'
            '    if path == "/projects/1":\n'
            '        raise Refused("not that one")\n'
            '    return (new_name or "KEPT").upper()\n'
            'def before_dumps(session, msgs):\n'
            '    raise Refused("no dumps")\n'
            'def describe_active(name):\n'
            '    return "noted"\n')
        saved = os.environ['ANALOGHEALTH_POLICY']
        os.environ['ANALOGHEALTH_POLICY'] = str(policy)
        self.addCleanup(os.environ.__setitem__, 'ANALOGHEALTH_POLICY', saved)
        self.unit = unit = FakeUnit()

        class Port(FakeUnit):
            def __new__(cls, *_name):
                return unit
        saved_port, analogrun.open_port = analogrun.open_port, Port
        self.addCleanup(setattr, analogrun, 'open_port', saved_port)

    def test_hooks(self):
        import contextlib, io
        self.assertTrue(writepolicy.installed())
        src = Path(self.tmp.name, 'p.bin')
        src.write_bytes(bytes(100))
        self.assertEqual(analogrun.main(['data', 'put', '/projects/1', str(src), '--yes']), 2)
        self.assertEqual(self.unit.store['/projects/1'], bytes(range(256)) * 50)
        self.assertEqual(analogrun.main(['data', 'put', '/projects/7', str(src), '--yes']), 0)
        self.assertEqual(self.unit.names['/projects/7'], 'KEPT')
        out = Path(self.tmp.name, 'kit')
        self.assertEqual(analogrun.main(['kit-roundtrip', str(out), '--kit', '0', '--settle', '0']), 2)
        self.assertEqual(getattr(self.unit, 'received_kits', 0), 0)
        # a send over DIN asks the policy too (over USB), and is refused before anything goes out
        din = FakeDin()
        s = analogrun.Session(self.unit, self.tmp.name, din)
        Path(self.tmp.name, 'k.syx').write_bytes(KIT[0])
        with self.assertRaises(writepolicy.Refused):
            s.step('send k.syx din')
        self.assertEqual(din.got, [])
        text = io.StringIO()
        with contextlib.redirect_stdout(text):
            analogrun.main(['active'])
        self.assertIn("kit 1 is 'KIT 1' (noted)", text.getvalue())


class UnitDataTest(unittest.TestCase):
    def test_paths(self):
        self.assertEqual(unitdata.split_path('/soundbanks/C/7'), ('/soundbanks/C', 7))
        self.assertEqual(unitdata.split_path('/patterns/3'), ('/patterns', 3))
        for bad in ('/projects', '/projects/a'):
            with self.assertRaises(unitdata.DataError):
                unitdata.split_path(bad)

    def test_renamed_kit_dump(self):
        dump = make_kit('KIT 1')
        data = dump[10:-5]
        dump = dump[:10] + data + bytes([(sum(data) & 0x3FFF) >> 7, sum(data) & 0x7F]) + dump[-3:]
        new = unitdata.renamed_kit_dump(dump, 'NEW NAME')
        self.assertEqual(unitdata.kit_name(new), 'NEW NAME')
        cs = sum(new[10:-5]) & 0x3FFF
        self.assertEqual((new[-5] << 7) | new[-4], cs)
        self.assertEqual(new[-3:], dump[-3:])

    def test_kit_name(self):
        self.assertEqual(unitdata.kit_name(make_kit('KIT 1')), 'KIT 1')
        with self.assertRaises(unitdata.DataError):
            unitdata.kit_name(b'\xF0\x7E\xF7')


if __name__ == '__main__':
    unittest.main()
