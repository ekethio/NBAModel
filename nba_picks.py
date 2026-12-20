import requests
import sys
import json
import os
import re
import time
from datetime import datetime, date, timedelta
from zoneinfo import ZoneInfo

SEASON_START   = date(2026, 10, 1)
THRESHOLD      = 0.8    # seconds of time-to-shot shift, required in each of the last two games
MODELS         = {'A': 10, 'B': 6}   # model name -> baseline games before the last two
GAMES_FILE     = 'data/tempo_games.json'
PICKS_FILE     = 'data/picks.json'

BASE    = 'https://site.api.espn.com/apis/site/v2/sports/basketball/nba'
SUMMARY = 'https://site.web.api.espn.com/apis/site/v2/sports/basketball/nba/summary'
HEADERS = {'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36'}
ET      = ZoneInfo('America/New_York')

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

def load(path, default):
    if os.path.exists(path):
        with open(path) as f:
            return json.load(f)
    return default

def clock_secs(s):
    s = str(s or '0')
    if ':' in s:
        m, sec = s.split(':')
        return int(m) * 60 + float(sec)
    return float(s)

# ── Time to shot per team from one game's play-by-play ──────────────────────
START_GROUPS = ('made', 'dreb', 'steal', 'deadtov')

def home_spread(odds, home, away):
    """Home team's point spread from a scoreboard odds entry ('BOS -5.5' style details), or None."""
    det = (odds.get('details') or '').strip()
    if det.upper() in ('EVEN', 'PK', 'PICK'):
        return 0.0
    m = re.match(r'(\S+)\s+(-?\d+(?:\.\d+)?)$', det)
    if not m:
        return None
    v = abs(float(m.group(2)))
    if m.group(1) == home:
        return -v
    if m.group(1) == away:
        return v
    return None

def game_tts(summary):
    comp = summary['header']['competitions'][0]
    abbr = {c['team']['id']: c['team']['abbreviation'] for c in comp['competitors']}
    plays = sorted(summary.get('plays', []), key=lambda p: int(p.get('sequenceNumber', 0)))

    rows = []
    for p in plays:
        typ = (p.get('type', {}).get('text') or '').lower()
        txt = (p.get('text') or '').lower()
        rows.append({
            'per':  p.get('period', {}).get('number', 1),
            'rem':  clock_secs(p.get('clock', {}).get('displayValue')),
            'team': (p.get('team') or {}).get('id'),
            'typ':  typ, 'txt': txt,
            'shot': bool(p.get('shootingPlay')), 'made': bool(p.get('scoringPlay')),
            'away': int(p.get('awayScore') or 0), 'home': int(p.get('homeScore') or 0),
        })

    # Possession boundaries: (row index, seconds left, kind, team that ended it)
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
                bounds.pop()                                   # and-one: possession ends on the free throw
            if m and m.group(1) == m.group(2):
                if r['made']:
                    bounds.append((i, r['rem'], 'made', r['team'], 'made'))
                else:
                    last_miss = r['rem']
        elif 'rebound' in r['typ'] and 'defensive' in (r['typ'] + r['txt']):
            # Rebounds are timed at the miss so older and newer ESPN logging line up
            rem = last_miss if last_miss is not None else r['rem']
            bounds.append((i, rem, 'dreb', r['team'], 'dreb'))
            last_miss = None
        elif ('turnover' in r['typ'] or 'turnover' in r['txt'] or r['typ'] in ('traveling', 'offensive charge')
              or r['typ'].startswith('offensive foul')):
            live = 'steal' in r['txt'] or (i + 1 < len(rows) and 'steal' in rows[i + 1]['typ'])
            bounds.append((i, r['rem'], 'tov', r['team'], 'steal' if live else 'deadtov'))

    teams = list(abbr)
    out = {t: [] for t in teams}
    for k, (i, rem0, kind, who, group) in enumerate(bounds):
        # the event that ends this possession (often its shot) belongs to it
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
        if fga is None or fga['team'] not in out:
            continue
        if offense is not None and fga['team'] != offense:
            continue
        margin = abs(rows[i]['home'] - rows[i]['away'])
        late = rem0 <= 35 or (per >= 4 and rem0 <= 120 and margin <= 8)
        blowout = per >= 4 and margin >= 20
        tts = rem0 - fga['rem']
        if late or blowout or not (0 <= tts <= 24):
            continue
        out[fga['team']].append((tts, group))

    def groups(v):
        # mean time to shot and count by how the possession started, for the mix-adjusted measure
        res = {}
        for gname in START_GROUPS:
            x = [t for t, gg in v if gg == gname]
            res[gname] = [round(sum(x) / len(x), 3) if x else None, len(x)]
        return res
    return {abbr[t]: {'tts': round(sum(x for x, _ in v) / len(v), 3), 'n': len(v), 'groups': groups(v)}
            for t, v in out.items() if len(v) >= 30}

# ── Scan the schedule ───────────────────────────────────────────────────────
games = load(GAMES_FILE, {})
picks = load(PICKS_FILE, {})
today = datetime.now(ET).date()

last_cached = max((date.fromisoformat(g['date']) for g in games.values()), default=SEASON_START)
cur = max(SEASON_START, last_cached - timedelta(days=3))
upcoming = []
print(f"Scanning scoreboard {cur} to {today}...")
while cur <= today:
    ds = cur.strftime('%Y%m%d')
    try:
        data = get(f'{BASE}/scoreboard?dates={ds}')
    except Exception as e:
        print(f"  Skipping {ds}: {e}")
        cur += timedelta(days=1)
        continue
    for ev in data.get('events', []):
        if ev.get('season', {}).get('type') != 2:
            continue
        comp = ev['competitions'][0]
        home = next(c for c in comp['competitors'] if c['homeAway'] == 'home')
        away = next(c for c in comp['competitors'] if c['homeAway'] == 'away')
        status = comp.get('status', ev.get('status', {})).get('type', {})
        info = {'date': cur.isoformat(), 'tip': ev.get('date', ''),
                'home': home['team']['abbreviation'], 'away': away['team']['abbreviation'],
                'home_score': int(home.get('score') or 0), 'away_score': int(away.get('score') or 0),
                'periods': comp.get('status', {}).get('period')}
        if status.get('completed'):
            g = games.get(ev['id'])
            if g is None or 'tts' not in g:
                try:
                    tts = game_tts(get(f"{SUMMARY}?event={ev['id']}"))
                    if len(tts) == 2:
                        info['tts'] = tts
                    else:
                        print(f"  {info['away']} @ {info['home']} {info['date']}: play-by-play incomplete")
                except Exception as e:
                    print(f"  Summary failed for {ev['id']}: {e}")
                games[ev['id']] = info
            else:
                g.update({k: info[k] for k in ('home_score', 'away_score', 'periods') if info[k] is not None})
        elif cur == today and status.get('state') == 'pre':
            odds = (comp.get('odds') or [{}])[0]
            info['id'] = ev['id']
            info['line'] = odds.get('overUnder')
            info['home_spread'] = home_spread(odds, info['home'], info['away'])
            upcoming.append(info)
    cur += timedelta(days=1)

# One-time backfill: games stored before start-type groups were recorded get their play-by-play re-read
missing = [gid for gid, g in games.items() if 'tts' in g and any('groups' not in v for v in g['tts'].values())]
if missing:
    print(f"  Backfilling possession start types for {len(missing)} games")
for gid in missing[:400]:
    try:
        tts = game_tts(get(f"{SUMMARY}?event={gid}"))
        if len(tts) == 2:
            games[gid]['tts'] = tts
    except Exception as e:
        print(f"  Backfill failed for {gid}: {e}")

with open(GAMES_FILE, 'w') as f:
    json.dump(games, f, separators=(',', ':'))
print(f"  {sum('tts' in g for g in games.values())} games with time to shot; {len(upcoming)} games still to play today")

# ── Shifts: each of the last two games vs the games before them ─────────────
log = {}
for gid, g in games.items():
    for team, v in g.get('tts', {}).items():
        log.setdefault(team, []).append((g['date'], gid, v['tts']))
for team in log:
    log[team].sort()

def shift_direction(team, n):
    hist = log.get(team, [])
    if len(hist) < n + 2:
        return 0, None
    base = sum(x[2] for x in hist[-n - 2:-2]) / n
    d1, d2 = hist[-1][2] - base, hist[-2][2] - base
    if d1 <= -THRESHOLD and d2 <= -THRESHOLD:
        return 1, (round(d1, 2), round(d2, 2))     # faster: over
    if d1 >= THRESHOLD and d2 >= THRESHOLD:
        return -1, (round(d1, 2), round(d2, 2))    # slower: under
    return 0, (round(d1, 2), round(d2, 2))

def won_last(team):
    """Whether the team won its most recent game with time to shot (the second of its two trigger games)."""
    g = games[log[team][-1][1]]
    us, them = (g['home_score'], g['away_score']) if g['home'] == team else (g['away_score'], g['home_score'])
    return us > them

lg = [v['tts'] for g in games.values() for v in g.get('tts', {}).values()]
if lg:
    print(f"  League time to shot so far: {sum(lg) / len(lg):.2f} s over {len(lg)} team-games")

def grade(history):
    for p in history.values():
        g = games.get(p['id'])
        if g is None or p.get('result') or not (g['home_score'] or g['away_score']):
            continue
        total = g['home_score'] + g['away_score']
        p['final'] = total
        if p.get('line') is None:
            p['result'] = 'No line'
        elif total == p['line']:
            p['result'] = 'P'
        else:
            p['result'] = 'W' if (total > p['line']) == (p['side'] == 'Over') else 'L'

now = datetime.now(ET).strftime('%Y-%m-%d %H:%M ET')
old = picks.get('models', {'A': {'history': picks.get('history', [])}})   # older files held one model
models = {}
for name, n in MODELS.items():
    ready = sum(len(v) >= n + 2 for v in log.values())
    print(f"Model {name}: teams with enough games: {ready} of {len(log)}")
    history = {p['id']: p for p in old.get(name, {}).get('history', [])}
    for g in upcoming:
        dh, sh = shift_direction(g['home'], n)
        da, sa = shift_direction(g['away'], n)
        if dh or da:
            print(f"  {g['away']} @ {g['home']}: {g['away']} {sa} {da:+d}, {g['home']} {sh} {dh:+d}")
        if dh * da < 0 or dh + da == 0:
            continue
        side = 'Over' if dh + da > 0 else 'Under'
        # Shifts carried by a team that just lost have been close to break-even: pass on those, but keep grading them
        shifters = [t for t, d in ((g['home'], dh), (g['away'], da)) if d]
        passed = not all(won_last(t) for t in shifters)
        p = history.get(g['id'])
        if p is None:
            history[g['id']] = {'id': g['id'], 'date': g['date'], 'tip': g['tip'],
                                'matchup': f"{g['away']} @ {g['home']}", 'side': side,
                                'line': g['line'], 'posted': now, 'passed': passed}
        elif p.get('line') is None and g['line'] is not None:
            p['line'] = g['line']
    grade(history)
    hist = sorted(history.values(), key=lambda p: (p['date'], p['tip']), reverse=True)

    def record(bets):
        w = sum(p.get('result') == 'W' for p in bets)
        l = sum(p.get('result') == 'L' for p in bets)
        pu = sum(p.get('result') == 'P' for p in bets)
        return {'w': w, 'l': l, 'p': pu, 'units': round(w * 100 / 110 - l, 2)}

    rec = record([p for p in hist if not p.get('passed')])
    # Teams close to a trigger: both of the last two games past the threshold (triggered), or only the last one
    # (one more game the same way triggers). Shifts are seconds vs the baseline; negative = faster.
    watch = []
    for team, games_ in log.items():
        if len(games_) < n + 2:
            continue
        dirn, pair = shift_direction(team, n)
        d1, d2 = pair
        last = games[games_[-1][1]]
        opp = last['away'] if last['home'] == team else last['home']
        if dirn:
            status = 'triggered'
        elif abs(d1) >= THRESHOLD:
            status = 'one game'
        else:
            continue
        watch.append({'team': team, 'status': status, 'side': ('Over' if (dirn or -d1) > 0 else 'Under'),
                      'last': d1, 'prev': d2, 'last_date': games_[-1][0], 'last_opp': opp, 'won': won_last(team)})
    watch.sort(key=lambda w: (w['status'] != 'triggered', -abs(w['last'])))
    models[name] = {'record': rec, 'passed_record': record([p for p in hist if p.get('passed')]), 'history': hist, 'watch': watch}
    print(f"  {sum(p['date'] == today.isoformat() for p in hist)} bets today, record {rec['w']}-{rec['l']}-{rec['p']}")

# ── Fast matchups: two of the fastest teams meet -> over ──────────────────────
# Teams are ranked on game day by season-to-date mix-adjusted time to shot (each game's start types held at the
# league's shares, so a game full of steals doesn't read fast). When both teams are in the FAST_TOP fastest, bet
# the over. 2020-21 to 2025-26 at closing totals: 92-64 (59.0%); two slow teams going under shows nothing.
FAST_TOP = 5
FAST_MIN_GAMES = 5
history = {p['id']: p for p in old.get('F', {}).get('history', [])}
tot = {k: [0.0, 0] for k in START_GROUPS}
for g in games.values():
    for v in g.get('tts', {}).values():
        for k, (m, cnt) in (v.get('groups') or {}).items():
            if cnt:
                tot[k][0] += m * cnt
                tot[k][1] += cnt
allp = sum(c for _, c in tot.values())
mix_log = {}
if allp:
    lmean = {k: tot[k][0] / tot[k][1] for k in START_GROUPS if tot[k][1]}
    share = {k: tot[k][1] / allp for k in START_GROUPS}
    for g in games.values():
        for team, v in g.get('tts', {}).items():
            gr = v.get('groups')
            if not gr:
                continue
            # each start type's gap to the league, shrunk by n/(n+5), weighted at league shares
            mix_log.setdefault(team, []).append(sum(
                share[k] * ((gr[k][0] - lmean[k]) * gr[k][1] / (gr[k][1] + 5) if gr[k][1] and k in lmean else 0.0)
                for k in START_GROUPS))
ranked = sorted((sum(v) / len(v), t) for t, v in mix_log.items() if len(v) >= FAST_MIN_GAMES)
fastest = [t for _, t in ranked[:FAST_TOP]] if len(ranked) >= 20 else []
if fastest:
    print("  Fastest teams (mix-adjusted): " + ', '.join(f"{t} {m:+.2f}" for m, t in ranked[:FAST_TOP]))
for g in upcoming:
    if g['home'] not in fastest or g['away'] not in fastest:
        continue
    print(f"  Fast matchup: {g['away']} @ {g['home']} -> Over {g['line']}")
    p = history.get(g['id'])
    if p is None:
        history[g['id']] = {'id': g['id'], 'date': g['date'], 'tip': g['tip'],
                            'matchup': f"{g['away']} @ {g['home']}", 'side': 'Over',
                            'line': g['line'], 'posted': now, 'passed': False}
    elif p.get('line') is None and g['line'] is not None:
        p['line'] = g['line']
grade(history)
hist = sorted(history.values(), key=lambda p: (p['date'], p['tip']), reverse=True)
models['F'] = {'record': record(hist), 'passed_record': {'w': 0, 'l': 0, 'p': 0, 'units': 0}, 'history': hist,
               'watch': [], 'fastest': [{'team': t, 'gap': round(m, 2)} for m, t in ranked[:FAST_TOP]] if fastest else []}

# ── Burst: a bad team plays well in two straight games -> back it next game (spread) ──
# Ratings are season-to-date average point margin (5+ games). A game's residual is its margin minus
# (team rating - opponent rating + 2 for home / -2 away), both ratings as of before that game. Trigger: the team is
# in the bottom third of the league by rating, has 12+ games, and EACH of its last two games beat expectation by
# BURST_MIN points. A single blowout does not count; both games must carry the signal.
# Backtest at closing spreads: 105-61 (63.3%) over 2020-21..2025-26, profitable every season, including 2023-24 and
# 2024-25, which were held out (42-20).
BURST_MIN = 12
history = {p['id']: p for p in old.get('R', {}).get('history', [])}
done = sorted((g for g in games.values() if g.get('home_score') or g.get('away_score')), key=lambda g: g['tip'])
marg, resid = {}, {}
for g in done:
    h, a = g['home'], g['away']
    rt = {t: (sum(marg[t]) / len(marg[t]) if len(marg.get(t, [])) >= 5 else None) for t in (h, a)}
    for t, o, side in ((h, a, 1), (a, h, -1)):
        m = side * (g['home_score'] - g['away_score'])
        exp = None if rt[t] is None or rt[o] is None else rt[t] - rt[o] + 2 * side
        resid.setdefault(t, []).append(None if exp is None else m - exp)
    for t, side in ((h, 1), (a, -1)):
        marg.setdefault(t, []).append(side * (g['home_score'] - g['away_score']))
rating = {t: sum(v) / len(v) for t, v in marg.items() if len(v) >= 5}
ranked = sorted(rating.values())
cut = ranked[len(ranked) // 3] if len(ranked) >= 20 else None

def bursting(team):
    r = resid.get(team, [])
    return (cut is not None and len(r) >= 12 and team in rating and rating[team] <= cut
            and r[-1] is not None and r[-2] is not None and r[-1] >= BURST_MIN and r[-2] >= BURST_MIN)

for g in upcoming:
    picks_ = [t for t in (g['home'], g['away']) if bursting(t)]
    if len(picks_) != 1:
        continue
    team = picks_[0]
    hs = g.get('home_spread')
    spread = None if hs is None else (hs if team == g['home'] else -hs)
    print(f"  Burst: {team} (last two games {resid[team][-2]:+.1f}, {resid[team][-1]:+.1f} vs expectation) -> {team} {spread}")
    p = history.get(g['id'])
    if p is None:
        history[g['id']] = {'id': g['id'], 'date': g['date'], 'tip': g['tip'], 'matchup': f"{g['away']} @ {g['home']}",
                            'side': team, 'team': team, 'spread': spread,
                            'line': None if spread is None else f"{spread:+g}", 'posted': now, 'passed': False}
    elif p.get('spread') is None and spread is not None:
        p['spread'], p['line'] = spread, f"{spread:+g}"
for p in history.values():
    g = games.get(p['id'])
    if g is None or p.get('result') or not (g['home_score'] or g['away_score']):
        continue
    margin = (g['home_score'] - g['away_score']) * (1 if p['team'] == g['home'] else -1)
    p['final'] = f"{g['away_score']}-{g['home_score']}"
    if p.get('spread') is None:
        p['result'] = 'No line'
    else:
        cover = margin + p['spread']
        p['result'] = 'P' if cover == 0 else 'W' if cover > 0 else 'L'
hist = sorted(history.values(), key=lambda p: (p['date'], p['tip']), reverse=True)
models['R'] = {'record': record(hist), 'passed_record': {'w': 0, 'l': 0, 'p': 0, 'units': 0}, 'history': hist, 'watch': []}

# ── Letdown fade: bet against a team in a letdown spot (spread) ──────────────────
# An above-average team right after a close win (3 or less, or OT) over a top-10 team, or a clearly good team on the
# second night of a back-to-back with both games at home. Rules and backtests: boards/letdown.py.
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), 'boards'))
import letdown  # noqa: E402
history = {p['id']: p for p in old.get('L', {}).get('history', [])}
items = sorted(((gid, g) for gid, g in games.items() if g.get('home_score') or g.get('away_score')), key=lambda x: x[1]['tip'])
marg_l, last_l = letdown.state(items)
for g in upcoming:
    spots = {t: letdown.spot(t, t == g['home'], today, marg_l, last_l) for t in (g['home'], g['away'])}
    faded = [t for t, s_ in spots.items() if s_]
    if len(faded) != 1:
        continue
    bad = faded[0]
    team = g['away'] if bad == g['home'] else g['home']
    hs = g.get('home_spread')
    spread = None if hs is None else (hs if team == g['home'] else -hs)
    print(f"  Letdown: fade {bad} ({spots[bad]}) -> {team} {spread}")
    p = history.get(g['id'])
    if p is None:
        history[g['id']] = {'id': g['id'], 'date': g['date'], 'tip': g['tip'], 'matchup': f"{g['away']} @ {g['home']}",
                            'side': team, 'team': team, 'faded': bad, 'reason': spots[bad], 'spread': spread,
                            'line': None if spread is None else f"{spread:+g}", 'posted': now, 'passed': False}
    elif p.get('spread') is None and spread is not None:
        p['spread'], p['line'] = spread, f"{spread:+g}"
for p in history.values():
    g = games.get(p['id'])
    if g is None or p.get('result') or not (g['home_score'] or g['away_score']):
        continue
    margin = (g['home_score'] - g['away_score']) * (1 if p['team'] == g['home'] else -1)
    p['final'] = f"{g['away_score']}-{g['home_score']}"
    if p.get('spread') is None:
        p['result'] = 'No line'
    else:
        cover = margin + p['spread']
        p['result'] = 'P' if cover == 0 else 'W' if cover > 0 else 'L'
hist = sorted(history.values(), key=lambda p: (p['date'], p['tip']), reverse=True)
models['L'] = {'record': record(hist), 'passed_record': {'w': 0, 'l': 0, 'p': 0, 'units': 0}, 'history': hist, 'watch': []}

with open(PICKS_FILE, 'w') as f:
    json.dump({'updatedAt': now, 'today': today.isoformat(), 'models': models}, f, indent=1)
print(f"Saved {PICKS_FILE}")
