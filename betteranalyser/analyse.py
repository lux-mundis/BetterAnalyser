"""Walk-forward backtest and predictions for upcoming matches."""
from __future__ import annotations

import json
import math
import sqlite3
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor
from datetime import date

from .model import Ratings, fit, goal_markets, prob_over

FOOTBALL_LEAGUES = ["E0", "E1", "SP1", "D1", "I1", "F1", "N1", "P1"]
WINDOW = 1100           # days of history used for each fit
EDGE = 0.05             # simulated bets need at least this expected value

# Chosen on 2023/24 only; reported results start in 2024/25.
PARAMS = {
    "football": {"half_life": 300, "prior": 4, "rho": -0.08, "sot_weight": 0.5},
    "hockey": {"half_life": 300, "prior": 60, "rho": 0.0, "sot_weight": 0.0},
}
CORNERS = {"half_life": 300, "prior": 40}
CARDS = {"half_life": 300, "prior": 20}


def day_number(iso: str) -> int:
    return date.fromisoformat(iso[:10]).toordinal()


def load(conn: sqlite3.Connection, league: str) -> list[dict]:
    odds: dict = defaultdict(dict)
    for mid, bk, market, sel, closing, price in conn.execute(
            "SELECT o.match_id, bookmaker, market, selection, is_closing, price FROM odds o "
            "JOIN matches m USING (match_id) WHERE m.league=? "
            "AND bookmaker IN ('market_avg','market_max')", (league,)):
        odds[mid][(bk[7:], sel, closing)] = price
    out = []
    for r in conn.execute(
            "SELECT match_id, season, date, home, away, home_score, away_score, decided_in, stats "
            "FROM matches WHERE league=? AND home_score IS NOT NULL ORDER BY date, match_id",
            (league,)):
        mid, season, d, home, away, hs, as_, decided, stats = r
        if decided in ("OT", "SO"):         # model the 60-minute score
            hs, as_ = min(hs, as_), min(hs, as_)
        out.append({"id": mid, "season": season, "day": day_number(d), "date": d, "home": home,
                    "away": away, "hs": hs, "as": as_, "decided": decided,
                    "final": "H" if r[5] > r[6] else "A" if r[5] < r[6] else "D",
                    "s": json.loads(stats), "odds": odds.get(mid, {})})
    return out


class LeagueModel:
    """All fitted ratings for one league on one day."""

    def __init__(self, matches: list[dict], sport: str):
        self.sport, self.matches, self.p = sport, matches, PARAMS[sport]
        self.lines = (2.5,) if sport == "football" else (5.5, 6.5)
        self.teams_by_season = defaultdict(set)
        for m in matches:
            self.teams_by_season[m["season"]] |= {m["home"], m["away"]}
        self.goals = self.sot = self.corners = self.cards = None

    def _rows(self, day, home_key, away_key):
        lo = day - WINDOW
        return [(m["day"], m["home"], m["away"], m["s"][home_key], m["s"][away_key],
                 m["s"].get("referee")) for m in self.matches
                if lo <= m["day"] < day and m["s"].get(home_key) is not None
                and m["s"].get(away_key) is not None]

    def fit(self, day: int, season: int, extra: bool = True) -> None:
        p = self.p
        rows = [(m["day"], m["home"], m["away"], m["hs"], m["as"], None)
                for m in self.matches if day - WINDOW <= m["day"] < day]
        before = self.teams_by_season.get(season - 1)
        promoted = frozenset(self.teams_by_season[season] - before) if before else frozenset()
        kw = dict(half_life=p["half_life"], promoted=promoted,
                  promoted_factor=0.85 if self.sport == "football" else 1.0)
        self.goals = fit(rows, day, prior=p["prior"], start=self.goals, **kw)
        if self.sport == "football" and p["sot_weight"]:
            self.sot = fit(self._rows(day, "home_shots_on_target", "away_shots_on_target"), day,
                           prior=p["prior"] * 3, start=self.sot, **kw)
        if self.sport == "football" and extra:
            self.corners = fit(self._rows(day, "home_corners", "away_corners"), day,
                               start=self.corners, **CORNERS)
            self.cards = fit(self._rows(day, "home_yellow", "away_yellow"), day,
                             referees=True, start=self.cards, **CARDS)

    def predict(self, home: str, away: str, referee: str | None = None) -> dict:
        lh, la = self.goals.expect(home, away)
        w = self.p["sot_weight"]
        if self.sot and w and self.sot.home_avg:
            sh, sa = self.sot.expect(home, away)
            sh *= self.goals.home_avg / self.sot.home_avg
            sa *= self.goals.away_avg / self.sot.away_avg
            lh, la = lh ** (1 - w) * sh ** w, la ** (1 - w) * sa ** w
        out = goal_markets(lh, la, self.p["rho"], self.lines)
        out["lh"], out["la"] = lh, la
        if self.sport == "hockey":          # overtime is close to a coin flip
            out["win"] = out["H"] + out["D"] * (0.5 + 0.25 * (lh - la) / (lh + la))
        if self.corners and self.corners.home_avg:
            c = sum(self.corners.expect(home, away))
            out["corners"] = c
            out["corners9.5"] = prob_over(c, self.corners.dispersion, 9.5)
        if self.cards and self.cards.home_avg:
            c = sum(self.cards.expect(home, away, referee))
            out["cards"] = c
            for line in (3.5, 4.5):
                out[f"cards{line}"] = prob_over(c, self.cards.dispersion, line)
        return out


def fair(prices: list[float | None]) -> list[float] | None:
    """Bookmaker probabilities with the margin removed proportionally."""
    if not all(prices):
        return None
    inv = [1 / p for p in prices]
    return [x / sum(inv) for x in inv]


def _backtest_league(job) -> list[dict]:
    db_path, league, sport, first, last, extra, params = job
    if params:
        PARAMS[sport].update(params)
    conn = sqlite3.connect(db_path)
    matches = load(conn, league)
    conn.close()
    model = LeagueModel(matches, sport)
    out, fitted = [], None
    for m in matches:
        if not first <= m["season"] <= last:
            continue
        week = m["day"] // 7 * 7            # refit weekly, on data from before that week
        if week != fitted:
            model.fit(week, m["season"], extra)
            fitted = week
        out.append({**m, "league": league, "p": model.predict(m["home"], m["away"],
                                                              m["s"].get("referee"))})
    return out


def backtest(db_path, sport: str, first: int, last: int, *, extra=True, params=None) -> list[dict]:
    leagues = FOOTBALL_LEAGUES if sport == "football" else ["NHL"]
    jobs = [(str(db_path), lg, sport, first, last, extra, params) for lg in leagues]
    if len(jobs) == 1:
        return _backtest_league(jobs[0])
    with ProcessPoolExecutor(max_workers=4) as ex:
        return [m for part in ex.map(_backtest_league, jobs) for m in part]


def _logloss(ps: list[float]) -> float:
    return -sum(math.log(max(p, 1e-9)) for p in ps) / len(ps)


def _binary(rows: list[tuple[float, bool]]) -> dict:
    """Model quality on a yes/no market, against always quoting the overall average rate."""
    base = sum(y for _, y in rows) / len(rows)
    return {"n": len(rows), "model": _logloss([p if y else 1 - p for p, y in rows]),
            "baseline": _logloss([base if y else 1 - base for _, y in rows]),
            "hit": sum((p > 0.5) == y for p, y in rows) / len(rows)}


def summarise(rows: list[dict], sport: str) -> dict:
    res: dict = {"matches": len(rows), "from": min(m["date"] for m in rows),
                 "to": max(m["date"] for m in rows), "markets": {}}
    mk = res["markets"]
    if sport == "hockey":
        mk["Winner incl. overtime"] = _binary([(m["p"]["win"], m["final"] == "H") for m in rows])
        for line in (5.5, 6.5):             # settled on the full score, incl. the overtime goal
            mk[f"Over {line} goals"] = _binary(
                [(nhl_over(m["p"], line),
                  m["hs"] + m["as"] + (m["decided"] in ("OT", "SO")) > line) for m in rows])
        return res

    def outcome(m):
        return "H" if m["hs"] > m["as"] else "A" if m["hs"] < m["as"] else "D"

    three, two = [], []
    for m in rows:
        f = fair([m["odds"].get(("avg", s, 1)) or m["odds"].get(("avg", s, 0)) for s in "HDA"])
        if f:
            three.append((m["p"][outcome(m)], f["HDA".index(outcome(m))],
                          max("HDA", key=lambda s: m["p"][s]) == outcome(m),
                          max(range(3), key=lambda i: f[i]) == "HDA".index(outcome(m))))
        g = fair([m["odds"].get(("avg", s, 1)) or m["odds"].get(("avg", s, 0))
                  for s in ("over", "under")])
        if g:
            y = m["hs"] + m["as"] > 2.5
            two.append((m["p"]["over2.5"], g[0], y))
    freq = [sum(outcome(m) == s for m in rows) / len(rows) for s in "HDA"]
    mk["Match result"] = {
        "n": len(three), "model": _logloss([t[0] for t in three]),
        "bookmaker": _logloss([t[1] for t in three]),
        "baseline": -sum(f * math.log(f) for f in freq),
        "hit": sum(t[2] for t in three) / len(three),
        "bookmaker_hit": sum(t[3] for t in three) / len(three)}
    mk["Over 2.5 goals"] = _binary([(p, y) for p, _, y in two])
    b = _binary([(q, y) for _, q, y in two])
    mk["Over 2.5 goals"].update(bookmaker=b["model"], bookmaker_hit=b["hit"])
    mk["Both teams to score"] = _binary(
        [(m["p"]["btts"], m["hs"] > 0 and m["as"] > 0) for m in rows])
    for name, key, stat, line in (("Over 9.5 corners", "corners9.5", "corners", 9.5),
                                  ("Over 3.5 yellow cards", "cards3.5", "yellow", 3.5)):
        got = [(m["p"][key], m["s"][f"home_{stat}"] + m["s"][f"away_{stat}"] > line)
               for m in rows if key in m["p"] and m["s"].get(f"home_{stat}") is not None
               and m["s"].get(f"away_{stat}") is not None]
        if got:
            mk[name] = _binary(got)

    # One unit on everything the model calls value, at prices available before the match.
    res["bets"] = {}
    for label, book in (("average price", "avg"), ("best price", "max")):
        n = profit = 0
        by_season: dict = defaultdict(lambda: [0, 0.0])
        for m in rows:
            for sel, p, won in (*((s, m["p"][s], outcome(m) == s) for s in "HDA"),
                                ("over", m["p"]["over2.5"], m["hs"] + m["as"] > 2.5),
                                ("under", 1 - m["p"]["over2.5"], m["hs"] + m["as"] < 2.5)):
                price = m["odds"].get((book, sel, 0))
                if price and p * price > 1 + EDGE:
                    gain = price - 1 if won else -1
                    n += 1
                    profit += gain
                    by_season[m["season"]][0] += 1
                    by_season[m["season"]][1] += gain
        res["bets"][label] = {"n": n, "profit": profit, "roi": profit / n if n else 0,
                              "seasons": {s: v for s, v in sorted(by_season.items())}}
    return res


def nhl_over(p: dict, line: float) -> float:
    """Over on the final score: an overtime game adds one goal, so a level 60-minute
    score just under the line goes over."""
    from .model import poisson
    k = math.floor(line)
    extra = 0.0
    if k % 2 == 0:                          # e.g. 3-3 plus the winner is 7, over 6.5
        half = k // 2
        extra = poisson(p["lh"])[half] * poisson(p["la"])[half]
    return p[f"over{line}"] + extra
