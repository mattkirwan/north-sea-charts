"""Follow each storm sending swell our way from run to run, to its end.

Every GFS run flags the storms it has (swell_sources.storm_alerts), afresh:
nothing says whether a low in this run is the one in the last. This keeps a
list of storms (storms.json, published with the charts), each with an id that
stays the same, the stage it's at, and how it ended, so that people can be
told as one storm moves through them:

  new      one run has it. Runs come and go on a storm days out, so nobody is
           told of one until a second run has it too
  pressure watch the low: its first swell is more than WIND_H away
  wind     watch the wind: under WIND_H to the first swell
  day      its main swell is due: watch the readings
and then one of
  arrived  the coast's buoys measured a groundswell while it was due
  missed   it was due, the buoys were reading a small sea, and saw none
  passed   it was due, and nothing says: no readings, or a sea of our own big
           enough to hide it (a buoy gives the period of the biggest waves only)
  faded    FADE_RUNS runs running no longer had it, while they still could

What people follow is the swell, so that's what makes it one storm: its main
swell due within SAME_H of when it was, or, with the low deepest within MATCH_H
and MATCH_KM of where it was, within MATCH_DUE_H. A second low sending swell for
the same hours is part of the storm, not another. The alerts need the 24 hours before a storm's fastest
deepening to be in the run, so each storm drops out of them as it gets near:
from then on, or once the winds making its swell have blown, not being there
says nothing, and it runs to its end on the last forecast that had it.

A storm's log is every stage it reached and when, for whatever tells people.
Nothing here says whether to surf it: that's the reader's call.

Standard library only.
"""
import math

H = 3600 * 1000
# How fast a low must deepen to be followed, in bergerons (1 is a bomb). Bombs
# alone missed the biggest swell Whitby measured from October to Christmas 2026
# (11 Dec, 4 m, up to 16 s); following any low at all doubled the storms.
LEAST = 0.7
SAME_H = 18
MATCH_H, MATCH_KM, MATCH_DUE_H = 30, 1500, 42
WIND_H = 48                        # "wind" from this long before the first swell
FADE_RUNS = 4                      # a day of runs without it
AFTER_H = 12                       # how long after the forecast's end swell still counts as this storm's
KEEP_DAYS = 14                     # ended storms stay listed this long
# Groundswell at the coast: the buoys, nearest Saltburn first, and what counts.
BUOYS = ('Whitby', 'Scarborough', 'Newbiggin')
SWELL_S, SWELL_M, SWELL_N = 11, 0.5, 3
HIDES_M = 1                        # a typical sea this big can hide a groundswell from the buoys
OPEN = ('new', 'pressure', 'wind', 'day')


def km(a, b):
    la, lb = math.radians(a['lat']), math.radians(b['lat'])
    s = (math.sin((lb - la) / 2) ** 2 + math.cos(la) * math.cos(lb)
         * math.sin(math.radians(b['lon'] - a['lon']) / 2) ** 2)
    return 2 * 6371 * math.asin(math.sqrt(s))


def due(alert):
    """When its main swell is due at the coast: from, to (ms)."""
    return min(p['arriveFrom'] for p in alert['pulses']), max(p['arriveTo'] for p in alert['pulses'])


def apart(a, b):
    """How far apart two alerts are, None if they're different storms."""
    late = abs(due(a)[0] - due(b)[0]) / H
    hours, dist = abs(a['at'] - b['at']) / H, km(a, b)
    if late <= SAME_H or (late <= MATCH_DUE_H and hours <= MATCH_H and dist <= MATCH_KM):
        return late / SAME_H + hours / MATCH_H + dist / MATCH_KM
    return None


def match(storms, alerts):
    """Pairs each alert with the storm it is, nearest pairs first, one to one.
    Returns {alert index: storm}."""
    pairs = []
    for i, a in enumerate(alerts):
        for j, s in enumerate(storms):
            d = apart(a, s['alert'])
            if d is not None:
                pairs.append((d, i, j))
    out, used = {}, set()
    for _, i, j in sorted(pairs):
        if i not in out and j not in used:
            out[i] = storms[j]
            used.add(j)
    return out


def groundswell(stations, start, end):
    """The groundswell the coast's buoys measured from start to end:
    dict(buoy, n, m, s, sea), the biggest and longest of the readings that
    count and the typical height of them all, from the first buoy with any
    readings then; None if none has."""
    by_name = {st.get('name'): st for st in stations}
    for name in BUOYS:
        rows = [r for r in (by_name.get(name) or {}).get('hist') or []
                if start <= r[0] <= end and r[1] is not None and r[2] is not None]
        if rows:
            hit = [r for r in rows if r[2] >= SWELL_S and r[1] >= SWELL_M]
            return dict(buoy=name, n=len(hit), m=max((r[1] for r in hit), default=None), s=max((r[2] for r in hit), default=None),
                        sea=sorted(r[1] for r in rows)[len(rows) // 2])
    return None


def move(s, stage, now):
    if s['stage'] != stage:
        s['stage'] = stage
        s['log'].append([now, stage])


def follow(storms, alerts, run, stations=(), now=None):
    """The list after one more run: storms as it was, the run's alerts, its
    start (ms) and the buoys' readings (waves.json's stations, last 48 h).
    now: the time (ms), the run's start if not given."""
    now = now or run
    storms = [dict(s, log=list(s['log'])) for s in storms]
    if any(s['run'] >= run for s in storms):
        return storms                                # this run, or a later one, is in already
    going = [s for s in storms if s['stage'] in OPEN]
    pairs = match(going, alerts)
    had = {id(s) for s in pairs.values()}
    for i, a in enumerate(alerts):
        if i in pairs:
            s = pairs[i]
            s.update(alert=a, seen=s['seen'] + 1, gone=0)
        elif not any(s['stage'] in OPEN and abs(due(a)[0] - due(s['alert'])[0]) <= SAME_H * H for s in storms):
            storms.append(dict(id=f"{run // H}-{round(a['lat'])}-{round(a['lon'])}", stage='new', alert=a, first=run,
                               seen=1, gone=0, swell=None, log=[[now, 'new']]))
    for s in storms:
        s['run'] = run
        if s not in going:
            continue
        a = s['alert']
        start, end = due(a)
        if id(s) not in had and run <= min(a['deepeningAt'] - 24 * H, min(p['genAt'] for p in a['pulses'])):
            s['gone'] += 1
            if s['gone'] >= FADE_RUNS or s['stage'] == 'new':
                move(s, 'faded', now)
                continue
        if s['stage'] == 'new' and s['seen'] < 2:
            if id(s) not in had:                     # one run had it, and none can again
                move(s, 'faded', now)
            continue
        if now >= start:
            got = groundswell(stations, start - AFTER_H * H, end + AFTER_H * H)
            # The readings held go back two days: keep the best seen so far.
            if got and (not s['swell'] or got['n'] >= s['swell']['n']):
                s['swell'] = got
        if now > end + AFTER_H * H:
            w = s['swell']
            move(s, 'arrived' if w and w['n'] >= SWELL_N else 'missed' if w and w['sea'] < HIDES_M else 'passed', now)
        elif now >= start:
            move(s, 'day', now)
        elif now >= a['first'] - WIND_H * H and s['stage'] != 'day':
            move(s, 'wind', now)
        elif s['stage'] == 'new':
            move(s, 'pressure', now)
    return [s for s in storms if s['stage'] in OPEN or s['log'][-1][0] > now - KEEP_DAYS * 24 * H]
