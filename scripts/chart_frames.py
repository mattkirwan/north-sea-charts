"""The chart app's frames: NOAA's GFS and GFS-Wave on our own square of sea.

The app draws the chart itself (isobars, wind arrows, swell bands), so all it
needs is the model's fields on a regular grid over the square, frame by frame.
The square is polar stereographic on the Greenwich meridian, about 4,600 km a
side, from Cape Farewell and northern Svalbard down to Biscay and across to
Gdansk and North Cape. Every frame of a run is written: hourly to +120 h, then
3-hourly to +384 h, 209 in all, in a folder named for the run
(2026-10-26-06z/f000.bin.gz; the manifest's dir). A frame's address names its
run, so the app (and the phone's kept copies) can never take one run's frame
for another's: once the next run replaces the branch, the old addresses are
gone rather than quietly serving the new run's frames.

Each frame is one gzipped file in this order:
  pressure   uint16  (hPa - 850) * 20, smoothed        P x P   low bytes, then high bytes
  wind east  int8    m/s * 2, along the square's x     P x P
  wind north int8    m/s * 2, along the square's y     P x P   (y up)
  height     uint8   significant wave height, m * 10   S x S   (255 = no sea)
  period     uint8   period of the longest swell, s*5  S x S   (255 = no sea)
Rows run north to south (top of the square first), columns west to east, and
each grid's nodes sit on the square's edges. Every row is stored as the
differences along it (modulo 256, or 65536 for pressure), which gzip packs
much tighter: a frame is about 50 kB. The period is the longest of the
model's separate swells of 0.1 m or more, or the peak period where there's
only wind sea: the same as the old charts.

Beside the frames goes ice.json, the sea ice from MET Norway's latest ice
chart (a daily analysis, so one for the whole run, not one per frame): areas
grouped by concentration in tenths, as rings in the square's km, quantised to
0.1 km and delta-encoded like the base map's. The app draws it as a permanent
layer over every band. The manifest's ice names it and the chart's date. The
ice is a nice-to-have: if the chart can't be had, the last ice.json published
stays (its date says how old), and without one the frames still publish.

The grid itself (the square's projection and sizes, and NOAA's own cells) is
defined in grid.py. Over the North Sea the job also keeps each cell's own
values (not resampled) for the whole run, in tiles under cells/<run>/<steps>/
that the manifest's cells names: one place's forecast in one small file,
where the frames give the whole sea at one hour. Kept on R2 run after run.
Like the ice, the frames publish without them.

  python scripts/chart_frames.py OUT_DIR [RUN as 2026-10-26-06z] [--steps 0,1,2]
  python scripts/chart_frames.py --base assets/base.json     # the land, once
"""
import datetime as dt
import gzip
import json
import os
import sys
import tempfile
import time
from concurrent.futures import ProcessPoolExecutor

import numpy as np

import gfs_latest
import grid
from grid import FWD, P_N, PROJ4, S_N, X0, X1, Y0, Y1, nodes

AREA = dict(w=-80, e=72, s=35, n=88)               # what to cut from the global grids
STEPS = list(range(0, 121)) + list(range(123, 385, 3))
GFS = {'PRMSL:mean sea level': 'p', 'UGRD:10 m above ground': 'u', 'VGRD:10 m above ground': 'v'}
WAVE = {'HTSGW:surface': 'hs', 'PERPW:surface': 'tp', **{f'SWELL:{k} in sequence': f'sh{k}' for k in (1, 2, 3)},
        **{f'SWPER:{k} in sequence': f'sp{k}' for k in (1, 2, 3)}, 'DIRPW:surface': 'dp',
        **{f'SWDIR:{k} in sequence': f'sd{k}' for k in (1, 2, 3)}}
# stored = (value - base) * scale; the manifest's scale. Period in 0.2 s steps,
# up to 50.8 s: at 0.1 s a long swell (26.6 s, 2026-12-18) passed the byte's 25.4.
SCALE = dict(p=[20, 850], wind=2, h=10, t=5)
LONG_MIN_M = 0.1
ICE_URL = 'https://cryo.met.no/sites/cryo/files/latest/NIS_arctic_latest_pl_a.zip'
ICE_SIMPLIFY_KM = 0.5
WAIT_MIN = 20                                      # the loop starts us once +384 h is out; well inside the job's hour


def get(url, rng=None, timeout=90):
    import urllib.request
    for attempt in range(4):
        try:
            req = urllib.request.Request(url, headers={'Range': f'bytes={rng[0]}-{rng[1]}'} if rng else {})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.read()
        except Exception:
            if attempt == 3:
                raise
            time.sleep(5 * (attempt + 1))


def get_idx(url):
    import urllib.error
    end = time.time() + WAIT_MIN * 60
    while True:
        try:
            return get(url + '.idx').decode().splitlines()
        except urllib.error.HTTPError as e:
            if e.code not in (403, 404) or time.time() > end:
                raise
            time.sleep(60)


def fetch(url, wanted):
    """Just the wanted fields of one GRIB file, as (values, lat0, lon0) on the
    0.25° grid cut to AREA (lat from north, lon from west)."""
    import xarray as xr
    idx = get_idx(url)
    out = {}
    for i, line in enumerate(idx):
        parts = line.split(':')
        name = f'{parts[3]}:{parts[4]}'
        if name in wanted and wanted[name] not in out:
            start = int(parts[1])
            end = int(idx[i + 1].split(':')[1]) - 1 if i + 1 < len(idx) else ''
            with tempfile.NamedTemporaryFile(suffix='.grib2', delete=False) as f:
                f.write(get(url, (start, end)))
            ds = xr.open_dataset(f.name, engine='cfgrib', backend_kwargs={'indexpath': ''})
            var = ds[list(ds.data_vars)[0]]
            var = var.assign_coords(longitude=((var.longitude + 180) % 360) - 180).sortby('longitude')
            if var.latitude[0] < var.latitude[-1]:
                var = var.sortby('latitude', ascending=False)
            var = var.sel(latitude=slice(AREA['n'], AREA['s']), longitude=slice(AREA['w'], AREA['e'])).load()
            out[wanted[name]] = (var.values.astype(np.float64), float(var.latitude[0]), float(var.longitude[0]))
            os.unlink(f.name)
    missing = set(wanted.values()) - set(out)
    if missing:
        raise RuntimeError(f'{url}: missing {sorted(missing)}')
    return out


def sample(field, lat0, lon0, lon, lat, step=0.25):
    """Bilinear samples of a 0.25° field at lon/lat; NaN where any corner is NaN."""
    from scipy.ndimage import map_coordinates
    r = (lat0 - lat) / step
    c = (lon - lon0) / step
    ok = np.isfinite(field)
    val = map_coordinates(np.where(ok, field, 0.0), [r, c], order=1, mode='nearest')
    w = map_coordinates(ok.astype(np.float64), [r, c], order=1, mode='nearest')
    return np.where(w > 0.999, val, np.where(w > 0.5, val / np.maximum(w, 1e-9), np.nan))


def to_coast(field, cells=2):
    """Fill the model's missing cells along the coast with the nearest sea value,
    up to `cells` away, so the bands reach under the land drawn on top."""
    from scipy.ndimage import distance_transform_edt
    bad = ~np.isfinite(field)
    if not bad.any():
        return field
    d, (i, j) = distance_transform_edt(bad, return_indices=True)
    out = field[i, j]
    out[d > cells] = np.nan
    return out


def frame(run, step):
    """One frame's bytes (before gzip) and a few numbers to check it by."""
    from scipy.ndimage import gaussian_filter
    a = fetch(gfs_latest.grib_url(run, step), GFS)
    w = fetch(wave_url(run, step), WAVE)
    plon, plat = nodes(P_N)
    slon, slat = nodes(S_N)
    p = sample(a['p'][0] / 100, a['p'][1], a['p'][2], plon, plat)
    p = gaussian_filter(p, 0.9, mode='nearest')
    u = sample(a['u'][0], a['u'][1], a['u'][2], plon, plat)
    v = sample(a['v'][0], a['v'][1], a['v'][2], plon, plat)
    lam = np.radians(plon)
    ux, uy = u * np.cos(lam) - v * np.sin(lam), u * np.sin(lam) + v * np.cos(lam)
    hs, lat0, lon0 = w['hs']
    tp, dl = longest_swell(w)
    h = sample(to_coast(hs), lat0, lon0, slon, slat)
    t = sample(to_coast(tp), lat0, lon0, slon, slat)
    check(step, p, u, v, h, t)
    stats = dict(p=[round(float(p.min()), 1), round(float(p.max()), 1)], h=round(float(np.nanmax(h)), 1),
                 t=round(float(np.nanmax(t)), 1), wind=round(float(np.nanmax(np.hypot(u, v))), 1))
    try:
        box = cells(a, w, tp, dl)
    except Exception as e:
        # The frame doesn't wait on its cells: without them there are no tiles this run.
        print(f'  f{step:03d} no cells: {type(e).__name__}: {e}', flush=True)
        box = None
    return encode(p, ux, uy, h, t), stats, box


def longest_swell(w):
    """The period of the longest of the model's separate swells of 0.1 m or
    more, and the direction it comes from, on the wave model's grid; the peak
    period and direction where there's only wind sea, NaN where there's no sea."""
    hs = w['hs'][0]
    per = np.stack([np.where(np.nan_to_num(w[f'sh{k}'][0]) >= LONG_MIN_M, np.nan_to_num(w[f'sp{k}'][0], nan=-1), -1) for k in (1, 2, 3)])
    which = np.argmax(per, axis=0)[None]
    longest = np.take_along_axis(per, which, 0)[0]
    dirs = np.stack([w[f'sd{k}'][0] for k in (1, 2, 3)])
    swell = np.isfinite(hs) & (longest > 0)
    return (np.where(swell, longest, w['tp'][0]),
            np.where(swell, np.take_along_axis(dirs, which, 0)[0], w['dp'][0]))


def cells(a, w, tl, dl):
    """The frame's hour in the cells of grid.CELL_BOX: the model's own values,
    as grid.py lists them, float32 (rows north to south, columns west to east)."""
    wlat, wlon = w['hs'][1], w['hs'][2]
    alat, alon = a['p'][1], a['p'][2]
    wave = lambda f: grid.cut(f, wlat, wlon)
    atmos = lambda f: grid.cut(f, alat, alon)
    out = dict(hs=wave(w['hs'][0]), tp=wave(w['tp'][0]), tl=wave(tl), dl=wave(dl), dp=wave(w['dp'][0]),
               u=atmos(a['u'][0]), v=atmos(a['v'][0]), p=atmos(a['p'][0] / 100))
    return {k: v.astype(np.float32) for k, v in out.items()}


def check(step, p, u, v, h, t):
    """Refuse a frame whose numbers can't be the model's: broken data (wrong
    units, missing values), not weather. Sea-level pressure over Greenland's
    ice and Siberia's winter highs passes 1080 hPa (the record is 1084)."""
    if not np.isfinite(p).all() or p.min() < 870 or p.max() > 1095:
        raise RuntimeError(f'f{step:03d}: implausible pressure {np.nanmin(p):.0f}-{np.nanmax(p):.0f}')
    if not (np.isfinite(u).all() and np.isfinite(v).all()) or np.hypot(u, v).max() > 90:
        raise RuntimeError(f'f{step:03d}: implausible wind')
    # About 70% of the square is sea; much less means the wave model's file is
    # broken (all NaN would pass the checks below unseen), not sea ice.
    if np.isfinite(h).mean() < 0.4 or np.isfinite(t).mean() < 0.4:
        raise RuntimeError(f'f{step:03d}: waves over only {np.isfinite(h).mean():.0%} of the square')
    if np.nanmax(h) > 25 or np.nanmax(t) > 35:
        raise RuntimeError(f'f{step:03d}: implausible waves {np.nanmax(h):.1f} m {np.nanmax(t):.0f} s')


def encode(p, ux, uy, h, t):
    """A frame's bytes before gzip, in the order and scales the module's
    docstring gives (the app's decode() in app.js reads them back)."""
    (ps, pb), ws, hs, ts = SCALE['p'], SCALE['wind'], SCALE['h'], SCALE['t']
    q = lambda x, k: np.where(np.isfinite(x), np.clip(np.round(x * k), 0, 254), 255).astype(np.int64)
    rows = lambda a, m: (np.diff(a, axis=1, prepend=0) % m)
    pd = rows(np.round((p - pb) * ps).astype(np.int64), 65536)
    return ((pd & 255).astype(np.uint8).tobytes() + (pd >> 8).astype(np.uint8).tobytes() +
            rows(np.clip(np.round(ux * ws), -127, 127).astype(np.int64), 256).astype(np.uint8).tobytes() +
            rows(np.clip(np.round(uy * ws), -127, 127).astype(np.int64), 256).astype(np.uint8).tobytes() +
            rows(q(h, hs), 256).astype(np.uint8).tobytes() + rows(q(t, ts), 256).astype(np.uint8).tobytes())


def wave_url(run, step):
    return f'{gfs_latest.BUCKET}/gfs.{run:%Y%m%d}/{run:%H}/wave/gridded/gfswave.t{run:%H}z.global.0p25.f{step:03d}.grib2'


def _one(args):
    run, step, out = args
    for attempt in range(3):
        try:
            body, stats, box = frame(run, step)
            with open(os.path.join(out, f'f{step:03d}.bin.gz'), 'wb') as f:
                f.write(gzip.compress(body, 9))
            return step, stats, box, None
        except Exception as e:
            err = f'{type(e).__name__}: {e}'
            time.sleep(20)
    return step, None, None, err


def ice_layer(out, url=ICE_URL):
    """Write ice.json into out from MET Norway's latest ice chart. Returns the
    manifest's ice entry ({file, date}), or None without ice."""
    import zipfile
    import swell_sources
    import shapefile
    import shapely
    from shapely.geometry import box, shape
    from shapely.ops import transform, unary_union
    try:
        tmp = tempfile.mkdtemp()
        zpath = os.path.join(tmp, 'ice.zip')
        with open(zpath, 'wb') as f:
            f.write(get(url, timeout=120))
        with zipfile.ZipFile(zpath) as z:
            z.extractall(tmp)
        shp = next(os.path.join(tmp, n) for n in os.listdir(tmp) if n.endswith('.shp'))
        date = next(t for t in os.path.basename(shp).split('_') if t.isdigit() and len(t) == 8)
        date = f'{date[:4]}-{date[4:6]}-{date[6:]}'
        m = 0.1 * (X1 - X0)
        clip = box(X0 - m, Y1 - m, X1 + m, Y0 + m)
        lonlat_clip = box(-110, 25, 110, 90)
        proj = lambda x, y, z=None: FWD(np.asarray(x), np.asarray(y))
        r = shapefile.Reader(shp)
        names = [f[0] for f in r.fields[1:]]
        by_tenths = {}
        for sr in r.iterShapeRecords():
            t = swell_sources.ice_tenths(dict(zip(names, sr.record)).get('CT'))
            if t is None or not sr.shape.points:
                continue
            g = shape(sr.shape.__geo_interface__).buffer(0).intersection(lonlat_clip)
            if not g.is_empty:
                by_tenths.setdefault(t, []).append(g)
        enc = lambda pts: (lambda q: np.concatenate([q[:1], np.diff(q, axis=0)]).ravel().tolist())(np.round(np.asarray(pts) * 10).astype(int))
        classes = []
        for t, gs in sorted(by_tenths.items()):
            g = transform(proj, shapely.segmentize(unary_union(gs), 0.05)).buffer(0).intersection(clip).simplify(ICE_SIMPLIFY_KM)
            polys = [g] if g.geom_type == 'Polygon' else [p for p in getattr(g, 'geoms', []) if p.geom_type == 'Polygon']
            rings = [enc(np.asarray(ring.coords)[:-1]) for p in polys if p.area > 1 for ring in [p.exterior, *p.interiors]]
            if rings:
                classes.append(dict(t=t, rings=rings))
        if not classes:
            raise RuntimeError('no ice in the chart')
        with open(os.path.join(out, 'ice.json'), 'w') as f:
            json.dump(dict(unit=0.1, date=date, classes=classes), f, separators=(',', ':'))
        print(f'ice.json: chart of {date}, {len(classes)} classes, {os.path.getsize(os.path.join(out, "ice.json")) / 1e3:.0f} kB')
        return dict(file='ice.json', date=date)
    except Exception as e:
        print(f'No new ice this run: {type(e).__name__}: {e}')
    # Keep the last ice published, if there is one.
    repo = os.environ.get('GITHUB_REPOSITORY')
    try:
        body = get(f'https://raw.githubusercontent.com/{repo}/frames/ice.json', timeout=60)
        date = json.loads(body)['date']
        with open(os.path.join(out, 'ice.json'), 'wb') as f:
            f.write(body)
        print(f'Kept the published ice of {date}')
        return dict(file='ice.json', date=date)
    except Exception:
        return None


def run_dir(run):
    return f'{run:%Y-%m-%d-%H}z'


def cell_dir(run, keep):
    """Where a run's cell tiles go: cells/<run>/<steps>/. The number of steps
    is in it because a tile holds them all: a run published short and then
    again in full gets new addresses rather than changing files phones keep."""
    return f'cells/{run_dir(run)}/{len(keep)}'


def cell_tiles(out, run, keep, boxes):
    """Write the run's cell tiles (grid.py) for the steps published: the tiles
    holding beacon points, d4 along the coasts and d1 out at sea. Returns the
    manifest's cells entry, or None without them: the frames publish anyway."""
    try:
        missing = [s for s in keep if boxes.get(s) is None]
        if missing:
            raise RuntimeError(f'no cells for +{missing[0]} h' + (f' and {len(missing) - 1} more' if len(missing) > 1 else ''))
        d = cell_dir(run, keep)
        os.makedirs(os.path.join(out, d, 'd1'), exist_ok=True)
        box = {k: np.stack([boxes[s][k] for s in keep]) for k, _ in grid.VARS}
        fine, open_sea = grid.beacon_points(box)
        names = {grid.LATTICE: grid.tiles_with(fine), grid.COARSE: grid.tiles_with(open_sea, grid.COARSE)}
        size = 0
        for n, sub in ((grid.LATTICE, ''), (grid.COARSE, 'd1')):
            for name, t in grid.tiles(box, n).items():
                if name not in names[n]:
                    continue
                path = os.path.join(out, d, sub, f'{name}.bin.gz')
                with open(path, 'wb') as f:
                    f.write(gzip.compress(grid.encode_tile(t), 9))
                size += os.path.getsize(path)
        print(f'cells: {int(fine.sum())} beacon points by the coast in {len(names[grid.LATTICE])} tiles, '
              f'{int(open_sea.sum())} out at sea in {len(names[grid.COARSE])}, in {d}, {size / 1e6:.1f} MB')
        return grid.manifest_entry(d, names[grid.LATTICE], grid.bits(fine), names[grid.COARSE], grid.bits(open_sea))
    except Exception as e:
        print(f'No cell tiles this run: {type(e).__name__}: {e}')
        return None


def to_publish(steps, done, had=0):
    """The frames to publish: the unbroken run of them from the start. Under
    60% of the run is refused (SystemExit). A run published short is marked
    incomplete and the loop tries it again; a try that gets no further than
    the `had` frames already published gives None: publish nothing."""
    upto = next((i for i, s in enumerate(steps) if s not in done), len(steps))
    if upto < len(steps) * 0.6:
        raise SystemExit(f'Only {upto} frames in a row; not publishing')
    if upto <= had:
        print(f'{upto} frames in a row, no more than the {had} published; not publishing')
        return None
    return steps[:upto]


def run_frames(out, run, steps):
    d = run_dir(run)
    os.makedirs(os.path.join(out, d), exist_ok=True)
    t0 = time.time()
    done, failed, boxes = {}, {}, {}
    with ProcessPoolExecutor(max_workers=int(os.environ.get('WORKERS', '6'))) as pool:
        for step, stats, box, err in pool.map(_one, [(run, s, os.path.join(out, d)) for s in steps]):
            if err:
                failed[step] = err
                print(f'  f{step:03d} FAILED {err}', flush=True)
            else:
                done[step], boxes[step] = stats, box
                print(f'  f{step:03d} {stats}', flush=True)
    print(f'{len(done)} frames in {time.time() - t0:.0f} s; failed: {sorted(failed)}')
    good = sorted(done)
    keep = to_publish(steps, done, int(os.environ.get('PUBLISHED_FRAMES') or 0))
    if keep is None:
        return
    upto = len(keep)
    for s in good:
        if s not in keep:
            os.unlink(os.path.join(out, d, f'f{s:03d}.bin.gz'))
    ice = ice_layer(out)
    manifest = dict(
        ice=ice, cells=cell_tiles(out, run, keep, boxes), run=int(run.replace(tzinfo=dt.timezone.utc).timestamp() * 1000), runLabel=gfs_latest.label(run),
        made=int(time.time() * 1000), steps=keep, complete=upto == len(steps), dir=d, file='{dir}/f{step}.bin.gz', pad=3,
        square=dict(x0=X0, x1=X1, y0=Y0, y1=Y1, proj=PROJ4),
        grids=dict(p=P_N, s=S_N), scale=SCALE, encoding='row-delta-v1',
        source='NOAA GFS 0.25° (pressure, 10 m wind) and GFS-Wave 0.25° (height, longest swell period)')
    with open(os.path.join(out, 'manifest.json'), 'w') as f:
        json.dump(manifest, f, separators=(',', ':'))
    size = sum(os.path.getsize(os.path.join(out, d, f'f{s:03d}.bin.gz')) for s in keep)
    print(f'manifest: {len(keep)} frames, {size / 1e6:.1f} MB, {size / len(keep) / 1e3:.0f} kB a frame')


def base(path):
    """The land (Natural Earth 10 m) and a 10° graticule in the square's km,
    quantised to 0.1 km and delta-encoded, for the app to draw once. Cut well
    beyond the square, so the edges never show."""
    import cartopy.io.shapereader as shpreader
    import shapely
    from shapely.geometry import box, LineString
    from shapely.ops import transform
    mx, my = 0.35 * (X1 - X0), 0.45 * (Y0 - Y1)
    clip = box(X0 - mx, Y1 - my, X1 + mx, Y0 + my)
    lonlat_clip = box(-110, 25, 110, 90)
    proj = lambda x, y, z=None: FWD(np.asarray(x), np.asarray(y))
    rings = []
    for geom in shpreader.Reader(shpreader.natural_earth('10m', 'physical', 'land')).geometries():
        g = geom.intersection(lonlat_clip)
        if g.is_empty:
            continue
        g = transform(proj, shapely.segmentize(g, 0.05)).buffer(0).intersection(clip).simplify(0.3)
        polys = [g] if g.geom_type == 'Polygon' else [p for p in getattr(g, 'geoms', []) if p.geom_type == 'Polygon']
        for poly in polys:
            if poly.area < 2:
                continue
            for r in [poly.exterior, *poly.interiors]:
                rings.append(np.asarray(r.coords)[:-1])
    enc = lambda pts: (lambda q: np.concatenate([q[:1], np.diff(q, axis=0)]).ravel().tolist())(np.round(np.asarray(pts) * 10).astype(int))
    grat = []
    for lat in range(40, 90, 10):
        lon = np.arange(-120, 120.1, 0.5)
        grat.append(np.column_stack(FWD(lon, np.full_like(lon, lat))))
    for lon in range(-120, 121, 10):
        lat = np.arange(30, 90.01, 0.5)
        grat.append(np.column_stack(FWD(np.full_like(lat, lon), lat)))
    grat = [g for g in (np.asarray(LineString(g).intersection(clip).coords) if not LineString(g).intersection(clip).is_empty
                        and LineString(g).intersection(clip).geom_type == 'LineString' else None for g in grat) if g is not None]
    out = dict(unit=0.1, square=dict(x0=X0, x1=X1, y0=Y0, y1=Y1), land=[enc(r) for r in rings], grid=[enc(g) for g in grat])
    with open(path, 'w') as f:
        json.dump(out, f, separators=(',', ':'))
    print(f'{path}: {len(rings)} rings, {sum(len(r) for r in rings)} points, {os.path.getsize(path) / 1e3:.0f} kB')


if __name__ == '__main__':
    args = sys.argv[1:]
    if args[0] == '--base':
        base(args[1])
        raise SystemExit
    out = args[0]
    run = dt.datetime.strptime(args[1], '%Y-%m-%d-%Hz') if len(args) > 1 and not args[1].startswith('--') else gfs_latest.latest_run(full=True)
    steps = STEPS
    if '--steps' in args:
        steps = [int(s) for s in args[args.index('--steps') + 1].split(',')]
    print(f'Run {gfs_latest.label(run)}: {len(steps)} frames to +{steps[-1]} h')
    run_frames(out, run, steps)
