"""Builds the static website (one HTML file) from predictions, log and backtest."""
from __future__ import annotations

from datetime import datetime
from html import escape
from pathlib import Path

from .upcoming import league_name

TEMPLATE = Path(__file__).with_name("template.html")


def pct(x) -> str:
    return "–" if x in (None, "") else f"{100 * float(x):.0f}%"


def bar(ps: list[float], cls: str, label: str) -> str:
    names = ("Home", "Draw", "Away") if len(ps) == 3 else ("Home", "Away")
    kinds = "hda" if len(ps) == 3 else "ha"
    seg = "".join(f'<span class="{k}" style="flex-grow:{p:.4f}">{100 * p:.0f}</span>'
                  for k, p in zip(kinds, ps))
    text = ", ".join(f"{n} {100 * p:.0f}%" for n, p in zip(names, ps))
    return (f'<div class="barrow {cls}"><span class="who">{label}</span>'
            f'<div class="bar" role="img" aria-label="{label}: {text}">{seg}</div></div>')


def match_row(f: dict, names: dict) -> str:
    p, hockey = f["p"], f["sport"] == "hockey"
    home, away = (escape(names.get(f[s], f[s])) for s in ("home", "away"))
    bars = bar([p["win"], 1 - p["win"]] if hockey else [p["H"], p["D"], p["A"]], "", "Model")
    if f["book"]:
        bars += bar(f["book"], "book", "Bookmakers")
    facts = [("Expected goals", f'{p["lh"]:.1f} – {p["la"]:.1f}')]
    if not hockey:
        over = pct(p["over2.5"])
        if f["book_over"]:
            over += f' <small>bookmakers {pct(f["book_over"])}</small>'
        facts += [("Over 2.5 goals", over), ("Both teams score", pct(p["btts"]))]
        if "corners" in p:
            facts.append(("Over 9.5 corners", pct(p["corners9.5"])))
        if "cards" in p:
            facts.append(("Over 3.5 yellows", pct(p["cards3.5"])))
    dl = "".join(f"<div><dt>{k}</dt><dd>{v}</dd></div>" for k, v in facts)
    start = f["start"].isoformat()
    return (f'<article class="match" data-sport="{f["sport"]}"><header><h3>{home} <i>v</i> {away}'
            f'</h3><p><time datetime="{start}">{f["start"]:%d %b %H:%M} UTC</time> · '
            f'{escape(league_name(f["league"]))}</p></header><div class="bars">{bars}</div>'
            f"<dl>{dl}</dl></article>")


def record_html(log: list[dict], names: dict) -> str:
    done = [r for r in log if r["result"]]
    if not done:
        return ('<p class="empty">No logged prediction has finished yet. Each one is saved before '
                "the match starts and graded here once the result is in.</p>")

    def side(r):
        return max((float(r[k]), s) for k, s in
                   (("p_home", "H"), ("p_draw", "D"), ("p_away", "A")) if r[k])

    cards = []
    for sport, label in (("football", "Football"), ("hockey", "NHL")):
        rows = [r for r in done if r["sport"] == sport]
        if rows:
            hits = sum(side(r)[1] == r["result"] for r in rows)
            expected = sum(side(r)[0] for r in rows)
            cards.append(f"<div><dt>{label}: most likely result was right</dt>"
                         f"<dd>{hits} of {len(rows)}</dd><p>The model expected "
                         f"{expected:.0f}.</p></div>")
    word = {"H": "Home", "D": "Draw", "A": "Away"}
    body = ""
    for r in reversed(done[-100:]):
        p, s = side(r)
        ok = s == r["result"]
        h, a = (escape(names.get(r[k], r[k])) for k in ("home", "away"))
        body += (f'<tr><td>{r["start"][:10]}</td><td>{h} v {a}</td><td>{word[s]} {pct(p)}</td>'
                 f'<td>{r["home_score"]}–{r["away_score"]}</td>'
                 f'<td class="{"yes" if ok else "no"}">{"Right" if ok else "Wrong"}</td></tr>')
    return (f'<dl class="tiles">{"".join(cards)}</dl><div class="scroll"><table><thead><tr>'
            "<th>Date</th><th>Match</th><th>Model’s most likely</th><th>Score</th><th></th></tr>"
            f"</thead><tbody>{body}</tbody></table></div>")


def backtest_html(res: dict, title: str) -> str:
    rows = ""
    for name, m in res["markets"].items():
        gain = 100 * (m["baseline"] - m["model"]) / m["baseline"]
        book = m.get("bookmaker")
        if gain < 0.3:
            verdict = "No better than guessing the average"
        elif book is None:
            verdict = "Better than average; no odds to compare"
        else:
            verdict = "Beats bookmakers" if m["model"] < book else "Behind the bookmakers"
        rows += (f'<tr><td>{name}</td><td>{m["n"]:,}</td><td>{pct(m["hit"])}</td>'
                 f'<td>{pct(m.get("bookmaker_hit"))}</td><td>{m["baseline"]:.3f}</td>'
                 f'<td>{m["model"]:.3f}</td><td>{f"{book:.3f}" if book else "–"}</td>'
                 f"<td>{verdict}</td></tr>")
    return (f'<h3>{title}</h3><p>{res["matches"]:,} matches, {res["from"]} to {res["to"]}.</p>'
            '<div class="scroll"><table><thead><tr><th>Market</th><th>Matches</th>'
            "<th>Model right</th><th>Bookmakers right</th><th>Error: average</th>"
            "<th>Error: model</th><th>Error: bookmakers</th><th>Verdict</th></tr></thead>"
            f"<tbody>{rows}</tbody></table></div>")


def build(out_dir: Path, predictions: list[dict], names: dict, log: list[dict],
          football: dict, hockey: dict, updated: datetime) -> Path:
    matches = "".join(match_row(f, names) for f in predictions)
    notes = ""
    for sport, text in (
            ("football", "No upcoming football in the feed right now. The source usually posts "
                         "fixtures a few days before each round."),
            ("hockey", "No NHL games in the next four days.")):
        if not any(f["sport"] == sport for f in predictions):
            notes += f'<p class="empty" data-sport="{sport}">{text}</p>'
    b, best = football["bets"]["average price"], football["bets"]["best price"]

    def money(x):
        return f'{"lost" if x["roi"] < 0 else "made"} {abs(100 * x["roi"]):.1f}%'

    bets = (f'betting one unit whenever the model saw at least 5% value would have '
            f'<strong>{money(b)}</strong> of stakes at average prices ({b["n"]:,} bets) and '
            f'<strong>{money(best)}</strong> at the best price available ({best["n"]:,} bets).')
    advice = ("Where the model and the bookmakers disagree, the bookmakers have usually been "
              "closer. Do not read a gap as a value bet." if b["roi"] < 0 else
              "Past results do not promise future ones.")
    html = TEMPLATE.read_text(encoding="utf-8")
    for key, value in {
            "MATCHES": notes + matches, "RECORD": record_html(log, names),
            "BETS": bets, "ADVICE": advice, "UPDATED": updated.isoformat(),
            "UPDATED_TEXT": f"{updated:%d %b %Y %H:%M} UTC",
            "BACKTEST": backtest_html(football, "Football, eight leagues")
            + backtest_html(hockey, "NHL")}.items():
        html = html.replace("{{" + key + "}}", value)
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "index.html").write_text(html, encoding="utf-8")
    return out_dir / "index.html"
