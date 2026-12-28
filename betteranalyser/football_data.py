"""Collector for football-data.co.uk CSVs: results, match stats and bookmaker odds
(including closing odds from 2019/20 onwards) for the main European leagues."""
from __future__ import annotations

import csv
import io
import re
import sqlite3
from datetime import date, datetime

from . import db
from .net import fetch

BASE_URL = "https://www.football-data.co.uk/mmz4281/{code}/{league}.csv"

LEAGUES = {
    "E0": "England Premier League", "E1": "England Championship", "E2": "England League One",
    "E3": "England League Two", "EC": "England National League",
    "SC0": "Scotland Premiership", "SC1": "Scotland Championship",
    "D1": "Germany Bundesliga", "D2": "Germany 2. Bundesliga",
    "I1": "Italy Serie A", "I2": "Italy Serie B",
    "SP1": "Spain La Liga", "SP2": "Spain Segunda",
    "F1": "France Ligue 1", "F2": "France Ligue 2",
    "N1": "Netherlands Eredivisie", "B1": "Belgium Pro League", "P1": "Portugal Liga",
    "T1": "Turkey Super Lig", "G1": "Greece Super League",
}

BOOKMAKERS = {
    "B365": "bet365", "BW": "bwin", "IW": "interwetten", "PS": "pinnacle", "P": "pinnacle",
    "WH": "william_hill", "VC": "vc_bet", "BF": "betfair_sportsbook", "BFD": "betfred",
    "PP": "paddy_power", "SKB": "sky_bet", "BFE": "betfair_exchange",
    "1XB": "1xbet", "LB": "ladbrokes", "SJ": "stan_james", "GB": "gamebookers",
    "BS": "blue_square", "SB": "sportingbet", "SO": "sporting_odds", "BV": "betvictor",
    "CL": "coral", "BMGM": "betmgm",
    "Max": "market_max", "Avg": "market_avg", "BbMx": "market_max", "BbAv": "market_avg",
}
_BK = "|".join(sorted((re.escape(k) for k in BOOKMAKERS), key=len, reverse=True))
RE_1X2 = re.compile(rf"^({_BK})(C?)([HDA])$")
RE_OU = re.compile(rf"^({_BK})(C?)([<>])2\.5$")

STAT_COLUMNS = {
    "HTHG": "ht_home_goals", "HTAG": "ht_away_goals", "HS": "home_shots", "AS": "away_shots",
    "HST": "home_shots_on_target", "AST": "away_shots_on_target", "HF": "home_fouls",
    "AF": "away_fouls", "HC": "home_corners", "AC": "away_corners", "HY": "home_yellow",
    "AY": "away_yellow", "HR": "home_red", "AR": "away_red",
    "HxG": "home_xg", "AxG": "away_xg",
}


def season_code(start_year: int) -> str:
    """2024 -> '2425'"""
    return f"{start_year % 100:02d}{(start_year + 1) % 100:02d}"


def current_season() -> int:
    today = date.today()
    return today.year if today.month >= 7 else today.year - 1


def _parse_date(s: str) -> str:
    for fmt in ("%d/%m/%Y", "%d/%m/%y"):
        try:
            return datetime.strptime(s.strip(), fmt).date().isoformat()
        except ValueError:
            pass
    raise ValueError(f"Unrecognised date: {s!r}")


def _num(v: str | None, cast=float):
    if v is None or v.strip() == "":
        return None
    try:
        return cast(float(v))
    except ValueError:
        return None


def _odds_columns(header: list[str]) -> list[tuple[str, str, str, str, int]]:
    """Map CSV columns to (column, bookmaker, market, selection, is_closing)."""
    out = []
    for col in header:
        if m := RE_1X2.match(col):
            out.append((col, BOOKMAKERS[m[1]], "1x2", m[3], int(m[2] == "C")))
        elif m := RE_OU.match(col):
            out.append((col, BOOKMAKERS[m[1]], "ou2.5", "over" if m[3] == ">" else "under",
                        int(m[2] == "C")))
    return out


def collect(conn: sqlite3.Connection, league: str, season: int) -> int:
    """Download one league-season and upsert it. Returns number of matches stored."""
    url = BASE_URL.format(code=season_code(season), league=league)
    max_age = 6 * 3600 if season >= current_season() else None
    raw = fetch(url, max_age=max_age, final_after=f"{season + 1}-07-01")
    text = raw.decode("utf-8-sig", errors="replace")
    reader = csv.DictReader(io.StringIO(text))
    header = [h for h in (reader.fieldnames or []) if h]
    odds_cols = _odds_columns(header)

    count = 0
    for row in reader:
        if not row.get("Date") or not row.get("HomeTeam"):
            continue
        d = _parse_date(row["Date"])
        home, away = row["HomeTeam"].strip(), row["AwayTeam"].strip()
        match_id = f"fd:{league}:{d}:{home}:{away}"
        stats = {name: _num(row.get(col), float if "xG" in col else int) for col, name in STAT_COLUMNS.items()
                 if row.get(col) not in (None, "")}
        if row.get("Referee"):
            stats["referee"] = row["Referee"].strip()
        time_ = (row.get("Time") or "").strip()
        db.upsert_match(conn, {
            "match_id": match_id, "sport": "football", "league": league, "season": season,
            "date": d, "start_utc": f"{d}T{time_}" if time_ else None,  # UK local time
            "game_type": "regular", "home": home, "away": away,
            "home_score": _num(row.get("FTHG"), int), "away_score": _num(row.get("FTAG"), int),
            "result": (row.get("FTR") or "").strip() or None, "stats": stats,
            "source": "football-data.co.uk",
        })
        odds_rows = []
        for col, bk, market, sel, closing in odds_cols:
            price = _num(row.get(col))
            if price and price > 1:
                odds_rows.append((match_id, bk, market, sel, closing, price))
        db.upsert_odds(conn, odds_rows)
        count += 1
    conn.commit()
    return count
