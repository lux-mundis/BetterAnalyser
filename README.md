# BetterAnalyser

Collects historical football and hockey data for building and backtesting betting models.
Uses only the Python standard library, so there's nothing to install.

## Website

`py -m betteranalyser update` collects new data, predicts upcoming matches, grades old
predictions, reruns the backtest and writes `public/index.html`.

`.github/workflows/update-site.yml` does the same on GitHub every 4 hours and publishes the
page with GitHub Pages. In the repository, set **Settings > Pages > Source** to
**GitHub Actions**. `history/predictions.csv` is the prediction log; keep it in git.
`reports/` and `research_notes/` are ignored so they are not published.

In the backtest the model is more accurate than simple averages but less accurate than the
bookmakers, and betting on its disagreements with them loses money.

## Sources

| Source | Sport | Data |
|---|---|---|
| [football-data.co.uk](https://www.football-data.co.uk) | Football (20 European leagues) | Results, shots, corners, cards, 1X2 and Over/Under 2.5 odds from many bookmakers, opening and **closing** (closing from 2019/20) |
| `api-web.nhle.com` (unofficial NHL API, no key) | Hockey (NHL) | Regular-season and playoff results, OT/SO flag, 60-minute result, optional team stats (shots, PP, faceoffs, hits, PIM…) |

## Usage

```powershell
py -m betteranalyser football --leagues E0 D1 I1 SP1 F1 --seasons 2019-2025
py -m betteranalyser nhl --seasons 2021-2025 --stats
py -m betteranalyser status
py -m betteranalyser export football data/football.csv
py -m betteranalyser export hockey data/hockey.csv
```

Seasons are given as start years, so `2024` means 2024/25. Raw downloads are cached in
`data/raw/`. Finished seasons are never downloaded again, and the current season is refreshed
every few hours, so re-running a command is cheap.

## Database (`data/betteranalyser.db`, SQLite)

- `matches`: one row per game. Columns: `sport`, `league`, `season`, `date`, `home`, `away`,
  scores, `result` (H/D/A), `decided_in` (hockey REG/OT/SO), and `stats` as JSON.
  Hockey stats include `regulation_result`, the 60-minute 3-way result.
- `odds`: long format, `(match_id, bookmaker, market, selection, is_closing, price)`.
  Markets are `1x2` and `ou2.5`. The bookmakers include `pinnacle`, `bet365`, `market_avg`
  and `market_max`.

Example: Pinnacle closing-line implied probabilities for Premier League home wins

```sql
SELECT m.date, m.home, m.away, m.result, 1.0 / o.price AS implied_home
FROM matches m JOIN odds o USING (match_id)
WHERE m.league = 'E0' AND o.bookmaker = 'pinnacle' AND o.market = '1x2'
  AND o.selection = 'H' AND o.is_closing = 1;
```

## Ideas for next steps

- NHL odds: The Odds API historical endpoint (paid). Team names need mapping to NHL abbreviations.
- European cups: football-data.co.uk does not cover them, so another source is needed.
- Hockey xG: MoneyPuck game-level CSVs.
- European hockey leagues: API-Hockey (api-sports.io).
