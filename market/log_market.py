"""Market logger: timestamped NBA lines and injury news, recorded only when something changes.

  python market/log_market.py

Each run reads ESPN's scoreboard (DraftKings spread, total and moneylines for today's and tomorrow's games) and
ESPN's league-wide injury report, and appends to data/market/YYYY-MM.jsonl (by UTC month):
  {"k": "line", "ts", "id", "tip", "away", "home", "state", "spread" (home), "total", "ml_home", "ml_away"}
  {"k": "inj",  "ts", "team", "pid", "name", "status", "updated", "note"}
A line row is written when any of its numbers or the game state changed since the last row for that game; an
injury row when a player's status or update time changed, or when he drops off the report (status "Removed").
Run on a schedule, this builds the minute-to-hour record of news and line moves that free sources don't keep.
"""
import json
import os
import re
import time
from datetime import datetime, timedelta, timezone

import requests

BASE = 'https://site.api.espn.com/apis/site/v2/sports/basketball/nba'
HEADERS = {'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36'}
DIR = 'data/market'
ABBR = {'Atlanta Hawks': 'ATL', 'Boston Celtics': 'BOS', 'Brooklyn Nets': 'BKN', 'Charlotte Hornets': 'CHA',
        'Chicago Bulls': 'CHI', 'Cleveland Cavaliers': 'CLE', 'Dallas Mavericks': 'DAL', 'Denver Nuggets': 'DEN',
        'Detroit Pistons': 'DET', 'Golden State Warriors': 'GS', 'Houston Rockets': 'HOU', 'Indiana Pacers': 'IND',
        'LA Clippers': 'LAC', 'Los Angeles Lakers': 'LAL', 'Memphis Grizzlies': 'MEM', 'Miami Heat': 'MIA',
        'Milwaukee Bucks': 'MIL', 'Minnesota Timberwolves': 'MIN', 'New Orleans Pelicans': 'NO',
        'New York Knicks': 'NY', 'Oklahoma City Thunder': 'OKC', 'Orlando Magic': 'ORL', 'Philadelphia 76ers': 'PHI',
        'Phoenix Suns': 'PHX', 'Portland Trail Blazers': 'POR', 'Sacramento Kings': 'SAC', 'San Antonio Spurs': 'SA',
        'Toronto Raptors': 'TOR', 'Utah Jazz': 'UTAH', 'Washington Wizards': 'WSH'}


def get(url, retries=3):
    for i in range(retries):
        try:
            r = requests.get(url, headers=HEADERS, timeout=20)
            r.raise_for_status()
            return r.json()
        except Exception:
            if i == retries - 1:
                raise
            time.sleep(5)


def num(x):
    try:
        return float(str(x).replace('+', '')) if x not in (None, '') else None
    except ValueError:
        return 0.0 if str(x).upper() in ('EVEN', 'PK') else None


def home_spread(details, home, away):
    det = (details or '').strip()
    if det.upper() in ('EVEN', 'PK', 'PICK'):
        return 0.0
    m = re.match(r'(\S+)\s+(-?\d+(?:\.\d+)?)$', det)
    if not m:
        return None
    v = abs(float(m.group(2)))
    return -v if m.group(1) == home else v if m.group(1) == away else None


def last_state(paths):
    lines, inj = {}, {}
    for p in paths:
        if not os.path.exists(p):
            continue
        for row in open(p):
            r = json.loads(row)
            if r['k'] == 'line':
                lines[r['id']] = r
            else:
                inj[(r['team'], r['pid'])] = r
    return lines, inj


def main():
    now = datetime.now(timezone.utc)
    ts = now.strftime('%Y-%m-%dT%H:%MZ')
    os.makedirs(DIR, exist_ok=True)
    path = os.path.join(DIR, f'{now:%Y-%m}.jsonl')
    prev = os.path.join(DIR, f'{(now.replace(day=1) - timedelta(days=1)):%Y-%m}.jsonl')
    lines, inj = last_state([prev, path])
    out = []

    et_today = (now - timedelta(hours=5)).date()
    for day in (et_today, et_today + timedelta(days=1)):
        sb = get(f'{BASE}/scoreboard?dates={day:%Y%m%d}')
        for e in sb.get('events', []):
            c = e['competitions'][0]
            side = {x['homeAway']: x['team']['abbreviation'] for x in c['competitors']}
            o = (c.get('odds') or [{}])[0]
            ml = o.get('moneyline') or {}
            row = {'k': 'line', 'ts': ts, 'id': e['id'], 'tip': e['date'], 'away': side['away'], 'home': side['home'],
                   'state': e['status']['type']['state'],
                   'spread': home_spread(o.get('details'), side['home'], side['away']), 'total': o.get('overUnder'),
                   'ml_home': num(((ml.get('home') or {}).get('close') or {}).get('odds')),
                   'ml_away': num(((ml.get('away') or {}).get('close') or {}).get('odds'))}
            old = lines.get(e['id'])
            keys = ('state', 'spread', 'total', 'ml_home', 'ml_away')
            if old is None or any(old.get(k) != row[k] for k in keys):
                if old is not None and old.get('state') == 'post':
                    continue
                out.append(row)

    seen = set()
    for t in get(f'{BASE}/injuries').get('injuries', []):
        team = ABBR.get(t.get('displayName'), t.get('displayName'))
        for i in t.get('injuries', []):
            a = i.get('athlete') or {}
            pid = a.get('id') or i.get('id')
            seen.add((team, pid))
            row = {'k': 'inj', 'ts': ts, 'team': team, 'pid': pid, 'name': a.get('displayName'),
                   'status': i.get('status'), 'updated': i.get('date'), 'note': i.get('shortComment')}
            old = inj.get((team, pid))
            if old is None or old['status'] != row['status'] or old['updated'] != row['updated']:
                out.append(row)
    for (team, pid), old in inj.items():
        if (team, pid) not in seen and old['status'] != 'Removed':
            out.append({'k': 'inj', 'ts': ts, 'team': team, 'pid': pid, 'name': old['name'], 'status': 'Removed',
                        'updated': None, 'note': None})

    with open(path, 'a') as f:
        for r in out:
            f.write(json.dumps(r, separators=(',', ':')) + '\n')
    print(f'{ts}: {sum(r["k"] == "line" for r in out)} line rows, {sum(r["k"] == "inj" for r in out)} injury rows')


if __name__ == '__main__':
    main()
