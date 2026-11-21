# SPDX-License-Identifier: GPL-2.0-or-later
"""A +Drive sample upload that runs in the background while a plan's next steps go on (the
`drive-put` and `drive-put-wait` steps of analogrun).

It uses the plan's own MIDI port, not a second one: an emulator's USB MIDI over TCP takes one client
at a time, and a unit's port is the same cable. Its requests are Elektron's sample-store RPC (as
elektroid and Transfer send: 0x40 open a writer, 0x42 write a block, 0x41 close it), sent through the
session's Tap, which shares what arrives between threads while an upload runs.

The file is a 16-bit PCM WAV at 48 kHz, mono or stereo (no resampling here). The path is a file on
the +Drive's sample store; a write policy with check_sample_path is asked first, and refuses as
writepolicy.Refused. The outcome is one of:

    completed   the writer was closed and the unit answered the close
    cut         the writer was opened, then a block or the close got no answer (the unit went
                away, e.g. a reboot) or the port failed, or the plan ended first
    error       the open was refused or got no answer, or the unit refused a block or the close
"""
import struct
import threading
import time
import wave

import elkrpc
from analogusb import pack7, unpack7
import writepolicy

OPEN_W, CLOSE_W, WRITE = 0x40, 0x41, 0x42
BLOCK = 0x2000
RATE = 48000
LOOP_NO = 0x7F
OUTCOMES = ('completed', 'cut', 'error')


def read_wav(path):
    """-> (channels, frames, big-endian PCM) of a 16-bit 48 kHz WAV."""
    with wave.open(path, 'rb') as w:
        ch, width, rate, n = w.getnchannels(), w.getsampwidth(), w.getframerate(), w.getnframes()
        pcm = w.readframes(n)
    if width != 2 or ch not in (1, 2) or rate != RATE:
        raise ValueError('drive-put %s: %d-bit, %d channels, %d Hz: give a 16-bit mono or stereo WAV at '
                         '48 kHz' % (path, 8 * width, ch, rate))
    be = bytearray(len(pcm))
    be[0::2], be[1::2] = pcm[1::2], pcm[0::2]
    return ch, n, bytes(be)


def body_of(path):
    """The bytes the sample store is sent: its 64-byte sample header, then the PCM."""
    ch, frames, be = read_wav(path)
    header = struct.pack('>BB2xIIIIB3x40x', 0, ch - 1, len(be), RATE, 0, max(frames - 1, 0), LOOP_NO)
    return header + be


def check_path(path):
    """The +Drive path a drive-put writes: absolute, a file below the root; the write policy's
    check_sample_path rule when a policy is installed (one without that rule refuses)."""
    if not path.startswith('/') or path.endswith('/') or path.count('/') < 1 or '..' in path.split('/'):
        raise ValueError('drive-put: %r is not a file path on the +Drive (e.g. "/~T DIR/~T NAME")' % path)
    pol = writepolicy.policy()
    if pol is None:
        return
    rule = getattr(pol, 'check_sample_path', None)
    if rule is None:
        raise writepolicy.Refused('the installed write policy has no check_sample_path rule for +Drive samples')
    rule(path)


class Upload(threading.Thread):
    """One upload over `tap` (an analogrun Tap): OPEN, the blocks `gap` seconds apart, CLOSE."""

    def __init__(self, tap, body, path, gap=0.05, timeout=5.0):
        super().__init__(daemon=True, name='drive-put')
        self.tap, self.body, self.path, self.gap, self.timeout = tap, body, path, gap, timeout
        self.seq = 0x6000                 # apart from the session's own RPC numbers (0x100 up)
        self.blocks = (len(body) + BLOCK - 1) // BLOCK
        self.sent = self.acked = 0
        self.outcome, self.why = None, ''
        self.started = self.ended = None
        self.stopping = threading.Event()

    def call(self, cmd, args, timeout):
        self.seq = (self.seq + 1) & 0xFFFF or 1
        seq = self.seq
        self.tap.send(elkrpc.HEADER + pack7(struct.pack('>HHB', seq, 0, cmd) + args) + b'\xF7')
        found = []

        def answered(msgs):
            for m in msgs[len(found):]:
                r = elkrpc.parse(m)
                found.append(r[2] if r and r[0] == seq and r[1] == cmd | 0x80 else None)
            return any(f is not None for f in found)
        self.tap.receive(timeout, until=answered)
        for f in found:
            if f is not None:
                return f
        raise TimeoutError('no answer to 0x%02x' % cmd)

    @staticmethod
    def refused(a):
        if a[:1] == b'\x01':
            return None
        end = a.find(b'\0', 1)
        return (a[1:end] if end > 0 else a[1:]).decode('cp1252', 'replace') or 'status %r' % a[:1]

    def run(self):
        self.started = time.monotonic()
        try:
            self._run()
        except Exception as e:            # never into the plan's thread: an outcome, always
            self.outcome = self.outcome or ('cut' if self.sent or self.acked else 'error')
            self.why = self.why or '%s: %s' % (type(e).__name__, e)
        finally:
            self.ended = time.monotonic()

    def _run(self):
        try:
            a = self.call(OPEN_W, struct.pack('>I', len(self.body)) + self.path.encode('cp1252') + b'\0',
                          max(self.timeout, 10.0))
        except (TimeoutError, OSError) as e:
            self.outcome, self.why = 'error', 'open: %s' % e
            return
        bad = self.refused(a)
        if bad or len(a) < 5:
            self.outcome, self.why = 'error', 'open refused: %s' % (bad or 'short reply')
            return
        job = struct.unpack_from('>I', a, 1)[0]
        for k in range(self.blocks):
            if self.stopping.is_set():
                self.outcome, self.why = 'cut', 'the plan ended before block %d' % k
                return
            chunk = self.body[k * BLOCK:(k + 1) * BLOCK]
            self.sent += 1
            try:
                a = self.call(WRITE, struct.pack('>III', job, len(chunk), BLOCK * k) + chunk, self.timeout)
            except (TimeoutError, OSError) as e:
                self.outcome, self.why = 'cut', 'block %d of %d: %s' % (k + 1, self.blocks, e)
                return
            bad = self.refused(a)
            if bad:
                self.outcome, self.why = 'error', 'block %d refused: %s' % (k + 1, bad)
                return
            self.acked += 1
            if self.gap:
                self.stopping.wait(self.gap)
        try:
            a = self.call(CLOSE_W, struct.pack('>II', job, len(self.body)), max(self.timeout, 10.0))
        except (TimeoutError, OSError) as e:
            self.outcome, self.why = 'cut', 'close: %s' % e
            return
        bad = self.refused(a)
        self.outcome, self.why = ('error', 'close refused: %s' % bad) if bad else ('completed', '')

    def line(self):
        took = ((self.ended or time.monotonic()) - (self.started or time.monotonic()))
        return ('drive-put %s: %s, %d of %d blocks answered (%d sent), %.1f s%s'
                % (self.path, self.outcome or 'running', self.acked, self.blocks, self.sent, took,
                   ': %s' % self.why if self.why else ''))
