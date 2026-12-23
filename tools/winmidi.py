# SPDX-License-Identifier: GPL-2.0-or-later
"""A tiny SysEx client over the Windows MIDI API (winmm, through ctypes: no
packages). Opens an Analog Rytm MKII's or Analog Four MKII's USB MIDI ports, sends one SysEx message and
collects whatever SysEx comes back for a while.

Every winmm call runs under midiwatch's watchdog: one that does not return in
ANALOGRUN_WINMM_TIMEOUT seconds (default 10; opening a port gets twice that)
raises midiwatch.Stuck instead of hanging the run."""
import collections
import ctypes
import sys
import time
from ctypes import wintypes

import midiwatch
import shortmsg
import stallmark

winmm = ctypes.WinDLL('winmm')
OPEN_FACTOR = 2         # opening a port may wait for the MIDI service to set it up


def _w(name, *args, timeout=None):
    """winmm.<name>(*args) under the watchdog."""
    return midiwatch.WATCHDOG.call(name, getattr(winmm, name), *args, timeout=timeout)
MHDR_DONE = 0x1
MMSYSERR_INVALHANDLE = 5
MIDIERR_UNPREPARED = 64     # MIDIERR_BASE + 0: the header was not prepared
MIDIERR_STILLPLAYING = 65
MIDIERR_NOTREADY = 67
RETRY_SEND = (MIDIERR_UNPREPARED, MIDIERR_NOTREADY)   # midiOutLongMsg results worth a second try
SEND_TRIES = 4
SEND_PAUSES = (0.02, 0.1, 0.3)  # seconds before tries 2, 3, 4
CALLBACK_NULL = 0
CALLBACK_FUNCTION = 0x30000
MIM_DATA = 0x3C3
# void CALLBACK MidiInProc(HMIDIIN, UINT wMsg, DWORD_PTR instance, DWORD_PTR p1, DWORD_PTR p2)
MIDIINPROC = ctypes.WINFUNCTYPE(None, wintypes.HANDLE, wintypes.UINT, ctypes.c_size_t,
                                ctypes.c_size_t, ctypes.c_size_t)


def _codes(prep, sent):
    if prep:
        return 'midiOutPrepareHeader %d' % prep
    return 'midiOutLongMsg %d' % sent


class MIDIHDR(ctypes.Structure):
    pass


MIDIHDR._fields_ = [('lpData', ctypes.c_void_p), ('dwBufferLength', wintypes.DWORD),
                    ('dwBytesRecorded', wintypes.DWORD), ('dwUser', ctypes.c_void_p),
                    ('dwFlags', wintypes.DWORD), ('lpNext', ctypes.POINTER(MIDIHDR)),
                    ('reserved', ctypes.c_void_p), ('dwOffset', wintypes.DWORD),
                    ('dwReserved', ctypes.c_void_p * 8)]


def _names(count, caps_fn, struct):
    out = []
    for i in range(_w(count)):
        c = struct()
        _w(caps_fn, i, ctypes.byref(c), ctypes.sizeof(c))
        out.append(c.szPname)
    return out


class _InCaps(ctypes.Structure):
    _fields_ = [('wMid', wintypes.WORD), ('wPid', wintypes.WORD),
                ('vDriverVersion', wintypes.UINT), ('szPname', wintypes.WCHAR * 32),
                ('dwSupport', wintypes.DWORD)]


class _OutCaps(ctypes.Structure):
    _fields_ = [('wMid', wintypes.WORD), ('wPid', wintypes.WORD),
                ('vDriverVersion', wintypes.UINT), ('szPname', wintypes.WCHAR * 32),
                ('wTechnology', wintypes.WORD), ('wVoices', wintypes.WORD),
                ('wNotes', wintypes.WORD), ('wChannelMask', wintypes.WORD),
                ('dwSupport', wintypes.DWORD)]


def _pick(ports, names):
    """Ports whose name contains one of `names`; a port named exactly one wins."""
    exact = [k for k, n in enumerate(ports) if n.lower() in names]
    return exact or [k for k, n in enumerate(ports) if any(part in n.lower() for part in names)]


def find(name=None):
    """-> (input, output) device numbers. NAME is part of both port names, or
    'IN,OUT' to name them apart (an emulator's loopback ports)."""
    ins = _names('midiInGetNumDevs', 'midiInGetDevCapsW', _InCaps)
    outs = _names('midiOutGetNumDevs', 'midiOutGetDevCapsW', _OutCaps)
    if name and ',' in name:
        a, b = name.lower().split(',', 1)
        i, o = _pick(ins, (a.strip(),)), _pick(outs, (b.strip(),))
    else:
        names = (name.lower(),) if name else ('analog rytm', 'analog four')
        i, o = _pick(ins, names), _pick(outs, names)
    if len(i) != 1 or len(o) != 1:
        raise OSError('expected one %s MIDI port pair (ports: %s). Is it connected over USB and '
                      'switched on, with USB CONFIG set to USB MIDI or Overbridge? With both '
                      'units connected, pick one with --port NAME.'
                      % (name or 'Analog Rytm MKII or Analog Four MKII',
                         ', '.join(sorted(set(ins + outs))) or 'none'))
    return i[0], o[0]


class Port:
    def __new__(cls, name=None, *args, **kw):
        import midisock
        if midisock.is_address(name):           # an emulator over TCP: no MIDI ports
            return midisock.Port(name, short=kw.get('short', False), realtime=kw.get('realtime', False))
        return super().__new__(cls)

    def __init__(self, name=None, nbuf=16, size=65536, short=False, realtime=False):
        # a unit that hung on its restart blocks every winmm call to it: never open its port
        stallmark.refuse_if_stalled(name or '')
        i, o = find(name)
        # how it was opened, so analogrun's `reopen` can open the unit's port again after a restart
        self.opened_as = {'name': name, 'short': short, 'realtime': realtime}
        self.hin, self.hout = wintypes.HANDLE(), wintypes.HANDLE()
        # short=True: winmm hands short messages (MIM_DATA) only to a callback, so the input
        # is opened with one that keeps them for take_short(). SysEx still arrives in the
        # buffers below, polled as without it.
        self.keeps_short = short
        # realtime=True (with short): MIM_DATA real-time bytes F8-FF are kept too, one byte each
        self.keeps_realtime = short and realtime
        self.shorts = collections.deque(maxlen=20000)
        self._proc = MIDIINPROC(self._on_input) if short else None    # kept alive with the port
        self.bufs = []
        self._unfinished = []       # sends the driver had not finished with after 5 s
        opening = midiwatch.WATCHDOG.timeout * OPEN_FACTOR
        if short:
            r = _w('midiInOpen', ctypes.byref(self.hin), i, ctypes.cast(self._proc, ctypes.c_void_p),
                   0, CALLBACK_FUNCTION, timeout=opening)
        else:
            r = _w('midiInOpen', ctypes.byref(self.hin), i, 0, 0, CALLBACK_NULL, timeout=opening)
        if r:
            raise OSError('midiInOpen failed: %d (is another program using it?)' % r)
        try:
            r = _w('midiOutOpen', ctypes.byref(self.hout), o, 0, 0, CALLBACK_NULL, timeout=opening)
            if r:
                raise OSError('midiOutOpen failed: %d' % r)
            for _ in range(nbuf):
                mem = ctypes.create_string_buffer(size)
                h = MIDIHDR(lpData=ctypes.cast(mem, ctypes.c_void_p), dwBufferLength=size)
                _w('midiInPrepareHeader', self.hin, ctypes.byref(h), ctypes.sizeof(h))
                _w('midiInAddBuffer', self.hin, ctypes.byref(h), ctypes.sizeof(h))
                self.bufs.append((h, mem))
            _w('midiInStart', self.hin)
        except BaseException:
            self.close()
            raise
        if short:
            # Measured with loopMIDI on the PC: short messages sent within ~50 ms of the
            # start can be lost (18 of 20 fresh opens without a pause, none with 0.05 s).
            time.sleep(0.1)

    def _on_input(self, _handle, msg, _instance, p1, _p2):
        # The driver's thread: no winmm calls here, only keep the message.
        if msg == MIM_DATA:
            m = shortmsg.from_word(p1, self.keeps_realtime)
            if m:
                self.shorts.append(shortmsg.stamp(m))

    def take_short(self):
        """-> [(monotonic time, bytes)] of the short messages since the last call."""
        out = []
        while self.shorts:
            out.append(self.shorts.popleft())
        return out

    def send(self, data):
        """Send one SysEx message. A header that winmm would not prepare (seen on an A4 MKII,
        2026-12-09: midiOutLongMsg answered MIDIERR_UNPREPARED, 64, mid-run after hundreds of
        good sends, because midiOutPrepareHeader's result was never checked) sends nothing, so
        it is tried again, SEND_TRIES times in all with SEND_PAUSES between; each failed try is
        logged with both codes."""
        codes = []
        for attempt in range(SEND_TRIES):
            if attempt:
                time.sleep(SEND_PAUSES[min(attempt, len(SEND_PAUSES)) - 1])
            prep, sent = self._send_once(data)
            if prep == 0 and sent == 0:
                if codes:
                    sys.stderr.write('winmidi: SysEx sent on try %d after %s\n'
                                     % (attempt + 1, ', '.join(codes)))
                return
            codes.append(_codes(prep, sent))
            sys.stderr.write('winmidi: SysEx send try %d failed (%s), nothing sent\n'
                             % (attempt + 1, codes[-1]))
            if prep == MMSYSERR_INVALHANDLE or (prep == 0 and sent not in RETRY_SEND):
                break           # an error a second try would not fix (a port that went away)
        if prep:
            raise OSError('midiOutPrepareHeader failed: %d (%s)' % (prep, '; '.join(codes)))
        raise OSError('midiOutLongMsg failed: %d (%s)' % (sent, '; '.join(codes)))

    def _send_once(self, data):
        """-> (midiOutPrepareHeader's result, midiOutLongMsg's result or None if not called)."""
        mem = ctypes.create_string_buffer(bytes(data), len(data))
        h = MIDIHDR(lpData=ctypes.cast(mem, ctypes.c_void_p), dwBufferLength=len(data))
        self._sending = (h, mem)    # a hung or unfinished send may still use them
        prep = _w('midiOutPrepareHeader', self.hout, ctypes.byref(h), ctypes.sizeof(h))
        if prep:
            return prep, None
        r = _w('midiOutLongMsg', self.hout, ctypes.byref(h), ctypes.sizeof(h))
        if r:
            if r in RETRY_SEND:     # a fresh header is tried next: let this one go
                _w('midiOutUnprepareHeader', self.hout, ctypes.byref(h), ctypes.sizeof(h))
            return prep, r          # others (a stopped unit's 1) call nothing more, as before
        t = time.time()
        while not h.dwFlags & MHDR_DONE and time.time() - t < 5:
            time.sleep(0.001)
        u = _w('midiOutUnprepareHeader', self.hout, ctypes.byref(h), ctypes.sizeof(h))
        if u:
            # still playing after 5 s: the driver keeps the buffer, so it must stay alive
            self._unfinished.append((h, mem))
            sys.stderr.write('winmidi: SysEx of %d bytes not finished after 5 s '
                             '(midiOutUnprepareHeader %d); buffer kept\n' % (len(data), u))
        return 0, 0

    def send_short(self, *data):
        """A channel message (note, CC): up to three bytes."""
        word = sum(b << (8 * k) for k, b in enumerate(data))
        r = _w('midiOutShortMsg', self.hout, wintypes.DWORD(word))
        if r:
            raise OSError('midiOutShortMsg failed: %d' % r)

    def receive(self, seconds=1.0, until=None):
        """-> list of SysEx messages received within `seconds` (stops early
        once `until(msgs)` is true)."""
        msgs, end = [], time.time() + seconds
        while time.time() < end:
            for h, mem in self.bufs:
                if h.dwFlags & MHDR_DONE:
                    n = h.dwBytesRecorded
                    if n:
                        msgs.append(bytes(mem.raw[:n]))
                    h.dwBytesRecorded = 0
                    h.dwFlags &= ~MHDR_DONE
                    _w('midiInAddBuffer', self.hin, ctypes.byref(h), ctypes.sizeof(h))
            if until and until(msgs):
                break
            time.sleep(0.002)
        return msgs

    def abandon(self, reason='given up'):
        """Give the port up without a winmm call (close would call midiOutReset and
        midiOutClose, which can hang or fail on a port whose unit has stopped): the handles
        go to the process's end, which midiwatch.exit_if_stuck makes immediate. close() is
        then a no-op."""
        self.hin, self.hout = wintypes.HANDLE(), wintypes.HANDLE()
        midiwatch.abandon(reason)

    def close(self):
        # After a hung call every other one would hang behind it (or fail at once): leave the
        # handles to the process's end, which midiwatch.hard_exit makes immediate.
        hin, hout = self.hin, self.hout
        self.hin, self.hout = wintypes.HANDLE(), wintypes.HANDLE()
        if midiwatch.stuck():
            return
        if hin:
            _w('midiInStop', hin)
            _w('midiInReset', hin)
            for h, _mem in self.bufs:
                _w('midiInUnprepareHeader', hin, ctypes.byref(h), ctypes.sizeof(h))
            _w('midiInClose', hin)
        if hout:
            _w('midiOutReset', hout)
            _w('midiOutClose', hout)


if __name__ == '__main__':
    p = Port()
    try:
        p.send(bytes.fromhex('F07E7F0601F7'))       # universal Identity Request
        for m in p.receive(1.5):
            print(m.hex(' '))
    finally:
        p.close()
    midiwatch.exit_if_stuck(0)
