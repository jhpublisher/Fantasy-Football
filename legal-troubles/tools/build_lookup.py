#!/usr/bin/env python3
"""Matchup lookup data: every player in the ESPN pool + remaining NFL schedule + ESPN OPRK.

Season and weeks are read from ESPN at run time, so the same script works next year.
Usage: python3 build_lookup.py <out.json>   (loads as dashboard db doc lookup/current)
Env: LT_LEAGUE_ID (293318), LT_TEAM_ID (31), LT_SEASON (optional override)
Fails loudly (exit 1) on any empty or partial pull.
"""
import json, os, sys, time, urllib.request

LEAGUE = os.environ.get("LT_LEAGUE_ID", "293318")
MY = int(os.environ.get("LT_TEAM_ID", "31"))
UA = {"User-Agent": "Mozilla/5.0"}
POS = {1: "QB", 2: "RB", 3: "WR", 4: "TE", 5: "K", 16: "D/ST"}


def get(url, filt=None):
    h = dict(UA)
    if filt:
        h["X-Fantasy-Filter"] = json.dumps(filt)
    for i in range(3):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=h), timeout=60) as r:
                return json.load(r)
        except Exception as e:
            if i == 2:
                raise SystemExit(f"FAIL {url}: {e}")
            time.sleep(2 * (i + 1))


def fail(msg):
    raise SystemExit("FAIL " + msg)


def main(out):
    root = "https://lm-api-reads.fantasy.espn.com/apis/v3/games/ffl"
    season = int(os.environ.get("LT_SEASON") or get(root)["currentSeason"]["id"])
    base = f"{root}/seasons/{season}/segments/0/leagues/{LEAGUE}"

    lg = get(f"{base}?view=mStatus&view=mTeam&view=mSettings")
    ss = lg["settings"]["scheduleSettings"]
    reg = ss["matchupPeriodCount"]
    mp = {int(k): v for k, v in ss["matchupPeriods"].items()}
    week_to_mp = {w: m for m, ws in mp.items() for w in ws}
    last_week = max(week_to_mp)
    playoff_start = min(w for w, m in week_to_mp.items() if m > reg)
    cur = lg["scoringPeriodId"]
    teams = {t["id"]: (t.get("name") or t.get("abbrev") or f"Team {t['id']}").strip() for t in lg["teams"]}
    if MY not in teams:
        fail(f"team {MY} not in league")

    pro = get(f"{root}/seasons/{season}?view=proTeamSchedules_wl")["settings"]["proTeams"]
    ab = {t["id"]: t["abbrev"] for t in pro}
    sched = {}
    for t in pro:
        if t["id"] == 0:
            continue
        g = {}
        for w in range(cur, last_week + 1):
            games = t.get("proGamesByScoringPeriod", {}).get(str(w)) or []
            if not games:
                g[str(w)] = None  # bye
                continue
            x = games[0]
            home = x["homeProTeamId"] == t["id"]
            opp = x["awayProTeamId"] if home else x["homeProTeamId"]
            g[str(w)] = {"o": ab[opp], "a": 0 if home else 1, "k": x["date"], "tbd": bool(x.get("startTimeTBD"))}
        sched[t["abbrev"]] = g
    if len(sched) != 32:
        fail(f"schedule has {len(sched)} teams, need 32")

    pr = get(f"{base}?view=mPositionalRatings")["positionAgainstOpponent"]["positionalRatings"]
    oprk = {}
    for pid, name in POS.items():
        r = pr.get(str(pid), {}).get("ratingsByOpponent", {})
        oprk[name] = {ab[int(k)]: {"r": v["rank"], "a": round(v["average"], 1)} for k, v in r.items() if int(k) in ab and int(k) != 0}
        if len(oprk[name]) != 32:
            fail(f"OPRK {name} has {len(oprk[name])} teams, need 32")

    pool = get(f"{base}?view=kona_player_info",
               {"players": {"limit": 4000, "sortPercOwned": {"sortPriority": 1, "sortAsc": False}}})["players"]
    if len(pool) < 900:
        fail(f"player pool has {len(pool)} players")
    players = []
    for x in pool:
        p = x["player"]
        pos = POS.get(p.get("defaultPositionId"))
        if not pos:
            continue
        st = {"FREEAGENT": "F", "WAIVERS": "W"}.get(x.get("status", ""), "")
        inj = p.get("injuryStatus") or ""
        inj = "" if inj in ("ACTIVE", "NORMAL") else inj
        nfl = ab.get(p.get("proTeamId", 0), "") if p.get("proTeamId") else ""
        own = round(p.get("ownership", {}).get("percentOwned", 0), 1)
        players.append("|".join(str(v) for v in (p["id"], p["fullName"].replace("|", "/"), pos, nfl,
                                                  x.get("onTeamId", 0), st, inj, own)))
    mine = sum(1 for p in players if int(p.split("|")[4]) == MY)
    if mine == 0:
        fail("no players on our roster")

    doc = {"season": season, "asOf": int(time.time() * 1000), "currentWeek": cur, "lastWeek": last_week,
           "playoffStart": playoff_start, "myTeam": MY, "teams": {str(k): v for k, v in teams.items()}, "sched": sched, "oprk": oprk,
           "players": players,
           "playerFormat": "id|name|position|NFL team|fantasy team id (0 = none)|F free agent, W waivers, blank rostered|injury status (blank = active)|% owned"}
    json.dump(doc, open(out, "w"), separators=(",", ":"))
    print(f"ok season={season} week={cur} weeks {cur}-{last_week} playoffs from {playoff_start} "
          f"players={len(players)} mine={mine} bytes={os.path.getsize(out)}")


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "lookup.json")
