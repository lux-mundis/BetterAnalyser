"""Upcoming fixtures, predictions for them, and the log that grades those predictions."""
from __future__ import annotations

import csv
import io
import sqlite3
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import analyse, nhl
from .football_data import LEAGUES, _num, _parse_date, current_season
from .net import fetch

FIXTURES_URL = "https://www.football-data.co.uk/fixtures.csv"
HISTORY = Path(__file__).resolve().parent.parent / "history" / "predictions.csv"
FIELDS = ["key", "sport", "league", "start", "made_at", "home", "away", "p_home", "p_draw",
          "p_away", "p_over25", "p_btts", "p_corners95", "p_cards35", "exp_home", "exp_away",
          "book_home", "book_draw", "book_away", "book_over25",
          "home_score", "away_score", "result", "corners", "yellows"]


def now() -> datetime:
    return datetime.now(timezone.utc).replace(microsecond=0)


def football_fixtures() -> list[dict]:
    text = fetch(FIXTURES_URL, max_age=3 * 3600).decode("utf-8-sig", errors="replace")
    out = []
    for r in csv.DictReader(io.StringIO(text)):
        if r.get("Div") not in analyse.FOOTBALL_LEAGUES or not r.get("Date"):
            continue
        # Times are UK local. Read as UTC they are right in winter and an hour late in
        # summer, so summer kick-offs are moved back to avoid logging a started match.
        start = datetime.fromisoformat(f"{_parse_date(r['Date'])}T{r.get('Time') or '12:00'}")
        start = start.replace(tzinfo=timezone.utc)
        if _is_bst(start):
            start -= timedelta(hours=1)
        book = analyse.fair([_num(r.get(f"Avg{s}")) for s in "HDA"])
        over = analyse.fair([_num(r.get("Avg>2.5")), _num(r.get("Avg<2.5"))])
        season = current_season()
        out.append({"key": f"{r['Div']}:{season}:{r['HomeTeam'].strip()}:{r['AwayTeam'].strip()}",
                    "sport": "football", "league": r["Div"], "start": start, "season": season,
                    "home": r["HomeTeam"].strip(), "away": r["AwayTeam"].strip(),
                    "referee": (r.get("Referee") or "").strip() or None,
                    "book": book, "book_over": over[0] if over else None})
    return out


def _is_bst(d: datetime) -> bool:
    def last_sunday(month):
        x = datetime(d.year, month, 31, 1, tzinfo=timezone.utc)
        return x - timedelta(days=(x.weekday() + 1) % 7)
    return last_sunday(3) <= d < last_sunday(10)


def nhl_fixtures(days: int = 4) -> tuple[list[dict], dict]:
    week = nhl._get(f"schedule/{now().date().isoformat()}", max_age=1800)
    out, names = [], {}
    for day in week.get("gameWeek", []):
        for g in day.get("games", []):
            for t in (g["homeTeam"], g["awayTeam"]):
                place = t.get("placeName", {}).get("default", "")
                names[t["abbrev"]] = f"{place} {t.get('commonName', {}).get('default', '')}".strip()
            start = datetime.fromisoformat(g["startTimeUTC"].replace("Z", "+00:00"))
            if g.get("gameType") in nhl.GAME_TYPES and g.get("gameState") in ("FUT", "PRE") \
                    and start < now() + timedelta(days=days):
                out.append({"key": f"nhl:{g['id']}", "sport": "hockey", "league": "NHL",
                            "start": start, "season": int(str(g["season"])[:4]),
                            "home": g["homeTeam"]["abbrev"], "away": g["awayTeam"]["abbrev"],
                            "referee": None, "book": None, "book_over": None})
    return out, names


def predict(conn: sqlite3.Connection, fixtures: list[dict]) -> list[dict]:
    by_league = defaultdict(list)
    for f in fixtures:
        if f["start"] > now():
            by_league[f["league"]].append(f)
    out = []
    for league, fx in by_league.items():
        model = analyse.LeagueModel(analyse.load(conn, league), fx[0]["sport"])
        model.fit(now().date().toordinal(), fx[0]["season"])
        for f in fx:
            out.append({**f, "p": model.predict(f["home"], f["away"], f["referee"])})
    return sorted(out, key=lambda f: (f["start"], f["league"], f["home"]))


def _r(x):
    return "" if x is None else f"{x:.4f}"


def read_history() -> dict[str, dict]:
    if not HISTORY.exists():
        return {}
    with HISTORY.open(encoding="utf-8", newline="") as f:
        return {r["key"]: r for r in csv.DictReader(f)}


def update_history(conn: sqlite3.Connection, predictions: list[dict]) -> list[dict]:
    """Save the latest pre-match prediction, then fill in results for finished matches."""
    log = read_history()
    for f in predictions:                   # only matches that have not started get here
        p, b = f["p"], f["book"] or [None] * 3
        hockey = f["sport"] == "hockey"
        log[f["key"]] = dict(zip(FIELDS, [
            f["key"], f["sport"], f["league"], f["start"].isoformat(), now().isoformat(),
            f["home"], f["away"], _r(p["win"] if hockey else p["H"]),
            "" if hockey else _r(p["D"]), _r(1 - p["win"] if hockey else p["A"]),
            _r(p.get("over2.5")), "" if hockey else _r(p["btts"]), _r(p.get("corners9.5")),
            _r(p.get("cards3.5")), _r(p["lh"]), _r(p["la"]), *map(_r, b), _r(f["book_over"]),
            "", "", "", "", ""]))
    for key, r in log.items():
        if r["result"]:
            continue
        if r["sport"] == "hockey":
            where, args = "match_id=?", (key,)
        else:
            league, season, home, away = key.split(":")
            where, args = "league=? AND season=? AND home=? AND away=?", (league, season, home, away)
        m = conn.execute(
            "SELECT home_score, away_score, result, "
            "json_extract(stats,'$.home_corners')+json_extract(stats,'$.away_corners'), "
            "json_extract(stats,'$.home_yellow')+json_extract(stats,'$.away_yellow') "
            f"FROM matches WHERE {where} AND result IS NOT NULL", args).fetchone()
        if m:
            r.update(zip(FIELDS[-5:], ("" if v is None else str(v) for v in m)))
    rows = sorted(log.values(), key=lambda r: (r["start"], r["key"]))
    HISTORY.parent.mkdir(exist_ok=True)
    with HISTORY.open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, FIELDS, lineterminator="\n")
        w.writeheader()
        w.writerows(rows)
    return rows


def league_name(code: str) -> str:
    return LEAGUES.get(code, code)
