#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""The optional plan sections (runsections.py): when each runs, what stops it, what the result says.
test_runpause's made-up unit stands in for the runner. No unit and no emulator."""
import json
import os
import sys
import types
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_runpause as tr  # noqa: E402

import analogrun  # noqa: E402
import runpause  # noqa: E402
import runsections  # noqa: E402
import testplan  # noqa: E402

START = '[start]\nexpect-screen home\ntap PLAY\n'
REC_OFF = '[always record off]\nsay cleans: RECORD may be on\nexpect-screen home\ntap RECORD\nexpect-screen home\n'


class Base(tr.Base):
    def setUp(self):
        super().setUp()
        os.environ.pop(runpause.ENV)                    # no handover unless a test asks for one
        self.addCleanup(setattr, runpause, 'CPU_GAP', runpause.CPU_GAP)
        runpause.CPU_GAP = 0
        self.kit = ('~T A', 'a test project')
        self.unclean = False
        real = self.unit.module

        def module():
            m = real()
            m.active_project = lambda session: (self.unit.log.append('active'), self.kit)[1]
            session = m.Session

            class Session(session):
                def __init__(s, port, out, din=None):
                    super().__init__(port, out, din)
                    s.outs = out

                def step(s, line):
                    if line.startswith('shot'):
                        self.shots.append((os.path.relpath(s.out, self.d).split(os.sep)[-1], line))
                    return super().step(line)

                def close(s):
                    super().close()
                    if self.unclean:
                        raise RuntimeError('no reply to the release')
            m.Session = Session
            return m
        self.unit.module, self.shots = module, []

    def env(self, **kw):
        for k, v in kw.items():
            old = os.environ.get(k)
            self.addCleanup(lambda k=k, old=old: os.environ.pop(k, None) if old is None
                            else os.environ.__setitem__(k, old))
            os.environ[k] = v

    def cleanup(self):
        return [(c['section'], c['result']) for c in self.sum.get('cleanup', [])]


class OnPurpose(Base):
    PLAN = START + '[play]\nexpect-screen home\ntap UP\n[later]\ntap NO\n' + REC_OFF + '[on fail look]\nshot x.png\n'

    def test_fails_after_its_steps_and_cleans_up(self):
        self.env(ANALOGRUN_FAIL_ON_PURPOSE='play')
        self.assertEqual(self.run_plan(self.PLAN), 1, self.out)
        self.assertIn('tap UP', self.unit.log)            # its own steps ran
        self.assertNotIn('tap NO', self.unit.log)         # nothing after it but the readouts and the cleanup
        self.assertEqual(self.cleanup(), [('always record off', 'ran')])
        self.assertEqual((self.sum['on_purpose'], self.sum['pass'], self.sum['failure']['type']), ('play', False, 'on purpose'))
        self.assertEqual([s['step'] for s in self.sum['steps'] if s['result'] == 'FAIL'], ['play'])
        self.assertIn('FAIL (', self.out)

    def test_a_plan_without_sections_too(self):          # a part of a plan that a host runs in parts
        self.env(ANALOGRUN_FAIL_ON_PURPOSE='start')
        self.assertEqual(self.run_plan(START), 1, self.out)
        self.assertEqual((self.sum['on_purpose'], self.sum['stop']['missed_key']), ('start', False))

    def test_a_real_failure_is_no_purpose(self):
        self.env(ANALOGRUN_FAIL_ON_PURPOSE='play')
        self.run_plan(self.PLAN.replace('tap UP', 'expect-screen menu'))
        self.assertNotIn('on_purpose', self.sum)
        self.assertNotEqual(self.sum['failure'] and self.sum['failure']['type'], 'on purpose')

    def test_never_on_a_unit(self):
        self.env(ANALOGRUN_FAIL_ON_PURPOSE='play')
        self.run_plan(self.PLAN, head='emulator = no\n')
        self.assertEqual(self.unit.log, [])
        self.assertIn('only in the emulator', self.out)


class Independent(Base):
    PLAN = START + '[independent menu]\nexpect-screen home\nexpect-screen menu\n[after]\nexpect-screen home\ntap NO\n'

    def test_goes_on_and_stays_fail(self):
        self.assertEqual(self.run_plan(self.PLAN), runsections.WENT_ON_EXIT, self.out)
        self.assertEqual(self.results(), [('start', 'ok'), ('independent menu', 'FAIL'), ('after', 'ok')])
        self.assertIn('p on the emulator: FAIL (', self.out)
        self.assertFalse(self.sum['pass'])
        self.assertEqual(self.sum['failure']['type'], 'screen differs')
        self.assertIn('independent [independent menu] failed, the run went on: AssertionError', self.out)
        log = self.unit.log                              # every key let go before the next section
        self.assertLess(log.index('keys released'), log.index('tap NO'))

    def test_no_handover_for_it(self):
        os.environ[runpause.ENV] = self.pause
        self.assertEqual(self.run_plan(self.PLAN), runsections.WENT_ON_EXIT, self.out)
        self.assertNotIn('handovers', self.sum)

    def test_the_next_first_screen_has_to_match(self):
        body = START + '[independent a]\nexpect-screen home\nkeys lost\nexpect-screen menu\n' \
            '[independent b]\nexpect-screen home\ntap NO\n[c]\nexpect-screen home\ntap UP\n'
        self.assertEqual(self.run_plan(body), 1, self.out)
        self.assertEqual(self.results(), [('start', 'ok'), ('independent a', 'FAIL'), ('independent b', 'FAIL'),
                                          ('c', 'skip')])
        self.assertNotIn('tap UP', self.unit.log)
        self.assertIn('did not start on its first screen', self.out)

    def test_what_stops_the_run_all_the_same(self):
        cases = {'silent': ('boom no answer', lambda u: setattr(u, 'silent', 99), 'does not answer'),
                 'hands': ('boom stuck', lambda u: None, 'needs hands on the unit'),
                 'load': ('boom key action expired', lambda u: setattr(u, 'cpu', 98.0), 'CPU 98.0 %'),
                 'no stats': ('boom key action expired', lambda u: setattr(u, 'cpu', None), 'gives no stats')}
        for name, (line, break_, why) in cases.items():
            with self.subTest(name):
                self.unit.__init__()
                body = START + '[independent x]\nexpect-screen home\n%s\n[after]\nexpect-screen home\n' % line
                hit = self.unit.module

                def module(u=self.unit):
                    m = hit()
                    step = m.Session.step

                    def stepped(s, l):
                        if l.startswith('boom'):
                            break_(u)
                        return step(s, l)
                    m.Session.step = stepped
                    return m
                self.unit.module = module
                self.assertEqual(self.run_plan(body), 1, self.out)
                self.unit.module = hit
                self.assertIn(why, self.out)
                self.assertEqual(self.results()[-1], ('after', 'skip'))

    def test_keys_not_confirmed_released(self):
        self.unclean = True
        self.assertEqual(self.run_plan(self.PLAN), 1)
        self.assertIn('did not confirm that every key', self.out)

    def test_readouts_at_once_in_their_own_folder(self):
        body = self.PLAN + '[on fail: look]\nshot look.png\n'
        self.assertEqual(self.run_plan(body), runsections.WENT_ON_EXIT, self.out)
        self.assertEqual(self.shots, [('independent-1', 'shot look.png')])
        self.assertLess(self.unit.log.index('shot look.png'), self.unit.log.index('keys released'))

    def test_a_pass_is_a_pass(self):
        self.assertEqual(self.run_plan(self.PLAN.replace('screen menu', 'screen home')), 0, self.out)
        self.assertTrue(self.sum['pass'])


class Always(Base):
    def test_after_a_pass(self):
        self.assertEqual(self.run_plan(START + REC_OFF), 0, self.out)
        self.assertEqual(self.cleanup(), [('always record off', 'ran')])
        self.assertEqual(self.unit.log.count('tap RECORD'), 1)

    def test_after_a_failure_evidence_first(self):
        body = START + '[check]\nexpect-screen page\n' + REC_OFF + '[on fail: look]\nshot look.png\n'
        self.assertEqual(self.run_plan(body), 1, self.out)
        self.assertEqual(self.cleanup(), [('always record off', 'ran')])
        log = self.unit.log
        self.assertLess(log.index('shot look.png'), log.index('keys released'))
        self.assertLess(log.index('active'), log.index('tap RECORD'))
        self.assertIn('p on the emulator: FAIL (', self.out)          # a clean cleanup improves nothing
        self.assertIn('first failure, check: ', self.out)
        self.assertIn('cleanup [always record off] ran', self.out)

    def refused(self, why, body=None, rc=1, word='skip', **kw):
        got = self.run_plan(body or START + '[check]\nexpect-screen page\n' + REC_OFF, **kw)
        self.assertEqual(got, rc, self.out)
        self.assertEqual(self.cleanup(), [('always record off', 'skipped')])
        self.assertIn(('always record off', word), self.results())
        self.assertNotIn('tap RECORD', self.unit.log)
        self.assertRegex(self.out, r'cleanup \[always record off\] skipped: .*%s.*; may be left as it was: RECORD may '
                                   r'be on' % why)

    def test_wrong_first_screen(self):
        self.refused('not the screen it starts from', START + '[check]\nkeys lost\nexpect-screen page\n' + REC_OFF)

    def test_no_proof_of_a_test_project(self):
        for kit in (('MINE', 'not a test project'), ('~T A', None)):
            self.kit = kit
            self.unit.log.clear()
            self.refused('no proof that a test project is active')

    def test_load(self):
        self.unit.cpu = 98.0
        self.refused('CPU 98.0 %')

    def test_nothing_sent_yet(self):
        self.unit.screen = 'mine'
        self.refused('had sent nothing yet', START + REC_OFF)

    def test_hands_on_the_unit(self):
        self.refused('needs hands on the unit', START + '[check]\nboom stuck\n' + REC_OFF)

    def test_silent(self):
        real = self.unit.module

        def module():
            m = real()
            step = m.Session.step

            def stepped(s, l):
                if l.startswith('boom'):
                    self.unit.silent = 99
                return step(s, l)
            m.Session.step = stepped
            return m
        self.unit.module = module
        self.refused('does not answer', START + '[check]\nboom no answer\n' + REC_OFF)

    def test_missed_key_without_stats(self):
        self.unit.cpu = None
        self.refused('gives no stats', START + '[check]\nboom key action expired\n' + REC_OFF)

    def test_no_stats_alone_is_no_reason(self):
        self.unit.cpu = None
        self.assertEqual(self.run_plan(START + REC_OFF), 0, self.out)

    def test_claim_lost(self):
        self.env(**{runsections.CLAIM_ENV: json.dumps([sys.executable, '-c', 'print("claim it first"); raise SystemExit(3)'])})
        real = testplan.Plan.__init__

        def init(p, *a, **k):
            real(p, *a, **k)
            p.emulator = False
        testplan.Plan.__init__ = init
        self.addCleanup(setattr, testplan.Plan, '__init__', real)
        self.refused('claim is no longer held')

    def test_failed_flash(self):
        body = START + REC_OFF
        real = testplan.Plan.flash
        testplan.Plan.flash = lambda p: (_ for _ in ()).throw(RuntimeError('flash failed: x'))
        self.addCleanup(setattr, testplan.Plan, 'flash', real)
        self.refused('ended before the plan', body, head='flash = x.syx\n')
        # a host's earlier part flashed after keys had been sent
        self.env(**{runsections.AFTER_ENV: json.dumps({'failed': True, 'sent': True, 'type': 'flash'})})
        self.unit.log.clear()
        self.refused('a flash failed or stalled', REC_OFF)

    def test_skipped_in_a_passing_run_is_a_fail(self):
        self.kit = ('MINE', 'not a test project')
        self.refused('no proof', START + REC_OFF, word='FAIL')
        self.assertIn('first failure, always record off: skipped: ', self.out)

    def test_a_failed_cleanup_is_a_fail_beside_the_first(self):
        bad = REC_OFF.replace('tap RECORD\nexpect-screen home', 'tap RECORD\nexpect-screen off')
        self.assertEqual(self.run_plan(START + bad), 1, self.out)
        self.assertEqual(self.cleanup(), [('always record off', 'failed')])
        self.assertEqual(self.run_plan(START + '[check]\nexpect-screen page\n' + bad), 1, self.out)
        self.assertIn('first failure, check: ', self.out)
        self.assertIn('cleanup [always record off] failed: AssertionError', self.out)

    def test_after_an_independent_failure(self):
        body = START + '[independent x]\nexpect-screen home\nexpect-screen menu\n' + REC_OFF
        self.assertEqual(self.run_plan(body), runsections.WENT_ON_EXIT, self.out)
        self.assertEqual(self.cleanup(), [('always record off', 'ran')])

    def test_after_an_ended_handover(self):
        os.environ[runpause.ENV] = self.pause
        self.answer(([], 'end'))
        self.assertEqual(self.run_plan(START + '[check]\nexpect-screen page\n' + REC_OFF), 1, self.out)
        self.assertIsNone(self.seen[0]['next'])          # the cleanup is not a section to go on with
        self.assertEqual(self.cleanup(), [('always record off', 'ran')])

    def test_as_a_part_of_its_own(self):
        self.env(**{runsections.AFTER_ENV: json.dumps({'failed': True, 'sent': True})})
        self.assertEqual(self.run_plan(REC_OFF), 0, self.out)
        self.unit.screen = 'lost'
        self.assertEqual(self.run_plan(REC_OFF), 1)
        self.assertNotIn('first failure', self.out)      # that one came before this part
        self.env(**{runsections.AFTER_ENV: json.dumps({'failed': True, 'sent': True, 'actor': 'owner'})})
        self.unit.log.clear()
        self.refused('needs hands', REC_OFF)


class Recover(Base):
    def test_never_runs_by_itself(self):
        body = START + '[check]\nexpect-screen page\n[recover popup]\ntap NO\n'
        self.assertEqual(self.run_plan(body), 1)
        self.assertNotIn('tap NO', self.unit.log)
        self.assertIn(('recover popup', 'skip'), self.results())

    def test_the_result_names_it(self):
        os.environ[runpause.ENV] = self.pause
        self.unit.screen = 'popup'
        real = runpause.write_json

        def write(path, data):
            if path.endswith('.steps'):
                data = [dict(s, recover='recover popup') for s in data]
            real(path, data)
        runpause.write_json = write
        self.addCleanup(setattr, runpause, 'write_json', real)
        self.answer((['keys home'], 'retry'))
        self.assertEqual(self.run_plan(START + '[recover popup]\nkeys home\n'), runpause.RECOVERED_EXIT, self.out)
        self.assertIn('handover 1 sent, from [recover popup]: keys home', self.out)


class Checks(Base):
    def no(self, why, body, **kw):
        with self.assertRaisesRegex(ValueError, why):
            self.run_plan(body, **kw)

    def test_refused(self):
        self.no('has no independent, always or recover', START + '[recover x]\ntap NO\n', unit='digitone')
        self.no('has no independent, always or recover', START + REC_OFF, unit='digitone')
        self.no('comes after', REC_OFF + START)
        self.no('does not start with a screen check', START + '[always x]\ntap NO\nexpect-screen home\n')
        self.no('does not start with a screen check', START + '[always x]\nexpect-screen home else-tap=NO\n')
        self.no('needs a name', START + '[always]\nexpect-screen home\n')

    def test_names(self):
        self.assertEqual([runsections.kind(n) for n in ('always x', 'Recover y', 'independent z', 'alwaysx', 'start',
                                                        'recovery of a kit')],
                         ['always', 'recover', 'independent', None, None, None])

    def test_other_plans_keep_their_summary(self):
        self.assertEqual(self.run_plan(START), 0)
        self.assertFalse({'sent', 'cleanup', 'independent'} & set(self.sum))
        self.assertEqual(self.unit.sessions, 1)


class Active(unittest.TestCase):
    def test_the_policys_word(self):
        real = analogrun.unitdata.kit_name, analogrun.writepolicy.describe_active
        self.addCleanup(lambda: (setattr(analogrun.unitdata, 'kit_name', real[0]),
                                 setattr(analogrun.writepolicy, 'describe_active', real[1])))
        analogrun.unitdata.kit_name = lambda m: m.decode()
        analogrun.writepolicy.describe_active = lambda n: 'a test project' if n.startswith('~T') else None
        s = types.SimpleNamespace(dump_request=lambda k, n: (k, n), capture=lambda request, wait, quiet: [b'~T A'])
        self.assertEqual(analogrun.active_project(s), ('~T A', 'a test project'))


if __name__ == '__main__':
    unittest.main()
