"""testplan: a plan's flash passes only when the device comes back on the flashed OS."""

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'tools'))

import testplan  # noqa: E402


class FlashOs(unittest.TestCase):
    def test_expected_from_build_json(self):
        with tempfile.TemporaryDirectory() as d:
            img = os.path.join(d, 'URB1.syx')
            with open(img + '.json', 'w') as fh:
                json.dump({'version': 'URB1'}, fh)
            self.assertEqual(testplan.expected_os(img), 'URB1')

    def test_expected_from_stock_name(self):
        self.assertEqual(testplan.expected_os('/x/Unit_MKII_OS1.56.syx'), '1.56')
        self.assertIsNone(testplan.expected_os('/x/RK56.syx'))

    def test_check(self):
        self.assertIn('as expected', testplan.check_flash_os('back after 21 s: Unit, OS URB1', 'URB1'))
        with self.assertRaises(RuntimeError):
            testplan.check_flash_os('back after 12 s: Unit, OS URA1', 'URB1')
        with self.assertRaises(RuntimeError):
            testplan.check_flash_os('no answer', 'URB1')
        self.assertIn('not checked', testplan.check_flash_os('back after 12 s: Unit, OS X', None))


if __name__ == '__main__':
    unittest.main()
