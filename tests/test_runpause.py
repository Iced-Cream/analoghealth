#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""A plan that pauses at an unexpected state (runpause.py): who acts, the limits, the verdict. A
made-up unit (a screen name, keys that can be missed, a CPU reading) stands in for the runner, and
a thread for the session that answers. No unit and no emulator."""
import json
import os
import sys
import tempfile
import threading
import time
import types
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
import runpause  # noqa: E402
import testplan  # noqa: E402

FAILTYPES = '''
class T:
    def __init__(self, t, a): self.d = {'type': t, 'actor': a, 'sent': 'not known'}
    def as_dict(self): return self.d
def classify(text, kind=None, expected_os=None, flash_log=None):
    last = [l for l in text.splitlines() if l.startswith('first failure, ')][-1]
    for word, t, a in (('differs', 'screen differs', 'thread'), ('expired', 'key not taken in time', 'thread'),
                       ('no answer', 'unit silent or slower than the wait', 'elkbench'),
                       ('stuck', 'PC MIDI error', 'owner'), ('flash', 'flash', 'elkbench')):
        if word in last:
            return T(t, a)
    return T('unknown', 'thread')
'''


class Unit:
    """The made-up unit: `expect-screen X` passes while the screen is X; `keys X` shows screen X."""

    def __init__(self):
        self.screen, self.missed, self.silent, self.cpu = 'home', 0, 0, 50.0
        self.log, self.open, self.sessions = [], 0, 0

    def module(self):
        unit = self

        class Port:
            def __init__(self):
                assert not unit.open, 'the port is open already'
                unit.open = 1

            def close(self):
                unit.open = 0
                unit.log.append('port closed')

        class Session:
            record_refs, refs = False, None

            def __init__(self, port, out, din=None):
                self.out, self.dead = out, False
                unit.sessions += 1

            def step(self, line):
                assert unit.open and not self.dead, 'a step on a closed port'
                w = line.split('#')[0].split()
                unit.log.append(line)
                if w[0] in ('ping', 'expect-screen', 'stats') and unit.silent:
                    unit.silent -= 1
                    raise TimeoutError('no answer to RPC 0x01')
                if w[0] == 'expect-screen' and w[1] != unit.screen:
                    raise AssertionError('screen differs from %s' % w[1])
                if w[0] in ('tap', 'keys') and unit.missed:
                    unit.missed -= 1
                    raise TimeoutError('key action expired')
                if w[0] == 'keys':
                    unit.screen = w[1]
                if w[0] == 'boom':
                    raise RuntimeError(' '.join(w[1:]))
                if w[0] == 'stats':
                    if unit.cpu is None:
                        raise RuntimeError('no stats here')
                    unit.out.write('  second 9: CPU %.1f %%, DSP 1.0 %%\n' % unit.cpu)

            def close(self):
                self.dead = True
                unit.log.append('keys released')

        m = types.ModuleType('standin')
        m.open_port, m.Session = (lambda name: Port()), Session
        return m


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.d = Path(self.tmp.name)
        (self.d / 'ft.py').write_text(FAILTYPES)
        self.pause = str(self.d / 'pause.json')
        self.unit = Unit()
        for k, v in {'ELKBENCH_FAILTYPES': str(self.d / 'ft.py'), runpause.ENV: self.pause,
                     'ANALOGRUN_HANDOVER_SECONDS': '20'}.items():
            old = os.environ.get(k)
            self.addCleanup(lambda k=k, old=old: os.environ.pop(k, None) if old is None
                            else os.environ.__setitem__(k, old))
            os.environ[k] = v
        for k, v in {'POLL': 0.02, 'ANSWER_WAIT': 0.2}.items():
            self.addCleanup(setattr, runpause, k, getattr(runpause, k))
            setattr(runpause, k, v)
        self.seen = []

    def answer(self, *answers):
        """A session: for each pause (or refusal) in turn, `(steps, action)` or `(steps, action, cause)`."""
        def run():
            last = (0, None)
            for n, (steps, action, *cause) in enumerate(answers):
                while True:
                    p = runpause.read_json(self.pause)
                    if p and (p['n'] > last[0] or last[1] and p.get('refused_id') == last[1]):
                        break
                    if self.over:
                        return
                    time.sleep(0.01)
                self.seen.append(p)
                self.assertEqual(self.unit.open, 0)        # the port is free for the hand steps
                for s in steps:
                    self.unit.screen = s.split()[1]
                runpause.write_json(self.pause + '.steps', (runpause.read_json(self.pause + '.steps') or []) + [
                    {'step': s, 'ok': True} for s in steps])
                last = (p['n'], 'a%d' % n)
                if action:
                    runpause.write_json(self.pause + '.answer', {'id': 'a%d' % n, 'action': action,
                                                                 'cause': cause[0] if cause else 'popup'})
        self.over = False
        t = threading.Thread(target=run, daemon=True)
        t.start()
        self.addCleanup(t.join, 5)

    def run_plan(self, body, head='', unit='rytm'):
        f = self.d / 'p.txt'
        f.write_text('name = p\nunit = %s\nemulator = yes\n%s%s' % (unit, head, body))
        p = testplan.Plan(str(f))
        p.runner = self.unit.module
        self.unit.out = p.log
        with open(self.d / 'out.txt', 'w') as p.stdout:
            rc = p.run()
        self.over = True
        self.out = (self.d / 'out.txt').read_text()
        self.log = Path(p.run_dir, 'log.txt').read_text()
        self.sum = json.loads(Path(p.run_dir, 'summary.json').read_text())
        return rc

    def results(self):
        return [(s['step'], s['result']) for s in self.sum['steps']]


START = '[start]\nexpect-screen home\n'
WORKS = '[feature]\nsay proves works: it does\nexpect-screen page\n'


class Recovery(Base):
    def test_wrong_start_screen_fixed_and_resumed(self):
        self.unit.screen = 'popup'
        self.answer((['keys home'], 'retry', 'a popup covered the screen'))
        rc = self.run_plan(START + '[go]\nkeys page\n' + WORKS)
        self.assertEqual(rc, runpause.RECOVERED_EXIT, self.out)
        self.assertIn('p on the emulator: PASS AFTER RECOVERY (', self.out)
        self.assertNotIn('PASS (', self.out)
        self.assertFalse(self.sum['pass'])                 # nothing that asks for a pass finds one
        self.assertEqual(self.sum['verdict'], 'PASS AFTER RECOVERY')
        self.assertEqual(self.sum['failure']['type'], 'screen differs')
        self.assertEqual(self.results(), [('start', 'recovered'), ('start', 'ok'), ('go', 'ok'), ('feature', 'ok')])
        h = self.sum['handovers'][0]
        self.assertEqual((h['cause'], [s['step'] for s in h['steps']]), ('a popup covered the screen', ['keys home']))
        self.assertIn('handover 1 sent: keys home', self.out)
        self.assertIn('home matched', h['screen_check'])
        self.assertFalse(os.path.exists(self.pause))

    def test_pause_shoots_releases_and_closes_in_that_order(self):
        self.unit.screen = 'popup'
        self.answer(([], 'end'))
        self.assertEqual(self.run_plan(START + '[on fail: read]\nstats\n'), 1)
        self.assertEqual(self.unit.log, ['expect-screen home', 'stats', 'shot handover-1.png', 'keys released',
                                         'port closed'])
        self.assertEqual(self.seen[0]['shot'], 'handover-1.png')
        self.assertTrue(self.seen[0]['keys_released'])
        self.assertEqual(self.results(), [('start', 'FAIL'), ('on fail: read', 'readout')])

    def test_resume_refused_until_the_screen_is_there(self):
        self.unit.screen = 'popup'
        self.answer(([], 'retry'), (['keys home'], 'retry'))
        self.assertEqual(self.run_plan(START), runpause.RECOVERED_EXIT, self.out)
        self.assertIn('not the screen [start] starts from', self.seen[1]['refused'])
        self.assertEqual(self.seen[1]['n'], 1)             # the same handover, on the same clock
        self.assertEqual(self.seen[1]['until'], self.seen[0]['until'])
        self.assertEqual(len(self.sum['handovers']), 1)

    def test_the_pause_says_when_the_runner_has_the_port(self):
        real, states = self.unit.module, []

        def module():
            m = real()
            opened = m.open_port
            m.open_port = lambda name: (states.append((runpause.read_json(self.pause) or {}).get('resuming')),
                                        opened(name))[1]
            return m
        self.unit.module = module
        self.unit.screen = 'menu'
        self.answer(([], 'retry'), (['keys home'], 'retry'))
        self.assertEqual(self.run_plan('[start]\nexpect-screen home\n'), runpause.RECOVERED_EXIT)
        self.assertEqual(states, [None, True, True])
        self.assertNotIn('resuming', self.seen[1])                 # refused: it waits again

    def test_no_screen_to_check_is_said(self):
        self.unit.missed = 1
        self.answer(([], 'retry'))
        self.assertEqual(self.run_plan('[go]\ntap X\n'), runpause.RECOVERED_EXIT)
        self.assertIn('starts with no screen check', self.out)

    def test_a_clean_run_is_a_plain_pass(self):
        self.assertEqual(self.run_plan(START), 0)
        self.assertTrue(self.sum['pass'])
        self.assertNotIn('verdict', self.sum)

    def test_a_second_failure_of_the_retry_stays(self):
        self.unit.screen = 'popup'
        self.answer((['keys home'], 'retry'), ([], 'end'))
        self.assertEqual(self.run_plan('[start]\nexpect-screen home\nkeys other\nexpect-screen page\n'), 1)
        self.assertIn(': FAIL (', self.out)


class WhoActs(Base):
    def test_a_silent_read_is_repeated_by_the_runner(self):
        self.unit.silent = 1
        self.assertEqual(self.run_plan(START), runpause.RECOVERED_EXIT, self.out)   # and is no plain pass
        self.assertEqual(self.sum['handovers'], [])
        self.assertEqual(self.sum['repeated_reads'][0]['line'], 'expect-screen home')
        self.assertIn('repeated by elkbench', self.out)
        self.assertEqual(self.unit.sessions, 2)

    def test_a_unit_that_stays_silent_is_handed_over(self):
        self.unit.silent = 99
        self.answer(([], 'end'))
        self.assertEqual(self.run_plan(START), 1)
        self.assertEqual(len(self.seen), 1)

    def test_a_check_that_sends_a_key_is_not_repeated(self):
        self.unit.silent = 1
        self.answer(([], 'end'))
        self.assertEqual(self.run_plan('[start]\nexpect-screen home else-tap=NO\n'), 1)
        self.assertEqual(self.sum['repeated_reads'], [])

    def test_hands_on_the_unit_stops_as_before(self):
        self.assertEqual(self.run_plan('[a]\nboom stuck\n[b]\nwait 0\n'), 1)
        self.assertEqual(self.results(), [('a', 'FAIL'), ('b', 'skip')])
        self.assertIn('not handed over: it needs hands on the unit', self.out)

    def test_an_unknown_failure_goes_to_the_thread(self):
        self.answer(([], 'end'))
        self.run_plan('[a]\nboom what\n')
        self.assertEqual(self.seen[0]['failure']['type'], 'unknown')

    def test_a_failed_flash_never_pauses(self):
        (self.d / 'x.syx').write_bytes(b'x')
        real = testplan.Plan.flash
        self.addCleanup(setattr, testplan.Plan, 'flash', real)
        testplan.Plan.flash = lambda s: (_ for _ in ()).throw(RuntimeError('flash failed: no reply'))
        self.assertEqual(self.run_plan(START, head='flash = x.syx\n'), 1)
        self.assertEqual(self.unit.sessions, 0)
        self.assertFalse(os.path.exists(self.pause + '.count'))

    def test_not_for_the_digitone(self):
        self.unit.screen = 'popup'
        self.assertEqual(self.run_plan(START, unit='digitone'), 1)
        self.assertNotIn('handovers', self.sum)

    def test_off_without_the_file_or_a_failure_type(self):
        self.unit.screen = 'popup'
        os.environ[runpause.ENV] = ''
        self.assertEqual(self.run_plan(START + '[b]\nwait 0\n[on fail]\nstats\n'), 1)
        self.assertEqual(self.unit.log, ['expect-screen home', 'stats', 'keys released', 'port closed'])
        self.assertEqual(set(self.sum), {'plan', 'name', 'unit', 'emulator', 'pass', 'seconds', 'flash_sha256', 'steps',
                                         'screen_waits', 'failure'})
        os.environ[runpause.ENV] = self.pause
        os.environ['ELKBENCH_FAILTYPES'] = ''
        self.assertEqual(self.run_plan(START), 1)
        self.assertIn('could not be typed', self.out)


class Limits(Base):
    def test_no_answer_ends_the_run(self):
        os.environ['ANALOGRUN_HANDOVER_SECONDS'] = '0.3'
        self.unit.screen = 'popup'
        self.assertEqual(self.run_plan(START + '[b]\nwait 0\n'), 1)
        self.assertIn('no answer in', self.out)
        self.assertEqual(self.results(), [('start', 'FAIL'), ('b', 'skip')])
        self.assertEqual(self.unit.log[-2:], ['keys released', 'port closed'])
        self.assertFalse(os.path.exists(self.pause))

    def test_the_time_can_only_be_shortened(self):
        os.environ['ANALOGRUN_HANDOVER_SECONDS'] = '99999'
        self.assertEqual(runpause.seconds(), 900)

    def test_a_fourth_handover_is_refused(self):
        self.unit.screen = 'popup'
        self.answer(*[([], 'skip')] * 3)
        self.assertEqual(self.run_plan(''.join(
                                               '[start %d]\nwait 0\ntap X\nexpect-screen home\n' % n
                                               for n in range(5))), 1)
        self.assertEqual(len(self.seen), 3)
        self.assertIn('3 handovers in this run already', self.out)
        self.assertEqual([r for _, r in self.results()], ['FAIL'] * 4 + ['skip'])

    def test_the_count_spans_the_parts_of_a_plan(self):
        runpause.write_json(self.pause + '.count', [{}, {}, {}])
        self.unit.screen = 'popup'
        self.assertEqual(self.run_plan(START), 1)
        self.assertIn('3 handovers in this run already', self.out)

    def test_missed_key_reads_the_cpu_first(self):
        self.unit.missed = 1
        self.answer(([], 'retry'))
        self.assertEqual(self.run_plan('[go]\ntap X\n'), runpause.RECOVERED_EXIT)
        self.assertEqual(self.unit.log[:4], ['tap X', 'stats', 'stats', 'shot handover-1.png'])
        self.assertIsNone(self.seen[0]['reads_only'])

    def test_a_key_with_no_answer_is_a_missed_key(self):
        self.unit.missed, self.unit.cpu = 1, 99.0
        real = self.unit.module

        def module():
            m = real()
            step = m.Session.step

            def silent(s, line):
                try:
                    return step(s, line)
                except TimeoutError as e:
                    raise TimeoutError('no answer: is it on?') if 'expired' in str(e) else e
            m.Session.step = silent
            return m
        self.unit.module = module
        self.assertEqual(self.run_plan('[go]\ntap X\n'), 1)
        self.assertEqual(self.sum['failure']['actor'], 'elkbench')
        self.assertIn('CPU 99.0 % after a missed key', self.out)

    def test_missed_key_on_a_full_cpu_ends_the_run(self):
        self.unit.missed, self.unit.cpu = 1, 98.0
        self.assertEqual(self.run_plan('[go]\ntap X\n'), 1)
        self.assertIn('CPU 98.0 % after a missed key', self.out)
        self.assertFalse(os.path.exists(self.pause + '.count'))

    def test_missed_key_without_stats_is_reads_only(self):
        self.unit.missed, self.unit.cpu = 1, None
        self.answer(([], 'end'))
        self.run_plan('[go]\ntap X\n')
        self.assertIn('gives no stats', self.seen[0]['reads_only'])

    def test_a_failed_feature_check_stays_fail(self):
        self.answer((['keys page'], 'retry'))
        self.assertEqual(self.run_plan(START + WORKS + '[after]\nexpect-screen page\n'), 1)
        self.assertEqual(self.results(), [('start', 'ok'), ('feature', 'FAIL'), ('feature', 'ok'), ('after', 'ok')])
        self.assertIn(': FAIL (', self.out)
        self.assertEqual(self.sum['verdict'], 'FAIL')
        self.assertTrue(self.seen[0]['feature_check'])

    def test_a_skipped_section_is_never_a_pass(self):
        self.unit.screen = 'popup'
        self.answer(([], 'skip'))
        self.assertEqual(self.run_plan(START + '[b]\nwait 0\n'), 1)
        self.assertEqual(self.results(), [('start', 'FAIL'), ('b', 'ok')])

    def test_a_section_that_wrote_is_retried_from_the_setup(self):
        self.answer(([], 'retry'))
        self.unit.missed = 0
        body = '[setup: a]\nkeys home\n[b]\nsave-project 121 x Y\nboom once\n'
        real = self.unit.module

        def module():
            m = real()
            step = m.Session.step

            def once(s, line):
                if line == 'boom once' and self.unit.log.count('boom once'):
                    return self.unit.log.append(line)
                return step(s, line)
            m.Session.step = once
            return m
        self.unit.module = module
        rc = self.run_plan('[look]\nwait 0\n' + body)
        self.assertEqual(self.seen[0]['retry_from'], 'setup: a')
        self.assertEqual([n for n, _ in self.results()], ['look', 'setup: a', 'b', 'setup: a', 'b'])
        self.assertEqual(rc, 1)                    # `boom` is no known step: a check, outside the setup

    def test_a_section_that_wrote_with_no_setup_is_not_retried(self):
        self.answer(([], 'retry'), ([], 'end'))
        self.assertEqual(self.run_plan('[b]\nsave-project 121 x Y\nkeys page\nexpect-screen home\n'), 1)
        self.assertIsNone(self.seen[0]['retry_from'])
        self.assertIn('retried only from the setup', self.seen[1]['refused'])


class Rules(unittest.TestCase):
    def test_what_is_a_feature_check(self):
        f = runpause.is_feature_check
        self.assertFalse(f('start', ['expect-screen a'], 'expect-screen a'))
        self.assertFalse(f('x', ['say proves setup: y'], 'expect-screen a'))
        self.assertTrue(f('setup', ['say proves works: y'], 'expect-screen a'))      # its own word wins
        self.assertTrue(f('x', ['say proves set-and-kept: y'], 'save-project 1 a b'))
        self.assertTrue(f('x', [], 'expect-screen a'))                              # not said: a check
        self.assertTrue(f('x', [], 'some-new-step'))
        self.assertFalse(f('x', ['say proves works: y'], 'tap A'))

    def test_first_screen(self):
        s = runpause.first_screen
        self.assertEqual(s(['say x', 'wait 1', 'expect-screen a 2']), 'expect-screen a 2')
        self.assertIsNone(s(['tap A', 'expect-screen a']))
        self.assertIsNone(s(['expect-screen a else-tap=NO']))


if __name__ == '__main__':
    unittest.main()
