"""Tempo Board CSVs and the Priors Board time-to-shot pace document, from the repo's data files.

  python boards/tempo.py --out DIR [--board board.json] [--through YYYY-MM-DD]

Writes DIR/team_tempo.csv, DIR/league_reference.csv, DIR/tempo_watch.csv and, when --board is given,
DIR/tts_pace.json. Reads data/tempo_games.json and data/picks.json (run nba_picks.py first so the watch
lists are current); game pace comes from ESPN box scores (cached in boards/.cache).

--board is a JSON object {team: {"p": projected pace on the Priors Board, "def_tts": defensive tempo
rating in seconds}} taken from the Priors Board, which the actual-pace column is measured against.
"""
import argparse
import csv
import json
import os
import sys
from datetime import date

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import pbp  # noqa: E402

GROUPS = ('made', 'dreb', 'steal', 'deadtov')
START_LABEL = {'made': 'After a made basket or free throw', 'dreb': 'After a defensive rebound',
               'steal': 'After a steal', 'deadtov': 'After a dead-ball turnover'}
PER_S = 3.3      # pace per second of time to shot
BOARD_K = 6      # projected pace counts as this many games in the blend


def load_games(through):
    games = json.load(open('data/tempo_games.json'))
    return {gid: g for gid, g in games.items()
            if len(g.get('tts', {})) == 2 and (through is None or g['date'] <= through)}


def league_mix(games):
    tot = {k: [0.0, 0] for k in GROUPS}
    for g in games.values():
        for v in g['tts'].values():
            for k, (m, c) in v['groups'].items():
                if c:
                    tot[k][0] += m * c
                    tot[k][1] += c
    allp = sum(c for _, c in tot.values())
    mean = {k: tot[k][0] / tot[k][1] for k in GROUPS}
    share = {k: tot[k][1] / allp for k in GROUPS}
    return sum(tot[k][0] for k in GROUPS) / allp, mean, share


def pooled(vs):
    gs = {k: [0.0, 0] for k in GROUPS}
    for v in vs:
        for k, (m, c) in v['groups'].items():
            if c:
                gs[k][0] += m * c
                gs[k][1] += c
    return gs


def adjusted(gs, mean, share):
    """Time to shot with start types held at league shares (a start type a team never had counts at league mean)."""
    return sum(share[k] * (gs[k][0] / gs[k][1] if gs[k][1] else mean[k]) for k in GROUPS)


def team_logs(games):
    log = {}
    for g in games.values():
        for t, v in g['tts'].items():
            opp = g['away'] if g['home'] == t else g['home']
            log.setdefault(t, []).append((g['date'], g.get('tip', ''), opp, v))
    for t in log:
        log[t].sort(key=lambda x: (x[0], x[1]))
    return log


def team_tempo(log, mean, share):
    rows = []
    for t in sorted(log):
        vs = [x[3] for x in log[t]]
        n = sum(v['n'] for v in vs)
        raw = sum(v['tts'] * v['n'] for v in vs) / n
        gs = pooled(vs)
        adj = adjusted(gs, mean, share)
        last = adjusted(pooled(vs[-1:]), mean, share)
        last2 = adjusted(pooled(vs[-2:]), mean, share)
        base = adjusted(pooled(vs[:-2]), mean, share) if len(vs) > 2 else adj
        rows.append([t, round(adj, 2), round(raw, 2), round(raw - adj, 2), round(last, 2), round(last2, 2),
                     round(last2 - base, 2), len(vs), n, round(gs['steal'][1] / max(1, sum(c for _, c in gs.values())), 3)])
    return rows


def offense_vs_defense(log, lg, iters=10):
    """Each offense's raw time to shot vs league, adjusted for the defenses it faced (possession-weighted)."""
    rows = [(t, opp, v['tts'], v['n']) for t, xs in log.items() for _, _, opp, v in xs]
    off = {t: 0.0 for t in log}
    de = {t: 0.0 for t in log}
    for _ in range(iters):
        for t in off:
            rs = [r for r in rows if r[0] == t]
            off[t] = sum(r[3] * (r[2] - lg - de.get(r[1], 0)) for r in rs) / sum(r[3] for r in rs)
        for t in de:
            rs = [r for r in rows if r[1] == t]
            de[t] = sum(r[3] * (r[2] - lg - off.get(r[0], 0)) for r in rs) / sum(r[3] for r in rs) if rs else 0.0
    return off


def game_pace(s):
    """Possessions per 48 minutes from a game's ESPN box score (both teams' estimates averaged)."""
    poss = []
    for t in s['boxscore']['teams']:
        st = {x['name']: x['displayValue'] for x in t['statistics']}
        fga = int(st['fieldGoalsMade-fieldGoalsAttempted'].split('-')[1])
        fta = int(st['freeThrowsMade-freeThrowsAttempted'].split('-')[1])
        poss.append(fga + 0.44 * fta - int(st['offensiveRebounds']) + int(st['totalTurnovers']))
    periods = max([p.get('period', {}).get('number', 4) for p in s.get('plays', [])] or [4])
    return sum(poss) / 2 * 48 / (48 + 5 * max(0, periods - 4))


def tts_pace(log, lg, board, through):
    games = json.load(open('data/tempo_games.json'))
    pace_rows = []
    for gid, g in games.items():
        if len(g.get('tts', {})) != 2 or (through and g['date'] > through):
            continue
        pace = game_pace(pbp.summary(gid))
        pace_rows += [(g['home'], g['away'], pace), (g['away'], g['home'], pace)]
    box_league = sum(r[2] for r in pace_rows) / len(pace_rows)
    off = offense_vs_defense(log, lg)
    g_count = {t: len(log[t]) for t in log}
    lp = sum(b['p'] for b in board.values()) / len(board)

    def best(t):   # the opponent's current best pace estimate vs league: board pace blended with time-to-shot pace
        b = board[t]
        tp = lp - PER_S * (off.get(t, 0) + b.get('def_tts', 0))
        w = g_count.get(t, 0) / (g_count.get(t, 0) + BOARD_K)
        return b['p'] * (1 - w) + tp * w - lp

    obs = {}
    for me, opp, pace in pace_rows:
        if opp in board:
            obs.setdefault(me, []).append(pace - box_league - best(opp))
    teams = {t: {'g': g_count[t], 'obs': round(sum(obs[t]) / len(obs[t]), 2) if obs.get(t) else None,
                 'off': round(off[t], 3), 'og': len(obs.get(t, []))} for t in sorted(log)}
    return {'basis': 'raw', 'box_league': round(box_league, 2), 'k': BOARD_K, 'per_s': PER_S,
            'obs_method': "game pace minus league minus opponent's current best estimate "
                          f"(board pace blended with time-to-shot pace, {BOARD_K}-game board weight)",
            'teams': teams}


def tempo_watch():
    picks = json.load(open('data/picks.json'))
    rows = []
    for k in ('A', 'B'):
        for w in picks['models'].get(k, {}).get('watch', []):
            rows.append([f'Model {k}', w['team'], w['status'].capitalize(), w['side'], w['last'], w['prev'],
                         f"{w['last_date']} vs {w['last_opp']}", 'W' if w['won'] else 'L'])
    return rows


def write_csv(path, header, rows):
    with open(path, 'w', newline='') as f:
        wr = csv.writer(f)
        wr.writerow(header)
        wr.writerows(rows)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--out', required=True)
    ap.add_argument('--board')
    ap.add_argument('--through')
    a = ap.parse_args()
    os.makedirs(a.out, exist_ok=True)
    games = load_games(a.through)
    lg, mean, share = league_mix(games)
    log = team_logs(games)
    last = max(g['date'] for g in games.values())
    write_csv(os.path.join(a.out, 'team_tempo.csv'),
              ['team', 'adjusted', 'raw', 'mix_effect', 'last_game', 'last_two', 'shift_last_two', 'games',
               'possessions', 'steal_share'], team_tempo(log, mean, share))
    write_csv(os.path.join(a.out, 'league_reference.csv'), ['start', 'tts', 'share'],
              [['All possessions', round(lg, 2), 1.0]] +
              [[START_LABEL[k], round(mean[k], 2), round(share[k], 3)] for k in GROUPS])
    write_csv(os.path.join(a.out, 'tempo_watch.csv'),
              ['model', 'team', 'status', 'side', 'last_game', 'game_before', 'last_played', 'last_result'],
              tempo_watch())
    if a.board:
        doc = tts_pace(log, lg, json.load(open(a.board)), a.through)
        doc.update({'through': last, 'updated': date.today().isoformat()})
        json.dump(doc, open(os.path.join(a.out, 'tts_pace.json'), 'w'), indent=1)
    print(f'{len(games)} games through {last}')


if __name__ == '__main__':
    main()
