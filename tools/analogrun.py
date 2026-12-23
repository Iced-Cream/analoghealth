# SPDX-License-Identifier: GPL-2.0-or-later
"""One program on a unit's USB MIDI port: keys, screenshots, notes and CCs,
SysEx dumps and the data store, in one session, so a step can look at the
screen while a key is held. The Analog Rytm MKII by default; --port NAME
(before the command) picks another unit, e.g. --port "Analog Four", or
--port "IN,OUT" names the input and output ports apart (an emulator's
loopback ports: --port "a4-emu usb out,a4-emu usb in"). --din PORT, in the
same forms, names the MIDI interface cabled to the unit's DIN ports (or an
emulator's DIN MIDI over TCP) for send, capture, cc, nrpn, note, bend and
at with a trailing din. The
kit and pattern dump commands work on both units: the unit's product id (RPC
Ping) picks its SysEx device byte.

    python analogrun.py shot OUT.png [--scale N]       the screen now (stock OS too)
    python analogrun.py run SCRIPT [--out DIR]         steps from a file ('-' = stdin)
    python analogrun.py [--quiet] run PLAN             a test plan, one verdict (testplan.py)
    python analogrun.py --quiet [--log F] COMMAND ...  one line: ok, or what failed
    python analogrun.py do 'hold FUNC; shot f.png; release FUNC'
    python analogrun.py dump-capture OUT.syx [--kit N | --work-kit | --work-pattern | --keys SEQ | --request HEX] [--quiet S]
    python analogrun.py kit-roundtrip DIR --kit N      dump kit N, send it back, dump again
    python analogrun.py info                           product, OS version
    python analogrun.py active                         the active project's kit 1 name
    python analogrun.py data ls PATH
    python analogrun.py data get PATH OUT
    python analogrun.py data put PATH IN [--name NAME] --yes   replaces an item
    python analogrun.py data roundtrip PATH DIR [--to PATH2] [--name NAME] --yes
    python analogrun.py data clear PATH BACKUP --yes   empties an item (saves it first)

Steps (one per line or separated by ';'; '#' starts a comment):

    tap KEY [MS]          press and release (analoghealth build)
    tap-noreply KEY [MS]  press and release KEY where the unit may never answer (a key that
                          crashes the firmware): no answer is logged as "no answer
                          (expected)", not a failure; the key session is then given up
                          (a cancel is tried first, so no key stays held if the unit still
                          takes it), and later steps should be `try` readouts only
    try STEP...           a readout step (ping, dump, peek-set, stats, shot) that may get no
                          answer: a timeout is logged as "try: no answer: ..." and the run
                          goes on; it checks nothing (not an assertion)
    hold KEY [MS]         press; the firmware lets go after MS (default its maximum, 2 s);
                          key revision 5 holds up to 4 keys at once, each with its own MS
    release KEY
    keys SEQ              as analogusb.py keys: 'GLOBAL,DOWN,FUNC(YES)'; with key revision 5,
                          several holds: 'T5+FUNC(RECORD)' (pressed in order, let go in reverse);
                          a hold a pad follows waits 0.3 s first (PERF/SCNE + pad: a pad
                          sooner is a plain press; after `hold PERF` steps, wait 0.3 too)
    turn ENC DELTA [STEP] encoder turn, if the analoghealth build has them: DELTA raw
                          encoder counts, STEP of them per UI tick (20 a second); a
                          list menu needs many (docs/REMOTE-KEYS.md, TURN)
    pad PADS [VEL] [HOLD_MS] [raw=R] [pressure=V,V,..] [every=MS] [key=bridge|panel|none]
        [shots=FILE@MS,..]
                          Rytm pads struck as the panel strikes them (analoghealth 1.3):
                          PADS one name or several (BD,SD), VEL 1-127 (default 100) or the
                          raw force R, held HOLD_MS (default 100), pressure values every MS;
                          shots: screenshots while the pad is down, each MS after the strike
                          (one pad only; MS below HOLD_MS)
    padplay FILE.json [pads=BD,SD]  a pad performance logged with analogusb.py padcap, again
    shot FILE             screenshot: .png (4x) or .bin (raw framebuffer)
    expect-screen NAME [S]  stop unless the screen equals NAME.bin (in the plan's refs
                          folder), retrying for S seconds; a mismatch reports the differing
                          rows and columns and saves NAME-got.png and NAME-diff.png;
                          rows=A-B (anywhere after NAME) compares rows A..B only,
                          cols=A-B columns A..B only (a dialog whose box width follows
                          a name, say);
                          settle: a match must still hold 0.4 s later;
                          a match logs how long it waited, in ms, from the step's start
                          and from the end of the step before (a save's YES tap, say);
                          else-tap=KEY [tries=N]: on a mismatch tap KEY and check again,
                          N times at most (default 1, up to 4), before failing;
                          load-wait=S (default 60, 0 = off): a screen that still differs
                          when the time is up but shows the unit busy (the home title
                          row's spinner, a box with a striped bar such as INITIALIZING
                          PROJECT or WAIT) is polled up to S s more, unless the reference
                          shows it too; the log says how long a check waited for a load.
                          A screenshot the unit does not answer is no picture yet until
                          the time is up
    cc CH NUM VAL [din]   MIDI channel 1-16; din: into the unit's DIN MIDI input (--din),
                          not USB (the same for nrpn, note, bend and at)
    nrpn CH MSB LSB VAL [din]  VAL 0-16383 (CC 99, 98, 6, 38)
    note CH NOTE VEL [MS] [din]  note on, off after MS (default 100)
    bend CH VAL [din]     pitch bend, VAL -8192..8191 (0 = centre)
    at CH VAL [din]       channel aftertouch (pressure) 0-127
    at CH NOTE VAL [din]  polyphonic aftertouch of one note
    pc CH PROG [din]      program change 0-127
    spp BEATS             Song Position Pointer (F2 lsb msb), BEATS 0-16383 MIDI beats
                          (16th notes); USB only
    wait S
    stats                 one analoghealth CPU/DSP/heap line
    dump ADDR LEN FILE    DDR to a file (analoghealth)
    peek-set FILE ITEM..  several reads into one file, ITEM ADDR:LEN or [PTR]+OFF:LEN
                          (through the u32 at PTR); see peekset.py (analoghealth)
    peek-grown FILE A B C BASEPTR MAXBYTES  the blocks a heap bitmap gained: bits clear
                          in peek-set file A and set in B and C, the units around them
                          read (unit 0 at [BASEPTR]); see peekset.py (analoghealth)
    drive-put WAV PATH [gap=MS]  upload WAV (16-bit PCM, 48 kHz) to the +Drive file PATH in the
                          background over this port, MS ms between 8 KB blocks (default 50),
                          while the next steps run (driveput.py); the write policy's
                          check_sample_path is asked first; one at a time
    drive-put-wait S [completed|cut|error|any]  wait up to S seconds for it to end and fail
                          unless it ended so (default completed); still running after S:
                          stopped before its next block (cut). The steps' end stops one too.
    telos-read-loop NAME [every=MS]  TELOS READ (0x0B, Drive Loader protocol 2) of the loader's
                          file NAME (.build .status .store .units active, or a listed .elemod),
                          whole, again and again, MS ms apart (default 200), in the background
                          over this port while the next steps run (telosread.py); reads only
    telos-read-loop-stop [min=N] [max-gap=S]  stop it and report its whole reads, BUSY answers,
                          reads the file changed under, errors and the longest gap between
                          reads; fail on any READ error, on fewer than N whole reads (default
                          1), and on a gap over S seconds. The steps' end stops one too.
    send FILE.syx [din]   send the SysEx messages in a file (e.g. a saved dump); din: into
                          the unit's DIN MIDI input (--din), the write policy still asked
                          over USB
    capture FILE.syx S [any|none] [din]  listen S seconds, then save every SysEx the unit sent
                          since the last send (or since this step) to FILE, the session's
                          own RPC and diagnostics traffic left out; FILE is written even
                          when nothing came. any: stop unless something came; none: stop
                          if anything came. din: what came out of its DIN MIDI output
                          since the last send there, not USB
    capture FILE.txt S [any|none] short [nrpn=CH:MSB:LSB[:VAL]].. [cc=CH:NUM[:VAL]].. [din]
                          the same for short messages instead of SysEx: notes, CCs and
                          NRPNs (no clock or other real time), saved as text with the
                          NRPNs they carry decoded; each nrpn=/cc= (which imply short)
                          stops the run unless such a message came (VAL: the NRPN's
                          value, CC 6 << 7 | CC 38 when a CC 38 follows, else CC 6).
                          The ports are opened to keep short messages only when a step
                          asks for them, so SysEx-only runs read them as before
    capture FILE.txt S [any|none] short realtime[=noclock] [rt=XX].. [din]
                          the same, keeping real-time bytes too (F8 clock, FA start,
                          FB continue, FC stop, FE, FF), one per line; realtime=noclock
                          keeps all of them but clock F8; each rt=XX (hex F8-FF, implies
                          short and realtime) stops the run unless that byte came. The
                          ports keep real-time bytes only when a step asks for them
    ping                  the unit's product, name and OS version (RPC Ping, read-only)
    save-project N NAME SEQ  key-driven SAVE PROJECT into slot N (keys SEQ, ending on the
                          save), checked, then renamed NAME; slot N must be empty (a
                          write policy's before_save_project may empty it)
    save-kit SEQ          key-driven kit save (keys SEQ), checked
    say TEXT              print TEXT
    listen TEXT           the person listens for TEXT: the run sends nothing until they
                          have finished (Enter; or, with ANALOGRUN_LISTEN_FILE set, until
                          the host removes that file); skipped in emulator plans

Kit dumps: the OS answers a dump request

    F0 00 20 3C <dev> 00 <id> 01 01 <number> 00 00 00 05 F7

(<dev> 07 on the Analog Rytm MKII, 06 on the Analog Four MKII) with the
object as a dump (<id> - 0x10): 62 a saved kit 0-127 (--kit N), 68 the kit
being edited (--work-kit), 6A the pattern being edited (--work-pattern); the
number is not used for the last two. Both units store a kit dump they receive
in the slot the dump names at any time, and reload it when that slot is the
active kit, so a round trip needs no menu on the unit. A kit's name is bytes
4-19 of the unpacked dump on both.

A local write policy (writepolicy.py), if one is installed on this computer,
is asked before every write, rename, clear, dump sent and key-driven save, and
can refuse it (exit 2). Without one the runner writes wherever it is told.

Key steps open a analoghealth key session on first use and close it (releasing
any synthetic key) at the end; everything else works on a stock OS. Each
command here is the only user of the port while it runs: close Transfer,
Overbridge's MIDI, screendump and analogusb.py first.

On Windows every MIDI call has a time limit (ANALOGRUN_WINMM_TIMEOUT seconds,
default 10, twice that to open a port; midiwatch.py): a call stuck in the
Windows MIDI service ends the run with exit 4 instead of hanging it.
"""
import argparse
import json
import os
import shlex
import struct
import sys
import threading
import time

import elkrpc
import shortmsg
import testplan
import unitdata
import writepolicy
from analogusb import Diag, PEEK_RANGES, RemoteKeys, decode_stats, key_sequence, peek, play_sequence, req_stats, pad_caps
import peekset
import analogpads

ELEKTRON = bytes([0xF0, 0x00, 0x20, 0x3C])
KIT_REQUEST, WORK_KIT_REQUEST, WORK_PATTERN_REQUEST = 0x62, 0x68, 0x6A
RYTM, FOUR = 0x07, 0x06
# RPC Ping product id -> dump device byte. By id, not name: the A4 MKII OS
# answers "Analog Four" on a unit but "Analog Keys" in the emulator.
DUMP_DEVICES = {0x10: RYTM, 0x0E: FOUR}       # Analog Rytm MKII, Analog Four MKII


def readable(addr, length):
    """Inside one of analoghealth's peek ranges (DDR, the SRAM)."""
    return any(lo <= addr and addr + length <= hi for lo, hi in PEEK_RANGES)


def dump_device(pid, name=''):
    """The SysEx device byte of a unit's dumps, from its RPC Ping reply."""
    if pid not in DUMP_DEVICES:
        raise ValueError('no kit/pattern dumps known for %s (product id 0x%02X): Analog Rytm '
                         'MKII or Analog Four MKII only' % (name or 'this unit', pid))
    return DUMP_DEVICES[pid]


def dump_request(kind, number=0, device=RYTM):
    """A dump request: the object comes back as dump id kind - 0x10."""
    if not 0 <= number < 128:
        raise ValueError('number 0..127')
    return bytes([0xF0, 0x00, 0x20, 0x3C, device, 0x00, kind, 0x01, 0x01, number,
                  0x00, 0x00, 0x00, 0x05, 0xF7])


# the steps `try` may wrap: readouts only, which change nothing on the unit
TRY_OPS = ('ping', 'dump', 'peek-set', 'stats', 'shot')


def channel(ch):
    """MIDI channel 1-16 -> the status nibble 0-15."""
    if not 1 <= ch <= 16:
        raise ValueError('MIDI channel 1..16, not %d' % ch)
    return ch - 1


def data7(v):
    if not 0 <= v <= 127:
        raise ValueError('MIDI data byte 0..127, not %d' % v)
    return v


def spp_beats(a):
    """An spp step's words after spp -> BEATS: one integer 0..16383 (as int(x, 0) reads it).
    USB only: no trailing din."""
    if len(a) != 1:
        raise ValueError('spp BEATS: one number 0..16383 (USB only), not %r' % ' '.join(a))
    try:
        beats = int(a[0], 0)
    except ValueError:
        raise ValueError('spp BEATS: an integer 0..16383, not %r' % a[0]) from None
    if not 0 <= beats <= 16383:
        raise ValueError('spp BEATS: 0..16383, not %d' % beats)
    return beats


class Tap:
    """The Port, keeping every SysEx that arrives so a dump sent while another
    request waits for its reply is not lost."""

    def __init__(self, port):
        self.port = port
        self.seen = []
        self.since = None                # a list while a capture step is listening
        self.since_short = None          # the same for short messages (a port opened short)
        # While a drive-put uploads in the background (shared > 0), two threads use the port:
        # one reads it at a time (_pull), what arrives goes to seen for both, and each thread's
        # receive returns what arrived since that thread's last send or receive (_cursor).
        self.shared = 0
        self._lock = threading.RLock()
        self._pull = threading.Lock()
        self._send = threading.Lock()
        self._cursor = {}

    def share(self, on):
        with self._lock:
            self.shared += 1 if on else -1
            if self.shared == 0:
                self._cursor.clear()

    @property
    def short(self):
        return bool(getattr(self.port, 'keeps_short', False))

    def listen(self):
        """Keep what arrives from now on for the next capture step."""
        self.since = []
        self.listen_short()

    def listen_short(self):
        if self.short:
            self.port.take_short()               # what came before this is not kept
            self.since_short = []

    def send(self, data):
        if self.shared:
            with self._lock:
                self._cursor[threading.get_ident()] = len(self.seen)
        with self._send:
            self.port.send(data)

    def send_short(self, *data):
        with self._send:
            self.port.send_short(*data)

    def receive(self, seconds=1.0, until=None):
        if self.shared:
            return self._receive_shared(seconds, until)
        msgs = self.port.receive(seconds, until)
        self.seen.extend(msgs)
        if self.since is not None:
            self.since.extend(msgs)
        if self.short:
            shorts = self.port.take_short()
            if self.since_short is not None:
                self.since_short.extend(shorts)
        return msgs

    def _receive_shared(self, seconds, until):
        """receive while another thread uses the port too: short reads, one thread at a time,
        everything kept in seen; -> what arrived since this thread's last send or receive."""
        tid = threading.get_ident()
        end = time.monotonic() + seconds
        with self._lock:
            cur = self._cursor.get(tid, len(self.seen))
        while True:
            with self._pull:
                got = self.port.receive(min(0.02, max(end - time.monotonic(), 0)))
                shorts = self.port.take_short() if self.short else []
            with self._lock:
                self.seen.extend(got)
                if self.since is not None:
                    self.since.extend(got)
                if self.since_short is not None:
                    self.since_short.extend(shorts)
                msgs = self.seen[cur:]
            if until is not None and until(msgs):
                break
            if time.monotonic() >= end:
                break
            if not got:
                time.sleep(0.002)
        with self._lock:
            self._cursor[tid] = cur + len(msgs)
        return msgs


OUT = None                       # --quiet points this at a log (None: stdout)
LOAD_WAIT_S = 60                 # expect-screen's default load-wait=S (screen_busy)
LOAD_GRACE_S = 2.0               # its time to finish drawing after the last busy picture, at least


def say(*args, **kw):
    kw.setdefault('flush', True)
    print(*args, file=OUT or sys.stdout, **kw)


def screen_diff(got, want, w=128, h=64, rows=None, cols=None):
    """Two framebuffers -> (differing pixels as (y, x), a short text report); `rows`
    (first, last) compares only those rows, `cols` (first, last) only those columns."""
    g, r = elkrpc.Screen(w, h, got).rows(), elkrpc.Screen(w, h, want).rows()
    first, last = rows or (0, h - 1)
    left, right = cols or (0, w - 1)
    diff = [(y, x) for y in range(first, last + 1) for x in range(left, right + 1) if g[y][x] != r[y][x]]
    if not diff:
        return diff, 'identical'
    ys, xs = [d[0] for d in diff], [d[1] for d in diff]
    y0, y1, x0, x1 = min(ys), max(ys), min(xs), max(xs)
    within = (['rows %d-%d' % rows] if rows else []) + (['columns %d-%d' % cols] if cols else [])
    text = '%d pixels differ in rows %d-%d, columns %d-%d%s' % (
        len(diff), y0, y1, x0, x1, ' (comparing %s)' % ', '.join(within) if within else '')
    if y1 - y0 < 12 and x1 - x0 < 64:          # small enough to show: + lit only now, - only before
        art = []
        for y in range(y0, y1 + 1):
            art.append(''.join('+' if g[y][x] and not r[y][x] else '-' if r[y][x] and not g[y][x]
                               else '#' if g[y][x] else '.' for x in range(x0, x1 + 1)))
        text += '\n    ' + '\n    '.join(art)
    return diff, text


def _home_title(g):
    """The home view's title row (rows 0-8 lit from column 0 to 69, the kit name in dark
    text, column 70 a dark divider before the BPM box), on the Rytm MKII and the A4 MKII."""
    return (len(g) >= 9 and len(g[0]) > 70 and all(g[y][x] for y in (0, 1, 7, 8) for x in range(70))
            and not any(g[y][70] for y in range(9)))


def _spinner(g):
    """The busy spinner in the home title row: dark pixels in columns 63-68, rows 2-6, with
    the title's lit background on both sides (columns 61-62 and 69), so kit-name text running
    into the spot does not count."""
    if not _home_title(g):
        return False
    rows = range(2, 7)
    return (any(not g[y][x] for y in rows for x in range(63, 69))
            and all(g[y][x] for y in rows for x in (61, 62, 69)))


def _striped_bar(g):
    """A progress bar of moving diagonal stripes (INITIALIZING PROJECT, WAIT): a lit top and
    bottom border, and between them five rows of 3 lit, 3 dark, each row one column to the
    right of the row above. -> its (row, first column, last column), or None."""
    h, w = len(g), len(g[0]) if g else 0
    for y in range(h - 6):
        row, x = g[y], 0
        while x < w:
            if not row[x]:
                x += 1
                continue
            x0 = x
            while x < w and row[x]:
                x += 1
            x1 = x - 1
            if x1 - x0 < 30 or not all(g[y + 6][i] for i in range(x0, x1 + 1)):
                continue
            a, b = x0 + 4, x1 - 10          # inside the end caps, room for one period and the shift
            inner = range(y + 1, y + 6)
            # each row: 3 of every 6 lit, in one run (two edges in 6 columns, not a dither),
            # repeating every 6 columns, and one column further right on the next row
            if (all(sum(g[r][a:a + 6]) == 3 for r in inner)
                    and all(sum(g[r][i] != g[r][i + 1] for i in range(a, a + 6)) == 2 for r in inner)
                    and all(g[r][i] == g[r][i + 6] for r in inner for i in range(a, b))
                    and all(g[r + 1][i + 1] == g[r][i] for r in inner[:-1] for i in range(a, b))):
                return y, x0, x1
    return None


def screen_busy(screen):
    """What shows the unit busy on a Screen: 'spinner' (the home title row's busy icon,
    shown while a background job such as a project load or save runs; the Rytm MKII and the
    A4 MKII draw the same one), 'loading box' (a striped bar: INITIALIZING PROJECT, WAIT,
    LOADING '...', OVERBRIDGE SYNC, ERASING FLASH), or None. A unit loads in seconds where
    the emulator loads at once, so a check made too early sees these."""
    if screen is None:
        return None
    g = screen.rows()
    if _spinner(g):
        return 'spinner'
    if _striped_bar(g):
        return 'loading box'
    return None


def ours(m):
    """The session's own traffic: RPC (elkrpc) or analoghealth's diagnostics channel."""
    return m.startswith(elkrpc.HEADER) or (m.startswith(ELEKTRON) and m[4:6] == b'\x7d\x00')


def pad_shots(text, hold_ms, pads):
    """`shots=FILE@MS,FILE@MS` of a pad step -> [(ms, file)] in time order: screenshots
    while the pad is down, so each MS must fall before the release at HOLD_MS. One pad
    per step (several pads play one after another, each with its own timing)."""
    if not text:
        return []
    if pads != 1:
        raise ValueError('shots= needs a single pad')
    out = []
    for item in text.split(','):
        name, at, ms = item.rpartition('@')
        if not at or not name or not ms.isdigit():
            raise ValueError('shots=FILE@MS,.. (e.g. shots=press.png@500)')
        if not 0 <= int(ms) < hold_ms:
            raise ValueError('shot %s at %s ms: the pad is let go at %d ms' % (name, ms, hold_ms))
        out.append((int(ms), name))
    return sorted(out)


def is_dump(m):
    """Elektron SysEx that is neither the RPC channel nor analoghealth's."""
    return m.startswith(ELEKTRON) and not m.startswith(elkrpc.HEADER) and m[4:6] != b'\x7d\x00'


class Session:
    def __init__(self, port, out='.', din=None):
        self.port = Tap(port)
        self.din = Tap(din) if din is not None else None     # the DIN MIDI port (--din)
        if din is not None and hasattr(din, 'resolve') and din.device is None:
            din.device = self.device                     # a LazyDin probes for this unit's byte
        self.rpc = elkrpc.Rpc(self.port)
        self.diag = Diag(self.port)
        self.out = out
        self.refs = None                 # folder of reference screens (.bin)
        self.record_refs = False         # expect-screen saves the screen as the reference
        self._keys = None
        self._device = None
        self.port_gone = None            # why the port was given up after a tap-noreply (port_lost)
        self.upload = None               # the drive-put running in the background (driveput.Upload)
        self.readloop = None             # the telos-read-loop running in the background (telosread.Loop)
        self.step_end = None             # when the last step ended (time.monotonic)
        self.screen_waits = []           # each expect-screen match: (ref, ms waited, ms since the step before)

    def device(self):
        """This unit's SysEx device byte (from RPC Ping on its USB port, once)."""
        if self._device is None:
            self._device = dump_device(*self.rpc.ping())
        return self._device

    def dump_request(self, kind, number=0):
        """A dump request in this unit's SysEx (its device byte from RPC Ping, once)."""
        return dump_request(kind, number, self.device())

    @property
    def keys(self):
        if self._keys is None:
            self._keys = RemoteKeys(self.diag)
        return self._keys

    def close(self):
        self.end_upload()
        self.end_readloop()
        if self.port_gone:
            return                       # nothing more goes to a port that was given up
        if self._keys is not None:
            self._keys.cancel()
            self._keys = None

    def end_upload(self, wait=3.0):
        """A drive-put still running when the steps end: stopped before its next block, and
        reported; the port is then the plan's alone again."""
        up, self.upload = self.upload, None
        if up is None:
            return
        if up.is_alive():
            up.stopping.set()
            up.join(wait)
        self.port.share(False)
        say('  %s (at the end of the steps)' % up.line())

    def end_readloop(self):
        """A telos-read-loop still running when the steps end (a failed step, or no stop step):
        stopped and reported, not judged; the port is then the plan's alone again."""
        lp, self.readloop = self.readloop, None
        if lp is None:
            return
        lp.stop()
        self.port.share(False)
        say('  %s (stopped at the end of the steps, not judged)' % lp.line())

    def telos_read_loop(self, a):
        """telos-read-loop NAME [every=MS]: whole TELOS READs of NAME in the background."""
        import telosread
        opts = dict(w.split('=', 1) for w in a if '=' in w)
        a = [w for w in a if '=' not in w]
        if len(a) != 1 or set(opts) - {'every'}:
            raise ValueError('telos-read-loop NAME [every=MS]')
        if self.readloop is not None:
            raise ValueError('telos-read-loop: one at a time (telos-read-loop-stop ends the one before)')
        if self.upload is not None:
            raise ValueError('telos-read-loop: a drive-put runs; drive-put-wait first')
        if self.port_gone:
            raise ValueError('telos-read-loop: the port was given up (%s)' % self.port_gone)
        every = int(opts.get('every', '200'), 0) / 1000.0
        if not 0 <= every <= 10:
            raise ValueError('telos-read-loop every=MS: 0..10000')
        lp = telosread.Loop(self.port, a[0], every=every)
        self.port.share(True)
        self.readloop = lp
        lp.start()
        say('  telos-read-loop %s: whole READs %d ms apart, in the background' % (a[0], int(every * 1000)))

    def telos_read_loop_stop(self, a):
        """telos-read-loop-stop [min=N] [max-gap=S]: stop the loop, report it and judge it."""
        opts = dict(w.split('=', 1) for w in a if '=' in w)
        if [w for w in a if '=' not in w] or set(opts) - {'min', 'max-gap'}:
            raise ValueError('telos-read-loop-stop [min=N] [max-gap=S]')
        least = int(opts.get('min', '1'), 0)
        gap = float(opts['max-gap']) if 'max-gap' in opts else None
        if least < 1:
            raise ValueError('telos-read-loop-stop min=N: N at least 1')
        lp, self.readloop = self.readloop, None
        if lp is None:
            raise ValueError('telos-read-loop-stop: no telos-read-loop is running')
        lp.stop()
        self.port.share(False)
        say('  ' + lp.line())
        why = lp.verdict(least, gap)
        if why:
            raise AssertionError('telos-read-loop %s: %s' % (lp.name, why))

    def port_lost(self, err):
        """After the key that stops the unit, the MIDI driver failed (e.g. Windows'
        "midiOutLongMsg failed: 1", an OSError from winmidi) or a winmm call hung: the port is
        given up. The key session is dropped unsent, later try steps send nothing, and the port's
        handles go to the process's end (winmidi's abandon), so closing waits on nothing."""
        if self.port_gone:
            return
        self.port_gone = '%s: %s' % (type(err).__name__, err)
        self._keys = None
        abandon = getattr(self.port.port, 'abandon', None)
        if abandon is not None:
            abandon(self.port_gone)
        say('  the USB MIDI port is given up (%s): later steps send nothing to it' % self.port_gone)

    def reopen(self, seconds=30.0):
        """`reopen [SECONDS]`: after a restart the unit leaves USB and comes back, and Windows'
        handles to its old port then fail (hardware A4 2026-12-03, run r-f4be47: "midiOutLongMsg
        failed: 64" on the ping after a LOAD PROJECT MODS YES restart). The old port is given up,
        the unit's port opened again by the name it was opened with (retried while it is away),
        and pinged until it answers, up to SECONDS. A port without opened_as (the emulator's TCP
        port, which a restart does not break) is kept: there only the ping loop runs."""
        self.end_upload()
        old = self.port.port
        how = getattr(old, 'opened_as', None)
        end = time.monotonic() + seconds
        cur, opens, last = old, 0, None
        if how is not None:
            abandon = getattr(old, 'abandon', None)
            if abandon is not None:
                abandon('reopen: the unit restarted')
            cur = None
        while True:
            try:
                if cur is None:
                    cur = open_port(how['name'], short=how['short'], realtime=how['realtime'])
                    opens += 1
                    self.port.port = cur
                pid, name = self.rpc.ping()
                break
            except TimeoutError as e:        # the port is there, the unit not answering yet
                last = e
            except OSError as e:             # away, or a handle that failed: open it again
                last = e
                if how is not None and cur is not None:
                    cur.abandon('reopen: %s' % e)
                    cur = None
            if time.monotonic() >= end:
                raise TimeoutError('reopen: no answer within %g s (%s: %s)'
                                   % (seconds, type(last).__name__, last))
            time.sleep(0.25)
        self._keys = None                    # the unit's key session ended with the restart
        self._device = None
        self.port_gone = None
        say('  reopen: port opened %d time(s); ping: product 0x%02X %r, OS %s'
            % (opens, pid, name, self.rpc.version()))

    def path(self, name):
        return name if os.path.isabs(name) else os.path.join(self.out, name)

    def leg(self, a, least):
        """A send/capture step's words -> (its Tap, the words without a trailing din)."""
        if len(a) > least and a[-1].lower() == 'din':
            if self.din is None:
                raise ValueError('din: no DIN MIDI port (give --din PORT)')
            return self.din, a[:-1]
        return self.port, a

    # --- steps ----------------------------------------------------------------

    def shot(self, name, scale=4):
        screen = self.rpc.screenshot()
        with open(self.path(name), 'wb') as fh:
            fh.write(screen.pixels if name.endswith('.bin') else screen.png(scale))
        return screen

    def shots_during(self, shots):
        """A `between` for RemoteKeys.pads: each (ms, file) shot once the script has been
        running that long; the line says when it was really taken."""
        left = list(shots)

        def between(ms):
            while left and ms >= left[0][0]:
                at, name = left.pop(0)
                s = self.shot(name)
                say('  %s: %dx%d, %d lit, at %.0f ms (asked %d)' % (name, s.w, s.h, s.lit(), ms, at))
        return between

    def cc(self, ch, num, val, tap=None):
        (tap or self.port).send_short(0xB0 | channel(ch), data7(num), data7(val))

    def nrpn(self, ch, msb, lsb, val, tap=None):
        if not 0 <= val < 16384:
            raise ValueError('NRPN value 0..16383, not %d' % val)
        for n, v in ((99, msb), (98, lsb), (6, val >> 7), (38, val & 0x7F)):
            self.cc(ch, n, v, tap)

    def note(self, ch, note, vel, ms=100, tap=None):
        tap = tap or self.port
        tap.send_short(0x90 | channel(ch), data7(note), data7(vel))
        time.sleep(ms / 1000)
        tap.send_short(0x80 | channel(ch), data7(note), 0)

    def bend(self, ch, val, tap=None):
        if not -8192 <= val <= 8191:
            raise ValueError('pitch bend -8192..8191, not %d' % val)
        v = val + 8192
        (tap or self.port).send_short(0xE0 | channel(ch), v & 0x7F, v >> 7)

    def aftertouch(self, ch, *a, tap=None):
        """at CH VAL (channel pressure) or at CH NOTE VAL (polyphonic)."""
        tap = tap or self.port
        if len(a) == 1:
            tap.send_short(0xD0 | channel(ch), data7(a[0]))
        elif len(a) == 2:
            tap.send_short(0xA0 | channel(ch), data7(a[0]), data7(a[1]))
        else:
            raise ValueError('at CH VAL or at CH NOTE VAL')

    def program(self, ch, prog, tap=None):
        """pc CH PROG: a program change (two bytes)."""
        (tap or self.port).send_short(0xC0 | channel(ch), data7(prog))

    def spp(self, beats, tap=None):
        """spp BEATS: a Song Position Pointer, F2 lsb msb (BEATS in MIDI beats, 16th notes)."""
        if not 0 <= beats <= 16383:
            raise ValueError('spp BEATS: 0..16383, not %d' % beats)
        (tap or self.port).send_short(0xF2, beats & 0x7F, (beats >> 7) & 0x7F)

    def short_leg(self, a):
        """A cc/nrpn/note/bend/at/pc step's words -> (its Tap, the numbers). A trailing din
        sends into the unit's DIN MIDI input (--din) instead of USB."""
        if a and a[-1].lower() == 'din':
            if self.din is None:
                raise ValueError('din: no DIN MIDI port (give --din PORT)')
            return self.din, [int(x, 0) for x in a[:-1]]
        return self.port, [int(x, 0) for x in a]

    def drive_put(self, a):
        """drive-put WAV PATH [gap=MS]: start uploading WAV (16-bit, 48 kHz) to the +Drive file
        PATH in the background, over this port, MS apart between blocks (default 50); the next
        steps run meanwhile. The write policy's check_sample_path is asked first."""
        import driveput
        opts = dict(w.split('=', 1) for w in a if '=' in w)
        a = [w for w in a if '=' not in w]
        if len(a) != 2 or set(opts) - {'gap'}:
            raise ValueError('drive-put WAV PATH [gap=MS]')
        if self.upload is not None:
            raise ValueError('drive-put: one upload at a time (drive-put-wait ends the one before)')
        if self.port_gone:
            raise ValueError('drive-put: the port was given up (%s)' % self.port_gone)
        driveput.check_path(a[1])
        body = driveput.body_of(self.path(a[0]))
        gap = int(opts.get('gap', '50'), 0) / 1000.0
        up = driveput.Upload(self.port, body, a[1], gap=gap)
        self.port.share(True)
        self.upload = up
        up.start()
        say('  drive-put %s: %d bytes in %d blocks, %d ms apart, in the background'
            % (a[1], len(body), up.blocks, int(gap * 1000)))

    def drive_put_wait(self, a):
        """drive-put-wait S [completed|cut|error|any]: wait up to S seconds for the drive-put
        to end and report its outcome; fail unless it is the one named (default completed).
        Still running after S: cut short (stopped before its next block); that fails unless
        cut or any was named."""
        import driveput
        if not 1 <= len(a) <= 2:
            raise ValueError('drive-put-wait S [completed|cut|error|any]')
        want = a[1].lower() if len(a) > 1 else 'completed'
        if want not in driveput.OUTCOMES + ('any',):
            raise ValueError('drive-put-wait: the outcome is completed, cut, error or any')
        up = self.upload
        if up is None:
            raise ValueError('drive-put-wait: no drive-put is running')
        up.join(float(a[0]))
        if up.is_alive():
            up.stopping.set()
            up.join(max(up.timeout, 3.0) + 1)
            if up.is_alive() or not up.outcome:
                up.outcome, up.why = 'cut', up.why or 'still running after %s s' % a[0]
        self.upload = None
        self.port.share(False)
        say('  ' + up.line())
        if want != 'any' and up.outcome != want:
            raise AssertionError('drive-put ended %s, not %s (%s)' % (up.outcome, want, up.why or 'no reason'))

    def key_steps(self, text):
        play_sequence(self.keys, key_sequence(text))

    def tap_noreply(self, key, ms=None):
        """tap-noreply KEY [MS]: a tap the unit may never answer (a key that stops the firmware).
        The tap is one request (the firmware presses and lets go itself), so a unit that takes it
        holds nothing afterwards. No answer is expected, not a failure: a cancel is then tried
        (so no key stays held if the unit still answers), and the key session is given up, so
        closing the session does not wait on a unit that no longer answers."""
        if self.port_gone:
            raise RuntimeError('tap-noreply %s: the port was given up (%s)' % (key, self.port_gone))
        try:
            self.keys.tap(key, ms)
        except TimeoutError as e:
            say('  tap-noreply %s: no answer (expected): %s' % (key, e))
            keys, self._keys = self._keys, None
            if keys is not None:
                try:
                    keys.cancel()
                    say('  tap-noreply: key session cancelled, no key held')
                except (TimeoutError, ValueError, RuntimeError) as e:
                    say('  tap-noreply: key session not cancelled (no answer): %s' % e)
                except OSError as e:     # the driver failed on the cancel (see below)
                    say('  tap-noreply: key session not cancelled (MIDI driver error): %s' % e)
                    self.port_lost(e)
            return
        except OSError as e:
            # A MIDI driver error after the key (T290: "midiOutLongMsg failed: 1" on the unit,
            # then midiOutClose hung) or a hung winmm call (midiwatch.Stuck): no answer as well.
            say('  tap-noreply %s: no answer (expected; MIDI driver error): %s' % (key, e))
            self.port_lost(e)
            return
        say('  tap-noreply %s: the unit answered (the tap completed)' % key)

    def step(self, line):
        try:
            self._step(line)
        finally:
            self.step_end = time.monotonic()    # expect-screen times its wait from here too

    def _step(self, line):
        words = shlex.split(line, comments=True)
        if not words:
            return
        op, a = words[0].lower(), words[1:]
        num = lambda s: int(s, 0)
        if op == 'tap':
            self.keys.tap(a[0], num(a[1]) if len(a) > 1 else None)
        elif op == 'tap-noreply':
            if not 1 <= len(a) <= 2:
                raise ValueError('tap-noreply KEY [MS]')
            self.tap_noreply(a[0], num(a[1]) if len(a) > 1 else None)
        elif op == 'try':
            if not a:
                raise ValueError('try STEP...: a readout step (%s)' % ', '.join(TRY_OPS))
            if a[0].lower() not in TRY_OPS:
                raise ValueError('try %s: try runs a readout step only (%s)' % (a[0], ', '.join(TRY_OPS)))
            if self.port_gone:
                say('  try: no answer: %s (not sent: the port was given up: %s)'
                    % (shlex.join(a), self.port_gone))
                return
            try:
                self.step(shlex.join(a))
            except TimeoutError as e:
                say('  try: no answer: %s (%s)' % (shlex.join(a), e))
            except OSError as e:         # a MIDI driver error or a hung call: the same, and the port goes
                say('  try: no answer: %s (MIDI driver error: %s)' % (shlex.join(a), e))
                self.port_lost(e)
        elif op == 'drive-put':
            self.drive_put(a)
        elif op == 'drive-put-wait':
            self.drive_put_wait(a)
        elif op == 'telos-read-loop':
            self.telos_read_loop(a)
        elif op == 'telos-read-loop-stop':
            self.telos_read_loop_stop(a)
        elif op == 'hold':
            self.keys.press(a[0], num(a[1]) if len(a) > 1 else None)
        elif op == 'release':
            self.keys.release(a[0])
        elif op == 'keys':
            self.key_steps(' '.join(a))
        elif op == 'turn':
            if not hasattr(self.keys, 'turn'):
                raise ValueError('this analogusb.py has no encoder turns')
            self.keys.turn(a[0].upper(), num(a[1]), num(a[2]) if len(a) > 2 else 1)
        elif op == 'pad':
            opts = dict(w.split('=', 1) for w in a[1:] if '=' in w)
            a = [w for w in a if '=' not in w]
            if set(opts) - {'raw', 'pressure', 'every', 'key', 'shots'} or not 1 <= len(a) <= 3:
                raise ValueError('pad PADS [VEL] [HOLD_MS] [raw=R] [pressure=V,..] [every=MS] [key=..]'
                                 ' [shots=FILE@MS,..]')
            shots = pad_shots(opts.get('shots'), num(a[2]) if len(a) > 2 else 100,
                              len(a[0].split(',')))
            threshold = pad_caps(self.diag)['threshold']
            raw = (num(opts['raw']) if 'raw' in opts
                   else analogpads.raw_for(num(a[1]) if len(a) > 1 else 100, threshold))
            key = opts.get('key', 'bridge')
            if key not in ('bridge', 'panel', 'none'):
                raise ValueError('key=bridge, panel or none')
            pressure = [num(v) for v in opts['pressure'].split(',')] if 'pressure' in opts else []
            for name in a[0].upper().split(','):
                self.keys.pads(analogpads.hit(name, raw, num(a[2]) if len(a) > 2 else 100, pressure,
                                              num(opts.get('every', '10')),
                                              None if key == 'none' else key),
                               between=self.shots_during(shots) if shots else None)
                say('  %s struck: raw %d, velocity %d' % (name, raw, analogpads.velocity(raw, threshold)))
        elif op == 'padplay':
            which = [w[5:].upper().split(',') for w in a[1:] if w.startswith('pads=')]
            entries, _ = analogpads.load(self.path(a[0]))
            chained = pad_caps(self.diag)['queue'] > 0       # PAD NEXT: the take's own timing
            plan = analogpads.replay_plan(analogpads.messages(entries), which[0] if which else None,
                                          carry=chained)
            if not plan:
                raise ValueError('%s holds no pad messages' % a[0])
            if chained:
                self.keys.pad_chain(plan)
            else:
                for _, script in plan:
                    self.keys.pads(script)
            say('  played %d pad events' % sum(len(s) for _, s in plan))
        elif op == 'shot':
            s = self.shot(a[0])
            say('  %s: %dx%d, %d lit' % (a[0], s.w, s.h, s.lit()))
        elif op == 'expect-screen':
            # expect-screen NAME[.bin] [WAIT_S] [rows=A-B] [cols=A-B]: compare with the reference (refs
            # folder if set), retrying for up to WAIT_S while the screen settles; rows=A-B
            # compares only rows A..B (a test build's own drawing elsewhere, say, that
            # depends on timing), and the failure report and diff picture cover only those;
            # cols=A-B likewise compares only columns A..B (127 at most).
            # `settle` (testplan adds it when it folds a wait into the check): a match counts
            # only when the screen still matches 0.4 s later.
            # else-tap=KEY [tries=N] (default 1): when the screen does not match (after the retries), tap
            # KEY, wait 0.8 s and check again, at most N times; then fail as usual. For a page key that
            # reopens a remembered subpage and toggles while on it (the Rytm's TRIG: page 1 / EUCLIDEAN).
            # load-wait=S (default LOAD_WAIT_S, 0 = off): when the time is up, the screen still
            # differs and shows the unit busy (screen_busy: the title row's spinner, a box with a
            # striped bar) while the reference does not, keep polling for up to S seconds more;
            # once the unit is no longer busy the check gets its own wait again (within S), for a
            # screen still being drawn. It only ever waits longer: the comparison is unchanged.
            # A screenshot the unit does not answer counts as no picture yet until the time is up.
            settle = 'settle' in a[1:]
            a = [w for w in a if w != 'settle']
            given = [w for w in a[1:] if w.startswith('load-wait=')]
            a = [w for w in a if not w.startswith('load-wait=')]
            try:
                load_wait = float(given[0][10:]) if given else LOAD_WAIT_S
                assert 0 <= load_wait <= 600
            except (ValueError, AssertionError):
                raise ValueError('load-wait=S with 0 <= S <= 600, not %r' % given[0])
            else_tap = [w[9:] for w in a[1:] if w.startswith('else-tap=')]
            tries = [w[6:] for w in a[1:] if w.startswith('tries=')]
            if tries and not else_tap:
                raise ValueError('tries= goes with else-tap=KEY')
            tries = int(tries[0]) if tries else 1
            if else_tap and not 1 <= tries <= 4:
                raise ValueError('tries=N with 1 <= N <= 4, not %d' % tries)
            a = [w for w in a if not w.startswith(('else-tap=', 'tries='))]
            opts = {k: [w for w in a[1:] if w.startswith(k + '=')] for k in ('rows', 'cols')}
            a = a[:1] + [w for w in a[1:] if not w.startswith(('rows=', 'cols='))]
            limits = {}
            for k, top in (('rows', 63), ('cols', 127)):
                if opts[k]:
                    try:
                        limits[k] = tuple(int(v) for v in opts[k][0][5:].split('-'))
                        assert len(limits[k]) == 2 and 0 <= limits[k][0] <= limits[k][1] <= top
                    except (ValueError, AssertionError):
                        raise ValueError('%s=A-B with 0 <= A <= B <= %d, not %r' % (k, top, opts[k][0]))
            span, cspan = limits.get('rows'), limits.get('cols')
            ref = a[0] if a[0].endswith('.bin') else a[0] + '.bin'
            refpath = os.path.join(self.refs, ref) if self.refs and not os.path.isabs(ref) else self.path(ref)
            # Wait time: from this step's start (and from the end of the step before, such as
            # the YES tap that starts a save) to the request of the first screenshot that
            # matched; screens are polled about every 0.2 s plus one screenshot's round trip.
            t0, before = time.monotonic(), getattr(self, 'step_end', None)
            asked = [t0]
            if self.record_refs:
                got = self.rpc.screenshot()
                os.makedirs(os.path.dirname(refpath) or '.', exist_ok=True)
                with open(refpath, 'wb') as fh:
                    fh.write(got.pixels)
                with open(os.path.splitext(refpath)[0] + '.png', 'wb') as fh:
                    fh.write(got.png(4))
                say('  recorded %s' % refpath)
                return
            with open(refpath, 'rb') as fh:
                want = fh.read()
            wait_s = float(a[1]) if len(a) > 1 else 0

            def same(g):
                if g is None:                # no picture: the unit did not answer the read
                    return False
                return g.pixels == want if span is None and cspan is None else not screen_diff(
                    g.pixels, want, g.w, g.h, span, cspan)[0]

            shown, missed = [None], [0, None]   # the last picture the unit sent; reads unanswered, the last error

            def shoot():
                asked[0] = time.monotonic()
                try:
                    shown[0] = self.rpc.screenshot()
                except TimeoutError as e:    # no picture yet: polled again while time is left
                    missed[:] = [missed[0] + 1, e]
                    say('  no answer to a screenshot (%s): no picture yet' % e)
                    return None
                return shown[0]

            ref_busy = []                    # whether the reference itself shows the unit busy

            def busy(g):
                if g is None or not load_wait:
                    return None
                if not ref_busy:
                    ref_busy.append(screen_busy(elkrpc.Screen(g.w, g.h, want)) if len(want) == len(g.pixels)
                                    else 'unknown size')
                return None if ref_busy[0] else screen_busy(g)

            matched = [None]                 # request time of the first shot of the match that held
            grace = max(wait_s, LOAD_GRACE_S)   # after the last busy picture: time to finish drawing

            def poll(got, end):
                due, hard, load = end, end + load_wait, [None, None]   # load: busy since, what showed it

                def check(got):
                    nonlocal end
                    kind = busy(got)
                    if kind:
                        now = time.monotonic()
                        if load[0] is None:
                            load[:] = [now, kind]
                        end = max(end, min(hard, now + grace))

                def done(got):
                    over = time.monotonic() - due
                    if load[0] is not None and over > 0:
                        waits = self.__dict__.setdefault('load_waits', [])
                        waits.append((ref, load[1], round(over * 1000)))
                        say('  %s: waited %d ms past its %g s for a load (%s showed)%s'
                            % (ref, over * 1000, wait_s, load[1],
                               '' if same(got) else '; the load wait ran out' if
                               time.monotonic() >= hard else ''))
                    return got
                check(got)
                while True:
                    while not same(got) and time.monotonic() < end:
                        time.sleep(0.2)
                        got = shoot()
                        check(got)
                    if not same(got):
                        return done(got)
                    matched[0] = asked[0]
                    if not settle:
                        return done(got)
                    time.sleep(0.4)
                    got = shoot()
                    check(got)
                    if same(got) or time.monotonic() >= end:
                        return done(got)
            got = poll(shoot(), time.monotonic() + wait_s)
            for k in range(tries if else_tap else 0):
                if same(got) or got is None:     # no tap into a unit that did not answer the read
                    break
                say('  not %s yet: tap %s (%d of %d)' % (ref, else_tap[0], k + 1, tries))
                self.keys.tap(else_tap[0], None)
                time.sleep(0.8)
                got = poll(shoot(), time.monotonic() + wait_s)
            if not same(got) and shown[0] is None:
                raise missed[1]              # no picture came at all: the read's own timeout
            if not same(got) and same(shown[0]):
                raise AssertionError('screen matched %s, but the read to confirm it (settle) went '
                                     'unanswered' % ref)
            if not same(got):
                got = shown[0]               # the last picture the unit sent
                diff, text = screen_diff(got.pixels, want, got.w, got.h, span, cspan)
                if missed[0]:
                    text += ' (%d screenshot%s went unanswered)' % (missed[0], '' if missed[0] == 1 else 's')
                stem = self.path(os.path.splitext(os.path.basename(ref))[0])
                with open(stem + '-got.png', 'wb') as fh:
                    fh.write(got.png(4))
                with open(stem + '-diff.png', 'wb') as fh:
                    fh.write(diff_png(got.w, got.h, diff))
                raise AssertionError('screen differs from %s: %s (saved %s-got.png, -diff.png)'
                                     % (ref, text, os.path.basename(stem)))
            ms = round((matched[0] - t0) * 1000)
            since = round((matched[0] - before) * 1000) if before is not None else None
            self.__dict__.setdefault('screen_waits', []).append((ref, ms, since))
            say('  matched %s after %d ms%s' % (ref, ms, '' if since is None else
                                                ' (%d ms after the step before ended)' % since))
        elif op in ('cc', 'nrpn', 'note', 'bend', 'at', 'pc'):
            tap, n = self.short_leg(a)
            want = {'cc': (3,), 'nrpn': (4,), 'note': (3, 4), 'bend': (2,), 'at': (2, 3), 'pc': (2,)}[op]
            if len(n) not in want:
                raise ValueError('%s: %s numbers, not %d' % (op, ' or '.join(map(str, want)), len(n)))
            {'cc': self.cc, 'nrpn': self.nrpn, 'note': self.note, 'bend': self.bend,
             'at': self.aftertouch, 'pc': self.program}[op](*n, tap=tap)
        elif op == 'spp':
            self.spp(spp_beats(a))
        elif op == 'wait':
            time.sleep(float(a[0]))
        elif op == 'key-wait':
            # key-wait S: later key steps wait up to S s for the unit to answer (default 3)
            s = float(a[0])
            if not 1 <= s <= 300:
                raise ValueError('key-wait S: 1 to 300 seconds')
            self.keys.status_wait = s
            say('  key steps now wait up to %g s for an answer' % s)
        elif op == 'save-wait':
            # save-wait S: later save-project steps wait up to S s for the slot to fill (default 15)
            s = float(a[0])
            if not 1 <= s <= 900:
                raise ValueError('save-wait S: 1 to 900 seconds')
            self.save_wait = s
            say('  save-project steps now wait up to %g s for the saved project' % s)
        elif op == 'stats':
            s = decode_stats(self.diag.call(req_stats))
            say('  second %d: CPU %.1f %%, DSP %.1f %% (peak %.1f %%), heap free %d' % (
                s['seconds'], 100 * s.get('cpu', 0), 100 * s.get('dsp', 0),
                100 * s.get('dsp_peak', 0), s['heap_free']))
        elif op == 'dump':
            data = peek(self.diag, num(a[0]), num(a[1]))
            with open(self.path(a[2]), 'wb') as fh:
                fh.write(data)
        elif op == 'peek-set':
            if len(a) < 2:
                raise ValueError('peek-set FILE ITEM...')
            items = [peekset.parse_item(w) for w in a[1:]]
            blob, notes = peekset.run_set(lambda ad, n: peek(self.diag, ad, n), readable, items)
            with open(self.path(a[0]), 'wb') as fh:
                fh.write(blob)
            say('  %s: %d items, %d bytes' % (a[0], len(items), len(blob)))
            for n in notes:
                say('  ' + n)
        elif op == 'peek-grown':
            if len(a) != 6:
                raise ValueError('peek-grown FILE A B C BASEPTR MAXBYTES')
            snaps = []
            for f in a[1:4]:
                with open(self.path(f), 'rb') as fh:
                    r = peekset.records(fh.read())
                if len(r) != 1 or not r[0][3]:
                    raise ValueError('peek-grown: %s is not a one-item peek-set file' % f)
                snaps.append(r[0][3])
            base, = struct.unpack('>I', peek(self.diag, num(a[4]), 4))
            maxbytes = num(a[5])
            if not 0 < maxbytes <= 1 << 20:
                raise ValueError('peek-grown: MAXBYTES 1..1048576')
            blob, notes, count = peekset.run_grown(lambda ad, n: peek(self.diag, ad, n), readable,
                                                   snaps[0], snaps[1], snaps[2], base, maxbytes)
            with open(self.path(a[0]), 'wb') as fh:
                fh.write(blob)
            say('  %s: %d blocks grown, %d bytes read (unit 0 at 0x%08x)' % (a[0], count, len(blob), base))
            for n in notes:
                say('  ' + n)
        elif op == 'send':
            tap, a = self.leg(a, 1)
            msgs = load_syx(self.path(a[0]))
            writepolicy.before_dumps(self, msgs)     # over USB RPC, whichever port sends
            tap.listen()                     # a capture step after this keeps the replies
            self.send_dump(msgs, port=tap)
            say('  sent %d messages, %d bytes%s' % (len(msgs), sum(map(len, msgs)),
                                                    ' over DIN' if tap is self.din else ''))
        elif op == 'capture':
            # capture FILE S [any|none] [din]: the replies to a send, or the silence, as evidence
            tap, a = self.leg(a, 2)
            matchers = [m for m in map(shortmsg.parse_matcher, a[2:]) if m]
            short = bool(matchers) or any(w.lower() == 'short' or w.lower().startswith('realtime')
                                          for w in a[2:])
            if short:
                self.capture_short(tap, a, matchers)
                return
            want = a[2].lower() if len(a) > 2 else None
            if want not in (None, 'any', 'none') or len(a) > 3:
                raise ValueError('capture FILE S [any|none] [din]')
            if tap.since is None:
                tap.since = []
            end = time.monotonic() + float(a[1])
            while time.monotonic() < end:
                tap.receive(min(0.05, max(end - time.monotonic(), 0)))
            got = [m for m in tap.since if m[:1] == b'\xF0' and not ours(m)]
            tap.since = []                   # the next capture keeps only what comes after
            save_syx(self.path(a[0]), got)
            say('  captured %d messages, %d bytes' % (len(got), sum(map(len, got))))
            if want == 'any' and not got:
                raise AssertionError('no SysEx came back within %s s' % a[1])
            if want == 'none' and got:
                raise AssertionError('%d SysEx message(s) came back (saved in %s)'
                                     % (len(got), os.path.basename(a[0])))
        elif op == 'reopen':
            if len(a) > 1:
                raise ValueError('reopen [SECONDS]')
            self.reopen(float(a[0]) if a else 30.0)
        elif op == 'ping':
            pid, name = self.rpc.ping()
            say('  ping: product 0x%02X %r, OS %s' % (pid, name, self.rpc.version()))
        elif op == 'save-project':
            # save-project N NAME SEQ: SEQ ends on the unit's save (its naming screen's
            # YES); the new project is then renamed NAME over the data store.
            path = '/projects/%d' % num(a[0])
            name = writepolicy.check_write(self.rpc, path, a[1])
            if unitdata.target(self.rpc, path)[0] is not None:
                note = writepolicy.before_save_project(self, path)
                if note:
                    say('  ' + note)
            held, _ = unitdata.target(self.rpc, path)
            if held is not None:
                # The A4's SAVE PROJECT AS asks OVERWRITE '<name>'? first when the slot
                # holds a project other than the active one, so SEQ
                # may end on the naming screen, and a full slot would not show the save.
                raise unitdata.DataError('%s holds %r: save-project needs an empty slot '
                                         '(data clear it first)' % (path, held))
            self.key_steps(' '.join(a[2:]))
            wait_s = getattr(self, 'save_wait', 15)
            start = time.monotonic()
            end = start + wait_s
            while unitdata.target(self.rpc, path)[0] is None:
                if time.monotonic() > end:
                    raise unitdata.DataError('%s still empty %g s after the keys: check the unit'
                                             % (path, wait_s))
                time.sleep(0.5)
            took = time.monotonic() - start
            mark(self, path, name)
            say('  %s saved, named %r (slot filled %.1f s after the keys)' % (path, name, took))
            # SAVE PROJECT AS makes the saved copy the active project (seen on the unit).
            note = writepolicy.after_save_project(self, path, name)
            if note:
                say('  ' + note)
        elif op == 'save-kit':
            note = writepolicy.before_save_kit(self)
            if note:
                say('  ' + note)
            self.key_steps(' '.join(a))
        elif op == 'say':
            say(' '.join(a))
        elif op == 'listen':
            # The person listens to the unit: nothing more is sent until they say they have
            # finished, however long that takes.
            self.close()                     # no synthetic key stays held meanwhile
            what = ' '.join(a)
            say('  listening: %s' % what)
            flag = os.environ.get('ANALOGRUN_LISTEN_FILE')
            if flag:
                # A host that asks the person itself: it removes the file when they have finished.
                with open(flag, 'w', encoding='utf-8') as fh:
                    json.dump({'what': what, 'since': time.time()}, fh)
                while os.path.exists(flag):
                    time.sleep(0.5)
            else:
                input('  press Enter when you have finished listening ')
            say('  finished listening')
        else:
            raise ValueError('unknown step %r' % op)

    def capture_short(self, tap, a, matchers):
        """capture FILE S [any|none] short [nrpn=..] [cc=..]: the short messages since the last
        send (or this step), saved as text, then the checks."""
        rt = shortmsg.realtime_mode(a[2:], matchers)
        rest = [w for w in a[2:] if w.lower() != 'short' and not w.lower().startswith('realtime')
                and not shortmsg.parse_matcher(w)]
        want = rest[0].lower() if rest else None
        if want not in (None, 'any', 'none') or len(rest) > 1:
            raise ValueError('capture FILE S [any|none] short [realtime[=noclock]] [nrpn=CH:MSB:LSB[:VAL]] '
                             '[cc=CH:NUM[:VAL]] [rt=XX] [din]')
        if not tap.short:
            raise ValueError('capture ... short: this port was opened without short messages '
                             '(analogrun opens it so when a step has short, nrpn= or cc=)')
        if rt and not getattr(tap.port, 'keeps_realtime', False):
            raise ValueError('capture ... realtime: this port was opened without real-time bytes '
                             '(analogrun opens it so when a step has realtime or rt=)')
        start = time.monotonic()
        if tap.since_short is None:
            tap.listen_short()
        end = start + float(a[1])
        while time.monotonic() < end:
            tap.receive(min(0.05, max(end - time.monotonic(), 0)))
        got, tap.since_short = tap.since_short, []    # the next capture keeps only what comes after
        got = shortmsg.filter_realtime(got, rt)       # only the real-time bytes this step asked for
        msgs = [m for _, m in got]
        with open(self.path(a[0]), 'w', encoding='utf-8') as fh:
            fh.write(shortmsg.text(got, start))
        found = shortmsg.nrpns(msgs)
        rts = [m[0] for m in msgs if len(m) == 1 and m[0] >= 0xF8]
        say('  captured %d short messages, %d NRPN values%s%s' % (
            len(msgs), len(found),
            ', real time: %s' % (', '.join('%s x%d' % (shortmsg.REALTIME[b], rts.count(b))
                                           for b in sorted(set(rts))) or 'none') if rt else '',
            ' over DIN' if tap is self.din else ''))
        if want == 'any' and not msgs:
            raise AssertionError('no short message came within %s s' % a[1])
        if want == 'none' and msgs:
            raise AssertionError('%d short message(s) came (saved in %s)'
                                 % (len(msgs), os.path.basename(a[0])))
        missing = [m for m in matchers if not shortmsg.matches(m, msgs)]
        if missing:
            seen = sorted({'%d:%d:%d' % f[:3] for f in found})
            raise AssertionError('no %s came within %s s (NRPNs seen: %s%s; saved in %s)' % (
                ', '.join('rt=%02X' % n[0] if k == 'rt' else '%s=%s' % (k, ':'.join(map(str, n)))
                          for k, n in missing), a[1],
                ', '.join(seen) or 'none',
                '; real time seen: %s' % (' '.join('%02X' % b for b in sorted(set(rts))) or 'none')
                if rt else '', os.path.basename(a[0])))

    def run(self, text):
        lines = [s for line in text.splitlines() for s in line.split(';')]
        for n, line in enumerate(lines, 1):
            if line.strip() and not line.strip().startswith('#'):
                say('%3d  %s' % (n, line.strip()))
                self.step(line)

    # --- SysEx dumps ------------------------------------------------------------

    def capture(self, keys=None, request=None, wait=30.0, quiet=1.0):
        """Start a dump (keys on the unit, a raw request, or a person) and collect
        it: every Elektron dump message until none has come for `quiet` s."""
        self.port.seen.clear()
        if request:
            self.port.send(request)
        if keys:
            self.key_steps(keys)
        if not keys and not request:
            say('start the SysEx send on the unit now (waiting %g s)' % wait)
        end, last = time.monotonic() + wait, None
        while True:
            self.port.receive(0.05)
            dumps = [m for m in self.port.seen if is_dump(m)]
            if dumps and last != len(dumps):
                last, quiet_end = len(dumps), time.monotonic() + quiet
            if dumps and time.monotonic() >= quiet_end:
                return dumps
            if not dumps and time.monotonic() >= end:
                raise TimeoutError('no dump arrived')

    def send_dump(self, msgs, gap=0.05, port=None):
        for m in msgs:
            (port or self.port).send(m)
            time.sleep(gap)


def save(path, data):
    with open(path, 'wb') as fh:
        fh.write(data)


def save_syx(path, msgs):
    save(path, b''.join(msgs))


def load_syx(path):
    with open(path, 'rb') as fh:
        data = fh.read()
    out, at = [], 0
    while True:
        s = data.find(b'\xF0', at)
        e = data.find(b'\xF7', s)
        if s < 0 or e < 0:
            return out
        out.append(data[s:e + 1])
        at = e + 1


def compare(a, b):
    """-> list of (message, offset) where two dumps differ, or [] if equal."""
    if len(a) != len(b):
        return [('count', len(a), len(b))]
    diffs = []
    for i, (x, y) in enumerate(zip(a, b)):
        if len(x) != len(y):
            diffs.append((i, 'length', len(x), len(y)))
        else:
            diffs += [(i, k) for k in range(len(x)) if x[k] != y[k]]
    return diffs


def backup(s, path, out):
    """Save what `path` holds now before it is replaced (nothing if it is empty)."""
    try:
        save(out, s.rpc.data_read(path))
        say('saved the current %s to %s' % (path, out))
    except elkrpc.RpcError:
        say('%s holds nothing to back up' % path)


def mark(s, path, name):
    """Give a just-written item its name and confirm it in the listing; no name
    (none asked for or given by the policy): leave it as written."""
    if name is None:
        return
    unitdata.rename(s.rpc, path, name)
    now, _ = unitdata.target(s.rpc, path)
    if now != name:
        raise unitdata.DataError('%s should be named %r but lists as %r' % (path, name, now))


def diff_png(w, h, diff):
    """A PNG with only the differing pixels lit."""
    stride = (h + 31) // 32
    cols = [0] * w
    for y, x in diff:
        cols[x] |= 1 << (stride * 32 - h + y)
    pixels = b''.join(c.to_bytes(stride * 4, 'big') for c in cols)
    return elkrpc.Screen(w, h, pixels).png(4)


def open_port(name='Analog Rytm', short=False, realtime=False):
    """The unit's (or an interface's) MIDI port; short=True also keeps short messages
    (notes, CCs, NRPNs) for capture ... short, and realtime=True with it the real-time
    bytes F8-FF. Without them the port is as it always was."""
    if sys.platform == 'win32':
        from winmidi import Port
    else:
        from midimido import Port
    if realtime:
        return Port(name, short=True, realtime=True)
    return Port(name, short=True) if short else Port(name)


def din_port(name, result, opener, short=False):
    """The DIN port: opened now, or with a probe result file, a dinprobe.LazyDin over the
    ;-separated candidates that picks one at the first DIN step."""
    if not result:
        return opener(name)
    import dinprobe
    return dinprobe.LazyDin(name.split(';'), opener, result, say=say, short=short)


def wants_short(text):
    """Whether steps text has a capture step that reads short messages."""
    return _capture_wants(text, lambda x: x == 'short' or x.startswith(('nrpn=', 'cc=', 'rt=', 'realtime')))


def wants_realtime(text):
    """Whether steps text has a capture step that keeps real-time bytes."""
    return _capture_wants(text, lambda x: x.startswith(('rt=', 'realtime')))


def _capture_wants(text, word):
    for line in text.splitlines():
        for part in line.split(';'):
            try:
                w = shlex.split(part, comments=True)
            except ValueError:
                continue
            if w and w[0].lower() == 'capture' and any(word(x.lower()) for x in w[2:]):
                return True
    return False


def progress(frac):
    say('\r  %5.1f %%' % (100 * frac), end='', flush=True)


def main(argv=None):
    ap = argparse.ArgumentParser(prog='analogrun.py', description=__doc__.split('\n')[0],
                                 formatter_class=argparse.RawDescriptionHelpFormatter,
                                 epilog=__doc__.split('\n', 1)[1])
    ap.add_argument('--port', default=None,
                    help='part of the unit\'s MIDI port name (default: Analog Rytm), or IN,OUT')
    ap.add_argument('--din', default=None,
                    help='the MIDI port cabled to the unit\'s DIN ports (name, IN,OUT or tcp:ADDR), '
                         'for send/capture ... din; with --din-probe, candidates separated by ;')
    ap.add_argument('--din-probe', default=None, metavar='RESULT.json',
                    help='probe the --din candidates at the first DIN step (dinprobe.py: a working-kit dump '
                         'request to this unit) and use the one where it answers; the choice goes to RESULT.json')
    ap.add_argument('-q', '--quiet', dest='quiet_mode', action='store_true',
                    help='print one line (ok, or what failed); the rest goes to --log')
    ap.add_argument('--log', help='with --quiet: append the full output to this file')
    sub = ap.add_subparsers(dest='cmd', required=True)
    p = sub.add_parser('shot')
    p.add_argument('out')
    p.add_argument('--scale', type=int, default=4)
    p = sub.add_parser('run')
    p.add_argument('script')
    p.add_argument('--out', default='.')
    p = sub.add_parser('do')
    p.add_argument('steps')
    p.add_argument('--out', default='.')
    sub.add_parser('info')
    sub.add_parser('active', help="the active project's kit 1 name, and whether it is a test project")
    p = sub.add_parser('dump-capture')
    p.add_argument('out')
    p.add_argument('--kit', type=int, help='request saved kit N (0-127, kit 1 on the unit is 0)')
    p.add_argument('--work-kit', action='store_true', help='request the kit being edited')
    p.add_argument('--work-pattern', action='store_true', help='request the pattern being edited')
    p.add_argument('--keys', help='or a key sequence that starts SYSEX SEND on the unit')
    p.add_argument('--request', help='or any request, as hex bytes')
    p.add_argument('--wait', type=float, default=30.0)
    p.add_argument('--quiet', type=float, default=1.0, help='end of dump after S s without data')
    p = sub.add_parser('kit-roundtrip')
    p.add_argument('dir')
    p.add_argument('--kit', type=int, help='saved kit N (0-127, kit 1 on the unit is 0)')
    p.add_argument('--keys', help='or a key sequence that starts SYSEX SEND of the kit')
    p.add_argument('--request', help='or a dump request, as hex bytes')
    p.add_argument('--receive-keys', help='key sequence that readies the unit to receive, if needed')
    p.add_argument('--settle', type=float, default=2.0, help='s to wait after sending the kit back')
    p = sub.add_parser('data')
    p.add_argument('op', choices=('ls', 'get', 'put', 'roundtrip', 'clear'))
    p.add_argument('path')
    p.add_argument('file', nargs='?')
    p.add_argument('--to', help='roundtrip: write to this path instead of PATH')
    p.add_argument('--name', help="the target's new name")
    p.add_argument('--yes', action='store_true', help='put/roundtrip/clear: allow replacing or emptying the object')
    args = ap.parse_args(argv)

    if args.cmd == 'run' and args.script != '-' and testplan.is_plan(args.script):
        return testplan.run_plan(args.script, port=args.port, quiet=args.quiet_mode, din=args.din,
                                 din_probe=args.din_probe)
    if not args.quiet_mode:
        return _main(ap, args)
    global OUT
    OUT = open(args.log, 'a', encoding='utf-8') if args.log else open(os.devnull, 'w')
    try:
        rc = _main(ap, args)
    except Exception as e:                       # noqa: BLE001 - one line, details in the log
        import traceback
        traceback.print_exc(file=OUT)
        print('failed: %s: %s' % (type(e).__name__, e))
        return 1
    finally:
        OUT.close()
        OUT = None
    print('ok' if rc == 0 else 'failed (exit %d)%s' % (rc, ', see ' + args.log if args.log else ''))
    return rc


def active_project(s):
    """-> (the name of the active project's stored kit 1, what the local write policy says of it, or
    None without a policy). A read only."""
    msgs = s.capture(request=s.dump_request(KIT_REQUEST, 0), wait=5.0, quiet=0.5)
    name = unitdata.kit_name(msgs[0])
    return name, writepolicy.describe_active(name)


def _main(ap, args):
    if args.cmd == 'data' and args.op in ('put', 'roundtrip', 'clear') and not args.yes:
        ap.error('data %s replaces the object on the unit: add --yes' % args.op)
    if args.cmd == 'data' and args.op != 'ls' and not args.file:
        ap.error('data %s needs a file or directory' % args.op)

    want = None                         # (dump request id, number) once the unit is known
    request = None
    if args.cmd in ('dump-capture', 'kit-roundtrip'):
        if getattr(args, 'work_kit', False):
            want = (WORK_KIT_REQUEST, 0)
        elif getattr(args, 'work_pattern', False):
            want = (WORK_PATTERN_REQUEST, 0)
        elif args.kit is not None:
            if not 0 <= args.kit < 128:
                ap.error('--kit is 0..127')
            want = (KIT_REQUEST, args.kit)
        elif args.request:
            request = bytes.fromhex(args.request)
        if args.cmd == 'kit-roundtrip' and not (want or request or args.keys):
            ap.error('kit-roundtrip needs --kit N (or --keys / --request)')

    text = None                         # run/do: the steps, read first (short messages?)
    if args.cmd == 'do':
        text = args.steps
    elif args.cmd == 'run':
        if args.script == '-':
            text = sys.stdin.read()
        else:
            with open(args.script) as fh:
                text = fh.read()
    short = bool(text) and wants_short(text)
    realtime = short and wants_realtime(text)
    # short messages (and real time) only when a step asks: else the ports open exactly as before
    opener = ((lambda name: open_port(name, short=True, realtime=True)) if realtime else
              (lambda name: open_port(name, short=True)) if short else open_port)
    port = opener(args.port or 'Analog Rytm')
    try:
        din = din_port(args.din, args.din_probe, opener, short) if args.din else None
    except BaseException:
        port.close()
        raise
    # --out is a folder for run and do; for shot and dump-capture it is the file itself
    s = Session(port, args.out if args.cmd in ('run', 'do') else '.', din)
    try:
        if want:
            request = s.dump_request(*want)
        if args.cmd == 'shot':
            screen = s.shot(args.out, args.scale)
            say('%s: %dx%d, %d lit pixels' % (args.out, screen.w, screen.h, screen.lit()))
        elif args.cmd in ('run', 'do'):
            os.makedirs(args.out, exist_ok=True)
            s.run(text)
            say('done')
        elif args.cmd == 'info':
            pid, name = s.rpc.ping()
            say('%s (product id 0x%02X), OS %s' % (name, pid, s.rpc.version()))
        elif args.cmd == 'active':
            name, note = active_project(s)
            say('active project: kit 1 is %r%s' % (name, ' (%s)' % note if note else ''))
        elif args.cmd == 'dump-capture':
            msgs = s.capture(args.keys, request, args.wait, args.quiet)
            save_syx(args.out, msgs)
            say('%s: %d messages, %d bytes' % (args.out, len(msgs), sum(map(len, msgs))))
        elif args.cmd == 'kit-roundtrip':
            os.makedirs(args.dir, exist_ok=True)
            req = request
            first = s.capture(args.keys, req, wait=5.0 if req else 30.0)
            save_syx(os.path.join(args.dir, 'kit-out.syx'), first)
            say('received %d messages, %d bytes' % (len(first), sum(map(len, first))))
            writepolicy.before_dumps(s, first)
            if args.receive_keys:
                s.key_steps(args.receive_keys)
            s.send_dump(first)
            time.sleep(args.settle)
            s.shot(os.path.join(args.dir, 'after-receive.png'))
            again = s.capture(args.keys, req, wait=5.0 if req else 30.0)
            save_syx(os.path.join(args.dir, 'kit-back.syx'), again)
            diffs = compare(first, again)
            if diffs:
                say('FAIL: the kit came back different: %s%s' % (
                    diffs[:12], ' ...' if len(diffs) > 12 else ''))
                return 1
            say('PASS: sent back and dumped again, byte-identical')
        elif args.cmd == 'data':
            if args.op == 'ls':
                for e in s.rpc.data_list(args.path):
                    if 'id' in e:
                        say('%-24s id %4d  %8d B  ops 0x%04x%s%s%s' % (
                            e['name'] or '-', e['id'], e['size'], e['ops'], '  dir' if e['dir'] else '',
                            '' if e['valid'] else '  (no valid data)', '  +metadata' if e['metadata'] else ''))
                    else:
                        say('%-24s dir, %d entries' % (e['name'], e['entries']))
            elif args.op == 'get':
                data = s.rpc.data_read(args.path, progress=progress)
                with open(args.file, 'wb') as fh:
                    fh.write(data)
                say('\n%s: %d bytes' % (args.file, len(data)))
            elif args.op == 'clear':
                name, _ = unitdata.target(s.rpc, args.path)
                if name is None:
                    say('%s is already empty' % args.path)
                    return 0
                writepolicy.check_write(s.rpc, args.path)
                backup(s, args.path, args.file)
                s.rpc.data_clear(args.path)
                say('cleared %s' % args.path)
            elif args.op == 'put':
                with open(args.file, 'rb') as fh:
                    data = fh.read()
                name = writepolicy.check_write(s.rpc, args.path, args.name)
                backup(s, args.path, args.file + '.before.bin')
                s.rpc.data_write(args.path, data, progress=progress)
                mark(s, args.path, name)
                say('\nwrote %d bytes to %s, named %r' % (len(data), args.path, name))
            else:
                os.makedirs(args.file, exist_ok=True)
                to = args.to or args.path
                data = s.rpc.data_read(args.path, progress=progress)
                save(os.path.join(args.file, 'out.bin'), data)
                say('\nread %s: %d bytes' % (args.path, len(data)))
                name = writepolicy.check_write(s.rpc, to, args.name)
                if to != args.path:
                    backup(s, to, os.path.join(args.file, 'target-before.bin'))
                s.rpc.data_write(to, data, progress=progress)
                # Read back before the rename: renaming rewrites the stored image.
                try:
                    back = s.rpc.data_read(to, progress=progress)
                finally:
                    mark(s, to, name)
                say('\nwrote %s, named %r' % (to, name))
                save(os.path.join(args.file, 'back.bin'), back)
                expected = {0x17, 0x18}         # the slot number (u16), which the unit rewrites
                if len(back) != len(data) or any(
                        x != y for i, (x, y) in enumerate(zip(data, back)) if i not in expected):
                    n = sum(x != y for x, y in zip(back, data)) + abs(len(back) - len(data))
                    at = [i for i, (x, y) in enumerate(zip(data, back)) if x != y][:8]
                    say('\nFAIL: %s read back %d bytes, %d differ: %s' % (to, len(back), n, ', '.join(
                        '0x%x %02x->%02x' % (i, data[i], back[i]) for i in at)))
                    return 1
                say('\nPASS: %s read back identical (%d bytes) apart from its slot number, '
                      'then named %r' % (to, len(back), name))
        return 0
    except writepolicy.Refused as e:
        say('\nrefused (write policy): %s' % e)
        return 2
    except unitdata.DataError as e:
        say('\nrefused: %s' % e)
        return 2
    finally:
        try:
            s.close()
        finally:
            port.close()
            if din is not None:
                din.close()


if __name__ == '__main__':
    import midiwatch
    try:
        rc = main()
    except midiwatch.Stuck as e:
        say('\nerror: %s' % e)
        rc = midiwatch.STUCK_EXIT
    # after a hung winmm call a normal exit can wait on it for good
    sys.exit(midiwatch.exit_if_stuck(rc))
