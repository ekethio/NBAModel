"""Priors Board ref/site document: the website's opponent-adjusted ratings (Ratings tab), as a reference.

  python boards/site_ratings.py --out site_ratings.json

Reads data/nba_stats.json. For each team and window (season, last 14, last 7): adjusted ORTG, DRTG and net,
raw pace and games.
"""
import argparse
import json

ABBR = {
    'Atlanta Hawks': 'ATL', 'Boston Celtics': 'BOS', 'Brooklyn Nets': 'BKN', 'Charlotte Hornets': 'CHA',
    'Chicago Bulls': 'CHI', 'Cleveland Cavaliers': 'CLE', 'Dallas Mavericks': 'DAL', 'Denver Nuggets': 'DEN',
    'Detroit Pistons': 'DET', 'Golden State Warriors': 'GS', 'Houston Rockets': 'HOU', 'Indiana Pacers': 'IND',
    'LA Clippers': 'LAC', 'Los Angeles Lakers': 'LAL', 'Memphis Grizzlies': 'MEM', 'Miami Heat': 'MIA',
    'Milwaukee Bucks': 'MIL', 'Minnesota Timberwolves': 'MIN', 'New Orleans Pelicans': 'NO',
    'New York Knicks': 'NY', 'Oklahoma City Thunder': 'OKC', 'Orlando Magic': 'ORL', 'Philadelphia 76ers': 'PHI',
    'Phoenix Suns': 'PHX', 'Portland Trail Blazers': 'POR', 'Sacramento Kings': 'SAC', 'San Antonio Spurs': 'SA',
    'Toronto Raptors': 'TOR', 'Utah Jazz': 'UTAH', 'Washington Wizards': 'WSH',
}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--out', required=True)
    a = ap.parse_args()
    s = json.load(open('data/nba_stats.json'))
    teams = {}
    for name, r in s['ratings'].items():
        teams[ABBR[name]] = {w: {'o': v['adj_ortg'], 'd': v['adj_drtg'], 'n': v['adj_net'], 'p': v['pace'], 'g': v['games']}
                             for w, v in r.items() if w in ('season', 'l14', 'l7')}
    doc = {'source': 'NBA site Ratings tab (SOS-adjusted)', 'stats_updated': s['updatedAt'],
           'league': s.get('league_avg', {}), 'teams': teams}
    json.dump(doc, open(a.out, 'w'), indent=1)
    print(f"{len(teams)} teams, stats updated {s['updatedAt']}")


if __name__ == '__main__':
    main()
