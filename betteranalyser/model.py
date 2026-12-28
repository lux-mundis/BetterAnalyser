"""Team-strength model for match counts (goals, corners, yellow cards).

Expected home count = league home average x home attack x away defence, and the
mirror image for the away side. Ratings are fitted by iterative scaling on past
matches, recent ones weighing more, and pulled towards the league average so
that a few freak results do not dominate.
"""
from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import dataclass, field

MAX_GOALS = 12


@dataclass
class Ratings:
    home_avg: float = 0.0
    away_avg: float = 0.0
    attack: dict = field(default_factory=dict)
    defence: dict = field(default_factory=dict)
    referee: dict = field(default_factory=dict)
    dispersion: float = 1.0     # variance / mean of match totals (1 = Poisson)

    def expect(self, home: str, away: str, referee: str | None = None) -> tuple[float, float]:
        r = self.referee.get(referee, 1.0)
        return (self.home_avg * self.attack.get(home, 1.0) * self.defence.get(away, 1.0) * r,
                self.away_avg * self.attack.get(away, 1.0) * self.defence.get(home, 1.0) * r)


def fit(rows: list[tuple], day: int, *, half_life: float, prior: float,
        promoted: frozenset = frozenset(), promoted_factor: float = 1.0,
        referees: bool = False, start: Ratings | None = None, iterations: int = 8) -> Ratings:
    """rows: (day, home, away, home_count, away_count, referee); only days before `day` are used.

    prior: strength of the pull to average, in units of the counted thing (e.g. goals).
    promoted: teams new to the league, which start weaker than average.
    """
    data = [(0.5 ** ((day - r[0]) / half_life), *r[1:]) for r in rows if r[0] < day]
    total = sum(r[0] for r in data)
    out = Ratings()
    if not total:
        return out
    out.home_avg = sum(r[0] * r[3] for r in data) / total
    out.away_avg = sum(r[0] * r[4] for r in data) / total
    teams = {r[1] for r in data} | {r[2] for r in data} | promoted
    for t in teams:
        out.attack[t] = start.attack.get(t, 1.0) if start else 1.0
        out.defence[t] = start.defence.get(t, 1.0) if start else 1.0
    att_mean = {t: promoted_factor if t in promoted else 1.0 for t in teams}
    def_mean = {t: 1 / promoted_factor if t in promoted else 1.0 for t in teams}

    scored, conceded = defaultdict(float), defaultdict(float)
    for w, h, a, hc, ac, _ in data:
        scored[h] += w * hc
        scored[a] += w * ac
        conceded[h] += w * ac
        conceded[a] += w * hc

    for _ in range(iterations):
        for own, other, counts, mean, flip in (
                (out.attack, out.defence, scored, att_mean, False),
                (out.defence, out.attack, conceded, def_mean, True)):
            exp = defaultdict(float)
            for w, h, a, _hc, _ac, ref in data:
                r = w * out.referee.get(ref, 1.0)
                exp[h] += r * other[a] * (out.away_avg if flip else out.home_avg)
                exp[a] += r * other[h] * (out.home_avg if flip else out.away_avg)
            for t in teams:
                own[t] = (counts[t] + prior * mean[t]) / (exp[t] + prior)
        if referees:
            seen, exp = defaultdict(float), defaultdict(float)
            for w, h, a, hc, ac, ref in data:
                if ref:
                    seen[ref] += w * (hc + ac)
                    exp[ref] += w * (out.home_avg * out.attack[h] * out.defence[a]
                                     + out.away_avg * out.attack[a] * out.defence[h])
            out.referee = {k: (seen[k] + 2 * prior) / (exp[k] + 2 * prior) for k in seen}

    pearson = 0.0
    for w, h, a, hc, ac, ref in data:
        m = sum(out.expect(h, a, ref))
        if m > 0:
            pearson += w * (hc + ac - m) ** 2 / m
    out.dispersion = max(1.0, pearson / total)
    return out


def poisson(mean: float, n: int = MAX_GOALS) -> list[float]:
    p = [math.exp(-mean)]
    for k in range(1, n + 1):
        p.append(p[-1] * mean / k)
    return p


def score_matrix(lh: float, la: float, rho: float = 0.0) -> list[list[float]]:
    """Probability of every score; rho < 0 lifts 0-0 and 1-1 (Dixon-Coles correction)."""
    ph, pa = poisson(lh), poisson(la)
    m = [[x * y for y in pa] for x in ph]
    m[0][0] *= 1 - lh * la * rho
    m[0][1] *= 1 + lh * rho
    m[1][0] *= 1 + la * rho
    m[1][1] *= 1 - rho
    s = sum(map(sum, m))
    return [[v / s for v in row] for row in m]


def goal_markets(lh: float, la: float, rho: float = 0.0,
                 lines: tuple[float, ...] = (2.5,)) -> dict:
    m = score_matrix(lh, la, rho)
    n = range(len(m))
    out = {
        "H": sum(m[i][j] for i in n for j in n if i > j),
        "D": sum(m[i][i] for i in n),
        "A": sum(m[i][j] for i in n for j in n if i < j),
        "btts": sum(m[i][j] for i in n for j in n if i and j),
    }
    for line in lines:
        out[f"over{line}"] = sum(m[i][j] for i in n for j in n if i + j > line)
    return out


def prob_over(mean: float, dispersion: float, line: float) -> float:
    """P(total > line), negative binomial when totals vary more than Poisson allows."""
    k_max = int(math.floor(line))
    if mean <= 0:
        return 0.0
    if dispersion <= 1.001:
        return 1 - sum(poisson(mean, k_max))
    r = mean / (dispersion - 1)
    q = 1 - 1 / dispersion
    p = dispersion ** -r
    cdf = p
    for k in range(1, k_max + 1):
        p *= (r + k - 1) / k * q
        cdf += p
    return max(0.0, 1 - cdf)
