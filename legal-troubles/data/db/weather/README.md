# Game weather (Joe, Dec 9, 2026)

- `db.json`: the whole weather database in one file: every NFL week, per game (keyed by ESPN event id):
  - `forecasts.<slot>`: National Weather Service forecast saved before kickoff (slots tue/fri/sat/sun; `wed` = the first run on Dec 9). Never overwritten.
  - `actual`: measured during the game (kickoff to +3h15m) at the nearest airport weather station (METAR, Iowa Environmental Mesonet archive).
  - `impact`: rule-of-thumb rating (wind, gusts, rain, snow, cold), not a scoring model.
  - plus the 14 fantasy rosters, this week's opponent and NFL byes, for the Weather tab.
- Written by the Action step "Weather saves" (tools/weather/weather_db.py): measured weather every run; a forecast snapshot on the first morning run (6–11 AM ET) of Tue/Fri/Sat/Sun. A guard refuses any write that would remove or change a saved forecast or measured record; a failed run keeps the last good file.
- The claude.ai dashboard keeps its own copy (artifact file weather/db.json) via the scheduled task "Weather saves" (7:46 AM ET). Same tools and sources, so the two copies match except for the exact time each forecast was saved.
