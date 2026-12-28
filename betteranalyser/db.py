"""SQLite storage: one `matches` table for both sports plus a long-format `odds` table."""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path

DB_PATH = Path(__file__).resolve().parent.parent / "data" / "betteranalyser.db"

SCHEMA = """
CREATE TABLE IF NOT EXISTS matches (
    match_id    TEXT PRIMARY KEY,
    sport       TEXT NOT NULL,          -- 'football' | 'hockey'
    league      TEXT NOT NULL,          -- e.g. 'E0' (Premier League), 'NHL'
    season      INTEGER NOT NULL,       -- start year, 2024 = 2024/25
    date        TEXT NOT NULL,          -- ISO date (local match date)
    start_utc   TEXT,                   -- hockey: UTC; football: UK local time
    game_type   TEXT,                   -- 'regular' | 'playoff' (hockey)
    home        TEXT NOT NULL,
    away        TEXT NOT NULL,
    home_score  INTEGER,
    away_score  INTEGER,
    result      TEXT,                   -- 'H' | 'D' | 'A' (hockey: winner incl. OT/SO)
    decided_in  TEXT,                   -- hockey: 'REG' | 'OT' | 'SO'
    stats       TEXT,                   -- JSON with extra stats (shots, corners, cards...)
    source      TEXT NOT NULL,
    updated_at  TEXT DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS ix_matches_lookup ON matches(sport, league, season, date);

CREATE TABLE IF NOT EXISTS odds (
    match_id    TEXT NOT NULL REFERENCES matches(match_id),
    bookmaker   TEXT NOT NULL,          -- 'bet365', 'pinnacle', 'market_avg', 'market_max'...
    market      TEXT NOT NULL,          -- '1x2' | 'ou2.5'
    selection   TEXT NOT NULL,          -- 'H','D','A' | 'over','under'
    is_closing  INTEGER NOT NULL,       -- 0 = opening/early price, 1 = closing price
    price       REAL NOT NULL,          -- decimal odds
    PRIMARY KEY (match_id, bookmaker, market, selection, is_closing)
);
"""


def connect(path: Path = DB_PATH) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.executescript(SCHEMA)
    return conn


def upsert_match(conn: sqlite3.Connection, m: dict) -> None:
    m = dict(m)
    m["stats"] = json.dumps(m.get("stats") or {}, separators=(",", ":"))
    cols = ["match_id", "sport", "league", "season", "date", "start_utc", "game_type",
            "home", "away", "home_score", "away_score", "result", "decided_in", "stats", "source"]
    values = [m.get(c) for c in cols]
    conn.execute(
        f"INSERT INTO matches ({','.join(cols)}) VALUES ({','.join('?' * len(cols))}) "
        f"ON CONFLICT(match_id) DO UPDATE SET "
        + ", ".join(f"{c}=excluded.{c}" for c in cols[1:] if c != "stats")
        + ", stats=json_patch(matches.stats, excluded.stats)"
        + ", updated_at=datetime('now')",
        values,
    )


def upsert_odds(conn: sqlite3.Connection, rows: list[tuple]) -> None:
    """rows: (match_id, bookmaker, market, selection, is_closing, price)"""
    conn.executemany(
        "INSERT INTO odds (match_id, bookmaker, market, selection, is_closing, price) "
        "VALUES (?,?,?,?,?,?) ON CONFLICT DO UPDATE SET price=excluded.price",
        rows,
    )
