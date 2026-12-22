"""testplan: a plan whose OS file was flashed and proven by the program that starts it sends no flash."""

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'tools'))

import testplan  # noqa: E402


class FlashDone(unittest.TestCase):
    def flash(self, mark):
        with tempfile.TemporaryDirectory() as d:
            img = os.path.join(d, 'X.syx')
            Path(img).write_bytes(b'abc')
            plan = mock.Mock(settings={'flash': img}, emulator=False)
            plan.rel = lambda p: p
            plan.emulator_gate = mock.Mock(side_effect=AssertionError('the flash went on'))
            with mock.patch.dict(os.environ, {'ANALOGRUN_FLASH_DONE': mark(testplan.sha256(img))}):
                return testplan.sha256(img), testplan.Plan.flash(plan)

    def test_the_proven_file_is_not_sent_again(self):
        digest, (got, detail) = self.flash(lambda d: d + ' OS X read twice')
        self.assertEqual(got, digest)
        self.assertIn('OS X read twice', detail)

    def test_another_file_is_refused(self):
        with self.assertRaisesRegex(RuntimeError, 'another OS file'):
            self.flash(lambda d: '0' * 64 + ' x')


if __name__ == '__main__':
    unittest.main()
