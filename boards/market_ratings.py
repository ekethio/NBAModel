"""Market-implied team ratings, backed out of this season's closing lines (Priors Board ref/market doc).

  python boards/market_ratings.py --out market_ratings.json [--half-life 15] [--league 114]

For every finished game in data/tempo_games.json: DraftKings closing spread and total (ESPN odds feed) and the box
score (cached in boards/.cache). Fits each team's offense, defense and pace, a home edge, and the price of missing
players, so that predicted spreads and totals match the closing lines, weighting recent games more (half-life in
days). Ratings are full-strength (players who sat are priced separately) and shifted so the league averages
--league points per 100. Pace is barely identified by the market (a total can't tell fast from efficient), so it
stays close to each team's actual possessions.

Missing players: anyone who played in 3+ of his team's previous 8 games, averages 12+ minutes, and did not play.
Player value v = minutes per game x Game Score per minute above replacement (45% of league rate). A missing
player costs a1*v + a2*v^2 points per 100 (stars cost more than in proportion), plus his own adjustment, fitted from
the games he missed and held close to the curve (prior SD 0.75 per 100), 84% off his team's offense, 16% its
defense. Tested by refitting each day on earlier games only and predicting the next day's closing spreads
(Nov 25 - Dec 16, 135 games): one flat rate 1.64 points off, the curve 1.59, curve + own adjustments 1.52.
"""
import argparse
import gzip
import json
import os
import sys
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import pbp  # noqa: E402

ODDS = 'https://sports.core.api.espn.com/v2/sports/basketball/leagues/nba/events/{0}/competitions/{0}/odds'
OT_PTS = 1.2
FO, FD = 0.84, 0.16      # share of a missing player's cost taken off his team's offense / added to its defense
PLAYER_SD = 0.75         # how far a player's own price may move from the curve (points per 100, prior SD)


def num(x):
    try:
        return float(str(x).lstrip('ou')) if x not in (None, '') else None
    except ValueError:
        return 0.0 if str(x).upper() in ('EVEN', 'PK') else None


def closing(gid):
    path = os.path.join(pbp.CACHE, f'odds_{gid}.json.gz')
    if os.path.exists(path):
        with gzip.open(path, 'rt') as f:
            return json.load(f)
    r = pbp.get(ODDS.format(gid))
    its = [i for i in r.get('items', []) if 'Live' not in i['provider']['name']]
    it = next((i for i in its if i['provider']['name'] == 'DraftKings'), its[0] if its else {})
    ho = it.get('homeTeamOdds') or {}
    sc = num((((ho.get('close') or {}).get('pointSpread')) or {}).get('american'))
    tc = num((((it.get('close') or {}).get('total')) or {}).get('american'))
    out = {'sc': sc if sc is not None else it.get('spread'), 'tc': tc if tc is not None else it.get('overUnder')}
    os.makedirs(pbp.CACHE, exist_ok=True)
    with gzip.open(path, 'wt') as f:
        json.dump(out, f)
    return out


def split(s):
    a, b = s.split('-')
    return int(a), int(b)


def played(p):
    return not p['dnp'] and p.get('MIN') not in (None, '', '0', '--')


def load_games():
    games = json.load(open('data/tempo_games.json'))
    out = []
    for gid, g in games.items():
        if not (g.get('home_score') or g.get('away_score')):
            continue
        line = closing(gid)
        if line['sc'] is None or line['tc'] is None:
            continue
        s = pbp.summary(gid)
        teams, players = {}, {}
        for t in s['boxscore']['teams']:
            st = {x['name']: x['displayValue'] for x in t['statistics']}
            teams[t['team']['abbreviation']] = (split(st['fieldGoalsMade-fieldGoalsAttempted'])[1]
                                                + 0.44 * split(st['freeThrowsMade-freeThrowsAttempted'])[1]
                                                - int(st['offensiveRebounds']) + int(st['totalTurnovers']))
        for t in s['boxscore']['players']:
            st = t['statistics'][0]
            players[t['team']['abbreviation']] = [
                {'id': a['athlete']['id'], 'name': a['athlete']['displayName'],
                 'dnp': bool(a.get('didNotPlay')) or not a.get('stats'), **dict(zip(st['names'], a.get('stats') or []))}
                for a in st['athletes']]
        periods = max([p.get('period', {}).get('number', 4) for p in s.get('plays', [])] or [4])
        out.append({**g, **line, 'poss': teams, 'players': players, 'periods': periods})
    return sorted(out, key=lambda g: g['tip'])


def player_values(G):
    pl = defaultdict(lambda: {'min': 0.0, 'gs': 0.0, 'g': 0, 'name': ''})
    for g in G:
        for t, lst in g['players'].items():
            for p in lst:
                if not played(p):
                    continue
                fgm, fga = split(p['FG'])
                ftm, fta = split(p['FT'])
                gs = (int(p['PTS']) + 0.4 * fgm - 0.7 * fga - 0.4 * (fta - ftm) + 0.7 * int(p['OREB'])
                      + 0.3 * int(p['DREB']) + int(p['STL']) + 0.7 * int(p['AST']) + 0.7 * int(p['BLK'])
                      - 0.4 * int(p['PF']) - int(p['TO']))
                q = pl[(t, p['id'])]
                q['min'] += float(p['MIN'])
                q['gs'] += gs
                q['g'] += 1
                q['name'] = p['name']
    repl = 0.45 * sum(q['gs'] for q in pl.values()) / sum(q['min'] for q in pl.values())
    val = {k: (q['min'] / q['g']) * (q['gs'] / q['min'] - repl) / 10 for k, q in pl.items() if q['g'] >= 3}
    return pl, val


def absences(G, pl, val):
    """{(tip, team): [player keys missing]} for players with positive value."""
    hist = defaultdict(list)
    miss = {}
    for g in G:
        for t in (g['home'], g['away']):
            cnt = defaultdict(int)
            for pg in hist[t][-8:]:
                for p in pg['players'][t]:
                    if played(p):
                        cnt[p['id']] += 1
            now = {p['id'] for p in g['players'][t] if played(p)}
            miss[(g['tip'], t)] = [(t, pid) for pid, c in cnt.items() if c >= 3 and pid not in now and (t, pid) in val
                                   and pl[(t, pid)]['min'] / pl[(t, pid)]['g'] >= 12 and val[(t, pid)] > 0]
            hist[t].append(g)
    return miss


def fit(G, miss, val, half, today):
    T = sorted({g['home'] for g in G} | {g['away'] for g in G})
    TI = {t: i for i, t in enumerate(T)}
    N = len(T)
    gp = np.array([sum(g['poss'].values()) / 2 * 48 / (48 + 5 * max(0, g['periods'] - 4)) for g in G])
    LP = gp.mean()
    A = np.zeros((len(G), N))
    for i, g in enumerate(G):
        A[i, TI[g['home']]] = A[i, TI[g['away']]] = 1
    pdata = np.linalg.lstsq(np.vstack([A, np.eye(N) * 0.6]), np.concatenate([gp - LP, np.zeros(N)]), rcond=None)[0]
    age = np.array([(today - datetime.fromisoformat(g['date']).date()).days for g in G])
    w = 0.5 ** (age / half)
    sc = np.array([g['sc'] for g in G], float)
    tc = np.array([g['tc'] for g in G], float)
    hi = np.array([TI[g['home']] for g in G])
    ai = np.array([TI[g['away']] for g in G])
    P = sorted({k for g in G for t in (g['home'], g['away']) for k in miss[(g['tip'], t)]})
    PI = {k: i for i, k in enumerate(P)}
    NP = len(P)
    Vh, Va = np.zeros((len(G), 2)), np.zeros((len(G), 2))
    Dh, Da = np.zeros((len(G), NP)), np.zeros((len(G), NP))
    for i, g in enumerate(G):
        for side, V, D in (('home', Vh, Dh), ('away', Va, Da)):
            for k in miss[(g['tip'], g[side])]:
                V[i] += (val[k], val[k] ** 2)
                D[i, PI[k]] = 1

    def unpack(x):
        return x[:N], x[N:2 * N], x[2 * N:3 * N], x[3 * N], x[3 * N + 1], x[3 * N + 2], x[3 * N + 3], x[3 * N + 4:]

    def pred(x):
        o, d, p, L, hca, a1, a2, own = unpack(x)
        Eh = a1 * Vh[:, 0] + a2 * Vh[:, 1] + Dh @ own
        Ea = a1 * Va[:, 0] + a2 * Va[:, 1] + Da @ own
        poss = LP + p[hi] + p[ai]
        eh = L + o[hi] + d[ai] + hca / 2 - FO * Eh + FD * Ea
        ea = L + o[ai] + d[hi] - hca / 2 - FO * Ea + FD * Eh
        return -(poss * (eh - ea) / 100), poss * (eh + ea) / 100 + OT_PTS

    def resid(x):
        s, t = pred(x)
        o, d, p, *_, own = unpack(x)
        return np.concatenate([np.sqrt(w) * (s - sc) / 1.5, np.sqrt(w) * (t - tc) / 2.5, o / 6.0, d / 6.0,
                               (p - pdata) / 2.5, [o.sum() * 3, d.sum() * 3], own / PLAYER_SD])

    x = np.concatenate([np.zeros(2 * N), pdata, [114.0, 2.0, 1.7, 0.0], np.zeros(NP)])
    for _ in range(20):
        r0 = resid(x)
        J = np.empty((len(r0), len(x)))
        for j in range(len(x)):
            xx = x.copy()
            xx[j] += 1e-4
            J[:, j] = (resid(xx) - r0) / 1e-4
        step = np.linalg.lstsq(J, -r0, rcond=None)[0]
        x += step
        if np.abs(step).max() < 1e-5:
            break
    s, t = pred(x)
    recent = age <= 21
    o, d, p, L, hca, a1, a2, own = unpack(x)
    price = {k: (a1 * v + a2 * v * v + (own[PI[k]] if k in PI else 0.0)) * LP / 100 for k, v in val.items() if v > 0}
    return T, (o, d, p, L, hca), LP, price, {'spread_miss': round(float(np.abs(s - sc)[recent].mean()), 2),
                                             'total_miss': round(float(np.abs(t - tc)[recent].mean()), 2), 'games': len(G),
                                             'curve': [round(float(a1), 3), round(float(a2), 3)]}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--out', required=True)
    ap.add_argument('--half-life', type=float, default=15.0)
    ap.add_argument('--league', type=float, default=114.0)
    a = ap.parse_args()
    today = datetime.now(ZoneInfo('America/New_York')).date()
    G = load_games()
    pl, val = player_values(G)
    miss = absences(G, pl, val)
    T, (o, d, p, L, hca), LP, price, check = fit(G, miss, val, a.half_life, today)
    nmiss = defaultdict(int)
    for v in miss.values():
        for k in v:
            nmiss[k] += 1
    stars = sorted(price.items(), key=lambda kv: -kv[1])[:60]
    doc = {
        'updated': today.isoformat(), 'through': G[-1]['date'], 'league': a.league, 'half_life_days': a.half_life,
        'home_pts': round(float(hca * LP / 100), 2), 'fit_last_3_weeks': check,
        'teams': {t: {'o': round(float(a.league + o[i]), 1), 'd': round(float(a.league + d[i]), 1),
                      'n': round(float(o[i] - d[i]), 1), 'p': round(float(LP + p[i]), 1)} for i, t in enumerate(T)},
        'stars': [{'team': k[0], 'name': pl[k]['name'], 'pts': round(float(v), 1), 'missed': nmiss.get(k, 0),
                   'mpg': round(pl[k]['min'] / pl[k]['g'], 1)} for k, v in stars],
        'note': 'ORTG/DRTG/net from closing spreads and totals (recent games weighted, full strength, league set to '
                f'{a.league:g}); pace mostly from actual possessions, since totals cannot separate pace from efficiency.',
    }
    json.dump(doc, open(a.out, 'w'), indent=1)
    print(f"{check['games']} games through {doc['through']}; last 3 weeks: spreads within {check['spread_miss']}, "
          f"totals within {check['total_miss']}; home {doc['home_pts']} pts")


if __name__ == '__main__':
    main()
