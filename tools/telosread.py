# SPDX-License-Identifier: GPL-2.0-or-later
"""TELOS READ of one file, again and again, in the background while a plan's next steps go on
(the `telos-read-loop` and `telos-read-loop-stop` steps of analogrun).

Drive Loaders with TELOS protocol 2 (drive-loader-ar2 0.21, drive-loader-a4mk2 0.9) have no /mods
Data route: a USB client reads the loader's files with TELOS READ (0x0B). The loop stands in for such
a client holding reads open while the unit does something else (a MODS page save), so a plan can show
that the unit's work does not stall under it and the reads keep being answered.

It uses the plan's own MIDI port, not a second one (as driveput.py): an emulator's USB MIDI over TCP
takes one client at a time, and a unit's port is one cable. Its requests go through the session's
Tap, which shares what arrives between threads while the loop runs. It only reads.

    request  F0 7D 54 4C 0B <seq> <u32 offset, name[32], Elektron's 7-bit groups> F7
    reply    F0 7D 54 4C 4B <seq> <status, u32 total, u32 offset, up to 512 bytes; 7-bit groups> F7

A whole read asks offsets 0, 512, ... up to the total. Outcomes per whole read:

    read      every part came back OK at its offset and the total stayed the same
    changed   the total changed between parts (.status is live text, rewritten during a build):
              read again from 0, not an error; three changes in a row count once as `changed`
    busy      the unit answered BUSY for longer than `busy` seconds: counted, not an error
    error     no reply within the timeout, a status other than OK or BUSY, or a reply that is not
              a READ reply at the asked offset; the loop goes on after an error

The stop step fails on any error, on no completed read, and (when asked) on a longer gap between
two completed reads than max-gap seconds.
"""
import struct
import threading
import time

HDR = bytes((0xF0, 0x7D, 0x54, 0x4C))
READ = 0x0B
STATUS = ['OK', 'BUSY', 'BAD', 'NO_STORE', 'EXISTS', 'DIR_FULL', 'NO_ROOM', 'ORDER', 'CRC', 'WRITE',
          'NOT_FOUND', 'NO_UPLOAD', 'NO_FIT', 'IN_USE', 'RUNNING']
OK, BUSY = 0, 1
NAME = 32
TIMEOUT = 5.0                    # s for a READ reply
BUSY_WAIT = 10.0                    # s of BUSY answers before a part counts as busy
READ_NAMES = ('.build', '.status', '.store', '.units', 'active')   # the loader's own; or a listed entry


def status_name(n):
    return STATUS[n] if 0 <= n < len(STATUS) else 'S%d' % n


def pack7(data):
    out = bytearray()
    for i in range(0, len(data), 7):
        g = data[i:i + 7]
        out.append(sum(0x40 >> j for j, b in enumerate(g) if b & 0x80))
        out += bytes(b & 0x7F for b in g)
    return bytes(out)


def unpack7(data):
    out = bytearray()
    for i in range(0, len(data), 8):
        hi = data[i]
        for j, b in enumerate(data[i + 1:i + 8]):
            out.append(b | (0x80 if hi & (0x40 >> j) else 0))
    return bytes(out)


def request(seq, off, name):
    body = struct.pack('>I', off) + name.encode('latin-1') + bytes(NAME - len(name))
    return HDR + bytes((READ, seq & 0x7F)) + pack7(body) + b'\xf7'


def parse(raw):
    """A TELOS reply -> (cmd, seq, status, body), or None when it is not one."""
    raw = bytes(raw)
    if len(raw) < 8 or raw[:4] != HDR or raw[-1] != 0xF7 or not raw[4] & 0x40:
        return None
    plain = unpack7(raw[6:-1])
    if not plain:
        return None
    return raw[4] & 0x3F, raw[5], plain[0], plain[1:]


def check_name(name):
    """A name READ takes: the loader's own files or an entry's name (an .elemod), at most 31
    bytes, no folder."""
    if not name or '/' in name or '\\' in name or len(name.encode('latin-1', 'replace')) > NAME - 1:
        raise ValueError('telos-read-loop %r: a file name of at most %d bytes, no folder (%s, or a listed '
                         '.elemod)' % (name, NAME - 1, ', '.join(READ_NAMES)))
    if name not in READ_NAMES and not name.endswith('.elemod'):
        raise ValueError('telos-read-loop %r: one of %s, or a listed .elemod' % (name, ', '.join(READ_NAMES)))


class Error(Exception):
    """An error outcome of one whole read."""


class Loop(threading.Thread):
    """Whole READs of `name` over `tap` (an analogrun Tap), `every` seconds apart, until stopped."""

    def __init__(self, tap, name, every=0.2, timeout=None, busy=None, clock=time.monotonic):
        super().__init__(daemon=True, name='telos-read-loop')
        check_name(name)
        self.tap, self.name, self.every = tap, name, every
        self.timeout = TIMEOUT if timeout is None else timeout
        self.busy = BUSY_WAIT if busy is None else busy
        self.clock = clock
        self.seq = 0x40                   # apart from modsgate's (time-seeded) numbers, which never run with it
        self.reads = self.changed = self.busies = 0
        self.errors = []                  # (seconds from the start, why)
        self.last_size = None
        self.started = self.ended = None
        self.last_ok = None
        self.longest = 0.0                # the longest time with no completed read (from the start too)
        self.stopping = threading.Event()

    def ask(self, off):
        """One READ part -> (status, total, offset, bytes); BUSY asked again until `busy` s."""
        end_busy = self.clock() + self.busy
        while True:
            self.seq = (self.seq + 1) & 0x7F
            seq = self.seq
            self.tap.send(request(seq, off, self.name))
            found = []

            def answered(msgs):
                for m in msgs[len(found):]:
                    r = parse(m)
                    found.append(r if r and r[0] == READ and r[1] == seq else None)
                return any(f is not None for f in found)
            self.tap.receive(self.timeout, until=answered)
            got = next((f for f in found if f is not None), None)
            if got is None:
                raise Error('no reply to READ %s at %d within %g s' % (self.name, off, self.timeout))
            st, body = got[2], got[3]
            if st == BUSY:
                if self.clock() < end_busy and not self.stopping.is_set():
                    time.sleep(0.05)
                    continue
                return BUSY, None, None, b''
            if st != OK:
                raise Error('READ %s at %d: the unit answered %s' % (self.name, off, status_name(st)))
            if len(body) < 8:
                raise Error('READ %s at %d: a reply of %d bytes, not total and offset' % (self.name, off, len(body)))
            total, at = struct.unpack_from('>II', body)
            return OK, total, at, body[8:]

    def read_once(self):
        """One whole read -> 'read', 'changed' or 'busy'; Error on an error."""
        for _ in range(3):
            out, total = bytearray(), None
            while True:
                st, t, at, chunk = self.ask(len(out))
                if st == BUSY:
                    return 'busy'
                if total is None:
                    total = t
                elif t != total:
                    break                    # it changed under the read: from 0 again
                if at != len(out):
                    raise Error('READ %s came back at offset %d, wanted %d' % (self.name, at, len(out)))
                out += chunk
                if len(out) >= total:
                    self.last_size = total
                    return 'read'
                if not chunk:
                    raise Error('READ %s: an empty reply at %d of %d bytes' % (self.name, len(out), total))
        return 'changed'

    def run(self):
        self.started = self.last_ok = self.clock()
        try:
            while not self.stopping.is_set():
                try:
                    what = self.read_once()
                except Error as e:
                    self.errors.append((self.clock() - self.started, str(e)))
                    what = 'error'
                except OSError as e:          # the MIDI driver failed: the loop ends with it
                    self.errors.append((self.clock() - self.started, 'MIDI driver error: %s' % e))
                    break
                now = self.clock()
                if what == 'read':
                    self.reads += 1
                    self.longest = max(self.longest, now - self.last_ok)
                    self.last_ok = now
                elif what == 'changed':
                    self.changed += 1
                elif what == 'busy':
                    self.busies += 1
                self.stopping.wait(self.every)
        finally:
            self.ended = self.clock()
            if self.last_ok is not None:
                self.longest = max(self.longest, self.ended - self.last_ok)

    def stop(self, wait=None):
        self.stopping.set()
        self.join(wait if wait is not None else 2 * self.timeout + 1)

    def line(self):
        took = (self.ended or self.clock()) - (self.started or self.clock())
        s = ('telos-read-loop %s: %d whole reads in %.1f s (last %s bytes), %d changed under the read, '
             '%d busy, %d errors; longest gap between reads %.1f s'
             % (self.name, self.reads, took, self.last_size if self.last_size is not None else '-', self.changed,
                self.busies, len(self.errors), self.longest))
        if self.errors:
            s += '; first error at %.1f s: %s' % self.errors[0]
        return s

    def verdict(self, least=1, max_gap=None):
        """-> None when the loop passed, else why not."""
        if self.is_alive():
            return 'still running'
        if self.errors:
            return '%d READ errors (first at %.1f s: %s)' % ((len(self.errors),) + self.errors[0])
        if self.reads < least:
            return '%d whole reads, fewer than %d' % (self.reads, least)
        if max_gap is not None and self.longest > max_gap:
            return 'a gap of %.1f s between whole reads, over %g s' % (self.longest, max_gap)
        return None
