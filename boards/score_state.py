"""Tempo Board score_state.csv: each team's change in mix-adjusted time to shot when leading or trailing by 10
or more, versus close games (within 9).

  python boards/score_state.py --out DIR --last PREVIOUS_score_state.csv [--through YYYY-MM-DD]

This season comes from ESPN play-by-play for every game in data/tempo_games.json (summaries cached in
boards/.cache). The 2025-26 columns (lead_last, trail_last) are carried over from --last.
"""
import argparse
import csv
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import pbp  # noqa: E402

GROUPS = pbp.GROUPS
EDGE = 10
SHRINK = 1     # each start type's gap to the league mean is shrunk by n/(n+1)


def adj(cell, mean, share):
    out = 0.0
    for k in GROUPS:
        s, c = cell[k]
        out += share[k] * (mean[k] + ((s / c - mean[k]) * c / (c + SHRINK) if c else 0.0))
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--out', required=True)
    ap.add_argument('--last', required=True)
    ap.add_argument('--through')
    a = ap.parse_args()
    games = json.load(open('data/tempo_games.json'))
    ids = sorted(gid for gid, g in games.items() if len(g.get('tts', {})) == 2
                 and (a.through is None or g['date'] <= a.through))
    cells = {}     # team -> state -> group -> [sum, count]
    for i, gid in enumerate(ids):
        for team, tts, group, lead in pbp.possessions(pbp.summary(gid)):
            state = 'lead' if lead >= EDGE else 'trail' if lead <= -EDGE else 'close'
            for t in (team, 'League'):
                c = cells.setdefault(t, {}).setdefault(state, {k: [0.0, 0] for k in GROUPS})[group]
                c[0] += tts
                c[1] += 1
        if (i + 1) % 50 == 0:
            print(f'  {i + 1}/{len(ids)} games')
    allc = {k: [sum(cells['League'][s][k][0] for s in cells['League']),
                sum(cells['League'][s][k][1] for s in cells['League'])] for k in GROUPS}
    n = sum(c for _, c in allc.values())
    mean = {k: allc[k][0] / allc[k][1] for k in GROUPS}
    share = {k: allc[k][1] / n for k in GROUPS}
    last = {r['team']: r for r in csv.DictReader(open(a.last))}
    rows = []
    for t in ['League'] + sorted(x for x in cells if x != 'League'):
        st = cells[t]
        close = adj(st['close'], mean, share)
        d = {s: round(adj(st[s], mean, share) - close, 2) if s in st else '' for s in ('lead', 'trail')}
        cnt = {s: sum(c for _, c in st[s].values()) if s in st else 0 for s in ('lead', 'trail')}
        prev = last.get(t, {})
        rows.append([t, prev.get('lead_last', ''), prev.get('trail_last', ''), d['lead'], d['trail'],
                     '' if t == 'League' else cnt['lead'], '' if t == 'League' else cnt['trail']])
    os.makedirs(a.out, exist_ok=True)
    with open(os.path.join(a.out, 'score_state.csv'), 'w', newline='') as f:
        w = csv.writer(f)
        w.writerow(['team', 'lead_last', 'trail_last', 'lead_this', 'trail_this', 'poss_lead_this', 'poss_trail_this'])
        w.writerows(rows)
    print(f'{len(ids)} games')


if __name__ == '__main__':
    main()
