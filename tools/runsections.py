# SPDX-License-Identifier: GPL-2.0-or-later
"""Optional plan sections (testplan.py uses it): a section's name says what it is.

    [independent NAME]   a check whose failure changes nothing for later sections. The failure is
                         recorded, every key is let go, and the run goes on; the plan ends in FAIL.
    [always NAME]        cleanup at the end, after a pass or a failure (RECORD off, say).
    [recover NAME]       written steps for a known case. Never run by the plan: the session that
                         takes a handover (runpause.py) may send them by name.

In the file: the ordinary and independent sections, then always and recover, then [on fail ...].
Rytm and A4 only. A plan without them runs as it always did.

After an independent failure the [on fail] readouts run at once, into a folder of their own; then the
port is closed (every key let go) and opened again. The run goes on only when the unit answers, the
failure needs nobody's hands and, after a missed key, the CPU is known and below CPU_END. If not, the
failure stops the run as any other. So does the next section's first screen check, if it fails.

An always section starts only when all of this holds, asked again before each: the plan sent
something, no flash failed or stalled, the last failure needs nobody's hands, the claim is still held,
the unit answers, the CPU is below CPU_END (a build with no stats: only after a missed key is that a
reason), the local write policy calls the active project a test project, and the section's own first
screen check passes. If not, it is skipped and the result says what may be left on (`say cleans:
WHAT`). A cleanup that fails, or is skipped where nothing else failed, makes the run FAIL; a clean one
never improves a result. It runs after the [on fail] readouts, so that they see the failure's state.

A host that runs a plan in parts gives the always sections as a part of their own, with what went
before in ANALOGRUN_AFTER (JSON: failed, sent, actor, missed_key, type). ANALOGRUN_CLAIM_CHECK (a JSON
command, exit 0: held) lets it say whether the claim is still held.

ANALOGRUN_FAIL_ON_PURPOSE names a section that counts as failed once all its steps went through, so that
an emulator run shows what the cleanup does after a failure. In the emulator only: a run on a unit
refuses it. The run is a FAIL as any other, and its summary says `on_purpose`.
"""
import json
import os
import re
import subprocess
import time

import runpause

KINDS = ('independent', 'always', 'recover')
NAME = re.compile(r'^(independent|always|recover)\s+(\S.*)$', re.I)
AFTER_ENV = 'ANALOGRUN_AFTER'
CLAIM_ENV = 'ANALOGRUN_CLAIM_CHECK'
ON_PURPOSE_ENV = 'ANALOGRUN_FAIL_ON_PURPOSE'
WENT_ON_EXIT = 21               # only independent sections failed: the run went on to its end
TEST_PROJECT = 'a test project'  # the write policy's word for a test project's kit 1
NO_SENDS = ('ping', 'stats', 'shot', 'wait', 'say', 'expect-screen', 'dump', 'peek-set', 'try')


ON_PURPOSE_SAID = 'failed on purpose, after its steps passed, to show the cleanup'
ON_PURPOSE = {'type': 'on purpose', 'sent': 'yes', 'actor': 'thread', 'flash_outcome': None,
              'reason': 'the run was asked to fail there'}


def kind(name):
    """'independent', 'always', 'recover' or None."""
    m = NAME.match(name.strip())
    return m.group(1).lower() if m else None


def cleans(lines):
    """What an always section cleans up, from its `say cleans: WHAT`."""
    for l in lines:
        m = re.match(r'say\s+cleans\s*:?\s+(\S.*)$', l.strip(), re.I)
        if m:
            return m.group(1).strip()
    return ''


def check(path, steps, unit, digi=()):
    """ValueError for a plan whose sections the runner could not run as they are meant."""
    late = None
    for i, (name, lines) in enumerate(steps):
        k = kind(name)
        if name.strip().lower() in KINDS:
            raise ValueError('%s: [%s] needs a name after the word' % (path, name))
        if k and unit in digi:
            raise ValueError('%s: [%s]: the %s runner has no independent, always or recover sections (Rytm and A4 '
                             'only)' % (path, name, unit))
        if k in ('always', 'recover'):
            late = name
        elif late and not name.lower().startswith('on fail'):
            raise ValueError('%s: [%s] comes after [%s]: always and recover sections come after every other one but '
                             '[on fail]' % (path, name, late))
        if k == 'always' and not runpause.first_screen(lines):
            raise ValueError('%s: [%s] does not start with a screen check: an always section starts only on the screen '
                             'it knows (an expect-screen without else-tap=, before any key)' % (path, name))


def first_line(text):
    """A failure without the picture of its pixels, which the run's result shows once."""
    return (text or '').split('\n', 1)[0]


def at_first_screen(ran):
    """Whether a section failed at its first screen check, with nothing sent before it."""
    ops = [runpause.op_of(l) for l in ran]
    return bool(ops) and ops[-1] == 'expect-screen' and not any('else-tap=' in l for l in ran) and all(
        o in ('', 'say', 'wait', 'shot') for o in ops[:-1])


class Sections:
    """The optional sections of one plan run."""

    def __init__(self, plan, link, runner):
        self.plan, self.link, self.runner = plan, link, runner
        try:
            before = json.loads(os.environ.get(AFTER_ENV) or '{}')
        except ValueError:
            before = {}
        self.before = before
        self.failed_before = bool(before.get('failed'))
        self.independent = []           # {'section', 'detail', 'failure', 'went_on', 'why'}
        self.cleanup = []               # {'section', 'result': ran | skipped | failed, 'why', 'cleans'}
        self.kinds = {}                 # index in plan.results -> its failure type
        self.stop = {'actor': before.get('actor'), 'type': before.get('type'),
                     'missed_key': bool(before.get('missed_key'))} if self.failed_before else None
        self.fresh = False              # an independent section failed just before this one

    # --- independent --------------------------------------------------------------------

    def typed(self, name):
        """The type of the failure in plan.results[-1], kept for the result."""
        k = self.plan.failure_type((name, 'FAIL', self.plan.results[-1][2])) or {}
        self.kinds[len(self.plan.results) - 1] = k
        return k

    def goes_on(self, name, ran):
        """Whether the run goes on after `name`, which failed after running `ran`."""
        fresh, self.fresh = self.fresh, False
        if kind(name) != 'independent':
            return False
        plan, n = self.plan, len(self.independent) + 1
        failure = self.typed(name)
        rec = {'section': name, 'detail': plan.results[-1][2], 'failure': failure, 'went_on': False}
        self.independent.append(rec)
        if fresh and at_first_screen(ran):
            rec['why'] = 'it did not start on its first screen after the independent failure before it'
        else:
            self.read(n, name)
            rec['why'] = self.settle(failure, runpause.op_of(ran[-1]) in runpause.KEYS)
        if rec['why']:
            plan.note('    the run does not go on: %s' % rec['why'])
            return False
        rec['went_on'] = self.fresh = True
        plan.note('    independent: every key let go, the run goes on')
        plan.mark()
        return True

    def read(self, n, name):
        """The [on fail] readouts of an independent failure, in a folder of their own, so that a
        later failure's do not overwrite them."""
        plan, session = self.plan, self.link.session
        todo = [(sec, body) for sec, body in plan.steps if sec.lower().startswith('on fail')]
        if not todo or session is None:
            return
        was = session.out
        session.out = os.path.join(plan.run_dir, 'independent-%d' % n)
        os.makedirs(session.out, exist_ok=True)
        try:
            for sec, body in todo:
                plan.readout(session, sec, body)
                a, b, detail = plan.results[-1]
                plan.results[-1] = (a, b, '%s (after [%s], in independent-%d)' % (detail, name, n))
        finally:
            session.out = was

    def settle(self, failure, missed_key):
        """Every key let go, and the unit fit to go on. -> why not, or None."""
        released = self.link.close()    # first of all, whatever is found next
        if failure.get('actor') == 'owner':
            return 'it needs hands on the unit'
        if not released:
            return 'the key session did not confirm that every key was let go'
        return self.unit_ready(missed_key or str(failure.get('type', '')).startswith('key'))

    def unit_ready(self, missed_key):
        """The port open, the unit answering, its CPU below CPU_END. -> why not, or None."""
        try:
            if self.link.session is None:
                self.link.open()
            self.link.session.step('ping')
        except Exception as e:           # noqa: BLE001
            return 'the unit does not answer: %s: %s' % (type(e).__name__, e)
        cpu = runpause.cpu(self.plan, self.link)
        if cpu is not None and cpu >= runpause.CPU_END:
            return 'CPU %.1f %% (%g %% or more)' % (cpu, runpause.CPU_END)
        if cpu is None and missed_key:
            return 'a key was missed and this build gives no stats, so the CPU is not known'
        return None

    # --- always -------------------------------------------------------------------------

    def stopped(self, name, line):
        """The failure that ends the run, for the cleanup after it."""
        k = self.kinds.get(len(self.plan.results) - 1) or self.typed(name)
        self.stop = {'actor': k.get('actor'), 'type': k.get('type'), 'missed_key': runpause.op_of(line) in runpause.KEYS}

    def clean(self, failed):
        """Run the always sections. failed: the run failed already."""
        failed = failed or self.failed_before
        for name, lines in self.plan.steps:
            if kind(name) != 'always':
                continue
            self.plan.note('[%s]%s' % (name, ' (after the failure)' if failed else ''))
            why, ran, err = self.refused(), [], None
            if not why:
                err, ran = self.plan.section(self.link, name, list(lines))
                if err is not None and at_first_screen(ran):
                    why, err = 'not the screen it starts from: %s' % err, None
            if why:
                self.plan.note('    skipped: %s' % why)
                self.end(name, lines, 'skipped', why, 'skip' if failed else 'FAIL')
            elif err is not None:
                self.end(name, lines, 'failed', '%s: %s' % (type(err).__name__, err), 'FAIL')
                self.stopped(name, ran[-1])
                failed = True
            else:
                self.end(name, lines, 'ran', '', 'ok')
            if why and not failed:
                failed = True

    def refused(self):
        """Why no cleanup may start now, or None: then the port is open and every key let go."""
        stop = self.stop or {}
        released = self.link.close()
        if not (self.plan.sent or self.before.get('sent')):
            return 'the plan had sent nothing yet, so there is nothing to clean up'
        if str(stop.get('type') or '') == 'flash':
            return 'a flash failed or stalled'
        if stop.get('actor') == 'owner':
            return 'the failure needs hands on the unit'
        if not released:
            return 'the key session did not confirm that every key was let go'
        why = self.claim_lost()
        if why:
            return why
        why = self.unit_ready(stop.get('missed_key') or str(stop.get('type') or '').startswith('key'))
        if why:
            return why
        try:
            kit, said = self.runner.active_project(self.link.session)
        except Exception as e:           # noqa: BLE001
            return 'the active project could not be read: %s: %s' % (type(e).__name__, e)
        if said != TEST_PROJECT:
            return 'no proof that a test project is active: kit 1 is %r (%s)' % (
                kit, said or 'no local write policy says what it is')
        return None

    def claim_lost(self):
        if self.plan.emulator:
            return None
        cmd = os.environ.get(CLAIM_ENV)
        if not cmd:
            return None
        try:
            r = subprocess.run(json.loads(cmd), capture_output=True, text=True, timeout=60)
            return None if r.returncode == 0 else 'the claim is no longer held (%s)' % (
                (r.stdout + r.stderr).strip()[-200:] or 'exit %d' % r.returncode)
        except (OSError, ValueError, subprocess.SubprocessError) as e:
            return 'the claim could not be checked: %s' % e

    def end(self, name, lines, result, why, word):
        rec = {'section': name, 'result': result, 'why': first_line(why), 'cleans': cleans(lines)}
        self.cleanup.append(rec)
        self.plan.results.append((name, word, '%s: %s' % (result, why) if why else ''))

    def own_part(self):
        """Whether this run is only the cleanup of a plan that a host runs in parts."""
        return all(kind(n) == 'always' for n, _ in self.plan.steps)

    def not_reached(self):
        """The always sections of a run that ended before the plan's first step."""
        for name, lines in self.plan.steps:
            if kind(name) == 'always' and not any(c['section'] == name for c in self.cleanup):
                self.end(name, lines, 'skipped', 'the run ended before the plan\'s first step', 'skip')

    # --- the result ---------------------------------------------------------------------

    def kind_of(self, result):
        return next((k for i, k in self.kinds.items() if self.plan.results[i] is result), None)

    def went_on_only(self):
        """Whether every failure is an independent section's that the run went on from."""
        bad = [n for n, r, _ in self.plan.results if r == 'FAIL']
        return bool(bad) and len(bad) == sum(r['went_on'] for r in self.independent)

    def summary(self):
        out = {'sent': bool(self.plan.sent)}
        if self.independent:
            out['independent'] = self.independent
        if self.cleanup:
            out['cleanup'] = self.cleanup
        if self.stop:
            out['stop'] = self.stop
        return out

    def lines(self):
        """What the sections did, for the run's result."""
        out = ['independent [%s] failed, %s: %s' % (
            r['section'], 'the run went on' if r['went_on'] else 'and the run stopped (%s)' % r['why'], first_line(r['detail']))
            for r in self.independent]
        for c in self.cleanup:
            out.append('cleanup [%s] %s%s' % (c['section'], c['result'], '' if c['result'] == 'ran' else
                                              ': %s; may be left as it was: %s' % (c['why'], c['cleans'] or 'not said')))
        return out
