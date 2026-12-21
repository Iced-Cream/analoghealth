"""testplan: a failed plan's summary.json carries its failure type, from elkbench's failtypes
(found by ELKBENCH_FAILTYPES); a passing plan, or one run without elkbench, has none, and an
error in the typing never changes the verdict. A stand-in failtypes module records what it got."""

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'tools'))

import testplan  # noqa: E402

STAND_IN = '''import json, os
class _T:
    def __init__(self, d): self.d = d
    def as_dict(self): return self.d
def classify(text, kind=None, expected_os=None, flash_log=None):
    if os.environ.get('STAND_IN_RAISE'):
        raise ValueError('typing broke')
    with open(os.environ['STAND_IN_SEEN'], 'w', encoding='utf-8') as fh:
        json.dump({'text': text, 'expected_os': expected_os, 'flash_log': flash_log}, fh)
    return _T({'type': 'flash', 'actor': 'owner', 'sent': 'yes', 'flash_outcome': 'not known'})
'''


class FailureType(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.plan = os.path.join(self.d, 'p.txt')
        with open(self.plan, 'w', encoding='utf-8') as fh:
            fh.write('name = p\nunit = rytm\nemulator = yes\nflash = X.syx\nflash-os = XB1\n\n[a]\nsay hi\n')
        self.ft = os.path.join(self.d, 'failtypes.py')
        with open(self.ft, 'w', encoding='utf-8') as fh:
            fh.write(STAND_IN)
        self.seen = os.path.join(self.d, 'seen.json')
        self.env = {k: os.environ.get(k) for k in ('ELKBENCH_FAILTYPES', 'STAND_IN_SEEN', 'STAND_IN_RAISE')}
        os.environ['ELKBENCH_FAILTYPES'] = self.ft
        os.environ['STAND_IN_SEEN'] = self.seen
        os.environ.pop('STAND_IN_RAISE', None)

    def tearDown(self):
        for k, v in self.env.items():
            os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)

    def run_plan(self, results, flash_ran=False, flash_log=None):
        p = testplan.Plan(self.plan, quiet=True)
        p.stdout = open(os.devnull, 'w')
        self.addCleanup(p.stdout.close)
        p.note('$ python -m elkflash upgrade X.syx --log x')     # a command line: not part of the text
        p.note('winmidi: SysEx send try 1 failed (midiOutLongMsg 7), nothing sent')
        p.results = list(results)
        p.flash_ran = flash_ran
        if flash_log is not None:
            with open(os.path.join(p.run_dir, 'elkflash.log'), 'w', encoding='utf-8') as fh:
                fh.write(flash_log)
        rc = p.finish(0, None)
        with open(os.path.join(p.run_dir, 'summary.json'), encoding='utf-8') as fh:
            return rc, json.load(fh)

    def test_failed_plan_gets_its_type(self):
        rc, s = self.run_plan([('flash', 'FAIL', 'flash failed: failed (exit 4): stuck')], flash_ran=True,
                              flash_log='Committed: writing\n')
        self.assertEqual(rc, 1)
        self.assertFalse(s['pass'])
        self.assertEqual(s['failure'], {'type': 'flash', 'actor': 'owner', 'sent': 'yes',
                                        'flash_outcome': 'not known'})
        self.assertTrue(s['flash_ran'])
        with open(self.seen, encoding='utf-8') as fh:
            seen = json.load(fh)
        self.assertIn('first failure, flash: flash failed: failed (exit 4): stuck', seen['text'])
        self.assertIn('nothing sent', seen['text'])                  # the log's own lines go in
        self.assertNotIn('$ python', seen['text'])                   # the commands it ran do not
        self.assertEqual(seen['expected_os'], 'XB1')
        self.assertEqual(seen['flash_log'], 'Committed: writing\n')

    def test_passing_plan_has_none(self):
        rc, s = self.run_plan([('a', 'ok', '')])
        self.assertEqual(rc, 0)
        self.assertNotIn('failure', s)
        self.assertNotIn('flash_ran', s)
        self.assertFalse(os.path.exists(self.seen))

    def test_without_elkbench_none(self):
        os.environ.pop('ELKBENCH_FAILTYPES')
        rc, s = self.run_plan([('a', 'FAIL', 'AssertionError: screen differs from x.bin')])
        self.assertEqual(rc, 1)
        self.assertNotIn('failure', s)

    def test_typing_error_never_changes_the_verdict(self):
        os.environ['STAND_IN_RAISE'] = '1'
        rc, s = self.run_plan([('a', 'FAIL', 'AssertionError: screen differs from x.bin')])
        self.assertEqual(rc, 1)
        self.assertFalse(s['pass'])
        self.assertEqual(s['failure'], {'error': 'ValueError: typing broke'})
        self.assertEqual(s['steps'], [{'step': 'a', 'result': 'FAIL',
                                       'detail': 'AssertionError: screen differs from x.bin'}])


class MergeWait(unittest.TestCase):
    def test_a_folded_wait_keeps_the_checks_load_wait(self):
        self.assertEqual(testplan.merge_wait('wait 2', ['expect-screen home 3 load-wait=90 rows=1-8']),
                         ['expect-screen home 5 settle load-wait=90 rows=1-8'])


if __name__ == '__main__':
    unittest.main()
