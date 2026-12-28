"""Collector for the (unofficial, keyless) NHL web API at api-web.nhle.com.

Stores regular-season and playoff results. With `with_stats=True` it also pulls
team game stats (shots, PP, faceoffs, hits, PIM...) for every finished game.
"""
from __future__ import annotations

import json
import sqlite3
from datetime import date, timedelta

from . import db
from .net import fetch

API = "https://api-web.nhle.com/v1"
GAME_TYPES = {2: "regular", 3: "playoff"}
FINISHED = {"OFF", "FINAL"}


def current_season() -> int:
    today = date.today()
    return today.year if today.month >= 9 else today.year - 1


def _get(path: str, max_age: float | None, final_after: str | None = None) -> dict:
    return json.loads(fetch(f"{API}/{path}", max_age=max_age, final_after=final_after).decode("utf-8"))


def _team_stats(game_id: int) -> dict:
    data = _get(f"gamecenter/{game_id}/right-rail", max_age=None)
    stats: dict = {}
    for item in data.get("teamGameStats", []):
        cat = item["category"]
        stats[f"home_{cat}"] = item.get("homeValue")
        stats[f"away_{cat}"] = item.get("awayValue")
    return stats


def collect(conn: sqlite3.Connection, season: int, *, with_stats: bool = False,
            progress=print) -> int:
    """Collect one NHL season (start year, 2024 = 2024/25). Returns games stored."""
    live = season >= current_season()
    max_age = 3 * 3600 if live else None
    cursor = f"{season}-09-15"
    end = f"{season + 1}-07-15"
    if live:
        end = min(end, (date.today() + timedelta(days=1)).isoformat())

    count = 0
    seen_weeks = set()
    while cursor and cursor <= end and cursor not in seen_weeks:
        seen_weeks.add(cursor)
        week = _get(f"schedule/{cursor}", max_age=max_age,
                    final_after=f"{season + 1}-07-15")
        for day in week.get("gameWeek", []):
            for g in day.get("games", []):
                if g.get("gameType") not in GAME_TYPES or g.get("gameState") not in FINISHED:
                    continue
                if str(g.get("season")) != f"{season}{season + 1}":
                    continue
                home, away = g["homeTeam"], g["awayTeam"]
                hs, as_ = home.get("score"), away.get("score")
                decided = (g.get("gameOutcome") or {}).get("lastPeriodType")
                stats = {
                    # 60-minute (3-way) result, what most European 1X2 hockey markets settle on
                    "regulation_result": ("D" if decided in ("OT", "SO")
                                          else ("H" if hs > as_ else "A")),
                    "venue": (g.get("venue") or {}).get("default"),
                }
                if with_stats:
                    stats.update(_team_stats(g["id"]))
                db.upsert_match(conn, {
                    "match_id": f"nhl:{g['id']}", "sport": "hockey", "league": "NHL",
                    "season": season, "date": day["date"], "start_utc": g.get("startTimeUTC"),
                    "game_type": GAME_TYPES[g["gameType"]],
                    "home": home["abbrev"], "away": away["abbrev"],
                    "home_score": hs, "away_score": as_,
                    "result": "H" if hs > as_ else "A", "decided_in": decided,
                    "stats": stats, "source": "api-web.nhle.com",
                })
                count += 1
        conn.commit()
        progress(f"  NHL {season}: week of {cursor} done, {count} games so far")
        cursor = week.get("nextStartDate")
    return count
