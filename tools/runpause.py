# SPDX-License-Identifier: GPL-2.0-or-later
"""A plan that pauses at an unexpected state instead of ending (testplan.py uses it).

Off unless the host sets ANALOGRUN_HANDOVER_FILE; without it a plan stops at its first failure,
as always. With it, a failed section is typed (testplan's failure_type) and, by who acts first:

- `elkbench`: a read (READS) that failed is repeated once on a port opened again, waiting up to
  ANSWER_WAIT s for the unit to answer; anything else waits for an answer and is then handed over;
- `thread`: the run pauses. The [on fail] readouts run, a screenshot is saved, every key is let go
  and the port is closed, so another process can look and send steps. Then the run waits;
- `owner` (hands on the unit): the run stops, as without this module. So does a failed flash,
  which happens before the sections and never comes here.

The pause is a file, ANALOGRUN_HANDOVER_FILE: what failed, its type, what may happen next and until
when. The host answers with FILE.answer: {'id', 'action': 'retry' | 'skip' | 'end', 'cause'}, and
keeps the steps it sent in FILE.steps. An answer that can't be taken (the next section's first
screen is not there yet) is refused in the pause file (`refused`, `refused_id`) and the pause goes
on, on the same clock. FILE.count holds the run's handovers over all parts of a plan.

Limits, kept here so that they hold with a silent or dead host: LIMIT_S per handover and MOST per
run (ANALOGRUN_HANDOVER_SECONDS may only shorten the time); after a missed key the CPU is read
first, and CPU_END % or more ends the run; a section that wrote to a slot is retried only from
the setup; a failed check of what the plan tests stays FAIL, and so does a skipped section.
A run that recovered ends with the verdict PASS AFTER RECOVERY and exit RECOVERED_EXIT, and its
summary.json keeps `pass` false: nothing that asks for a pass takes it for one.
"""
import json
import os
import re
import shlex
import time

ENV = 'ANALOGRUN_HANDOVER_FILE'
LIMIT_S = 900                  # s one handover may take
MOST = 3                       # handovers in one run, over all its parts
CPU_GAP = 2                    # s between the two CPU readings
CPU_END = 98.0                 # % CPU after a missed key at which the run ends
ANSWER_WAIT = 60               # s to wait for a silent unit to answer again
REPEATS = 3                    # reads repeated in one part
RECOVERED = 'PASS AFTER RECOVERY'
RECOVERED_EXIT = 20
POLL = 0.3

READS = ('ping', 'stats', 'shot', 'expect-screen', 'dump', 'peek-set')
# steps whose failure says nothing about what the plan tests; any other step is a check
NOT_CHECKS = ('tap', 'hold', 'release', 'keys', 'turn', 'pad', 'padplay', 'wait', 'say', 'shot', 'key-wait',
              'save-wait', 'cc', 'nrpn', 'note', 'bend', 'at', 'pc', 'spp', 'dump', 'peek-set')
KEYS = ('tap', 'hold', 'release', 'keys', 'turn', 'pad', 'padplay', 'tap-noreply')
SLOT_WRITES = ('save-project', 'save-kit', 'send')
SETUP_NAMES = ('start', 'setup', 'cleanup')
LATE = re.compile(r'^(always|recover)\s', re.I)
CPU_LINE = re.compile(r'CPU (\d+(?:\.\d+)?) %')


def words(line):
    try:
        return shlex.split(line, comments=True)
    except ValueError:
        return line.split()


def op_of(line):
    w = words(line)
    return w[0].lower() if w else ''


def proves(lines):
    """The kinds in a section's `say proves KIND: how` lines."""
    return {w[2].lower().rstrip(':') for w in map(words, lines)
            if len(w) > 2 and w[0].lower() == 'say' and w[1].lower().rstrip(':') == 'proves'}


def is_setup(name, lines):
    """A section that only builds or tears down state: `say proves setup`, or, without a proves
    line, a name that starts with start, setup or cleanup."""
    kinds = proves(lines)
    return kinds == {'setup'} or not kinds and name.strip().lower().startswith(SETUP_NAMES)


def is_feature_check(name, lines, line):
    """Whether `line`, which failed, checks what the plan tests: any check outside the setup."""
    return not is_setup(name, lines) and op_of(line) not in NOT_CHECKS


def first_screen(lines):
    """The expect-screen a section starts with (after say, wait and shot lines at most), or None.
    One with else-tap= sends a key itself, so it can't be asked beforehand."""
    for line in lines:
        w = words(line)
        op = w[0].lower() if w else ''
        if op == 'expect-screen':
            return None if any(x.startswith('else-tap=') for x in w) else line
        if op not in ('', 'say', 'wait', 'shot'):
            return None
    return None


def quiet_step(plan, link, line):
    """Run `line`; -> whether it passed. Its failure is noted only."""
    if link.session is None:
        return False
    try:
        plan.note('  ' + line)
        link.session.step(line)
        return True
    except Exception as e:               # noqa: BLE001
        plan.note('    failed: %s: %s' % (type(e).__name__, e))
        return False


def cpu(plan, link):
    """The higher of two CPU readings, or None when the build gives none."""
    plan.log.flush()
    log = os.path.join(plan.run_dir, 'log.txt')
    at = os.path.getsize(log)
    if not quiet_step(plan, link, 'stats'):
        return None
    time.sleep(CPU_GAP)
    quiet_step(plan, link, 'stats')
    plan.log.flush()
    with open(log, encoding='utf-8', errors='replace') as fh:
        fh.seek(at)
        got = [float(x) for x in CPU_LINE.findall(fh.read())]
    return max(got) if got else None


def read_json(path, default=None):
    try:
        with open(path, encoding='utf-8') as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return default


def write_json(path, data):
    """Whole or not at all; a reader on Windows may hold the old file open for a moment."""
    tmp = '%s.%d.tmp' % (path, os.getpid())
    with open(tmp, 'w', encoding='utf-8') as fh:
        json.dump(data, fh, indent=1)
    for k in range(50):
        try:
            return os.replace(tmp, path)
        except PermissionError:
            if k == 49:
                raise
            time.sleep(0.1)


def remove(path):
    for _ in range(50):
        try:
            return os.remove(path)
        except FileNotFoundError:
            return
        except PermissionError:
            time.sleep(0.1)


def seconds():
    try:
        return max(0.0, min(LIMIT_S, float(os.environ.get('ANALOGRUN_HANDOVER_SECONDS') or LIMIT_S)))
    except ValueError:
        return LIMIT_S


class Pauses:
    """The pauses of one plan run (one part of a plan the host runs in parts)."""

    def __init__(self, plan, link, path):
        self.plan, self.link, self.path = plan, link, path
        self.done = []                   # this part's handovers, for summary.json
        self.repeats = []                # reads repeated on a port opened again
        self.failures = []               # {'at': index in plan.results, 'section', 'stays'} not recovered
        self.kinds = {}                  # index in plan.results -> its failure type
        self.log_from = 0                # where log.txt starts for the next failure's type
        self.why_not = None              # why the last failure was not handed over
        self.read = False                # whether the [on fail] sections read the last failure

    def used(self):
        return len(read_json(self.path + '.count', []) or [])

    def recovered(self):
        return bool(self.repeats) or any(r[1] == 'recovered' for r in self.plan.results)

    # --- a read repeated ----------------------------------------------------------------

    def repeat(self, name, line, err, run):
        """Repeat `line` once on a port opened again, when it is a read that got no answer.
        -> whether it then passed."""
        if op_of(line) not in READS or 'else-tap=' in line or isinstance(err, AssertionError) \
                or len(self.repeats) >= REPEATS:
            return False
        detail = '%s: %s' % (type(err).__name__, err)
        kind = self.plan.failure_type((name, 'FAIL', detail)) or {}
        if kind.get('actor') != 'elkbench':
            return False
        self.plan.note('    no answer to a read: the port is opened again (up to %d s) and the read repeated once'
                       % ANSWER_WAIT)
        if not self.answers():
            return False
        try:
            run()
        except Exception as e:           # noqa: BLE001 - the first failure is the section's
            self.plan.note('    failed again: %s: %s' % (type(e).__name__, e))
            return False
        self.mark()
        self.repeats.append({'section': name, 'line': line, 'detail': detail, 'failure': kind})
        return True

    def answers(self, wait=None):
        """Open the port again until the unit answers a ping, up to `wait` s."""
        end = time.monotonic() + (ANSWER_WAIT if wait is None else wait)
        while True:
            self.link.close()
            try:
                self.link.open()
                self.link.session.step('ping')
                return True
            except Exception as e:       # noqa: BLE001 - tried again until the time is up
                if time.monotonic() >= end:
                    self.plan.note('    no answer: %s: %s' % (type(e).__name__, e))
                    return False
            time.sleep(1)

    # --- the pause ----------------------------------------------------------------------

    def passed(self, i):
        """Section i passed: its earlier failures are recovered, unless they stay."""
        for f in [f for f in self.failures if f['section'] == i and not f['stays']]:
            n, _, detail = self.plan.results[f['at']]
            self.plan.results[f['at']] = (n, 'recovered', detail)
            self.failures.remove(f)

    def failed(self, i, line, ran):
        """Section i failed at `line`, after running `ran` (its lines, that one last).
        -> the index of the section to go on with, or None: the run ends."""
        plan = self.plan
        name, lines = plan.steps[i]
        detail = plan.results[-1][2]
        self.why_not, self.read = None, False
        kind = plan.failure_type((name, 'FAIL', detail))
        self.kinds[len(plan.results) - 1] = kind
        stays = is_feature_check(name, lines, line)
        self.failures.append({'at': len(plan.results) - 1, 'section': i, 'stays': stays})
        if not kind or kind.get('error'):
            return self.no('the failure could not be typed')
        if kind.get('actor') not in ('thread', 'elkbench'):
            return self.no('it needs hands on the unit')
        used = self.used()
        if used >= MOST:
            return self.no('%d handovers in this run already, the most allowed' % used)
        reads_only = None
        if kind['actor'] == 'elkbench':
            self.answers()               # its own wait first, then the thread looks
        # a key that got no answer at all is typed as a silent unit: a missed key too
        if kind.get('type', '').startswith('key') or op_of(line) in KEYS:
            cpu = self.cpu()
            if cpu is None:
                reads_only = 'a key was missed and this build gives no stats, so the CPU is not known'
            elif cpu >= CPU_END:
                return self.no('CPU %.1f %% after a missed key (%g %% or more ends the run)' % (cpu, CPU_END))
        n = used + 1
        for sec, body in plan.steps:     # the state as the failure left it, before anything is changed
            if sec.lower().startswith('on fail') and self.link.session is not None:
                plan.readout(self.link.session, sec, body)
                self.read = True
        shot = 'handover-%d.png' % n
        shot = shot if self.quiet_step('shot ' + shot) else None
        keys = self.link.close()
        wrote = any(op_of(l) in SLOT_WRITES for l in ran) or bool(plan.settings.get('writes')) and any(
            op_of(l) in KEYS for l in ran)
        now = time.time()
        rec = {'n': n, 'most': MOST, 'plan': plan.name, 'section': name, 'line': line, 'detail': detail,
               'failure': kind, 'feature_check': stays, 'wrote': wrote, 'reads_only': reads_only,
               'keys_released': keys, 'run_dir': plan.run_dir, 'shot': shot, 'since': now,
               'until': now + seconds(), 'next': self.after(i)}
        rec['retry_from'] = self.retry_from(i, wrote)
        for x in ('.answer', '.steps'):
            remove(self.path + x)
        write_json(self.path + '.count', (read_json(self.path + '.count', []) or []) + [
            {'n': n, 'section': name, 'since': now}])
        write_json(self.path, rec)
        plan.note('[handover %d of %d] %s: keys let go, port closed, waiting up to %d s' % (n, MOST, name, seconds()))
        out = None
        try:
            out = self.wait(i, rec)
        finally:
            rec['steps'] = read_json(self.path + '.steps', []) or []
            rec['seconds'] = round(time.time() - now, 1)
            rec['refused'] = rec.pop('refusals', [])
            rec.pop('refused_id', None)
            self.done.append(rec)
            for x in ('', '.answer', '.steps'):
                remove(self.path + x)
            self.mark()
            plan.note('[handover %d] %s; cause: %s; %d step(s) by hand' % (
                n, rec.get('action', 'ended'), rec.get('cause') or 'not said', len(rec['steps'])))
        return out

    def no(self, why):
        self.why_not = why
        self.plan.note('    not handed over: %s' % why)
        return None

    def wait(self, i, rec):
        end = time.monotonic() + seconds()
        while time.monotonic() < end:
            a = read_json(self.path + '.answer')
            if not a:
                time.sleep(POLL)
                continue
            # the port is this runner's again from here until it says it still waits: no hand steps meanwhile
            write_json(self.path, dict(rec, resuming=True))
            remove(self.path + '.answer')
            rec['cause'] = a.get('cause') or rec.get('cause')
            action = a.get('action')
            if action == 'end':
                rec['action'] = 'ended by the thread'
                return None
            why, to = self.resume(i, rec, action)
            if why is None:
                rec['action'] = {'retry': 'retried', 'skip': 'skipped'}[action]
                rec['went_on_with'] = self.plan.steps[to][0] if to < len(self.plan.steps) else None
                return to
            rec.setdefault('refusals', []).append(why)
            write_json(self.path, dict(rec, refused=why, refused_id=a.get('id')))
        rec['action'] = 'ended: no answer in %d s' % seconds()
        return None

    def resume(self, i, rec, action):
        """-> (why not, None) or (None, the section to go on with), the port open again."""
        if action == 'skip':
            to = self.after(i, index=True)
        elif action == 'retry':
            wrote = rec['wrote'] or any(op_of(s.get('step', '')) in SLOT_WRITES
                                        for s in read_json(self.path + '.steps', []) or [])
            to = self.retry_from(i, wrote, index=True)
            if to is None:
                return ('[%s] wrote to a slot, so it is retried only from the setup, and this part of the plan '
                        'has none: skip it or end the run' % rec['section']), None
        else:
            return 'action is retry, skip or end, not %r' % action, None
        try:
            self.link.open()
        except Exception as e:           # noqa: BLE001
            self.link.close()
            return 'the port did not open: %s: %s' % (type(e).__name__, e), None
        steps = self.plan.steps
        if to >= len(steps) or steps[to][0].lower().startswith('on fail'):
            rec['screen_check'] = 'no section follows'
            return None, to
        check = first_screen(steps[to][1])
        if check is None:
            rec['screen_check'] = '[%s] starts with no screen check: the screen was not checked before going on' \
                % steps[to][0]
            self.plan.note('    ' + rec['screen_check'])
            return None, to
        try:
            self.plan.note('  %s (before going on)' % check)
            self.link.session.step(check)
        except Exception as e:           # noqa: BLE001
            self.link.close()
            return 'not the screen [%s] starts from: %s' % (steps[to][0], e), None
        rec['screen_check'] = '[%s]: %s matched' % (steps[to][0], words(check)[1])
        return None, to

    def lines(self):
        """What happened, for the run's result."""
        out = ['repeated by elkbench, %s: %s (%s)' % (r['section'], r['line'], r['detail']) for r in self.repeats]
        for h in self.done:
            out.append('handover %d, %s: %s; cause: %s; %s%s' % (
                h['n'], h['section'], h.get('action', 'ended'), h.get('cause') or 'not said',
                h.get('screen_check') or 'the run did not go on',
                '; a failed check of what the plan tests: it stays FAIL' if h['feature_check'] else ''))
            out += ['handover %d sent%s: %s%s' % (h['n'], ', from [%s]' % s['recover'] if s.get('recover') else '',
                                                  s.get('step'), '' if s.get('ok', True) else ' (failed)')
                    for s in h['steps']]
        if self.why_not:
            out.append('not handed over: ' + self.why_not)
        return out

    # --- small parts --------------------------------------------------------------------

    def quiet_step(self, line):
        return quiet_step(self.plan, self.link, line)

    def cpu(self):
        """The higher of two CPU readings, or None when the build gives none."""
        return cpu(self.plan, self.link)

    def mark(self):
        """The next failure is typed from here on in log.txt, not from what this one left there."""
        self.plan.log.flush()
        self.log_from = os.path.getsize(os.path.join(self.plan.run_dir, 'log.txt'))

    def kind_of(self, result):
        return next((k for i, k in self.kinds.items() if self.plan.results[i] is result), None)

    def runs(self, i):
        name = self.plan.steps[i][0]
        if LATE.match(name.strip()):     # not part of the plan's flow (runsections.py)
            return False
        return not (self.plan.emulator and name.endswith('(hardware)'))

    def after(self, i, index=False):
        """The section that runs after i (its name, or its index: past the end when none does)."""
        steps = self.plan.steps
        to = next((k for k in range(i + 1, len(steps)) if self.runs(k)), len(steps))
        return to if index else steps[to][0] if to < len(steps) and not steps[to][0].lower().startswith('on fail') \
            else None

    def retry_from(self, i, wrote, index=False):
        """The section a retry of i starts from: i, or the plan's first setup section when i wrote
        to a slot; None when there is none in this part."""
        steps = self.plan.steps
        to = i if not wrote else next((k for k in range(i + 1) if self.runs(k) and is_setup(*steps[k])), None)
        return to if index or to is None else steps[to][0]
