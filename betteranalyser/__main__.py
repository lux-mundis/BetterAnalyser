"""Command line interface.

    py -m betteranalyser football --leagues E0 D1 --seasons 2019-2025
    py -m betteranalyser nhl --seasons 2022-2025 --stats
    py -m betteranalyser update              (everything, then writes public/index.html)
    py -m betteranalyser status
    py -m betteranalyser export football data/football.csv
"""
from __future__ import annotations

import argparse
import csv
import sys
import urllib.error
from pathlib import Path

from . import analyse, db, football_data, nhl, site, upcoming


def parse_seasons(values: list[str]) -> list[int]:
    seasons: list[int] = []
    for v in values:
        if "-" in v:
            a, b = (int(x) for x in v.split("-", 1))
            seasons.extend(range(a, b + 1))
        else:
            seasons.append(int(v))
    return sorted(set(seasons))


def cmd_football(args) -> None:
    conn = db.connect()
    leagues = args.leagues or ["E0", "D1", "I1", "SP1", "F1"]
    for league in leagues:
        if league not in football_data.LEAGUES:
            print(f"Unknown league {league}. Known: {', '.join(football_data.LEAGUES)}")
            continue
        for season in parse_seasons(args.seasons):
            try:
                n = football_data.collect(conn, league, season)
                print(f"{league} {season}/{season + 1}: {n} matches")
            except urllib.error.HTTPError as e:
                print(f"{league} {season}/{season + 1}: not available ({e.code})")


def cmd_nhl(args) -> None:
    conn = db.connect()
    for season in parse_seasons(args.seasons):
        n = nhl.collect(conn, season, with_stats=args.stats,
                        progress=print if args.verbose else (lambda *_: None))
        print(f"NHL {season}/{season + 1}: {n} games")


def cmd_status(_args) -> None:
    conn = db.connect()
    rows = conn.execute(
        "SELECT sport, league, season, COUNT(*), MIN(date), MAX(date) FROM matches "
        "GROUP BY sport, league, season ORDER BY sport, league, season").fetchall()
    if not rows:
        print("Database is empty.")
        return
    print(f"{'sport':9} {'league':6} {'season':9} {'games':>6}  first       last")
    for sport, league, season, n, first, last in rows:
        print(f"{sport:9} {league:6} {season}/{(season + 1) % 100:02d}  {n:>6}  {first}  {last}")
    n_odds = conn.execute("SELECT COUNT(*) FROM odds").fetchone()[0]
    print(f"\nodds rows: {n_odds}   database: {db.DB_PATH}")


def cmd_export(args) -> None:
    """Flat CSV, one row per match, with Pinnacle and market-average closing 1X2 odds."""
    conn = db.connect()
    sql = """
    SELECT m.match_id, m.league, m.season, m.date, m.home, m.away, m.home_score, m.away_score,
           m.result, m.decided_in, m.stats,
           MAX(CASE WHEN o.bookmaker='pinnacle'   AND o.selection='H' THEN o.price END) AS psc_h,
           MAX(CASE WHEN o.bookmaker='pinnacle'   AND o.selection='D' THEN o.price END) AS psc_d,
           MAX(CASE WHEN o.bookmaker='pinnacle'   AND o.selection='A' THEN o.price END) AS psc_a,
           MAX(CASE WHEN o.bookmaker='market_avg' AND o.selection='H' THEN o.price END) AS avgc_h,
           MAX(CASE WHEN o.bookmaker='market_avg' AND o.selection='D' THEN o.price END) AS avgc_d,
           MAX(CASE WHEN o.bookmaker='market_avg' AND o.selection='A' THEN o.price END) AS avgc_a
    FROM matches m
    LEFT JOIN odds o ON o.match_id = m.match_id AND o.market='1x2' AND o.is_closing=1
    WHERE m.sport = ?
    GROUP BY m.match_id ORDER BY m.date
    """
    cur = conn.execute(sql, (args.sport,))
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow([d[0] for d in cur.description])
        n = 0
        for row in cur:
            w.writerow(row)
            n += 1
    print(f"Wrote {n} rows to {out}")


def cmd_update(args) -> None:
    """Collect new data, predict, grade, backtest and rebuild the website."""
    conn = db.connect()
    this = football_data.current_season()
    for league in analyse.FOOTBALL_LEAGUES:
        for season in range(this - 5, this + 1):
            try:
                football_data.collect(conn, league, season)
            except urllib.error.HTTPError as e:     # a new season's file appears late
                if season != this:
                    raise
                print(f"{league} {season}: not available yet ({e.code})")
    for season in range(nhl.current_season() - 4, nhl.current_season() + 1):
        nhl.collect(conn, season, progress=lambda *_: None)
    hockey_fixtures, names = upcoming.nhl_fixtures()
    predictions = upcoming.predict(conn, upcoming.football_fixtures() + hockey_fixtures)
    log = upcoming.update_history(conn, predictions)
    results = {sport: analyse.summarise(analyse.backtest(db.DB_PATH, sport, 2024, this), sport)
               for sport in ("football", "hockey")}
    page = site.build(Path(args.out), predictions, names, log, results["football"],
                      results["hockey"], upcoming.now())
    print(f"{len(predictions)} upcoming matches, {len(log)} logged predictions, wrote {page}")


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(prog="betteranalyser",
                                description="Collect historical football & hockey data.")
    sub = p.add_subparsers(dest="cmd", required=True)

    f = sub.add_parser("football", help="football-data.co.uk results, stats and odds")
    f.add_argument("--leagues", nargs="+", help="league codes, e.g. E0 D1 (default: top 5)")
    f.add_argument("--seasons", nargs="+", default=[f"2019-{football_data.current_season()}"],
                   help="start years or ranges, e.g. 2019-2025 (default: 2019 to now)")
    f.set_defaults(func=cmd_football)

    h = sub.add_parser("nhl", help="NHL results from api-web.nhle.com")
    h.add_argument("--seasons", nargs="+", default=[f"2021-{nhl.current_season()}"])
    h.add_argument("--stats", action="store_true",
                   help="also fetch team game stats (1 extra request per game)")
    h.add_argument("-v", "--verbose", action="store_true")
    h.set_defaults(func=cmd_nhl)

    u = sub.add_parser("update", help="collect, analyse and rebuild the website")
    u.add_argument("--out", default="public")
    u.set_defaults(func=cmd_update)

    s = sub.add_parser("status", help="show what is in the database")
    s.set_defaults(func=cmd_status)

    e = sub.add_parser("export", help="export matches + closing odds to CSV")
    e.add_argument("sport", choices=["football", "hockey"])
    e.add_argument("out")
    e.set_defaults(func=cmd_export)

    args = p.parse_args(argv)
    args.func(args)


if __name__ == "__main__":
    sys.exit(main())
