#!/usr/bin/env python3
"""weather_pull.py - NFL game weather for the Legal Troubles database.

Two kinds of records per game, kept side by side in <store>/2026-wNN.json:
  forecasts.<slot>  forecast snapshot taken before kickoff. Slots: tue, fri, sat, sun (Joe, Dec 9),
                    or the weekday name for an extra run. Create-only: a slot is never overwritten.
  actual            measured conditions during the game, from the nearest airport weather station
                    (METAR reports via the Iowa Environmental Mesonet archive). Written once, after the game.
Also kept for cross-checks: nflverse temp/wind/roof (temp/wind filled for few 2026 games).

Sources
  Forecast (US venues): National Weather Service, api.weather.gov (gridpoint data + hourly text).
  Actual: IEM ASOS archive, routine hourly reports, kickoff to kickoff + 3h15m. Backup station when the
          first one reports fewer than 2 times in that window (part-time stations).
  Schedule/venue: ESPN scoreboard. Roof open/closed for retractable roofs: nflverse games.csv (after the game).

Usage
  python3 weather_pull.py <store_dir> --snapshot auto|tue|fri|sat|sun|<weekday> [--week N]
  python3 weather_pull.py <store_dir> --actuals [--weeks 1-13]
  Both flags can be given together. Exit 2 when any game came back without data (reason recorded in the file).
Impact notes are a rule of thumb (wind, snow, rain, cold), not a scoring model.
"""
import argparse, csv, datetime as dt, io, json, os, sys, time, urllib.request, urllib.error
from zoneinfo import ZoneInfo

ET = ZoneInfo('America/New_York')
UTC = dt.timezone.utc
HERE = os.path.dirname(os.path.abspath(__file__))
UA_ESPN = {'User-Agent': 'Mozilla/5.0'}
UA_NWS = {'User-Agent': 'LegalTroubles-weather (github.com/jhpublisher)', 'Accept': 'application/geo+json'}
SEASON = 2026
WINDOW = dt.timedelta(hours=3, minutes=15)
PROBLEMS = []


class BeyondRange(RuntimeError):
    pass


def get(url, headers=None, tries=4, timeout=40, raw=False):
    last = None
    for k in range(tries):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=headers or UA_ESPN), timeout=timeout) as r:
                b = r.read()
                return b.decode() if raw else json.loads(b)
        except Exception as e:  # retry with back-off
            last = e
            time.sleep(2 + 5 * k)
    raise RuntimeError('%s -> %s' % (url.split('?')[0], last))


def now_utc():
    return dt.datetime.now(UTC)


def iso(t):
    return t.astimezone(UTC).strftime('%Y-%m-%dT%H:%MZ')


def parse_t(s):
    return dt.datetime.fromisoformat(s.replace('Z', '+00:00'))


# ---------------------------------------------------------------- schedule
def espn_week(week):
    j = get('https://site.api.espn.com/apis/site/v2/sports/football/nfl/scoreboard?seasontype=2&week=%d&dates=%d' % (week, SEASON))
    out = []
    for e in j.get('events', []):
        c = e['competitions'][0]
        teams = {x['homeAway']: x['team']['abbreviation'] for x in c['competitors']}
        w = e.get('weather') or {}
        scores = {x['homeAway']: x.get('score') for x in c['competitors']}
        out.append(dict(id=e['id'], kickoff=parse_t(e['date']), away=teams.get('away'), home=teams.get('home'),
                        line=espn_line(c, teams), score=scores,
                        completed=bool(e['status']['type']['completed']), state=e['status']['type'].get('state'),
                        venueId=str(c['venue']['id']), venueName=c['venue'].get('fullName'),
                        espnRecorded=({'text': w.get('displayValue'), 'tempF': w.get('temperature')} if w else None)))
    if not out:
        raise RuntimeError('ESPN scoreboard returned 0 games for week %d' % week)
    return out


def espn_line(c, teams):
    """Betting line ESPN shows for the game (DraftKings): favorite, points, total. None when ESPN has none."""
    o = (c.get('odds') or [{}])[0]
    det = (o.get('details') or '').strip()
    if not det:
        return None
    fav = None
    if (o.get('homeTeamOdds') or {}).get('favorite'): fav = teams.get('home')
    elif (o.get('awayTeamOdds') or {}).get('favorite'): fav = teams.get('away')
    elif det.split()[0] in teams.values(): fav = det.split()[0]
    sp = o.get('spread')
    try: sp = abs(float(sp)) if sp is not None else abs(float(det.split()[-1]))
    except ValueError: sp = 0.0   # 'EVEN' / pick'em
    tot = o.get('overUnder')
    return dict(source='%s via ESPN' % ((o.get('provider') or {}).get('name') or 'ESPN'), fav=fav if sp else None,
                spread=sp, total=float(tot) if tot is not None else None, details=det)


NV_TEAM = {'LA': 'LAR', 'WAS': 'WSH'}   # nflverse -> ESPN abbreviations


def nflverse_line(r):
    """Closing line from nflverse (spread_line > 0 = home team favored)."""
    sp, tot = num(r.get('spread_line')), num(r.get('total_line'))
    if sp is None:
        return None
    fav = NV_TEAM.get(r['home_team'], r['home_team']) if sp > 0 else NV_TEAM.get(r['away_team'], r['away_team']) if sp < 0 else None
    return dict(source='closing line (nflverse)', fav=fav, spread=abs(sp), total=tot)


_NFLV = None
def nflverse():
    global _NFLV
    if _NFLV is None:
        t = get('https://github.com/nflverse/nflverse-data/releases/download/schedules/games.csv', raw=True, timeout=90)
        _NFLV = {r['espn']: r for r in csv.DictReader(io.StringIO(t)) if r['season'] == str(SEASON)}
    return _NFLV


def current_week():
    j = get('https://site.api.espn.com/apis/site/v2/sports/football/nfl/scoreboard')
    return int(j['week']['number'])


# ---------------------------------------------------------------- conditions + impact
SEV = ['clear', 'partly', 'cloudy', 'fog', 'chance', 'rain', 'storm', 'mix', 'snow']
LABEL = {'clear': 'Clear', 'partly': 'Partly cloudy', 'cloudy': 'Cloudy', 'fog': 'Fog', 'chance': 'Chance of rain', 'rain': 'Rain',
         'storm': 'Thunderstorms', 'mix': 'Wintry mix', 'snow': 'Snow'}


def worst(a, b):
    return a if SEV.index(a) >= SEV.index(b) else b


def text_cond(s):
    s = (s or '').lower()
    if 'snow' in s or 'flurr' in s or 'blizzard' in s: return 'snow'
    if 'sleet' in s or 'freezing' in s or 'ice' in s or 'wintry' in s: return 'mix'
    if 'thunder' in s or 't-storm' in s: return 'storm'
    if 'rain' in s or 'shower' in s or 'drizzle' in s: return 'rain'
    if 'fog' in s or 'haze' in s or 'mist' in s: return 'fog'
    if 'mostly cloudy' in s or 'cloudy' == s.strip() or 'overcast' in s: return 'cloudy'
    if 'partly' in s or 'mostly sunny' in s or 'mostly clear' in s or 'cloud' in s: return 'partly'
    return 'clear'


def sky_cond(pct):
    if pct is None: return 'clear'
    return 'clear' if pct < 30 else 'partly' if pct < 70 else 'cloudy'


def impact(w, roof, roof_status=None):
    """Rule of thumb. w: dict with windMph, gustMph, tempF, cond, rainIn/snowIn, precipProb."""
    if roof == 'dome':
        return dict(level='none', notes=['Dome: weather is not a factor'])
    if roof == 'retractable' and roof_status != 'open':
        if roof_status == 'closed':
            return dict(level='none', notes=['Roof was closed: weather not a factor'])
        return dict(level='none', notes=['Retractable roof: usually closed in bad weather, so little or no effect'])
    if not w or w.get('error'):
        return dict(level='unknown', notes=['No weather data'])
    wind, gust, temp = w.get('windMph') or 0, w.get('gustMph') or 0, w.get('tempF')
    cond, pop = w.get('cond'), w.get('precipProb')
    snow, rain = w.get('snowIn') or 0, w.get('rainIn') or 0
    lvl, notes = 0, []
    if wind >= 20 or gust >= 35:
        lvl = 2; notes.append('High wind: kicking and deep passing much harder')
    elif wind >= 15 or gust >= 25:
        lvl = max(lvl, 1); notes.append('Windy: long field goals and deep passing harder')
    if cond == 'snow' or snow > 0:
        heavy = snow >= 1
        lvl = max(lvl, 2 if heavy else 1); notes.append(('Heavy snow' if heavy else 'Snow') + ': passing, kicking and footing harder; more running')
    elif cond == 'mix':
        lvl = max(lvl, 1); notes.append('Wintry mix: slick ball and footing')
    elif cond in ('rain', 'storm'):
        measured = 'precipIn' in w   # actual: judge by how much fell; forecast: by chance of rain
        real = (rain >= 0.10) if measured else (pop is not None and pop >= 50) or rain >= 0.1
        if real:
            heavy = rain >= 0.5
            lvl = max(lvl, 2 if heavy else 1); notes.append('Heavy rain: passing and ball security clearly worse' if heavy else 'Rain: ball security and passing slightly worse')
        else:
            notes.append('Light rain at times' if measured else 'Some chance of rain')
    if temp is not None and temp <= 20:
        lvl = max(lvl, 1); notes.append('Very cold: kicking slightly worse')
    if lvl == 0:
        notes.insert(0, 'Minimal impact')
    return dict(level=['low', 'moderate', 'high'][lvl], notes=notes)


# ---------------------------------------------------------------- forecast (NWS)
_POINTS = {}
def nws_grid(lat, lon):
    k = (lat, lon)
    if k not in _POINTS:
        p = get('https://api.weather.gov/points/%.4f,%.4f' % (lat, lon), UA_NWS)['properties']
        _POINTS[k] = (p['forecastGridData'], p['forecastHourly'])
    return _POINTS[k]


def expand(series, conv=lambda v: v):
    """NWS gridpoint values -> {hour_utc: value} (each validTime covers a duration)."""
    out = {}
    for v in series.get('values', []):
        start, dur = v['validTime'].split('/')
        t0 = parse_t(start)
        hours = 0
        d = dur[1:]
        if 'T' in d:
            days, tpart = d.split('T')
        else:
            days, tpart = d, ''
        if days: hours += 24 * int(days.rstrip('D') or 0)
        if 'H' in tpart: hours += int(tpart.split('H')[0])
        for h in range(max(hours, 1)):
            out[t0 + dt.timedelta(hours=h)] = conv(v['value']) if v['value'] is not None else None
    return out


def forecast(game, venue):
    grid_url, hourly_url = nws_grid(venue['lat'], venue['lon'])
    g = get(grid_url, UA_NWS)['properties']
    hr = get(hourly_url, UA_NWS)['properties']
    ko = game['kickoff'].replace(minute=0, second=0)
    hours = [ko + dt.timedelta(hours=i) for i in range(4)]  # kickoff hour + 3
    c2f = lambda c: c * 9 / 5 + 32
    kmh = lambda k: k / 1.609344
    mm = lambda m: m / 25.4
    T, W, G = expand(g['temperature'], c2f), expand(g['windSpeed'], kmh), expand(g['windGust'], kmh)
    P, S, Q = expand(g['probabilityOfPrecipitation']), expand(g['skyCover']), expand(g['quantitativePrecipitation'], mm)
    SN = expand(g['snowfallAmount'], mm)
    vals = lambda d: [d[h] for h in hours if d.get(h) is not None]
    t, w, gu, p, s = vals(T), vals(W), vals(G), vals(P), vals(S)
    if not t or not w:
        raise BeyondRange('kickoff %s is beyond the NWS forecast range (about 7 days)' % iso(game['kickoff']))
    # precip amounts come in multi-hour blocks; take the share of each block inside the game window
    def amount(series):
        tot, covered = 0.0, set()
        for v in series.get('values', []):
            if v['value'] is None: continue
            start, dur = v['validTime'].split('/')
            blk = expand({'values': [{'validTime': v['validTime'], 'value': 1}]})
            inside = [h for h in blk if h in hours]
            covered.update(inside)
            tot += v['value'] / 25.4 * len(inside) / max(len(blk), 1)
        return round(tot, 2) if len(covered) == len(hours) else None   # None: NWS gives no amount this far ahead
    rain_in, snow_in = amount(g['quantitativePrecipitation']), amount(g['snowfallAmount'])
    texts = [x['shortForecast'] for x in hr['periods'] if parse_t(x['startTime']).astimezone(UTC) in hours]
    cond, text = (sky_cond(sum(s) / len(s) if s else None), None)
    if texts:
        text = max(texts, key=lambda x: SEV.index(text_cond(x)))
        cond = text_cond(text)
    if snow_in: cond = worst(cond, 'snow')
    pop = round(max(p)) if p else 0
    if not texts and pop >= 50:   # hourly text feed ends ~156 h out; fall back to the rain chance
        cond = worst(cond, 'rain')
    if cond in ('rain', 'storm') and pop < 50:
        cond = 'chance'
    return dict(source='NWS', issued=g.get('updateTime'), takenAt=iso(now_utc()),
                tempF=round(sum(t) / len(t)), windMph=round(sum(w) / len(w)), windMaxMph=round(max(w)),
                gustMph=round(max(gu)) if gu else None, precipProb=round(max(p)) if p else 0,
                rainIn=rain_in, snowIn=snow_in, cond=cond, label=LABEL[cond], text=text or LABEL[cond],
                hourly=[dict(t=iso(h), tempF=round(T[h]) if T.get(h) is not None else None, windMph=round(W[h]) if W.get(h) is not None else None,
                             gustMph=round(G[h]) if G.get(h) is not None else None, precipProb=P.get(h)) for h in hours])


# ---------------------------------------------------------------- actual (IEM ASOS)
_OBS = {}
def station_obs(st, t0, t1):
    key = (st, t0.date(), t1.date())
    if key not in _OBS:
        u = ('https://mesonet.agron.iastate.edu/cgi-bin/request/asos.py?station=%s&data=tmpf&data=sknt&data=gust&data=p01i'
             '&data=wxcodes&data=skyc1&data=skyc2&data=skyc3&data=skyc4&data=vsby&year1=%d&month1=%d&day1=%d&year2=%d&month2=%d&day2=%d'
             '&tz=UTC&format=onlycomma&missing=empty&trace=0.0001&report_type=3') % (
            st, t0.year, t0.month, t0.day, (t1 + dt.timedelta(days=1)).year, (t1 + dt.timedelta(days=1)).month, (t1 + dt.timedelta(days=1)).day)
        rows = list(csv.DictReader(io.StringIO(get(u, raw=True, timeout=90))))
        for r in rows: r['_t'] = dt.datetime.strptime(r['valid'], '%Y-%m-%d %H:%M').replace(tzinfo=UTC)
        _OBS[key] = rows
    return _OBS[key]


def num(x):
    try: return float(x)
    except (TypeError, ValueError): return None


def actual(game, venue):
    ko = game['kickoff']
    best = None
    for st in [venue['station']] + ([venue['backup']] if venue.get('backup') else []):
        rows = [r for r in station_obs(st, ko, ko + WINDOW) if ko <= r['_t'] <= ko + WINDOW]
        # drop garbled reports (e.g. "220220G26KT" read as 220 kt): wind over 80 kt or above its own gust
        rows = [r for r in rows if not ((num(r['sknt']) or 0) > 80 or (num(r['gust']) is not None and (num(r['sknt']) or 0) > num(r['gust'])))]
        full = [r for r in rows if num(r['tmpf']) is not None and num(r['sknt']) is not None]
        if best is None or len(full) > len(best[2]): best = (st, rows, full)
        if len(full) >= 3: break
    st, rows, full = best
    if len(full) < 2:
        return dict(error='station %s had %d full reports (temp + wind) during the game' % (venue['station'], len(full)), station=venue['station'])
    t = [num(r['tmpf']) for r in rows if num(r['tmpf']) is not None]
    w = [num(r['sknt']) * 1.15078 for r in rows if num(r['sknt']) is not None]
    gu = [num(r['gust']) * 1.15078 for r in rows if num(r['gust']) is not None]
    pr = [num(r['p01i']) for r in rows if num(r['p01i']) is not None]
    codes = sorted({c for r in rows for c in (r['wxcodes'] or '').split() if c})
    cover = {'CLR': 0, 'SKC': 0, 'NSC': 0, 'CAVOK': 0, 'FEW': 20, 'SCT': 45, 'BKN': 75, 'OVC': 100, 'VV': 100}
    sky = [max([cover.get(r[k], 0) for k in ('skyc1', 'skyc2', 'skyc3', 'skyc4') if r.get(k)] or [0]) for r in rows]
    cond = sky_cond(sum(sky) / len(sky))
    j = ' '.join(codes)
    if 'SN' in j or 'SG' in j: cond = 'snow'
    elif 'FZ' in j or 'PL' in j: cond = 'mix'
    elif 'TS' in j: cond = 'storm'
    elif 'RA' in j or 'DZ' in j: cond = 'rain'
    elif 'FG' in j or 'BR' in j: cond = worst(cond, 'fog')
    precip = round(sum(pr), 2) if pr else None
    return dict(source='IEM ASOS (airport METAR)', station=st, reports=len(rows), takenAt=iso(now_utc()),
                window='%s to %s' % (iso(ko), iso(ko + WINDOW)),
                tempF=round(sum(t) / len(t)) if t else None, windMph=round(sum(w) / len(w)) if w else None,
                windMaxMph=round(max(w)) if w else None, gustMph=round(max(gu)) if gu else None,
                precipIn=precip, rainIn=(precip if cond in ('rain', 'storm', 'mix') else 0) if precip is not None else None,
                snowIn=None, wxCodes=codes, cond=cond, label=LABEL[cond], precipProb=None)


# ---------------------------------------------------------------- store
def load_week(store, week):
    fn = os.path.join(store, '%d-w%02d.json' % (SEASON, week))
    if os.path.exists(fn):
        return fn, json.load(open(fn))
    return fn, dict(season=SEASON, week=week, games={})


def save_week(fn, doc):
    doc['updatedAt'] = iso(now_utc())
    tmp = fn + '.tmp'
    json.dump(doc, open(tmp, 'w'), indent=1)
    os.replace(tmp, fn)


def base_game(g, V):
    v = V.get(g['venueId'])
    if not v:
        raise RuntimeError('venue %s (%s) missing from venues.json' % (g['venueId'], g['venueName']))
    return dict(espnId=g['id'], away=g['away'], home=g['home'], kickoff=iso(g['kickoff']),
                kickoffET=g['kickoff'].astimezone(ET).strftime('%a %b %-d, %-I:%M %p ET'),
                venueId=g['venueId'], venue=v['name'], city=v['city'], roof=v['roof'], station=v['station'],
                forecasts={}, actual=None)


def ok_actual(a):
    return bool(a) and not a.get('error') and a.get('tempF') is not None and a.get('windMph') is not None


def refresh_impact(rec):
    roof_status = rec.get('roofStatus')
    if rec.get('actual') and not rec['actual'].get('error'):
        rec['impact'] = dict(basis='actual', **impact(rec['actual'], rec['roof'], roof_status))
    elif rec['forecasts']:
        slot = max(rec['forecasts'], key=lambda s: rec['forecasts'][s].get('takenAt', ''))
        rec['impact'] = dict(basis='forecast:' + slot, **impact(rec['forecasts'][slot], rec['roof'], roof_status))
    else:
        rec['impact'] = dict(basis='none', **impact(None, rec['roof'], roof_status))
    for s, f in rec['forecasts'].items():
        f['impact'] = impact(f, rec['roof'], None)
    if rec.get('actual') and not rec['actual'].get('error'):
        rec['actual']['impact'] = impact(rec['actual'], rec['roof'], roof_status)


def run_week(store, week, V, slot=None, do_actuals=False):
    fn, doc = load_week(store, week)
    games = espn_week(week)
    nv = nflverse() if do_actuals else {}
    for g in games:
        rec = doc['games'].setdefault(g['id'], base_game(g, V))
        rec['kickoff'] = iso(g['kickoff']); rec['kickoffET'] = base_game(g, V)['kickoffET']  # schedule changes (flex)
        v = V[g['venueId']]
        rec['station'] = v['station']
        if slot and g['kickoff'] > now_utc() and slot not in rec['forecasts']:
            if not v.get('nws'):
                rec['forecasts'][slot] = dict(error='no NWS forecast outside the US', takenAt=iso(now_utc()))
                PROBLEMS.append('w%d %s@%s: no forecast source outside the US' % (week, g['away'], g['home']))
            else:
                try:
                    rec['forecasts'][slot] = forecast(g, v)
                except BeyondRange as e:   # explained gap: too far ahead for the NWS; the next save covers it
                    rec['forecasts'][slot] = dict(error=str(e), takenAt=iso(now_utc()))
                except Exception as e:
                    PROBLEMS.append('w%d %s@%s forecast: %s' % (week, g['away'], g['home'], e))
        # betting lines: a saved copy per forecast slot (never overwritten) and the latest line until kickoff
        if g['line'] and g['kickoff'] > now_utc():
            old = {k: v for k, v in (rec.get('lineLatest') or {}).items() if k != 'asOf'}
            if old != g['line']:   # keep the time the line was first seen at this number (no churn when unchanged)
                rec['lineLatest'] = dict(g['line'], asOf=iso(now_utc()))
            if slot and slot not in rec.setdefault('lines', {}):
                rec['lines'][slot] = dict(g['line'], takenAt=iso(now_utc()))
        if do_actuals and g['completed']:
            sc = g['score'] or {}
            if sc.get('away') not in (None, '') and sc.get('home') not in (None, ''):
                rec['final'] = dict(away=int(float(sc['away'])), home=int(float(sc['home'])))
            r = nv.get(g['id'])
            if r and 'closing' not in rec and nflverse_line(r):
                rec['closing'] = nflverse_line(r)
        if do_actuals and g['completed'] and now_utc() > g['kickoff'] + WINDOW and not ok_actual(rec.get('actual')):
            try:
                rec['actual'] = actual(g, v)
                if rec['actual'].get('error'): PROBLEMS.append('w%d %s@%s actual: %s' % (week, g['away'], g['home'], rec['actual']['error']))
            except Exception as e:
                rec['actual'] = dict(error=str(e)); PROBLEMS.append('w%d %s@%s actual: %s' % (week, g['away'], g['home'], e))
            if g['espnRecorded']: rec['espnRecorded'] = g['espnRecorded']   # ESPN drops game weather after the game; usually absent
            r = nv.get(g['id'])
            if r:
                rec['nflverse'] = dict(roof=r['roof'] or None, tempF=num(r['temp']), windMph=num(r['wind']))
                if v['roof'] == 'retractable' and r['roof'] in ('open', 'closed'):
                    rec['roofStatus'] = r['roof']
        refresh_impact(rec)
    save_week(fn, doc)
    n_fc = sum(1 for r in doc['games'].values() if slot and slot in r['forecasts'] and not r['forecasts'][slot].get('error'))
    n_ac = sum(1 for r in doc['games'].values() if r.get('actual') and not r['actual'].get('error'))
    print('week %d: %d games, %s forecasts %s, actuals %d' % (week, len(doc['games']), slot or '-', n_fc if slot else '-', n_ac))
    return doc


def snapshot_week(cw):
    """First week (from ESPN's current week on) that still has a game to kick off. ESPN may still show the
    finished week on Tuesday morning; the Tuesday save belongs to the coming week."""
    for w in range(cw, min(cw + 2, 18) + 1):
        if any(g['kickoff'] > now_utc() for g in espn_week(w)):
            return w
    return cw


def auto_slot():
    d = now_utc().astimezone(ET)
    return {1: 'tue', 4: 'fri', 5: 'sat', 6: 'sun'}.get(d.weekday(), d.strftime('%a').lower())


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('store')
    ap.add_argument('--snapshot')
    ap.add_argument('--week', type=int)
    ap.add_argument('--actuals', action='store_true')
    ap.add_argument('--weeks')
    a = ap.parse_args()
    os.makedirs(a.store, exist_ok=True)
    V = json.load(open(os.path.join(HERE, 'venues.json'))); V.pop('_about', None); V.pop('_stationNames', None)
    cw = current_week()
    if a.actuals:
        lo, hi = (map(int, a.weeks.split('-')) if a.weeks else (cw - 1, cw))
        for w in range(max(lo, 1), min(hi, 18) + 1):
            run_week(a.store, w, V, slot=(None if w != (a.week or cw) else None), do_actuals=True)
    if a.snapshot:
        slot = auto_slot() if a.snapshot == 'auto' else a.snapshot
        wk = a.week or snapshot_week(cw)
        run_week(a.store, wk, V, slot=slot, do_actuals=a.actuals)
    idx = sorted(f for f in os.listdir(a.store) if f.startswith('%d-w' % SEASON) and f.endswith('.json'))
    json.dump(dict(updatedAt=iso(now_utc()), weeks=idx, currentWeek=cw), open(os.path.join(a.store, 'index.json'), 'w'), indent=1)
    if PROBLEMS:
        print('PROBLEMS (%d):' % len(PROBLEMS)); [print(' -', p) for p in PROBLEMS]
        sys.exit(2)


if __name__ == '__main__':
    main()
