#!/usr/bin/env python3
"""weather_db.py - keeps the whole weather database in ONE file (the dashboard reads it as weather/db.json).

  python3 weather_db.py <db.json> [--snapshot auto|tue|fri|sat|sun] [--actuals] [--weeks A-B]
  python3 weather_db.py <db.json> --pack-from <store_dir>      (one-time: build db.json from week files)

Unpacks the file into week files, runs weather_pull.py on them, refreshes the 14 fantasy rosters, this
week's opponent and NFL byes, adds venue facts the page needs, and writes the file back. Never removes a
forecast slot or an actual that is already saved. Exit 2 if weather_pull reported a gap (file still written).
"""
import argparse, json, os, subprocess, sys, tempfile, datetime as dt, urllib.request
HERE = os.path.dirname(os.path.abspath(__file__))
SEASON = 2026
LEAGUE = 'https://lm-api-reads.fantasy.espn.com/apis/v3/games/ffl/seasons/%d/segments/0/leagues/293318' % SEASON
OUR = 31
UA = {'User-Agent': 'Mozilla/5.0'}
POS = {1: 'QB', 2: 'RB', 3: 'WR', 4: 'TE', 5: 'K', 16: 'D/ST'}
SLOT = {0: 'QB', 2: 'RB', 4: 'WR', 6: 'TE', 23: 'FLEX', 16: 'D/ST', 17: 'K', 20: 'Bench', 21: 'IR'}


def get(u):
    with urllib.request.urlopen(urllib.request.Request(u, headers=UA), timeout=60) as r:
        return json.loads(r.read())


def now():
    return dt.datetime.now(dt.timezone.utc).strftime('%Y-%m-%dT%H:%MZ')


def rosters():
    j = get(LEAGUE + '?view=mTeam&view=mRoster&view=mStatus&view=mMatchupScore')
    pro = {t['id']: t['abbrev'].upper() for t in get('https://lm-api-reads.fantasy.espn.com/apis/v3/games/ffl/seasons/%d?view=proTeamSchedules_wl' % SEASON)['settings']['proTeams']}
    teams = []
    for t in j['teams']:
        ps = [[e['playerPoolEntry']['player']['fullName'], POS.get(e['playerPoolEntry']['player']['defaultPositionId'], '?'),
               pro.get(e['playerPoolEntry']['player']['proTeamId'], 'FA'), SLOT.get(e['lineupSlotId'], str(e['lineupSlotId'])),
               e['playerPoolEntry']['player'].get('injuryStatus', 'ACTIVE')] for e in t['roster']['entries']]
        teams.append(dict(id=t['id'], n=(t.get('name') or (t.get('location', '') + ' ' + t.get('nickname', ''))).strip(), p=ps))
    if len(teams) != 14 or not any(t['id'] == OUR for t in teams) or sum(len(t['p']) for t in teams) < 14 * 10:
        raise RuntimeError('ESPN rosters look partial: %d teams, %d players' % (len(teams), sum(len(t['p']) for t in teams)))
    per = j['status']['currentMatchupPeriod']
    opp = None
    for m in j.get('schedule', []):
        ids = (m['home']['teamId'], (m.get('away') or {}).get('teamId'))
        if m['matchupPeriodId'] == per and OUR in ids:
            opp = ids[1] if ids[0] == OUR else ids[0]
    return dict(pulledAt=now(), matchupPeriod=per, our=OUR, opp=opp, teams=teams)


def byes(weeks):
    out = {}
    for w in weeks:
        j = get('https://site.api.espn.com/apis/site/v2/sports/football/nfl/scoreboard?seasontype=2&week=%d&dates=%d' % (w, SEASON))
        out[str(w)] = sorted(t['abbreviation'] for t in (j.get('week') or {}).get('teamsOnBye', []))
    return out


def pack(store, db, V, SN):
    for f in sorted(os.listdir(store)):
        if not (f.startswith('%d-w' % SEASON) and f.endswith('.json')): continue
        d = json.load(open(os.path.join(store, f)))
        for g in d['games'].values():
            v = V.get(g['venueId'], {})
            g['lon'], g['us'] = v.get('lon'), v.get('nws')
            if g.get('actual') and g['actual'].get('station'):
                g['actual']['stationName'] = SN.get(g['actual']['station'], g['actual']['station'])
        db['weeks'][str(d['week'])] = d


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('db'); ap.add_argument('--snapshot'); ap.add_argument('--actuals', action='store_true')
    ap.add_argument('--weeks'); ap.add_argument('--pack-from')
    a = ap.parse_args()
    V = json.load(open(os.path.join(HERE, 'venues.json'))); SN = V.pop('_stationNames', {}); V.pop('_about', None)
    db = json.load(open(a.db)) if os.path.exists(a.db) else dict(season=SEASON, weeks={})
    db['about'] = ('Legal Troubles game weather database. weeks.N.games.<espnId>: forecasts.<slot> = NWS forecast saved before kickoff '
                   '(slots tue/fri/sat/sun, never overwritten); actual = measured at the nearest airport station during the game. '
                   'Built by claude/tools/weather/weather_db.py + weather_pull.py.')
    rc = 0
    if a.pack_from:
        pack(a.pack_from, db, V, SN)
    else:
        with tempfile.TemporaryDirectory() as st:
            for w, d in db['weeks'].items():
                json.dump(d, open(os.path.join(st, '%d-w%02d.json' % (SEASON, int(w))), 'w'))
            def saved(d):   # every saved forecast (game, slot, time) and every game with measured weather
                return ({(gid, k, f.get('takenAt')) for gid, g in d['games'].items() for k, f in g['forecasts'].items()}
                        | {(gid, 'line:' + k, f.get('takenAt')) for gid, g in d['games'].items() for k, f in (g.get('lines') or {}).items()},
                        {gid for gid, g in d['games'].items() if g.get('actual') and not g['actual'].get('error')})
            before = {w: (saved(d), json.dumps({gid: g.get('actual') for gid, g in d['games'].items() if g.get('actual') and not g['actual'].get('error')}, sort_keys=True))
                      for w, d in db['weeks'].items()}
            cmd = [sys.executable, os.path.join(HERE, 'weather_pull.py'), st]
            if a.snapshot: cmd += ['--snapshot', a.snapshot]
            if a.actuals: cmd += ['--actuals']
            if a.weeks: cmd += ['--weeks', a.weeks]
            rc = subprocess.call(cmd)
            pack(st, db, V, SN)
            for w, ((fc, ac), acts) in before.items():   # guard: nothing saved before may disappear or change
                d = db['weeks'][w]
                fc2, ac2 = saved(d)
                same = json.dumps({gid: {k: v for k, v in d['games'][gid]['actual'].items() if k not in ('stationName', 'impact')} for gid in ac},
                                  sort_keys=True) == json.dumps({gid: {k: v for k, v in a_.items() if k not in ('stationName', 'impact')} for gid, a_ in json.loads(acts).items()}, sort_keys=True) if ac <= ac2 else False
                if not fc <= fc2 or not ac <= ac2 or not same:
                    raise SystemExit('GUARD: week %s lost or changed saved data; file not written' % w)
    db['rosters'] = rosters()
    ws = sorted(int(w) for w in db['weeks'])
    db['currentWeek'] = max(ws) if ws else None
    db['bye'] = byes([w for w in ws if w >= (max(ws) - 1)]) | {k: v for k, v in (db.get('bye') or {}).items() if int(k) < max(ws) - 1}
    db['updatedAt'] = now()
    tmp = a.db + '.tmp'; json.dump(db, open(tmp, 'w'), separators=(',', ':')); os.replace(tmp, a.db)
    print('db written: weeks %s, %d bytes, rosters %s, opp %s' % (ws, os.path.getsize(a.db), db['rosters']['pulledAt'], db['rosters']['opp']))
    # self-check (Quinn's Tier 2 gate for scheduled runs): every completed game older than 4 hours has a measured
    # actual, and on a snapshot run every game still to kick off has a forecast saved today (ET)
    nowt = dt.datetime.now(dt.timezone.utc); fails = []
    from zoneinfo import ZoneInfo
    et_day = lambda t: dt.datetime.fromisoformat(t.replace('Z', '+00:00')).astimezone(ZoneInfo('America/New_York')).date()
    for w, d in db['weeks'].items():
        for g in d['games'].values():
            ko = dt.datetime.fromisoformat(g['kickoff'].replace('Z', '+00:00'))
            act = g.get('actual') or {}
            if nowt - ko > dt.timedelta(hours=7) and (act.get('error') or act.get('tempF') is None):
                fails.append('w%s %s@%s: no measured weather yet%s' % (w, g['away'], g['home'], (' (' + act['error'] + ')') if act.get('error') else ''))
            if a.snapshot and ko > nowt and int(w) == db['currentWeek']:
                today = [f for f in g['forecasts'].values() if et_day(f['takenAt']) == et_day(now())]
                ok = [f for f in today if not f.get('error') or 'beyond the NWS forecast range' in f['error'] or 'outside the US' in f['error']]
                if not ok:
                    fails.append('w%s %s@%s: no forecast saved today%s' % (w, g['away'], g['home'], '' if g['us'] else ' (outside the US: no NWS forecast)'))
    print('CHECK %s: %d problem(s)' % ('PASS' if not fails else 'FAIL', len(fails)))
    for f in fails: print('  -', f)
    sys.exit(3 if fails else (2 if rc == 2 else rc))


if __name__ == '__main__':
    main()
