"""Priors Board slate/next document: a day's games with ESPN lines, tip times, back-to-backs and injury lists.

  python boards/slate.py --out slate_next.json [--date YYYY-MM-DD]

Players are listed with their average minutes this season (from the box scores of the games in
data/tempo_games.json, cached in boards/.cache). Injury rating adjustments ("inj") start at zero; they are
set on the board.
"""
import argparse
import json
import os
import sys
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import pbp  # noqa: E402

ET = ZoneInfo('America/New_York')
ENV = {'b2b': 1.75, 'ee': 0, 'hca': 1, 'ot': 0.6, 'pe': 0}


def home_spread(det, home, away):
    det = (det or '').strip()
    if det.upper() in ('EVEN', 'PK', 'PICK'):
        return 0.0
    parts = det.rsplit(' ', 1)
    if len(parts) != 2:
        return None
    try:
        v = abs(float(parts[1]))
    except ValueError:
        return None
    return -v if parts[0] == home else v if parts[0] == away else None


def avg_minutes():
    games = json.load(open('data/tempo_games.json'))
    tot = {}
    for gid, g in games.items():
        if len(g.get('tts', {})) != 2:
            continue
        for aid, (_, m) in pbp.minutes(pbp.summary(gid)).items():
            t = tot.setdefault(aid, [0.0, 0])
            t[0] += m
            t[1] += 1
    return {aid: s / n for aid, (s, n) in tot.items()}


def out_text(team, injuries, mins):
    groups = {'out': [], 'questionable': []}
    for i in injuries:
        st = (i.get('status') or '').lower()
        key = 'out' if st == 'out' else 'questionable' if st in ('day-to-day', 'questionable', 'doubtful') else None
        if key is None:
            continue
        a = i['athlete']
        m = mins.get(a['id'])
        groups[key].append(a['displayName'] + (f' {round(m)}m' if m else ''))
    parts = [f"out: {', '.join(groups['out'])}"] if groups['out'] else []
    if groups['questionable']:
        parts.append(f"questionable {', '.join(groups['questionable'])}")
    return f"{team} {' · '.join(parts)}" if parts else ''


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--out', required=True)
    ap.add_argument('--date')
    a = ap.parse_args()
    day = date.fromisoformat(a.date) if a.date else datetime.now(ET).date()
    sb = pbp.get(f"{pbp.BASE}/scoreboard?dates={day:%Y%m%d}")
    prev = pbp.get(f"{pbp.BASE}/scoreboard?dates={day - timedelta(days=1):%Y%m%d}")
    played = {c['team']['abbreviation'] for e in prev.get('events', []) for c in e['competitions'][0]['competitors']}
    mins = avg_minutes()
    out = []
    for e in sb.get('events', []):
        if e['status']['type']['state'] != 'pre':
            continue
        comp = e['competitions'][0]
        side = {c['homeAway']: c['team']['abbreviation'] for c in comp['competitors']}
        home, away = side['home'], side['away']
        odds = (comp.get('odds') or [{}])[0]
        s = pbp.summary(e['id'], final=False)
        inj = {x['team']['abbreviation']: x.get('injuries', []) for x in s.get('injuries', [])}
        tip = datetime.fromisoformat(e['date'].replace('Z', '+00:00')).astimezone(ET)
        out.append({
            'away': away, 'home': home,
            'b2b': {'away': away in played, 'home': home in played},
            'home_line': home_spread(odds.get('details'), home, away),
            'inj': {'away': {'d': 0, 'o': 0, 'p': 0}, 'home': {'d': 0, 'o': 0, 'p': 0}},
            'out_away': out_text(away, inj.get(away, []), mins),
            'out_home': out_text(home, inj.get(home, []), mins),
            'spread_text': odds.get('details') or '',
            'time': tip.strftime('%a %-I:%M %p'),
            'total': odds.get('overUnder'),
        })
    now = datetime.now(ET)
    doc = {'date': day.isoformat(), 'env': ENV, 'games': out,
           'label': f"{day:%a %b} {day.day} · {len(out)} game{'s' if len(out) != 1 else ''}",
           'updated': f"{now:%b} {now.day} {now:%-I:%M %p} ET"}
    json.dump(doc, open(a.out, 'w'), indent=1)
    print(doc['label'])


if __name__ == '__main__':
    main()
