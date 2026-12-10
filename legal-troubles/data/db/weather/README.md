# Game weather (Joe, Dec 9, 2026)

- `2026-wNN.json`: one file per NFL week. Per game (keyed by ESPN event id):
  - `forecasts.<slot>`: National Weather Service forecast saved before kickoff (slots tue/fri/sat/sun; `wed` = the first run on Dec 9). Never overwritten.
  - `actual`: measured during the game (kickoff to +3h15m) at the nearest airport weather station (METAR, Iowa Environmental Mesonet archive).
  - `impact`: rule-of-thumb rating (wind, gusts, rain, snow, cold), not a scoring model.
- `db.json`: all weeks + the 14 fantasy rosters, in one file, as the dashboard reads it.
- Live copy: the claude.ai dashboard's own file `weather/db.json`, updated by the scheduled task "Weather saves" (Sun/Mon/Tue/Fri/Sat 7:46 AM ET). Scheduled runs cannot push to GitHub, so this folder is a backup synced from interactive sessions.
- Tools: project docs claude/tools/weather/ (weather_pull.py, weather_db.py, venues.json).
