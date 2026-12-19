"""Letdown fade: bet against a team in a letdown spot.

Spots (only games already played count; ratings are season-to-date average point margin, 8+ games):
  - close-win letdown: an above-average team (rating > 0) whose last game was a win by 3 or less, or in
    overtime, over a team ranked in the top 10 at the time;
  - home back-to-back: a clearly good team (rating at least 0.5 standard deviations above average) on the
    second night of a back-to-back, playing at home.
Bad teams in the same spots have been about break-even: good teams are the effort-sensitive ones.
Tested against closing spreads, fading these went 39-28 (2018-19), 114-82 (2021-24) and 97-72 (2024-26) for
the stricter version; relaxing \"good\" on the close-win spot kept about 61% (122-78 across the same seasons).
"""
import statistics
from collections import defaultdict
from datetime import date

MIN_GAMES = 10


def ratings(marg):
    return {t: sum(v) / len(v) for t, v in marg.items() if len(v) >= 8}


def state(items):
    """items: finished games as (game id, game) sorted by tip; each game has date, home, away, home_score,
    away_score and optionally periods. Returns (margins by team, last game by team)."""
    marg, last = defaultdict(list), {}
    for _, g in items:
        rt = ratings(marg)
        ranked = sorted(rt, key=lambda t: -rt[t]) if len(rt) >= 20 else []
        for t, o, sd in ((g['home'], g['away'], 1), (g['away'], g['home'], -1)):
            m = sd * (g['home_score'] - g['away_score'])
            last[t] = {'date': date.fromisoformat(g['date']), 'm': m, 'opp': o,
                       'opp_rank': ranked.index(o) + 1 if o in ranked else None,
                       'ot': (g.get('periods') or 4) > 4}
        for t, sd in ((g['home'], 1), (g['away'], -1)):
            marg[t].append(sd * (g['home_score'] - g['away_score']))
    return marg, last


def spot(team, home, day, marg, last):
    """The letdown spot a team is in for a game on `day`, or None."""
    rt = ratings(marg)
    if len(rt) < 20 or team not in rt or len(marg[team]) < MIN_GAMES or team not in last:
        return None
    sd = statistics.pstdev(rt.values())
    q = rt[team] / sd if sd else 0.0
    lg = last[team]
    if q > 0 and lg['m'] > 0 and (lg['m'] <= 3 or lg['ot']) and lg['opp_rank'] and lg['opp_rank'] <= 10:
        return f"close win over {lg['opp']} (#{lg['opp_rank']})"
    if q >= 0.5 and home and (day - lg['date']).days == 1:
        return 'home back-to-back'
    return None
