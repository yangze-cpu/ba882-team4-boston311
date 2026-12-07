"""Shaping for the Equity page: census tracts grouped by poverty rate or income, with pooled rates.

Pure pandas, no Streamlit, so the tests can check every number. The input is
mart_dashboard_tract_equity: one row per tract, service and week, with the tract's ACS estimates
repeated on every row.

Rules (docs/dashboard/INTEGRATION.md):
- Quartiles are cut over tracts, each tract once, by its own estimate (SQL NTILE(4): sorted by the
  estimate, ties by tract id, the first quartiles take the extra tract when the count doesn't
  divide by 4). Then cases are pooled within a quartile.
- Rate = sum(overdue) / sum(eligible), never an average of the overdue_rate column; missing when
  nothing is due.
- A tract with no estimate is "Unavailable", its own group, never guessed into a quartile.
- Income is top-coded at $250,000 (`tract_income_censored`): such a tract still ranks as the
  richest, so it stays in the top income quartile.
"""

import math

import pandas as pd

Z95 = 1.959964            # two-sided 95%
MIN_CASES = 30            # fewer cases due and a rate is a small sample (the mart's small_sample_flag)
UNAVAILABLE = "Unavailable"
COUNTS = ["cases_opened", "eligible_cases", "overdue_cases"]

# (group key, short name) per measure, left to right: better-off tracts first, poorer tracts last.
POVERTY_GROUPS = [(1, "Lowest poverty"), (2, "Lower-middle"), (3, "Upper-middle"), (4, "Highest poverty")]
INCOME_GROUPS = [(4, "Highest income"), (3, "Upper-middle"), (2, "Lower-middle"), (1, "Lowest income")]
MEASURES = {
    "poverty": ("tract_poverty_rate", POVERTY_GROUPS),
    "income": ("tract_median_household_income", INCOME_GROUPS),
}


def ntile(values: pd.Series, n: int = 4) -> pd.Series:
    """SQL NTILE(n) over the non-missing values, sorted by value then index: 1..n, missing stays
    missing. The first (count mod n) groups get one extra member."""
    known = values.dropna()
    order = sorted(known.index, key=lambda i: (known[i], i))
    size, extra = divmod(len(known), n)
    groups = [g for g in range(1, n + 1) for _ in range(size + (1 if g <= extra else 0))]
    out = pd.Series(float("nan"), index=values.index)
    out[order] = groups
    return out


def tracts(rows: pd.DataFrame) -> pd.DataFrame:
    """One row per tract with its ACS estimates and its poverty and income quartile (1 = lowest
    value; missing when the estimate is). Cut over every tract in `rows`, so pass the whole mart
    to keep the quartiles fixed while filters change."""
    est = (rows.groupby("tract_geoid")
           .agg(tract_poverty_rate=("tract_poverty_rate", "first"),
                tract_poverty_rate_moe90_approx=("tract_poverty_rate_moe90_approx", "first"),
                tract_median_household_income=("tract_median_household_income", "first"),
                tract_income_censored=("tract_income_censored", "max")))
    est.index.name = "tract_geoid"
    est["poverty_q"] = ntile(est["tract_poverty_rate"])
    est["income_q"] = ntile(est["tract_median_household_income"])
    return est.reset_index()


def wilson(overdue: float, due: float, z: float = Z95) -> tuple[float, float]:
    """Wilson score interval for overdue / due; (nan, nan) when nothing is due."""
    if pd.isna(due) or due <= 0:
        return float("nan"), float("nan")
    p = overdue / due
    center = (p + z * z / (2 * due)) / (1 + z * z / due)
    half = z * math.sqrt(p * (1 - p) / due + z * z / (4 * due * due)) / (1 + z * z / due)
    return max(0.0, center - half), min(1.0, center + half)


def pooled(rows: pd.DataFrame) -> dict:
    """Summed counts, the rate from them, its 95% interval and how many tracts had a case due."""
    due, overdue = rows["eligible_cases"].sum(), rows["overdue_cases"].sum()
    lo, hi = wilson(overdue, due)
    return {"tracts": rows.loc[rows["eligible_cases"] > 0, "tract_geoid"].nunique(),
            "cases_opened": rows["cases_opened"].sum(), "eligible_cases": due,
            "overdue_cases": overdue, "overdue_rate": overdue / due if due > 0 else float("nan"),
            "ci_low": lo, "ci_high": hi}


def _range_label(est: pd.DataFrame, measure: str) -> str:
    field = MEASURES[measure][0]
    lo, hi = est[field].min(), est[field].max()
    if pd.isna(lo):
        return "no estimate"
    if measure == "poverty":
        return f"{lo:.0%}–{hi:.0%}"
    top = "$250k+" if est["tract_income_censored"].any() else f"${hi / 1000:,.0f}k"
    return f"${lo / 1000:,.0f}k–{top}"


def by_group(rows: pd.DataFrame, est: pd.DataFrame, measure: str, services: list[str]) -> pd.DataFrame:
    """One row per service and group (four quartiles, then Unavailable), in display order, with
    pooled counts, the rate and its 95% interval. `rows` are the filtered mart rows; `est` is
    tracts() over the whole mart. A group with no cases keeps its row, rate missing."""
    field, groups = MEASURES[measure]
    key = f"{measure}_q"
    labels = {q: name for q, name in groups}
    joined = rows.merge(est[["tract_geoid", key]], on="tract_geoid", how="left")
    out = []
    for service in services:
        mine = joined[joined["service_name"] == service]
        for order, (q, name) in enumerate([*groups, (None, UNAVAILABLE)]):
            in_group = mine[key].isna() if q is None else mine[key] == q
            tract_rows = est[est[key].isna()] if q is None else est[est[key] == q]
            stats = pooled(mine[in_group])
            out.append({"service_name": service, "group": labels.get(q, UNAVAILABLE), "order": order,
                        "quartile": q, "range": _range_label(tract_rows, measure),
                        "tracts_in_group": len(tract_rows), **stats,
                        "small_sample": stats["eligible_cases"] < MIN_CASES})
    return pd.DataFrame(out)


def gap(groups: pd.DataFrame, service: str) -> dict:
    """Highest- minus lowest-poverty quartile for one service: the two rates, the difference in
    points, and a `verdict` for the highest-poverty quartile. The verdict reads the same 95%
    intervals the chart draws: "higher" or "lower" when the two intervals don't overlap, "unclear"
    when they do. When either quartile has fewer than MIN_CASES cases due there is no gap to
    report: `points` is NaN and `verdict` None."""
    mine = groups[groups["service_name"] == service].set_index("quartile")
    rich, poor = mine.loc[1], mine.loc[4]
    out = {"rich": rich["overdue_rate"], "poor": poor["overdue_rate"],
           "points": float("nan"), "verdict": None}
    if rich["eligible_cases"] < MIN_CASES or poor["eligible_cases"] < MIN_CASES:
        return out
    out["points"] = (poor["overdue_rate"] - rich["overdue_rate"]) * 100
    out["verdict"] = ("higher" if poor["ci_low"] > rich["ci_high"]
                      else "lower" if poor["ci_high"] < rich["ci_low"] else "unclear")
    return out


def _mid(name: str) -> str:
    """A subject mid-sentence: 'potholes', but 'Sidewalk Repair cases' keeps its capitals."""
    return name[0].lower() + name[1:] if name[1:] == name[1:].lower() else name


def lead(gaps: dict, names: dict) -> str:
    """The page's answer in one or two sentences, from gap() per service."""
    rated = {s: g for s, g in gaps.items() if g["verdict"]}
    if not rated:
        return ("Too few cases due in this selection to compare the highest- and lowest-poverty "
                f"tracts (each needs {MIN_CASES} or more).")
    words = {"unclear": "no clear difference", "higher": "higher in the poorest tracts",
             "lower": "lower in the poorest tracts"}
    parts = []
    for s, g in rated.items():
        if not parts:
            parts.append(f"{names[s]} go overdue {g['poor']:.1%} of the time in the highest-poverty "
                         f"quarter of tracts and {g['rich']:.1%} in the lowest ({words[g['verdict']]})")
        else:
            parts.append(f"{_mid(names[s])}, {g['poor']:.1%} vs {g['rich']:.1%} ({words[g['verdict']]})")
    verdicts = [g["verdict"] for g in rated.values()]
    worse = [_mid(names[s]) for s, g in rated.items() if g["verdict"] == "higher"]
    if worse:
        answer = f"Yes, for {' and '.join(worse)}. "
    elif all(v == "lower" for v in verdicts):
        answer = "No. "
    else:
        answer = "No clear sign of it. "
    text = answer + "; ".join(parts) + "."
    if all(v == "unclear" for v in verdicts):
        text += (" The gap is" if len(verdicts) == 1 else " The gaps are") + (
            " within the 95% intervals on the chart below.")
    skipped = [_mid(names[s]) for s in gaps if s not in rated]
    if skipped:
        text += f" Too few cases due to compare {' or '.join(skipped)}."
    return text


def change_title(groups: pd.DataFrame, measure: str, names: dict) -> str:
    """A chart card's takeaway: the change from the better-off to the poorer end quartile, per
    service. 'From the lowest- to the highest-poverty tracts: potholes +1.9 pts, streetlight
    outages -5.2 pts'."""
    first, last = MEASURES[measure][1][0][0], MEASURES[measure][1][-1][0]
    parts = []
    for service in names:
        mine = groups[groups["service_name"] == service].set_index("quartile")
        ends = [mine.loc[q] for q in (first, last) if q in mine.index]
        # no change is quoted from an end group with fewer than MIN_CASES cases due
        rated = len(ends) == 2 and all(e["eligible_cases"] >= MIN_CASES for e in ends)
        change = (ends[1]["overdue_rate"] - ends[0]["overdue_rate"]) * 100 if rated else float("nan")
        parts.append(f"{_mid(names[service])} {'n/a' if pd.isna(change) else f'{change:+.1f} pts'}")
    ends = ("the lowest- to the highest-poverty" if measure == "poverty"
            else "the highest- to the lowest-income")
    return f"Overdue rate from {ends} tracts: " + ", ".join(parts)
