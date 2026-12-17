"""Player time-to-shot on / off this season (Rotation Builder "TTS on / off, 2026-27 so far").

  python boards/onoff.py --out onoff.json [--through YYYY-MM-DD]

For every game in data/tempo_games.json, tracks the five players each team has on the floor from ESPN
play-by-play (box-score starters, substitutions, and for periods after the first, the players who act or are
subbed out before being subbed in), then takes each possession with the tempo tracker's rules (pbp.possessions)
and credits the offense's five. Writes, per team: its overall time to shot and possessions, and per player
[TTS on, possessions on, TTS off, possessions off], plus minutes per game and games played.
"""
import argparse
import json
import os
import sys
from collections import defaultdict

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import pbp  # noqa: E402


def lineups(s):
    """List, per play (sorted by sequence), of {team abbr: set of athlete ids on the floor} after that play."""
    plays = sorted(s.get('plays', []), key=lambda p: int(p.get('sequenceNumber', 0)))
    team_of, starters, name = {}, defaultdict(set), {}
    tid = {}
    for t in s['boxscore']['players']:
        ab = t['team']['abbreviation']
        tid[t['team']['id']] = ab
        for a in t['statistics'][0]['athletes']:
            aid = a['athlete']['id']
            team_of[aid] = ab
            name[aid] = a['athlete']['displayName']
            if a.get('starter'):
                starters[ab].add(aid)
    by_period = defaultdict(list)
    for i, p in enumerate(plays):
        by_period[p.get('period', {}).get('number', 1)].append(i)
    on_court = [None] * len(plays)
    for per in sorted(by_period):
        idx = by_period[per]
        if per == 1:
            start = {t: set(v) for t, v in starters.items()}
        else:
            start, entered = defaultdict(set), set()
            for i in idx:
                p = plays[i]
                ids = [x['athlete']['id'] for x in p.get('participants') or [] if 'athlete' in x]
                if 'substitution' in (p.get('type', {}).get('text') or '').lower() and len(ids) >= 2:
                    inn, out = ids[0], ids[1]
                    if out not in entered and out in team_of:
                        start[team_of[out]].add(out)
                    entered.add(inn)
                else:
                    for aid in ids:
                        if aid in team_of and aid not in entered:
                            start[team_of[aid]].add(aid)
            for t in list(start):
                if len(start[t]) > 5:      # a jump-ball participant or a mislogged sub: keep the first five seen
                    start[t] = set(list(start[t])[:5])
        cur = {t: set(v) for t, v in start.items()}
        for i in idx:
            p = plays[i]
            if 'substitution' in (p.get('type', {}).get('text') or '').lower():
                ids = [x['athlete']['id'] for x in p.get('participants') or [] if 'athlete' in x]
                if len(ids) >= 2 and ids[0] in team_of:
                    t = team_of[ids[0]]
                    cur.setdefault(t, set()).discard(ids[1])
                    cur[t].add(ids[0])
            on_court[i] = {t: set(v) for t, v in cur.items()}
    return on_court, name, team_of


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--out', required=True)
    ap.add_argument('--through')
    a = ap.parse_args()
    games = json.load(open('data/tempo_games.json'))
    ids = sorted(gid for gid, g in games.items() if len(g.get('tts', {})) == 2
                 and (a.through is None or g['date'] <= a.through))
    on = defaultdict(lambda: [0.0, 0])          # (team, player id) -> [sum, n] while on the floor
    team = defaultdict(lambda: [0.0, 0])
    mins = defaultdict(lambda: [0.0, 0])
    names, bad = {}, 0
    for gid in ids:
        s = pbp.summary(gid)
        court, name, team_of = lineups(s)
        names.update(name)
        for t in s['boxscore']['players']:
            ab = t['team']['abbreviation']
            st = t['statistics'][0]
            for x in st['athletes']:
                v = dict(zip(st['names'], x.get('stats') or []))
                if v.get('MIN') not in (None, '', '0', '--') and not x.get('didNotPlay'):
                    m = mins[(ab, x['athlete']['id'])]
                    m[0] += float(v['MIN'])
                    m[1] += 1
        for t, tts, group, lead, i in pbp.possessions(s, index=True):
            five = (court[i] or {}).get(t, set())
            if len(five) != 5:
                bad += 1
            team[t][0] += tts
            team[t][1] += 1
            for aid in five:
                c = on[(t, aid)]
                c[0] += tts
                c[1] += 1
    out = {}
    for (t, aid), (sm, n) in on.items():
        ts, tn = team[t]
        off_n = tn - n
        row = out.setdefault(t, {'_team': [round(ts / tn, 2), tn], 'players': {}})
        mm = mins.get((t, aid), [0.0, 0])
        row['players'][names.get(aid, aid)] = {
            'onoff': [round(sm / n, 2), n, round((ts - sm) / off_n, 2) if off_n else None, off_n],
            'mpg': round(mm[0] / mm[1], 1) if mm[1] else None, 'gp': mm[1]}
    json.dump(out, open(a.out, 'w'), indent=1)
    tot = sum(v[1] for v in team.values())
    print(f'{len(ids)} games, {tot} possessions; {bad} ({bad / max(1, tot):.1%}) without a clean five on the floor')


if __name__ == '__main__':
    main()
