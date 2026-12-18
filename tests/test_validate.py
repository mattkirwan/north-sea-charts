"""The frame validator (scripts/validate_frames.py): it reads frames back the
way chart_frames.encode() wrote them, it notices a wrong number, and
Wetterzentrale's charts stay something to look at: nothing here, in the app
or in a workflow reads them for data, publishes them or uploads them.

  python -m unittest discover -s tests
"""
import glob
import os
import subprocess
import sys
import tempfile
import unittest

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.join(HERE, '..')
sys.path.insert(0, os.path.join(ROOT, 'scripts'))
import chart_frames as cf  # noqa: E402
import grid  # noqa: E402
import validate_frames as vf  # noqa: E402
from test_frames import fields  # noqa: E402


class Decode(unittest.TestCase):
    def test_reads_what_encode_wrote(self):
        P, S = 12, 9
        p, u, v, h, t = fields(P, S)
        d = vf.decode(cf.encode(p, u, v, h, t), P, S)
        np.testing.assert_allclose(d['p'], p, atol=0.5 / cf.SCALE['p'][0] + 1e-9)
        np.testing.assert_allclose(d['ux'], u, atol=0.25 + 1e-9)
        np.testing.assert_allclose(d['uy'], v, atol=0.25 + 1e-9)
        np.testing.assert_array_equal(np.isnan(d['h']), np.isnan(h))
        np.testing.assert_allclose(d['t'][~np.isnan(t)], t[~np.isnan(t)], atol=0.5 / cf.SCALE['t'] + 1e-9)

    def test_a_frame_of_the_wrong_size_is_refused(self):
        with self.assertRaisesRegex(ValueError, 'bytes'):
            vf.decode(b'\0' * 10, 12, 9)

    def test_points_land_in_the_square(self):
        fr = dict(p=np.zeros((cf.P_N, cf.P_N)))
        for name, lat, lon in vf.POINTS:
            vf.frame_at(fr, 'p', lon, lat)


def case(**over):
    """A comparison result with ours the same as NOAA's, then changed."""
    pt = dict(point='Mid North Sea', lat=56.5, lon=2.5, p=[1000.0, 1000.0], wind=[10.0, 10.0],
              hs=[2.0, 2.0], tp=[10.0, 10.0], dir=[90.0, 90.0])
    pt.update(over)
    g = {k: dict(n=5000, bias=0, rms=0.01, p99=0.05, max=0.1, worst_at=[0, 0]) for k in ('p', 'wind', 'hs', 'tp')}
    return dict(points=[pt], grid=g)


class Problems(unittest.TestCase):
    def test_agreeing_frame_passes(self):
        self.assertEqual(vf.problems(case()), [])

    def test_pressure_in_the_wrong_units(self):
        self.assertTrue(vf.problems(case(p=[100000.0, 1000.0])))

    def test_wind_rotated_wrongly(self):
        self.assertTrue(any('blowing' in s for s in vf.problems(case(dir=[180.0, 90.0]))))

    def test_calm_wind_direction_is_not_judged(self):
        self.assertEqual(vf.problems(case(wind=[2.0, 2.0], dir=[180.0, 90.0])), [])

    def test_waves_flipped_to_nothing(self):
        self.assertTrue(vf.problems(case(hs=[float('nan'), 2.0])))

    def test_coast_fill_where_noaa_has_no_sea_is_not_a_fault(self):
        self.assertEqual(vf.problems(case(hs=[0.2, float('nan')], tp=[8.0, float('nan')])), [])

    def test_a_period_off_the_blend_but_within_noaas_cells_round_it_passes(self):
        self.assertEqual(vf.problems(case(tp=[7.0, 10.4], tp_span=[6.9, 14.2])), [])
        self.assertTrue(vf.problems(case(tp=[4.0, 10.4], tp_span=[6.9, 14.2])))
        self.assertTrue(vf.problems(case(tp=[7.0, 10.4])))                 # no span: the point alone

    def test_a_wind_off_the_point_but_within_noaas_at_the_nodes_round_it_passes(self):
        # 2026-12-16 12z, Biscay: a jet between the frame's nodes.
        self.assertEqual(vf.problems(case(wind=[10.18, 16.78], wind_span=[8.71, 11.91])), [])
        self.assertTrue(vf.problems(case(wind=[3.0, 16.78], wind_span=[8.71, 11.91])))
        self.assertTrue(vf.problems(case(wind=[10.18, 16.78])))           # no span: the point alone

    def test_a_whole_grid_off(self):
        r = case()
        r['grid']['p']['rms'] = 5.0
        self.assertTrue(vf.problems(r))

    def test_too_few_cells_to_judge(self):
        r = case()
        r['grid']['hs']['n'] = 3
        self.assertTrue(vf.problems(r))


class CellProblems(unittest.TestCase):
    """The cell tiles against NOAA's own grid points (made-up values here)."""

    class Src:
        def __init__(self, **over):
            self.over = over

        def cell(self, cid):
            return {**dict(hs=1.23, tl=11.04, dp=359.3, p=1012.31, u=-3.1, v=4.2), **self.over}

    @staticmethod
    def ours(**over):
        # As stored: rounded to the tiles' steps (grid.py).
        return lambda cid: {**dict(hs=1.2, tl=11.0, dp=0.0, p=1012.3, u=-3.0, v=4.0), **over}

    def test_rounded_as_stored_passes(self):
        self.assertEqual(vf.cell_problems(self.ours(), self.Src()), [])

    def test_only_points_inside_the_cells_box(self):
        seen = []
        vf.cell_problems(lambda cid: seen.append(cid) or self.ours()(cid), self.Src())
        self.assertIn('d4:219:-4', seen)
        b = grid.CELL_BOX
        self.assertEqual(len(seen), sum(1 for _, la, lo in vf.POINTS if b['s'] <= la < b['n'] and b['w'] <= lo < b['e']))

    def test_cells_without_a_written_tile_are_passed_over(self):
        # Only the tiles with beacon points are written: a cell in none isn't compared.
        self.assertEqual(vf.cell_problems(lambda cid: None, self.Src()), [])

    def test_a_resampled_value_is_a_fault(self):
        found = vf.cell_problems(self.ours(hs=1.4), self.Src())
        self.assertTrue(found and all('cell hs' in f for f in found))

    def test_a_period_past_what_a_byte_holds_is_stored_at_the_ceiling(self):
        self.assertEqual(vf.cell_problems(self.ours(tl=50.8), self.Src(tl=53.0)), [])
        self.assertTrue(vf.cell_problems(self.ours(tl=50.8), self.Src(tl=20.0)))
        # 2026-12-18 06z +120 h, South of Iceland: NOAA's 26.64 s, stored at 0.1 s steps as 25.4.
        old = {**grid.CELL_SCALE, 'tp': 10, 'tl': 10}
        self.assertEqual(vf.cell_problems(self.ours(tl=25.4), self.Src(tl=26.64), old), [])
        self.assertTrue(vf.cell_problems(self.ours(tl=24.0), self.Src(tl=26.64), old))
        # Now stored as it is, in 0.2 s steps.
        self.assertEqual(vf.cell_problems(self.ours(tl=26.6), self.Src(tl=26.64)), [])
        self.assertTrue(vf.cell_problems(self.ours(tl=25.4), self.Src(tl=26.64)))

    def test_frames_decode_at_the_scale_their_manifest_gives(self):
        P = S = 3
        old = {**cf.SCALE, 't': 10}
        q = cf.SCALE
        try:
            cf.SCALE = old
            body = cf.encode(np.full((P, P), 1000.0), np.zeros((P, P)), np.zeros((P, P)), np.full((S, S), 2.0), np.full((S, S), 12.3))
        finally:
            cf.SCALE = q
        self.assertAlmostEqual(vf.decode(body, P, S, old)['t'][0, 0], 12.3)

    def test_tiles_decode_at_the_scale_their_manifest_gives(self):
        # A run stored at 0.1 s steps, read after the code moved to 0.2 s.
        old = {**grid.CELL_SCALE, 'tp': 10, 'tl': 10}
        t = {k: np.full((1, grid.TILE, grid.TILE), 1.0) for k, _ in grid.VARS}
        t['tl'][:] = 12.3
        q = grid.CELL_SCALE
        try:
            grid.CELL_SCALE = old
            body = grid.encode_tile(t)
        finally:
            grid.CELL_SCALE = q
        self.assertAlmostEqual(grid.decode_tile(body, 1, scale=old)['tl'][0, 0, 0], 12.3)

    def test_direction_wraps_past_north(self):
        self.assertEqual(vf.cell_problems(self.ours(dp=0.0), self.Src(dp=359.5)), [])
        self.assertTrue(vf.cell_problems(self.ours(dp=358.0), self.Src(dp=0.4)))

    def test_land_matches_land(self):
        nan = float('nan')
        self.assertEqual(vf.cell_problems(self.ours(hs=nan, tl=nan, dp=nan), self.Src(hs=nan, tl=nan, dp=nan)), [])
        self.assertTrue(vf.cell_problems(self.ours(hs=nan), self.Src()))


class WetterzentraleStaysInternal(unittest.TestCase):
    def test_pictures_are_only_written_where_git_ignores_them(self):
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaises(SystemExit) as e:
                vf.main(['--wetterzentrale', d, '--steps', '0'])
            self.assertIn('not ignored', str(e.exception))

    def test_the_folder_for_them_is_ignored(self):
        self.assertTrue(vf.git_ignored(os.path.join(ROOT, 'validation', 'f000.png')))

    def test_nothing_the_app_serves_mentions_it(self):
        for name in ('index.html', 'app.js', 'i18n.js', 'hints.js', 'sw.js', 'privacy.html', 'legacy.html'):
            with open(os.path.join(ROOT, name), encoding='utf-8') as f:
                self.assertNotIn('wetterzentrale.de', f.read().lower(), name)

    def test_only_the_validator_reads_it(self):
        users = [os.path.basename(p) for p in glob.glob(os.path.join(ROOT, 'scripts', '*')) + glob.glob(os.path.join(ROOT, '.github', 'workflows', '*'))
                 if os.path.isfile(p) and 'wetterzentrale.de' in open(p, encoding='utf-8').read().lower()]
        self.assertEqual(users, ['validate_frames.py'])

    def test_no_workflow_asks_for_the_pictures_or_uploads_anything_from_them(self):
        for p in glob.glob(os.path.join(ROOT, '.github', 'workflows', '*')):
            text = open(p, encoding='utf-8').read()
            self.assertNotIn('--wetterzentrale', text, p)
            if os.path.basename(p) == 'validate.yml':
                self.assertNotIn('upload-artifact', text)
                self.assertNotIn('git push', text)


if __name__ == '__main__':
    unittest.main()
