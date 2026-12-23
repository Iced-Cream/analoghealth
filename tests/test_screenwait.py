#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""expect-screen's load wait: a check whose time is up keeps polling while the screen shows
the unit busy (the home title row's spinner, a box with a striped bar), and a screenshot the
unit does not answer is no picture yet. The screens are drawn here, made up for the tests."""
from pathlib import Path
import io
import os
import sys
import tempfile
import time
import unittest
import unittest.mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
os.environ.setdefault('ANALOGHEALTH_POLICY', '')
import elkrpc
import analogrun

W, H = 128, 64


def blank():
    return [[0] * W for _ in range(H)]


def pixels(g):
    """rows -> the framebuffer: column-major big-endian u32 words, row 0 at the low end."""
    out = bytearray()
    for x in range(W):
        out += sum(g[y][x] << y for y in range(H)).to_bytes(8, 'big')
    return bytes(out)


def screen(g):
    return elkrpc.Screen(W, H, pixels(g))


def home(name_cols=range(2, 30), spinner=None, page=0):
    """A home view: the title row lit on columns 0-69 with the kit name as dark text, a dark
    divider at column 70, the BPM box lit after it; `spinner` dark (row, column) pixels;
    `page` picks one of a few made-up page drawings below the title."""
    g = blank()
    for y in range(9):
        for x in range(W):
            g[y][x] = 1 if x != 70 else 0
    for y in range(2, 7):                    # made-up "text": every other column dark
        for x in name_cols:
            if (x + y) % 2:
                g[y][x] = 0
    for y, x in spinner or ():
        g[y][x] = 0
    for y in range(20 + 4 * page, 24 + 4 * page):
        for x in range(10, 50):
            g[y][x] = 1
    return g


WEDGE = [(y, x) for y in range(2, 7) for x in range(63, 64 + (y - 2))]   # a made-up spinner frame


def loading_box(x0, x1, phase=0, under=None):
    """A box with a progress bar of diagonal stripes (3 lit, 3 dark, one column further right
    on each row), as INITIALIZING PROJECT or WAIT draws it, over `under` (rows)."""
    g = [row[:] for row in under] if under else blank()
    for y in range(18, 46):                  # the box: cleared, with a frame
        for x in range(x0 - 6, x1 + 7):
            g[y][x] = 1 if y in (18, 45) or x in (x0 - 6, x1 + 6) else 0
    for x in range(x0, x1 + 1):             # the bar's top and bottom borders
        g[34][x] = g[40][x] = 1
    for k, y in enumerate(range(35, 40)):
        g[y][x0] = g[y][x1] = 1
        for x in range(x0 + 1, x1):
            g[y][x] = 1 if (x - x0 - k + phase) % 6 < 3 else 0
    return g


class ScreenBusy(unittest.TestCase):
    def test_spinner(self):
        self.assertEqual(analogrun.screen_busy(screen(home(spinner=WEDGE))), 'spinner')
        for frame in ([(4, 65)], [(y, 68) for y in range(2, 7)], [(2, x) for x in range(63, 69)]):
            self.assertEqual(analogrun.screen_busy(screen(home(spinner=frame))), 'spinner', frame)

    def test_plain_home_is_not_busy(self):
        self.assertIsNone(analogrun.screen_busy(screen(home())))
        self.assertIsNone(analogrun.screen_busy(screen(blank())))
        self.assertIsNone(analogrun.screen_busy(None))

    def test_long_kit_name_is_not_the_spinner(self):
        # text that runs on into the spinner's columns also darkens columns 61-62
        self.assertIsNone(analogrun.screen_busy(screen(home(name_cols=range(2, 69)))))

    def test_dither_is_not_a_bar(self):
        g = blank()                          # a framed checkerboard: 3 of 6 lit, but no stripes
        for y in range(10, 17):
            for x in range(20, 100):
                g[y][x] = 1 if y in (10, 16) else (x + y) % 2
        self.assertIsNone(analogrun.screen_busy(screen(g)))

    def test_title_row_needed(self):
        g = home(spinner=WEDGE)
        g[0][70] = 1                         # no divider: not the home title row
        self.assertIsNone(analogrun.screen_busy(screen(g)))

    def test_both_boxes(self):
        wide, narrow = loading_box(20, 108), loading_box(29, 99)    # INITIALIZING PROJECT, WAIT
        for g in (wide, narrow):
            self.assertEqual(analogrun.screen_busy(screen(g)), 'loading box')
        for phase in range(6):                # the stripes move
            self.assertEqual(analogrun.screen_busy(screen(loading_box(20, 108, phase))), 'loading box')
        self.assertEqual(analogrun.screen_busy(screen(loading_box(29, 99, 2, home()))), 'loading box')

    def test_solid_or_plain_bars_are_not_busy(self):
        g = loading_box(20, 108)
        for y in range(35, 40):              # a filled bar (a level meter, say)
            for x in range(21, 108):
                g[y][x] = 1
        self.assertIsNone(analogrun.screen_busy(screen(g)))
        g = loading_box(20, 108)
        for y in range(35, 40):              # vertical stripes: no diagonal
            for x in range(21, 108):
                g[y][x] = 1 if (x - 21) % 6 < 3 else 0
        self.assertIsNone(analogrun.screen_busy(screen(g)))


class Unit:
    """screenshot() plays a script: each entry a rows grid, or an exception to raise (a read
    the unit does not answer), for `secs` seconds each; the last entry stays."""

    def __init__(self, *script):
        self.script, self.t0, self.calls = script, None, 0

    def screenshot(self):
        self.calls += 1
        now = time.monotonic()
        if self.t0 is None:
            self.t0 = now
        el, at = now - self.t0, 0.0
        for item, secs in self.script:
            at += secs
            if el < at:
                break
        if isinstance(item, Exception):
            raise item
        return screen(item)


class LoadWait(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.want = home(page=0)
        with open(os.path.join(self.d, 'r.bin'), 'wb') as fh:
            fh.write(pixels(self.want))
        self.out = io.StringIO()
        for p in (unittest.mock.patch.object(analogrun, 'OUT', self.out),
                  unittest.mock.patch.object(analogrun, 'LOAD_GRACE_S', 0.5)):
            p.start()
            self.addCleanup(p.stop)

    def session(self, unit):
        s = analogrun.Session.__new__(analogrun.Session)
        s.out, s.refs, s.record_refs, s.rpc = self.d, self.d, False, unit
        return s

    def step(self, unit, line):
        s = self.session(unit)
        t = time.monotonic()
        try:
            s.step(line)
        finally:
            self.took = time.monotonic() - t
            self.s = s
        return s

    def test_spinner_then_match(self):
        unit = Unit((home(spinner=WEDGE, page=1), 1.2), (self.want, 1))
        s = self.step(unit, 'expect-screen r 0.3')
        (ref, kind, ms), = s.load_waits
        self.assertEqual((ref, kind), ('r.bin', 'spinner'))
        self.assertTrue(700 <= ms < 2500, ms)
        self.assertRegex(self.out.getvalue(), r'r\.bin: waited \d+ ms past its 0\.3 s for a load \(spinner showed\)')
        self.assertRegex(self.out.getvalue(), r'matched r\.bin after \d+ ms')

    def test_loading_box_then_match(self):
        unit = Unit((loading_box(20, 108), 0.6), (loading_box(29, 99, 3), 0.6), (self.want, 1))
        s = self.step(unit, 'expect-screen r 0')
        self.assertEqual([k for _, k, _ in s.load_waits], ['loading box'])

    def test_half_drawn_after_the_load_gets_time(self):
        # the spinner goes, the page is still being drawn for a moment: the grace covers it
        unit = Unit((home(spinner=WEDGE, page=1), 0.6), (home(page=2), 0.3), (self.want, 1))
        self.step(unit, 'expect-screen r 0')
        self.assertEqual(len(self.s.load_waits), 1)

    def test_a_mismatch_stays_a_mismatch(self):
        unit = Unit((home(spinner=WEDGE, page=1), 0.5), (home(page=2), 5))
        with self.assertRaisesRegex(AssertionError, 'screen differs from r.bin'):
            self.step(unit, 'expect-screen r 0')
        self.assertLess(self.took, 2.5)                  # the grace after the spinner, not the limit
        self.assertTrue(os.path.exists(os.path.join(self.d, 'r-got.png')))

    def test_the_limit(self):
        unit = Unit((home(spinner=WEDGE, page=1), 60),)
        with self.assertRaisesRegex(AssertionError, 'screen differs'):
            self.step(unit, 'expect-screen r 0.2 load-wait=1')
        self.assertTrue(1.1 <= self.took < 2.5, self.took)
        self.assertRegex(self.out.getvalue(), 'the load wait ran out')
        with self.assertRaises(AssertionError):           # off
            self.step(Unit((home(spinner=WEDGE, page=1), 60),), 'expect-screen r 0 load-wait=0')
        self.assertLess(self.took, 0.5)
        self.assertNotIn('load_waits', self.s.__dict__)
        with self.assertRaisesRegex(ValueError, 'load-wait=S'):
            self.step(unit, 'expect-screen r load-wait=x')

    def test_reference_that_shows_the_spinner(self):
        with open(os.path.join(self.d, 'b.bin'), 'wb') as fh:
            fh.write(pixels(home(spinner=WEDGE)))
        unit = Unit((home(spinner=[(3, 66)], page=1), 60),)
        with self.assertRaisesRegex(AssertionError, 'screen differs from b.bin'):
            self.step(unit, 'expect-screen b 0.2')
        self.assertLess(self.took, 1.0)                  # no load wait
        self.assertNotIn('load_waits', self.s.__dict__)
        with open(os.path.join(self.d, 'x.bin'), 'wb') as fh:
            fh.write(pixels(loading_box(29, 99)))
        with self.assertRaises(AssertionError):
            self.step(Unit((loading_box(20, 108), 60),), 'expect-screen x 0')
        self.assertLess(self.took, 1.0)

    def test_busy_but_out_of_the_compared_rows_still_waits_only(self):
        # comparing rows 20-30 only: the spinner tells a load runs; once it is gone the page matches
        unit = Unit((home(spinner=WEDGE, page=1), 0.6), (self.want, 1))
        self.step(unit, 'expect-screen r 0 rows=20-30')
        self.assertEqual(len(self.s.load_waits), 1)

    def test_missed_read_is_no_picture_yet(self):
        unit = Unit((TimeoutError('no answer to RPC 0x05'), 0.5), (self.want, 1))
        self.step(unit, 'expect-screen r 1')
        self.assertRegex(self.out.getvalue(), 'no answer to a screenshot .*no picture yet')
        self.assertNotIn('load_waits', self.s.__dict__)

    def test_missed_reads_until_the_time_is_up(self):
        with self.assertRaisesRegex(TimeoutError, 'no answer to RPC'):
            self.step(Unit((TimeoutError('no answer to RPC 0x05'), 60),), 'expect-screen r 0.5')
        self.assertTrue(0.5 <= self.took < 1.5, self.took)
        with self.assertRaisesRegex(TimeoutError, 'no answer'):   # no time: as before, one read
            self.step(Unit((TimeoutError('no answer to RPC 0x05'), 60),), 'expect-screen r')
        # a picture first, then silence: fails on the last picture, saying reads went unanswered
        unit = Unit((home(page=1), 0.3), (TimeoutError('no answer to RPC 0x05'), 60))
        with self.assertRaisesRegex(AssertionError, r'(?s)screen differs from r\.bin: .*\(\d+ screenshots? went unanswered\)'):
            self.step(unit, 'expect-screen r 0.8')

    def test_no_else_tap_after_a_missed_read(self):
        taps = []

        class Keys:
            def tap(self, key, ms):
                taps.append(key)
        s = self.session(Unit((TimeoutError('no answer to RPC 0x05'), 60),))
        s._keys = Keys()
        with self.assertRaisesRegex(TimeoutError, 'no answer'):
            s.step('expect-screen r 0 else-tap=TRIG')
        self.assertEqual(taps, [])
        s = self.session(Unit((home(page=1), 60),))     # a picture that differs: tapped as before
        s._keys = Keys()
        with self.assertRaises(AssertionError):
            s.step('expect-screen r 0 else-tap=TRIG')
        self.assertEqual(taps, ['TRIG'])

    def test_missed_read_keeps_the_load_wait_going(self):
        unit = Unit((home(spinner=WEDGE, page=1), 0.5), (TimeoutError('no answer'), 0.2), (self.want, 1))
        self.step(unit, 'expect-screen r 0')
        self.assertEqual(len(self.s.load_waits), 1)

    def test_settle_still_needs_two_matches(self):
        unit = Unit((home(spinner=WEDGE, page=1), 0.4), (self.want, 0.3), (home(page=2), 60))
        with self.assertRaises(AssertionError):
            self.step(unit, 'expect-screen r 0 settle')

    def test_match_at_once_is_unchanged(self):
        s = self.step(Unit((self.want, 1),), 'expect-screen r')
        self.assertNotIn('load_waits', s.__dict__)
        self.assertNotIn('waited', self.out.getvalue())


if __name__ == '__main__':
    unittest.main()
