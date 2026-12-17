"""ESPN game summaries with a local cache, and per-possession time to shot with score state.

The possession rules mirror game_tts() in nba_picks.py (same boundaries, same late-game and blowout filters);
this version also keeps each possession's start type and the offense's score margin when it began.
"""
import gzip
import json
import os
import re
import time

import requests

BASE    = 'https://site.api.espn.com/apis/site/v2/sports/basketball/nba'
SUMMARY = 'https://site.web.api.espn.com/apis/site/v2/sports/basketball/nba/summary'
HEADERS = {'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36'}
CACHE   = os.path.join(os.path.dirname(os.path.abspath(__file__)), '.cache')
GROUPS  = ('made', 'dreb', 'steal', 'deadtov')


def get(url, retries=4, delay=5):
    for i in range(retries):
        try:
            r = requests.get(url, headers=HEADERS, timeout=20)
            r.raise_for_status()
            return r.json()
        except Exception as e:
            if i == retries - 1:
                raise
            print(f"  Retry {i+1} ({e}), waiting {delay}s...")
            time.sleep(delay)


def summary(gid, final=True):
    """A game's ESPN summary. Finished games are cached under boards/.cache; others are always fetched."""
    path = os.path.join(CACHE, f'{gid}.json.gz')
    if final and os.path.exists(path):
        with gzip.open(path, 'rt') as f:
            return json.load(f)
    s = get(f'{SUMMARY}?event={gid}')
    if final:
        os.makedirs(CACHE, exist_ok=True)
        with gzip.open(path, 'wt') as f:
            json.dump(s, f, separators=(',', ':'))
    return s


def clock_secs(s):
    s = str(s or '0')
    if ':' in s:
        m, sec = s.split(':')
        return int(m) * 60 + float(sec)
    return float(s)


def possessions(s, index=False):
    """[(offense abbreviation, time to shot, start type, offense's lead when it began)] for one game.
    With index=True each tuple also carries the position of the play that started the possession in the
    game's plays sorted by sequence number (for lineups on the floor)."""
    comp = s['header']['competitions'][0]
    abbr = {c['team']['id']: c['team']['abbreviation'] for c in comp['competitors']}
    side = {c['team']['id']: c['homeAway'] for c in comp['competitors']}
    plays = sorted(s.get('plays', []), key=lambda p: int(p.get('sequenceNumber', 0)))
    rows = []
    for p in plays:
        rows.append({
            'per':  p.get('period', {}).get('number', 1),
            'rem':  clock_secs(p.get('clock', {}).get('displayValue')),
            'team': (p.get('team') or {}).get('id'),
            'typ':  (p.get('type', {}).get('text') or '').lower(), 'txt': (p.get('text') or '').lower(),
            'shot': bool(p.get('shootingPlay')), 'made': bool(p.get('scoringPlay')),
            'away': int(p.get('awayScore') or 0), 'home': int(p.get('homeScore') or 0),
        })

    bounds, last_miss = [], None
    for i, r in enumerate(rows):
        if i == 0 or r['per'] != rows[i - 1]['per']:
            bounds.append((i, 720.0 if r['per'] <= 4 else 300.0, 'start', None, 'made'))
            last_miss = None
        ft = 'free throw' in r['typ'] or 'free throw' in r['txt']
        special = any(k in r['typ'] or k in r['txt'] for k in ('technical', 'flagrant', 'clear path'))
        if r['shot'] and not ft:
            if r['made']:
                bounds.append((i, r['rem'], 'made', r['team'], 'made'))
            else:
                last_miss = r['rem']
        elif ft and not special:
            m = re.search(r'(\d) of (\d)', r['typ'] + ' ' + r['txt'])
            if m and m.group(1) == '1' and bounds and bounds[-1][2] == 'made' and bounds[-1][3] == r['team']:
                bounds.pop()
            if m and m.group(1) == m.group(2):
                if r['made']:
                    bounds.append((i, r['rem'], 'made', r['team'], 'made'))
                else:
                    last_miss = r['rem']
        elif 'rebound' in r['typ'] and 'defensive' in (r['typ'] + r['txt']):
            rem = last_miss if last_miss is not None else r['rem']
            bounds.append((i, rem, 'dreb', r['team'], 'dreb'))
            last_miss = None
        elif ('turnover' in r['typ'] or 'turnover' in r['txt'] or r['typ'] in ('traveling', 'offensive charge')
              or r['typ'].startswith('offensive foul')):
            live = 'steal' in r['txt'] or (i + 1 < len(rows) and 'steal' in rows[i + 1]['typ'])
            bounds.append((i, r['rem'], 'tov', r['team'], 'steal' if live else 'deadtov'))

    teams = list(abbr)
    out = []
    for k, (i, rem0, kind, who, group) in enumerate(bounds):
        end_i = min(bounds[k + 1][0] + 1, len(rows)) if k + 1 < len(bounds) else len(rows)
        per = rows[i]['per']
        if kind == 'dreb':
            offense = who
        elif kind in ('made', 'tov'):
            offense = next((t for t in teams if t != who), None)
        else:
            offense = None
        fga = next((rows[j] for j in range(i + 1, end_i)
                    if rows[j]['per'] == per and rows[j]['shot']
                    and 'free throw' not in rows[j]['typ'] and 'free throw' not in rows[j]['txt']), None)
        if fga is None or fga['team'] not in abbr:
            continue
        if offense is not None and fga['team'] != offense:
            continue
        diff = rows[i]['home'] - rows[i]['away']
        margin = abs(diff)
        late = rem0 <= 35 or (per >= 4 and rem0 <= 120 and margin <= 8)
        blowout = per >= 4 and margin >= 20
        tts = rem0 - fga['rem']
        if late or blowout or not (0 <= tts <= 24):
            continue
        lead = diff if side[fga['team']] == 'home' else -diff
        out.append((abbr[fga['team']], tts, group, lead, i) if index else (abbr[fga['team']], tts, group, lead))
    return out


def minutes(s):
    """{athlete id: (team abbreviation, minutes)} for everyone who played in one game."""
    out = {}
    for team in (s.get('boxscore') or {}).get('players', []):
        ab = team['team']['abbreviation']
        for st in team.get('statistics', []):
            keys = [k.lower() for k in st.get('keys', st.get('names', []))]
            idx = next((j for j, k in enumerate(keys) if k in ('minutes', 'min')), None)
            if idx is None:
                continue
            for a in st.get('athletes', []):
                vals = a.get('stats') or []
                try:
                    m = float(vals[idx])
                except (ValueError, IndexError):
                    continue
                if m > 0:
                    out[a['athlete']['id']] = (ab, m)
    return out
