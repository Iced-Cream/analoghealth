# SPDX-License-Identifier: GPL-2.0-or-later
"""Test plans: one file, one command, one short verdict.

    python analogrun.py run PLAN.txt [--quiet]

A plan is settings (`key = value`) followed by named steps (`[name]`), each a
list of analogrun steps (see analogrun.py) or audio steps:

    name = SRC hold
    unit = rytm                   # the lock name of the unit (rytm, a4, digitone)
    port = Analog Rytm            # or the emulator's "rytm-emu usb out,rytm-emu usb in", or tcp:HOST:PORT
    din = USB MIDI Interface      # the MIDI interface on the unit's DIN ports, for send/capture ... din
                                  # (analogrun --din wins over it; opened only when a step uses din;
                                  # on a Digitone, a digirun.py with --din)
    digirun = C:/path/to/digihealth/tools      # digitone: where digirun.py is (or DIGIRUN_PATH)
    emulator = yes                # an emulator run: no lock, references may be recorded
    record-refs = yes             # (emulator only) expect-screen saves references
    refs = refs                   # folder of reference screens, next to the plan
    out = runs                    # where run folders go (default: runs, next to the plan)
    lock = python C:/path/to/devlock.py        # claim/release command (optional)
    flash = builds/X.syx          # flash this OS first (optional)
    elkflash = C:/path/to/elkflash             # the elkflash checkout
    emulator-run = runs/x-emu-...  # hardware flash: a passing emulator run of this plan
    flash-os = URB1                # the OS version the unit must report after the flash (optional:
                                   # else X.syx.json's version, or OSn.nn in a stock file's name)
    include = smoke.txt           # another plan's settings and steps; this file's settings win
    audio-tools = C:/path/to/usb-audio         # asio_tone.py, asio_rec.py, audiocheck.py
    audio-python = py -3.14
    audio-driver = Elektron Analog Rytm MKII   # ASIO driver name
    note = left on stock 1.74     # added to the release note

    [boot screen]
    expect-screen home 5          # reference home.bin, waiting up to 5 s
    [pattern audio]
    tap PLAY
    audio-tone 10 tone            # 997 Hz into the unit for 10 s, all inputs to tone.wav
    tap STOP
    audio-dropouts tone 1,2
    audio-compare stock-tone tone 1,2

A step whose name ends in "(hardware)" (audio over ASIO, say) is skipped in an
emulator run. Steps run in order and stop at the first failure (the rest are
skipped). Steps whose name starts with "on fail" (`[on fail: hang readout]`)
come last and run only after a failure, at once: read-only steps (dump,
peek-set, stats, ping, shot, wait, say, and `try` before a readout) that record the unit's state while it
is as the failure left it. Each of their lines runs even when an earlier one
fails; they never change the verdict (result `readout`), and are skipped when
nothing failed.
A `wait N` straight before an `expect-screen` is folded into the check, which then
polls for up to N plus its own seconds and passes once the screen matches and holds (not
while recording references).
Everything goes to a run folder (log.txt, screenshots, recordings,
summary.json); the command prints one line per step and the first failure's
detail. Each expect-screen match is timed (ms from its start, and from the end of
the step before): in log.txt and in summary.json's `screen_waits`. A failed run's
summary.json has `failure`, its failure type (type, flash outcome, whether the failing
call sent anything, who acts first), when elkbench runs it (ELKBENCH_FAILTYPES names
elkbench's failtypes.py; a run without it has no `failure`), and `flash_ran` once the
flasher was started. A hardware flash needs `emulator-run`: a passing emulator run of the
same plan with the same OS file (sha256), so a build reaches a unit only
after it has passed in the emulator.

A hardware flash that stalls on the unit's restart (elkflash exit 5: the unit hung with
the new OS written, as stock A4 1.56 can) takes the stall branch, not a failure: no
reflash and no port opened; the person reads the screen and power cycles the unit by hand
(asked through ANALOGRUN_LISTEN_FILE as a power-cycle step, or typed "done" here) while
`elkflash usb-cycle` watches it on USB; then `elkflash wait`, a shot, and stats twice 30 s
apart when the plan reads stats; then the plan's steps. A power cycle not seen on USB
fails the flash and keeps the claim (the unit stays marked as stalled in elklock).

Sections named `[independent NAME]`, `[always NAME]` and `[recover NAME]` (Rytm and A4) are a check whose
failure does not stop the run, cleanup that runs at the end however it went, and written steps for a
handover: runsections.py says when each runs. A run whose only failures are independent sections ends
with exit 21; it is a FAIL like any other.

With ANALOGRUN_HANDOVER_FILE set (elkbench), a Rytm or A4 plan pauses at an unexpected state instead
of ending: runpause.py. Without it nothing changes.

A Digitone plan (unit = digitone) runs its steps through digihealth's digirun.py
instead of analogrun.py (no send or save-* steps there). The two share module
names (elkrpc, midisock), so such a plan runs in a process of its own:

    python testplan.py PLAN.txt [--port PORT] [--quiet]
"""
import contextlib
import hashlib
import inspect
import json
import os
import re
import shlex
import subprocess
import sys
import time

import runpause
import runsections

KEY = re.compile(r'^([a-z][a-z0-9-]*)\s*=\s*(.*)$')
# elkflash's exit code when the unit hung on its restart after the commit (on USB, never left it,
# the new OS written; stock A4 1.56 does this). A plan's flash then takes the stall branch: no
# reflash, no port opened until the unit has been power-cycled by hand (watched on USB by
# elkflash usb-cycle), then a readback, then the plan's steps.
STALL_EXIT = 5
STALL_SEEN_WAIT = 90           # s after the person's "done" for usb-cycle to see the unit back
STALL_WATCH_LIMIT = 4 * 3600   # s usb-cycle watches at most
# 'SHA256 WHY': the plan's OS file is on the unit already, proven by the program that starts the run
# (elkbench, after a flash whose restart came late). The flash step then sends nothing.
FLASH_DONE_ENV = 'ANALOGRUN_FLASH_DONE'
STALL_STATS_GAP = 30           # s between the readback's two stats reads (analoghealth builds)
STALL_HAND = ('the %s stalled on its restart after the flash: the new OS is written, and nothing can read it '
              'over MIDI now. First read its screen by eye and note what it shows (expected: SUCCESS! '
              'REBOOTING) and the time. Then power cycle it by hand: switch it off, wait 10 s, switch it on, '
              'and let it boot to its start screen. Nothing is reflashed')


FAIL_ON_PURPOSE = 1            # ... and runsections.ON_PURPOSE_ENV, in the emulator
PLAN_SECTIONS = 1              # this runner knows independent, always and recover sections (elkbench asks)


class FlashStalled(RuntimeError):
    """elkflash exit 5: the unit hung on its restart; the new OS is written."""
PORTS = {'rytm': 'Analog Rytm', 'a4': 'Analog Four', 'digitone': 'Digitone'}
DIGI_UNITS = ('digitone',)               # units whose steps run through digirun.py


def uses_din(steps):
    """Whether any step ends in din (analogrun's DIN legs: send, capture, cc, nrpn, note,
    bend, at, pc)."""
    for _, lines in steps:
        for l in lines:
            w = shlex.split(l, comments=True)
            if w and w[-1].lower() == 'din' and (
                    w[0].lower() == 'send' and len(w) > 2 or
                    w[0].lower() == 'capture' and len(w) > 3 or
                    w[0].lower() in ('cc', 'nrpn', 'note', 'bend', 'at', 'pc') and len(w) > 3):
                return True
    return False


def uses_short(steps):
    """Whether any capture step reads short messages (short, nrpn=, cc=, rt=, realtime)."""
    return _capture_uses(steps, lambda x: x == 'short' or x.startswith(('nrpn=', 'cc=', 'rt=', 'realtime')))


def uses_realtime(steps):
    """Whether any capture step keeps real-time bytes (realtime[=noclock], rt=)."""
    return _capture_uses(steps, lambda x: x.startswith(('rt=', 'realtime')))


def _capture_uses(steps, word):
    for _, lines in steps:
        for l in lines:
            w = shlex.split(l, comments=True)
            if w and w[0].lower() == 'capture' and any(word(x.lower()) for x in w[2:]):
                return True
    return False


def is_plan(path):
    """A plan has settings or [step] headers; a plain steps file has neither."""
    try:
        with open(path, encoding='utf-8') as fh:
            lines = [l.strip() for l in fh if l.strip() and not l.strip().startswith('#')]
    except OSError:
        return False
    return any(l.startswith('[') and l.endswith(']') or re.match(r'include\s*=', l) for l in lines)


ON_FAIL = re.compile(r'^on fail\b', re.I)
READOUT_OPS = ('dump', 'peek-set', 'stats', 'ping', 'shot', 'wait', 'say', 'try')


def on_fail(name):
    """An [on fail ...] section: run only after a failure, read-only."""
    return bool(ON_FAIL.match(name))


def check_on_fail(path, steps):
    """[on fail] sections come after every other section and hold read-only steps only."""
    seen = False
    for name, lines in steps:
        if not on_fail(name):
            if seen:
                raise ValueError('%s: [%s] comes after an [on fail] section: those come last' % (path, name))
            continue
        seen = True
        for line in lines:
            w = shlex.split(line, comments=True)
            if w and w[0].lower() not in READOUT_OPS:
                raise ValueError('%s: [%s] has %r: an [on fail] section reads only (%s)'
                                 % (path, name, w[0], ', '.join(READOUT_OPS)))


def parse(path):
    settings, steps = {}, []
    with open(path, encoding='utf-8') as fh:
        for n, raw in enumerate(fh, 1):
            line = re.sub(r'(^|\s)#.*$', '', raw).strip()     # '#' starts a comment after a space
            if not line:
                continue
            if line.startswith('[') and line.endswith(']'):
                steps.append((line[1:-1].strip(), []))
            elif not steps:
                m = KEY.match(line)
                if not m:
                    raise ValueError('%s:%d: expected key = value before the first [step]' % (path, n))
                settings[m.group(1)] = m.group(2).strip()
            else:
                steps[-1][1].append(line)
    if 'include' in settings:
        # include = OTHER.txt: its settings and steps, with this file's settings on
        # top (e.g. the same plan for the emulator: emulator = yes, port = ...).
        base = settings.pop('include')
        base = base if os.path.isabs(base) else os.path.join(os.path.dirname(os.path.abspath(path)), base)
        inc_settings, inc_steps = parse(base)
        settings = dict(inc_settings, **settings)
        steps = steps or inc_steps
    if not steps:
        raise ValueError('%s: no [step] sections' % path)
    check_on_fail(path, steps)
    runsections.check(path, steps, settings.get('unit', 'rytm'), DIGI_UNITS)
    return settings, steps


def merge_wait(line, following):
    """`wait N` straight before `expect-screen REF [T] [rows=..] [cols=..]` (or before `shot X` and
    then that check) -> the lines to run instead of the next one or two: the check polling
    for N + T s and confirming the match holds (`settle`), then the shot if there was one;
    or None. The wait only gave the screen time to settle, and the check already retries,
    so this saves most of N; the shot is then of the same, checked screen."""
    w, nxt = shlex.split(line, comments=True), [shlex.split(l, comments=True) for l in following]
    if len(w) != 2 or w[0].lower() != 'wait' or not nxt or not nxt[0]:
        return None
    shot = []
    if nxt[0][0].lower() == 'shot' and len(nxt) > 1 and nxt[1]:
        shot, nxt = [following[0]], nxt[1:]
    if nxt[0][0].lower() != 'expect-screen':
        return None
    e = nxt[0]
    keep = ('rows=', 'cols=', 'else-tap=', 'tries=', 'load-wait=')
    t = [x for x in e[2:] if not x.startswith(keep)]
    try:
        total = float(w[1]) + (float(t[0]) if t else 0)
    except ValueError:
        return None
    return [' '.join(['expect-screen', e[1], '%g' % total, 'settle'] +
                     [x for x in e[2:] if x.startswith(keep)])] + shot


def sha256(path):
    h = hashlib.sha256()
    with open(path, 'rb') as fh:
        for block in iter(lambda: fh.read(1 << 20), b''):
            h.update(block)
    return h.hexdigest()


def expected_os(image):
    """The OS version `image` should report after a flash: the `version` an elekloader build
    writes beside it (X.syx.json), else the OSn.nn in a stock file's name; None when unknown."""
    try:
        with open(image + '.json', encoding='utf-8') as fh:
            v = json.load(fh).get('version')
        if v:
            return str(v)
    except (OSError, ValueError, AttributeError):
        pass
    m = re.search(r'OS[ _-]?(\d+\.\d+)', os.path.basename(image), re.I)
    return m.group(1) if m else None


def check_flash_os(last, want):
    """elkflash's last line (`back after N s: NAME, OS X`) against the version the flash should
    leave: a flash whose device comes back on another OS failed (the new OS did not boot, or an
    emulator refused it and kept the old one). -> the line, with what was checked."""
    m = re.search(r', OS (\S+)\s*$', last)
    got = m.group(1) if m else None
    if not want:
        return last + ' (OS version not checked: no flash-os, X.syx.json or OSn.nn in the name)'
    if got != want:
        raise RuntimeError('flash came back on OS %s, not %s: the flashed OS is not running (%s)'
                           % (got or '(none reported)', want, last))
    return last + ' (OS %s as expected)' % want


class Link:
    """A plan's connection to its unit: the port, the DIN port and the step session on them. Closing
    it lets go of every key; opening it again starts a fresh session (the old one is dead)."""

    def __init__(self, plan, runner):
        self.plan, self.runner = plan, runner
        self.port = self.din = self.session = None
        self.seen = 0                    # the session's screen waits already recorded

    def open(self):
        plan, runner = self.plan, self.runner
        # short messages (capture ... short) only when a step asks: else the ports open as before
        short = uses_short(plan.steps) and hasattr(runner, 'wants_short')
        # real-time bytes too (capture ... realtime / rt=) only with a runner that has them
        realtime = short and uses_realtime(plan.steps) and hasattr(runner, 'wants_realtime')
        opener = ((lambda name: runner.open_port(name, short=True, realtime=True)) if realtime else
                  (lambda name: runner.open_port(name, short=True)) if short else runner.open_port)
        self.port = opener(plan.port)
        try:
            if plan.din and plan.din_probe and hasattr(runner, 'din_port'):
                self.din = runner.din_port(plan.din, plan.din_probe, opener, short)
            elif plan.din and plan.din_probe:
                raise ValueError('this runner cannot probe DIN interfaces (--din-probe)')
            else:
                self.din = opener(plan.din) if plan.din else None
        except BaseException:
            self.port.close()
            self.port = None
            raise
        self.session = runner.Session(self.port, plan.run_dir, din=self.din) if self.din \
            else runner.Session(self.port, plan.run_dir)
        self.session.refs = plan.rel(plan.settings.get('refs', 'refs'))
        self.session.record_refs = plan.emulator and plan.settings.get('record-refs', 'no') == 'yes'
        self.seen = 0

    def close(self):
        """-> whether the key session said every key is let go (True too when none was open)."""
        session, port, din = self.session, self.port, self.din
        self.session = self.port = self.din = None
        ok = True
        try:
            if session is not None:
                session.close()
        except Exception as e:           # noqa: BLE001 - e.g. the unit restarted
            ok = False
            self.plan.note('closing the key session: %s' % e)
        finally:
            if port is not None:
                port.close()
            if din is not None:
                din.close()
        return ok


class Plan:
    def __init__(self, path, port=None, quiet=False, din=None, din_probe=None):
        self.path = os.path.abspath(path)
        self.here = os.path.dirname(self.path)
        self.settings, self.steps = parse(path)
        g = self.settings.get
        self.name = g('name') or os.path.splitext(os.path.basename(path))[0]
        self.unit = g('unit', 'rytm')
        self.emulator = g('emulator', 'no').lower() == 'yes'
        self.port = port or g('port') or PORTS.get(self.unit, 'Analog Rytm')
        self.din = (din or g('din')) if uses_din(self.steps) else None   # opened only for din steps
        self.din_probe = din_probe if din else None     # RESULT.json: din is ;-separated candidates
        self.quiet = quiet
        self.stdout = sys.stdout          # the verdict goes here, whatever the steps print
        stamp = time.strftime('%Y%m%d-%H%M%S')
        self.run_dir = os.path.join(os.path.normpath(self.rel(g('out', 'runs'))),
                                    '%s-%s-%s' % (re.sub(r'\W+', '-', self.name).strip('-'),
                                                  'emu' if self.emulator else self.unit, stamp))
        os.makedirs(self.run_dir, exist_ok=True)
        self.log = open(os.path.join(self.run_dir, 'log.txt'), 'a', encoding='utf-8')
        self.results = []                # (step, 'ok' | 'FAIL' | 'recovered' | 'skip' | 'readout', detail)
        self.screen_waits = []           # each expect-screen match: section, reference, ms waited
        self.claimed = False
        self.stall = None                # the flash's stall branch: {'flash', 'cycled'}
        self.pauses = None               # runpause.Pauses when the host lets the plan pause
        self.sent = False                # a step that may change the unit has run
        self.log_from = 0                # where log.txt starts for the next failure's type
        self.fail_at = self.on_purpose = None    # the section to fail on purpose, and whether it did
        self.sections = None             # runsections.Sections of a plan that has any
        self.flash_ran = False           # the flasher was started (summary.json: flash_ran)

    def rel(self, p):
        return p if os.path.isabs(p) else os.path.join(self.here, p)

    def note(self, text):
        self.log.write(text + '\n')
        self.log.flush()

    def mark(self):
        """The next failure is typed from here on in log.txt."""
        self.log.flush()
        self.log_from = os.path.getsize(os.path.join(self.run_dir, 'log.txt'))

    def call(self, cmd, cwd=None, timeout=600):
        """Run a command, its output to the log; -> (returncode, last output line)."""
        self.note('$ ' + ' '.join(cmd))
        r = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=timeout)
        self.note(r.stdout + r.stderr)
        lines = [l for l in (r.stdout + r.stderr).splitlines() if l.strip()]
        return r.returncode, (lines[-1].strip() if lines else '')

    # --- lock and flash ---------------------------------------------------------

    def lock(self, *args):
        cmd = self.settings.get('lock')
        if not cmd or self.emulator:
            return 0, 'no lock'
        return self.call(shlex.split(cmd, posix=False) + list(args), timeout=900)

    def flash(self):
        g = self.settings.get
        image = self.rel(g('flash'))
        digest = sha256(image)
        if os.environ.get(FLASH_DONE_ENV):
            # whoever started this run flashed the image already and read its OS back: nothing is sent
            done, _, why = os.environ[FLASH_DONE_ENV].partition(' ')
            if done != digest:
                raise RuntimeError('%s names another OS file than flash =' % FLASH_DONE_ENV)
            return digest, 'flashed before this run: ' + (why or 'no detail given')
        if not self.emulator:
            ok, why = self.emulator_gate(digest)
            if not ok:
                raise RuntimeError(why)
        cmd = [sys.executable, '-m', 'elkflash', 'upgrade', image, '--yes', '--no-confirm',
               '--wait', '--quiet', '--log', os.path.join(self.run_dir, 'elkflash.log')]
        if ',' in self.port:
            i, o = [p.strip() for p in self.port.split(',', 1)]
            cmd += ['--in-port', i, '--out-port', o]
        else:
            cmd += ['--port', self.port]
        lock = g('lock')
        if lock and not self.emulator:
            cmd = shlex.split(lock, posix=False) + ['run', self.unit, '--'] + cmd
        self.flash_ran = True            # from here on the flasher may have reached the unit
        rc, last = self.call(cmd, cwd=g('elkflash'), timeout=900)
        if rc == STALL_EXIT and not self.emulator:
            raise FlashStalled(digest, last)
        if rc:
            raise RuntimeError('flash failed: ' + last)
        return digest, check_flash_os(last, g('flash-os') or expected_os(image))

    def under_lock(self, cmd):
        lock = self.settings.get('lock')
        if lock and not self.emulator:
            return shlex.split(lock, posix=False) + ['run', self.unit, '--'] + cmd
        return cmd

    def stall_branch(self):
        """The flash stalled: the person reads the screen and power cycles the unit by hand while
        elkflash usb-cycle watches it on USB (nothing opens its port), then elkflash wait reads
        it back (it answers, and on which OS). -> that line. Raises when the power cycle was not
        seen or the unit does not answer after it; the unit then stays marked as stalled."""
        g = self.settings.get
        stop = os.path.join(self.run_dir, 'usb-cycle.stop')
        wlog = os.path.join(self.run_dir, 'usb-cycle.log')
        watch = self.under_lock([sys.executable, '-m', 'elkflash', 'usb-cycle', '--port', self.port,
                                 '--timeout-total', str(STALL_WATCH_LIMIT), '--stop-file', stop])
        self.note('$ ' + ' '.join(watch))
        with open(wlog, 'w', encoding='utf-8') as fh:
            w = subprocess.Popen(watch, cwd=g('elkflash'), stdout=fh, stderr=subprocess.STDOUT)
        what = STALL_HAND % self.unit
        flag = os.environ.get('ANALOGRUN_LISTEN_FILE')
        if flag:
            # the host (elkbench) asks the person, as at a power-cycle step, and removes the file
            # once they have said it is done
            with open(flag, 'w', encoding='utf-8') as fh:
                json.dump({'what': what, 'since': time.time(), 'power_cycle': True}, fh)
            while os.path.exists(flag) and (w.poll() is None or w.returncode == 0):
                time.sleep(0.5)
            said_done = not os.path.exists(flag)
            if not said_done:
                os.remove(flag)
        else:
            print('STALL: ' + what + '.', file=self.stdout)
            while input('  type done when it is on its start screen: ').strip().lower() != 'done':
                pass
            said_done = True
        if said_done:
            deadline = time.monotonic() + STALL_SEEN_WAIT
            while w.poll() is None and time.monotonic() < deadline:
                time.sleep(0.5)
        if w.poll() is None:
            open(stop, 'w').close()
            try:
                w.wait(timeout=30)
            except subprocess.TimeoutExpired:
                pass
        with open(wlog, encoding='utf-8', errors='replace') as fh:
            said = [l.strip() for l in fh.read().splitlines() if l.strip()]
        self.note('\n'.join(said))
        if w.returncode != 0:
            raise RuntimeError('the power cycle was not seen on USB (usb-cycle exit %s: %s); the unit stays '
                               'marked as stalled and the claim is kept' % (w.returncode, said[-1] if said else ''))
        rc, last = self.call(self.under_lock([sys.executable, '-m', 'elkflash', 'wait', '--port', self.port,
                                              '--timeout-total', '90']), cwd=g('elkflash'), timeout=300)
        if rc:
            raise RuntimeError('it does not answer after the power cycle: ' + last)
        return last

    def emulator_gate(self, digest):
        run = self.settings.get('emulator-run')
        if not run:
            return False, 'a hardware flash needs emulator-run = a passing emulator run of this plan'
        try:
            with open(os.path.join(self.rel(run), 'summary.json'), encoding='utf-8') as fh:
                s = json.load(fh)
        except OSError as e:
            return False, 'emulator-run has no summary.json: %s' % e
        if not (s.get('emulator') and s.get('pass')):
            return False, 'emulator-run %s did not pass in the emulator' % run
        if s.get('flash_sha256') != digest:
            return False, 'emulator-run flashed a different OS file (sha256 differs)'
        return True, ''

    # --- audio --------------------------------------------------------------------

    def audio(self, op, a):
        g = self.settings.get
        py = shlex.split(g('audio-python', sys.executable), posix=False)
        tools = g('audio-tools', '')
        wav = lambda n: os.path.join(self.run_dir, n + '.wav')
        if op == 'audio-tone':
            cmd = py + [os.path.join(tools, 'asio_tone.py'), g('audio-driver', ''), wav(a[1]), a[0], '0']
            cmd += a[2:3]
        elif op == 'audio-record':
            cmd = py + [os.path.join(tools, 'asio_rec.py'), 'rec', g('audio-driver', ''), a[0], wav(a[1])]
        elif op == 'audio-dropouts':
            cmd = py + [os.path.join(tools, 'audiocheck.py'), 'dropouts', wav(a[0]), '--quiet']
            cmd += ['--ch', a[1]] if len(a) > 1 else []
        elif op == 'audio-compare':
            ref = a[0] if a[0].endswith('.wav') else a[0] + '.wav'
            ref = ref if os.path.isabs(ref) else os.path.join(self.rel(g('refs', 'refs')), ref)
            cmd = py + [os.path.join(tools, 'audiocheck.py'), 'compare', ref, wav(a[1]), '--quiet',
                        '--png', os.path.join(self.run_dir, a[1] + '-compare.png')]
            cmd += ['--ch', a[2]] if len(a) > 2 else []
        else:
            raise ValueError('unknown step %r' % op)
        rc, last = self.call(cmd)
        if rc:
            raise AssertionError('%s %s: %s' % (op, ' '.join(a), last))

    # --- the run ------------------------------------------------------------------

    def runner(self):
        """The step runner's module: analogrun, or digirun for a Digitone plan."""
        if self.unit not in DIGI_UNITS:
            import analogrun
            analogrun.OUT = self.log
            return analogrun
        where = self.settings.get('digirun') or os.environ.get('DIGIRUN_PATH')
        if where:
            where = self.rel(where)
            sys.path.insert(0, os.path.dirname(where) if where.endswith('.py') else where)
        import digirun
        return digirun

    def run(self):
        t0 = time.monotonic()
        digest = None
        self.fail_at = os.environ.get(runsections.ON_PURPOSE_ENV)
        if self.fail_at and not self.emulator:   # before the claim, the flash and the port
            self.results.append(('fail on purpose', 'FAIL', 'only in the emulator: nothing was sent'))
            return self.finish(t0, digest)
        try:
            mod = self.runner()
        except ImportError as e:
            self.results.append(('runner', 'FAIL', 'no digirun.py (digirun = its folder): %s' % e))
            return self.finish(t0, digest)
        if self.din and 'din' not in inspect.signature(mod.Session).parameters:
            self.results.append(('din', 'FAIL', 'this digirun.py has no DIN legs (send/capture ... din)'))
            return self.finish(t0, digest)
        # digirun prints what its steps report: into the log, as analogrun's OUT does
        with contextlib.redirect_stdout(self.log) if mod.__name__ == 'digirun' else contextlib.nullcontext():
            return self.run_with(mod, t0)

    def run_with(self, runner, t0):
        link = Link(self, runner)
        digest = None
        if any(runsections.kind(n) for n, _ in self.steps):
            self.sections = runsections.Sections(self, link, runner)
        try:
            rc, last = self.lock('claim', self.unit, '--for', 'test plan ' + self.name,
                                 '--wait', '--timeout', '10m')
            if rc:
                self.results.append(('claim', 'FAIL', last))
                return self.finish(t0, digest)
            self.claimed = bool(self.settings.get('lock')) and not self.emulator
            stall = None
            if self.settings.get('flash'):
                try:
                    digest, last = self.flash()
                    self.results.append(('flash', 'ok', last))
                except FlashStalled as e:
                    digest = e.args[0]
                    self.stall = {'flash': e.args[1], 'cycled': False}
                    self.note('flash stalled on the restart: ' + e.args[1])
                    try:
                        back = self.stall_branch()
                    except Exception as e2:      # noqa: BLE001
                        self.results.append(('flash', 'FAIL', 'stalled on its restart, new OS written: %s' % e2))
                        return self.finish(t0, digest)
                    self.stall['cycled'] = True
                    try:                         # as a flash that did not stall: only on the flashed OS
                        back = check_flash_os(back, self.settings.get('flash-os') or
                                              expected_os(self.rel(self.settings.get('flash'))))
                    except RuntimeError as e3:
                        self.results.append(('flash', 'FAIL', 'stalled on its restart, power cycled by hand: %s'
                                             % e3))
                        return self.finish(t0, digest)
                    self.results.append(('flash', 'ok', 'stalled on its restart (new OS written), power cycled '
                                         'by hand, no reflash; ' + back))
                    stall = True
                except Exception as e:           # noqa: BLE001
                    self.results.append(('flash', 'FAIL', str(e)))
                    return self.finish(t0, digest)
            try:
                link.open()
            except Exception as e:               # noqa: BLE001
                if not (self.sections and self.sections.own_part()):
                    raise
                self.note('the port did not open: %s' % e)    # the cleanup asks again, and says why it can't start
            pause_file = os.environ.get(runpause.ENV)
            if pause_file and link.session is not None and self.unit not in DIGI_UNITS and not link.session.record_refs:
                self.pauses = runpause.Pauses(self, link, pause_file)
            failed = False
            if stall:
                # the stall branch's readback, before the plan's own steps: the screen, and on an
                # analoghealth build (the plan reads stats) stats twice STALL_STATS_GAP s apart
                lines = ['shot stall-readback.png']
                if any(shlex.split(l, comments=True)[:1] == ['stats'] for _, ls in self.steps for l in ls):
                    lines += ['stats', 'wait %d' % STALL_STATS_GAP, 'stats']
                self.note('[stall readback]')
                try:
                    for line in lines:
                        self.note('  ' + line)
                        link.session.step(line)
                    self.results.append(('stall readback', 'ok', '; '.join(lines)))
                except Exception as e:           # noqa: BLE001
                    self.results.append(('stall readback', 'FAIL', '%s: %s' % (type(e).__name__, e)))
                    failed = True
                    if self.sections:
                        self.sections.stopped('stall readback', line)
            i = 0
            while i < len(self.steps):
                name, lines = self.steps[i]
                i += 1
                if on_fail(name):
                    if self.pauses and self.pauses.read:
                        pass                     # read when the run paused, as the failure left it
                    elif failed and link.session is not None:
                        self.readout(link.session, name, lines)
                    else:
                        self.results.append((name, 'skip', 'no answer from the unit' if failed else
                                             'nothing failed'))
                    continue
                sec = runsections.kind(name)
                if sec == 'always':
                    continue                     # at the end, below
                if sec == 'recover':
                    self.results.append((name, 'skip', 'only by name, in a handover'))
                    continue
                if failed or (self.emulator and name.endswith('(hardware)')):
                    self.results.append((name, 'skip', ''))
                    continue
                self.note('[%s]' % name)
                err, ran = self.section(link, name, list(lines))
                if err is None and name == self.fail_at:
                    self.on_purpose, failed = name, True
                    self.results.append((name, 'FAIL', runsections.ON_PURPOSE_SAID))
                    if self.sections:
                        self.sections.stop = dict(runsections.ON_PURPOSE, missed_key=False)
                    continue
                if err is None:
                    self.results.append((name, 'ok', ''))
                    if self.pauses:
                        self.pauses.passed(i - 1)
                    if self.sections:
                        self.sections.fresh = False
                    continue
                self.results.append((name, 'FAIL', '%s: %s' % (type(err).__name__, err)))
                if self.sections and self.sections.goes_on(name, ran):
                    continue
                to = self.pauses.failed(i - 1, ran[-1], ran) if self.pauses else None
                if to is None:
                    failed = True
                    if self.sections:
                        self.sections.stopped(name, ran[-1])
                else:
                    i = to
            if self.sections:
                self.sections.clean(any(r[1] == 'FAIL' for r in self.results))
        finally:
            link.close()
            if hasattr(runner, 'OUT'):
                runner.OUT = None
        return self.finish(t0, digest)

    def section(self, link, name, lines):
        """Run a section's lines. -> (None, lines run), or (its failure, lines run with the failing
        one last)."""
        k = 0
        try:
            while k < len(lines):
                try:
                    self.line(link.session, lines, k)
                except Exception as e:           # noqa: BLE001 - recorded as the step's failure
                    import traceback
                    traceback.print_exc(file=self.log)
                    if not (self.pauses and self.pauses.repeat(
                            name, lines[k], e, lambda: self.line(link.session, lines, k))):
                        return e, lines[:k + 1]
                k += 1
                self.waits(link, name)
            return None, lines
        finally:
            self.waits(link, name)

    def waits(self, link, name):
        """Keep the screen waits the session noted since the last call."""
        got = getattr(link.session, 'screen_waits', [])
        for ref, ms, since in got[link.seen:]:
            self.screen_waits.append({'step': name, 'ref': ref, 'ms': ms, 'since_step_before_ms': since})
        link.seen = len(got)

    def line(self, session, lines, k):
        """Run lines[k]; a wait folded into the check after it puts the merged lines in their place."""
        line = lines[k]
        self.note('  ' + line)
        words = shlex.split(line, comments=True)
        if words and words[0].lower() not in runsections.NO_SENDS:
            self.sent = True
        merged = None if session.record_refs else merge_wait(line, lines[k + 1:k + 3])
        if merged:
            # wait N then expect-screen: poll from now instead, so the
            # check passes as soon as the screen is right (see merge_wait)
            self.note('    (waiting for the screen instead)')
            lines[k + 1:k + 1 + len(merged)] = merged
        elif words and words[0].startswith('audio-'):
            self.audio(words[0], words[1:])
        elif words and words[0].lower() == 'listen' and self.emulator:
            self.note('    (nobody listens to the emulator: skipped)')
        else:
            session.step(line)

    def readout(self, session, name, lines):
        """An [on fail] section after a failure: every line, whatever the one before did."""
        self.note('[%s] (after the failure)' % name)
        errors = []
        for line in lines:
            self.note('  ' + line)
            try:
                session.step(line)
            except Exception as e:           # noqa: BLE001 - recorded, the next line still runs
                self.note('    failed: %s: %s' % (type(e).__name__, e))
                errors.append('%s: %s: %s' % (line.split()[0], type(e).__name__, e))
        self.results.append((name, 'readout', '%d of %d step(s) done%s' % (
            len(lines) - len(errors), len(lines), '; ' + '; '.join(errors) if errors else '')))

    def failure_type(self, first):
        """A failed run's failure type (elkbench's failtypes, found by ELKBENCH_FAILTYPES) as a dict, or
        None when there is no failtypes (a run outside elkbench). From log.txt, the first failure and,
        for a flash, the flasher's log. Never raises: an error becomes {'error': ...}."""
        path = os.environ.get('ELKBENCH_FAILTYPES')
        if not path or not os.path.isfile(path):
            return None
        try:
            import importlib.util
            spec = importlib.util.spec_from_file_location(
                'elkbench_failtypes_%s' % hashlib.sha256(os.path.abspath(path).encode()).hexdigest()[:12], path)
            ft = sys.modules.get(spec.name)
            if ft is None:                   # registered first: its dataclass looks its module up
                ft = importlib.util.module_from_spec(spec)
                sys.modules[spec.name] = ft
                try:
                    spec.loader.exec_module(ft)
                except BaseException:
                    sys.modules.pop(spec.name, None)
                    raise
            self.log.flush()
            with open(os.path.join(self.run_dir, 'log.txt'), encoding='utf-8', errors='replace') as fh:
                fh.seek(max(self.log_from, self.pauses.log_from if self.pauses else 0))    # past failures already dealt with
                # not the commands it ran: the flasher's command line would make every failure a flash's
                text = ''.join(l for l in fh if not l.startswith('$ '))
            if first:
                text += '\nfirst failure, %s: %s\n' % (first[0], first[2])
            g = self.settings.get
            want = (g('flash-os') or expected_os(self.rel(g('flash')))) if g('flash') else None
            flog = os.path.join(self.run_dir, 'elkflash.log')
            flash_log = None
            if os.path.isfile(flog):
                with open(flog, encoding='utf-8', errors='replace') as fh:
                    flash_log = fh.read()
            return ft.classify(text, expected_os=want, flash_log=flash_log).as_dict()
        except Exception as e:           # noqa: BLE001 - typing must never fail or hide the run's result
            return {'error': '%s: %s' % (type(e).__name__, e)}

    def finish(self, t0, digest):
        s = self.sections
        if s:
            s.not_reached()
        ok = all(r[1] != 'FAIL' for r in self.results) and any(r[1] == 'ok' for r in self.results)
        first = next((r for r in self.results if r[1] == 'FAIL'), None)
        summary = {'plan': self.path, 'name': self.name, 'unit': self.unit, 'emulator': self.emulator,
                   'pass': ok, 'seconds': round(time.monotonic() - t0, 1), 'flash_sha256': digest,
                   'steps': [{'step': n, 'result': r, 'detail': d} for n, r, d in self.results],
                   'screen_waits': self.screen_waits}
        p = self.pauses
        recovered = ok and bool(p and p.recovered())
        if recovered:
            ok = summary['pass'] = False     # never a pass: `verdict` says what it is
            first = next((r for r in self.results if r[1] == 'recovered'), None)
        verdict = runpause.RECOVERED if recovered else 'PASS' if ok else 'FAIL'
        if p and (p.done or p.repeats):
            summary.update(verdict=verdict, handovers=p.done, repeated_reads=p.repeats)
        if p and p.why_not:
            summary['not_handed_over'] = p.why_not
        if s:
            summary.update(s.summary())
        if self.on_purpose:
            summary['on_purpose'] = self.on_purpose
            summary.setdefault('stop', dict(runsections.ON_PURPOSE, missed_key=False))
        if self.stall:
            summary['stall'] = self.stall
        if self.flash_ran:
            summary['flash_ran'] = True
        if not ok:
            failure = dict(runsections.ON_PURPOSE) if first and first[0] == self.on_purpose else \
                (p.done or p.repeats)[0]['failure'] if recovered else (
                p and p.kind_of(first) or s and s.kind_of(first) or self.failure_type(first))
            if failure:
                summary['failure'] = failure
        with open(os.path.join(self.run_dir, 'summary.json'), 'w', encoding='utf-8') as fh:
            json.dump(summary, fh, indent=1)
        if self.claimed and self.stall and not self.stall['cycled']:
            # a stalled unit is not released: the owner decides what happens next (TSG 3a)
            self.claimed = False
            print('the %s STALLED on its restart and was not seen power-cycled: the claim is kept' % self.unit,
                  file=self.stdout)
        if self.claimed:
            note = 'test plan %s: %s' % (self.name, verdict if ok or recovered else 'FAIL at %s' % (
                first[0] if first else 'a step before its cleanup'))
            if self.stall:
                note += "; the flash stalled on its restart, power cycled by hand"
            if self.settings.get('note'):
                note += '; ' + self.settings['note']
            self.lock('release', self.unit, '--note', note)
        self.log.close()
        lines = ['%s on %s: %s (%d steps, %.0f s) - %s' % (
            self.name, 'the emulator' if self.emulator else self.unit, verdict,
            len(self.results), summary['seconds'], self.run_dir)]
        if not self.quiet or not ok:
            lines += ['  %-4s %s' % (r, n) for n, r, _ in self.results]
        if self.stall:
            lines.append('STALL: the flash stalled on its restart (new OS written; no reflash): %s' % (
                'power cycled by hand, read back' if self.stall['cycled'] else
                'not seen power-cycled, the unit stays marked as stalled and the claim is kept'))
        if p:
            lines += p.lines()
        if s:
            lines += s.lines()
        if first and not recovered and not (s and s.failed_before):    # else the first one came before this part
            lines.append('first failure, %s: %s' % (first[0], first[2]))
        print('\n'.join(lines), file=self.stdout)
        return runpause.RECOVERED_EXIT if recovered else 0 if ok else \
            runsections.WENT_ON_EXIT if s and s.went_on_only() else 1


def run_plan(path, port=None, quiet=False, din=None, din_probe=None):
    if parse(path)[0].get('unit') in DIGI_UNITS and ('analogrun' in sys.modules or 'elkrpc' in sys.modules):
        # analogrun's elkrpc / midisock are loaded here: digirun needs its own, in a new process
        cmd = [sys.executable, os.path.abspath(__file__), path] + (['--port', port] if port else []) + \
            (['--din', din] if din else []) + (['--din-probe', din_probe] if din_probe else []) + \
            (['--quiet'] if quiet else [])
        r = subprocess.run(cmd, capture_output=True, text=True)
        print(r.stdout, end='')
        sys.stderr.write(r.stderr)
        return r.returncode
    return Plan(path, port, quiet, din, din_probe).run()


if __name__ == '__main__':
    import argparse
    ap = argparse.ArgumentParser(description='run a test plan (see the module docstring)')
    ap.add_argument('plan')
    ap.add_argument('--port')
    ap.add_argument('--din')
    ap.add_argument('--din-probe')
    ap.add_argument('--quiet', action='store_true')
    args = ap.parse_args()
    import midiwatch
    try:
        rc = run_plan(args.plan, args.port, args.quiet, args.din, args.din_probe)
    except midiwatch.Stuck as e:
        print('error: %s' % e, flush=True)
        rc = midiwatch.STUCK_EXIT
    # after a hung winmm call a normal exit can wait on it for good
    sys.exit(midiwatch.exit_if_stuck(rc))
