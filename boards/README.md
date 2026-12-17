# Board scripts

Rebuild the data behind the Tempo Board and the Priors Board. Run from the repo root after
`python nba_picks.py` (so `data/tempo_games.json` and the watch lists in `data/picks.json` are current).
ESPN game summaries are cached in `boards/.cache` (ignored by git).

| Script | Writes |
|---|---|
| `tempo.py --out DIR [--board board.json]` | `team_tempo.csv`, `league_reference.csv`, `tempo_watch.csv`, and with `--board`, `tts_pace.json` (the Priors Board `tts/pace` doc) |
| `score_state.py --out DIR --last OLD.csv` | `score_state.csv` (2025-26 columns carried over from `--last`) |
| `slate.py --out FILE [--date YYYY-MM-DD]` | the Priors Board `slate/next` doc |
| `site_ratings.py --out FILE` | the Priors Board `ref/site` doc (the website's opponent-adjusted ratings, reference only) |
| `market_ratings.py --out FILE` | the Priors Board `ref/market` doc (ratings implied by closing lines, reference only) |
| `onoff.py --out FILE` | player time-to-shot on / off this season (Rotation Builder "TTS on / off, 2026-27"), from lineups tracked through play-by-play |

`board.json` holds each team's projected pace and defensive tempo rating from the Priors Board:
`{"ATL": {"p": 103.4, "def_tts": 0.1}, ...}`.
