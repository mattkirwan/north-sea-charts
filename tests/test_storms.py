"""Following storms from run to run (scripts/storms.py): one storm keeps its
id, moves through its stages, and ends as it should."""
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, '..', 'scripts'))
import storms  # noqa: E402

H, DAY = storms.H, 24 * storms.H
T0 = 1798027200000                 # 2026-12-23 12z


def alert(at, lat=64.0, lon=-25.0, hpa=954):
    """A low deepest at `at`, fastest deepening 6 h before, first swell 32 h
    after and the main swell from 36 to 54 h after."""
    return dict(at=at, lat=lat, lon=lon, hPa=hpa, where='the Denmark Strait', deepeningAt=at - 6 * H, first=at + 32 * H,
                pulses=[dict(genAt=at, arriveFrom=at + 36 * H, arriveTo=at + 54 * H)], until=at + 54 * H)


def buoy(rows, name='Whitby'):
    return [dict(name=name, hist=rows)]


class Follow(unittest.TestCase):
    def runs(self, alerts_by_run, stations=lambda now: (), n=40, every=6):
        """Follows n runs, alerts_by_run(run) giving each one's; returns the last list."""
        st = []
        for k in range(n):
            run = T0 + k * every * H
            st = storms.follow(st, alerts_by_run(run), run, stations(run))
        return st

    def seen_while_it_can_be(self, at):
        return lambda run: [alert(at)] if run <= at - 30 * H else []

    def stages(self, s):
        return [stage for _, stage in s['log']]

    def test_one_storm_through_every_stage(self):
        at = T0 + 4 * DAY
        swell = lambda now: buoy([[t, 1.2, 13.3, 15] for t in range(at + 40 * H, now, H // 2)])
        (s,) = self.runs(self.seen_while_it_can_be(at), swell)
        self.assertEqual(self.stages(s), ['new', 'pressure', 'wind', 'day', 'arrived'])
        self.assertEqual(s['swell']['buoy'], 'Whitby')

    def test_moves_a_little_and_is_still_the_same_storm(self):
        at = T0 + 4 * DAY
        a = storms.follow([], [alert(at)], T0)
        b = storms.follow(a, [alert(at + 6 * H, 62.0, -20.0, 948)], T0 + 6 * H)
        self.assertEqual([s['id'] for s in b], [a[0]['id']])
        self.assertEqual(b[0]['alert']['hPa'], 948)

    def test_two_storms_stay_apart(self):
        at = T0 + 3 * DAY
        both = [alert(at), alert(at + 2 * DAY)]
        a = storms.follow([], both, T0)
        b = storms.follow(a, both[::-1], T0 + 6 * H)
        self.assertEqual({s['id']: s['alert']['at'] for s in a}, {s['id']: s['alert']['at'] for s in b})

    def test_one_run_on_its_own_tells_nobody(self):
        (s,) = self.runs(lambda run: [alert(T0 + 4 * DAY)] if run == T0 else [], n=4)
        self.assertEqual(self.stages(s), ['new', 'faded'])

    def test_fades_when_runs_drop_it(self):
        at = T0 + 4 * DAY + 12 * H
        (s,) = self.runs(lambda run: [alert(at)] if run <= T0 + 6 * H else [], n=10)
        self.assertEqual(self.stages(s), ['new', 'pressure', 'faded'])

    def test_a_run_or_two_without_it_is_not_fading(self):
        at = T0 + 4 * DAY
        (s,) = self.runs(lambda run: [] if run in (T0 + 12 * H, T0 + 18 * H) else [alert(at)], n=8)
        self.assertNotIn('faded', self.stages(s))

    def test_due_and_the_buoys_saw_nothing(self):
        flat = lambda now: buoy([[t, 0.4, 6.0, 90] for t in range(now - 48 * H, now, H // 2)])
        (s,) = self.runs(self.seen_while_it_can_be(T0 + 4 * DAY), flat)
        self.assertEqual(self.stages(s)[-1], 'missed')

    def test_due_and_no_readings(self):
        (s,) = self.runs(self.seen_while_it_can_be(T0 + 4 * DAY))
        self.assertEqual(self.stages(s)[-1], 'passed')

    def test_a_big_sea_of_our_own_can_hide_it(self):
        rough = lambda now: buoy([[t, 2.4, 8.3, 95] for t in range(now - 48 * H, now, H // 2)])
        (s,) = self.runs(self.seen_while_it_can_be(T0 + 4 * DAY), rough)
        self.assertEqual(self.stages(s)[-1], 'passed')

    def test_two_lows_for_the_same_hours_are_one_storm(self):
        at = T0 + 4 * DAY
        both = [alert(at), alert(at + 6 * H, 55.0, -45.0, 960)]
        a = storms.follow([], both, T0)
        self.assertEqual(len(a), 1)
        self.assertEqual(len(storms.follow(a, both[::-1], T0 + 6 * H)), 1)

    def test_next_buoy_when_whitby_is_out(self):
        got = storms.groundswell(buoy([], 'Whitby') + buoy([[T0, 1.0, 12.5, 10]], 'Scarborough'), T0 - H, T0 + H)
        self.assertEqual((got['buoy'], got['n']), ('Scarborough', 1))

    def test_the_same_run_again_changes_nothing(self):
        a = storms.follow([], [alert(T0 + 4 * DAY)], T0)
        self.assertEqual(storms.follow(a, [], T0), a)

    def test_ended_storms_are_dropped_after_a_while(self):
        self.assertEqual(self.runs(self.seen_while_it_can_be(T0 + 4 * DAY), n=100), [])


if __name__ == '__main__':
    unittest.main()
