# views/early_warning.py
#
# Early Warning, for 311 leadership and department heads: which open Pothole and Street Light
# Outage cases does the team's model say are most likely to go overdue, and how far should we
# trust it? The only page that shows model output. It reads the model team's views
# (data.at_risk, data.model_health, data.live_eval) and invents nothing: in local mode there are no
# scores, and the page says so.
#
# Rules this page keeps (README "Design"):
#   - The outcome is the 311 target-date rule. The 80% goal is the CityScore rule's and never
#     appears here.
#   - "on time" / "overdue", never "late". Rates come from summed counts.
#   - The model is only modestly better than its baseline; the trust card says so next to the
#     queue, not in a footnote.
#   - A service keeps its color; a legend only with two or more series.

import math

import altair as alt
import pandas as pd
import streamlit as st

import data
import ui

CUT = 0.5               # a case is flagged when its score is at or above this
SOON_DAYS = 3           # "reaches its target soon": within this many days from now
TOP_NEIGHBORHOODS = 12  # neighborhoods on the ranking
BIN = 0.05              # score histogram bin width

# Why a model service can have nothing in the queue (shown whenever one is absent).
ABSENT = {
    "Pothole": "a pothole's target close date is about a day after it opens, so most are already "
               "judged (closed on time or overdue) before the next daily scoring",
    "Street Light Outage": "no open streetlight outage case has a score whose outcome is still to "
                           "come (a streetlight's target is 14 days out, so this usually means "
                           "scoring has not run)",
}


# --- data shaping ------------------------------------------------------------------------------
def queue(scores: pd.DataFrame, now: pd.Timestamp) -> pd.DataFrame:
    """Every open scored case with its target date and days left, most at risk first (ties by
    case number, so the order is stable)."""
    rows = scores.copy()
    rows["target_date"] = rows["open_date"] + pd.to_timedelta(rows["target_window_hours"], unit="h")
    rows["days_to_target"] = (rows["target_date"] - now) / pd.Timedelta(days=1)
    rows["flagged"] = rows["overdue_prob"] >= CUT
    return rows.sort_values(["overdue_prob", "case_id"], ascending=[False, True]).reset_index(drop=True)


def headline(rows: pd.DataFrame) -> dict:
    flagged = rows[rows["flagged"]]
    soon = flagged[flagged["days_to_target"] <= SOON_DAYS]
    return {"scored": len(rows), "flagged": len(flagged), "soon": len(soon),
            "past": int((soon["days_to_target"] < 0).sum()),
            "by_service": rows.groupby("service_name").size().to_dict()}


def latest_run(health: pd.DataFrame) -> pd.Series | None:
    """The newest successful training run (any run if none is marked success)."""
    ok = health[health["status"].fillna("").str.lower() == "success"]
    runs = (ok if len(ok) else health).sort_values("created_at")
    return runs.iloc[-1] if len(runs) else None


def live_check(live: pd.DataFrame) -> pd.DataFrame:
    """Share that went overdue, flagged vs not, from summed counts. Cases whose outcome is still
    missing are left out."""
    known = live.dropna(subset=["actual", "overdue_prob"])
    groups = [("Flagged (50%+)", known[known["overdue_prob"] >= CUT]),
              ("Not flagged", known[known["overdue_prob"] < CUT]),
              ("All judged", known)]
    out = pd.DataFrame([{"group": name, "cases": len(g), "overdue": int(g["actual"].sum())}
                        for name, g in groups])
    out["rate"] = (out["overdue"] / out["cases"]).where(out["cases"] > 0)
    return out.set_index("group")


def by_neighborhood(rows: pd.DataFrame, services: list[str]) -> pd.DataFrame:
    """Flagged cases per neighborhood and service, for the neighborhoods with the most flagged
    cases (ties alphabetical). `scored` is the neighborhood's open scored cases, every service."""
    flagged = rows[rows["flagged"]].assign(neighborhood=lambda r: r["neighborhood"].fillna("Not recorded"))
    if flagged.empty:
        return pd.DataFrame(columns=["neighborhood", "service_name", "flagged", "scored", "total"])
    totals = flagged.groupby("neighborhood").size().rename("total").reset_index()
    top = totals.sort_values(["total", "neighborhood"], ascending=[False, True]).head(TOP_NEIGHBORHOODS)
    scored = rows.assign(neighborhood=rows["neighborhood"].fillna("Not recorded")) \
        .groupby("neighborhood").size().rename("scored")
    counts = (flagged[flagged["neighborhood"].isin(top["neighborhood"])]
              .groupby(["neighborhood", "service_name"]).size().rename("flagged").reset_index())
    out = counts.merge(top, on="neighborhood").merge(scored, on="neighborhood")
    out["order"] = out["neighborhood"].map({n: i for i, n in enumerate(top["neighborhood"])})
    out["service_order"] = out["service_name"].map({s: i for i, s in enumerate(services)})
    return out.sort_values(["order", "service_order"]).drop(columns=["order", "service_order"]) \
        .reset_index(drop=True)


def histogram(rows: pd.DataFrame, services: list[str]) -> pd.DataFrame:
    """Cases per 5-point score bin and service. With two services their bars sit side by side
    inside the bin (x/x2 computed here, so every bar keeps its own rounded end)."""
    # Round before flooring: 0.50 / 0.05 is 9.999... in floating point, which would drop a score of
    # exactly 50% (flagged) into the 45-50% band.
    steps = (rows["overdue_prob"] / BIN).round(9).apply(math.floor)
    rows = rows.assign(bin_start=(steps * BIN).clip(upper=1 - BIN).round(2))
    out = rows.groupby(["service_name", "bin_start"]).size().rename("cases").reset_index()
    out["bin_end"] = (out["bin_start"] + BIN).round(2)
    out["flagged"] = out["bin_start"] >= CUT - 1e-9
    out["range"] = out.apply(lambda r: f"{r['bin_start']:.0%} to {r['bin_end']:.0%}", axis=1)
    pad, width = 0.004, (BIN - 0.008) / max(len(services), 1)
    slot = out["service_name"].map({s: i for i, s in enumerate(services)})
    out["x"] = out["bin_start"] + pad + slot * width
    out["x2"] = out["x"] + width
    return out.sort_values(["bin_start", "service_name"]).reset_index(drop=True)


# --- words -------------------------------------------------------------------------------------
def when(ts: pd.Timestamp) -> str:
    """'Nov 24, 2026, 9:43 AM ET'."""
    local = ts.tz_convert(data.TZ)
    return f"{local:%b} {local.day}, {local:%Y}, {local:%I:%M %p} ET".replace(", 0", ", ")


def day(ts) -> str:
    return f"{ts:%b} {ts.day}, {ts:%Y}"


def absent_note(services_present: list[str]) -> str | None:
    missing = [s for s in data.MODEL_SERVICES if s not in services_present]
    if not missing:
        return None
    return " ".join(f"No {ui.SHORT_NAMES.get(s, s).lower()} in the queue today: {ABSENT[s]}."
                    for s in missing)


def trust_title(checks: pd.DataFrame, run: pd.Series | None) -> str:
    flagged, rest = checks.loc["Flagged (50%+)"], checks.loc["Not flagged"]
    if flagged["cases"] and rest["cases"]:
        gap = flagged["rate"] - rest["rate"]
        pair = f"flagged cases went overdue {flagged['rate']:.0%} of the time, the rest {rest['rate']:.0%}"
        if gap <= 0:
            return f"No edge so far: {pair}"
        if gap < 0.15:
            return f"A modest edge: {pair}"
        return pair[0].upper() + pair[1:]
    if run is not None and pd.notna(run["auc"]):
        return (f"AUC {run['auc']:.3f} vs a baseline of {run['baseline_auc']:.3f}; no scored case "
                "has a known outcome yet")
    return "No training run or live outcome recorded yet"


def neighborhood_title(table: pd.DataFrame) -> str:
    top = table.drop_duplicates("neighborhood").iloc[0]
    tied = table.drop_duplicates("neighborhood")
    tied = tied[tied["total"] == top["total"]]
    if len(tied) > 1:
        names = ", ".join(tied["neighborhood"].iloc[:-1]) + f" and {tied['neighborhood'].iloc[-1]}"
        return f"{names} have the most flagged cases ({int(top['total'])} each)"
    return (f"{top['neighborhood']} has the most flagged cases: {int(top['total'])} of its "
            f"{int(top['scored'])} open scored cases")


# --- charts ------------------------------------------------------------------------------------
def neighborhood_chart(table: pd.DataFrame, services: list[str]) -> alt.LayerChart:
    """Flagged cases per neighborhood, most first, one bar per service in its own color (side by
    side when both are present). Counts sit beside each bar in neutral ink, in place of an x-axis."""
    table = table.assign(share=(table["total"] / table["scored"]).map(lambda v: data.pct(v, 0)))
    order = list(dict.fromkeys(table["neighborhood"]))
    two = len(services) > 1
    base = alt.Chart(table).encode(
        y=alt.Y("neighborhood:N", title=None, sort=order,
                axis=alt.Axis(domain=False, ticks=False, labelPadding=8, labelLimit=180,
                              labelColor=ui.INK, labelFontSize=12)),
        x=alt.X("flagged:Q", axis=None,
                scale=alt.Scale(domain=[0, float(table["flagged"].max()) * 1.15], nice=False)),
        tooltip=[alt.Tooltip("neighborhood:N", title="Neighborhood"), ui.tip_service(),
                 ui.tip_count("flagged", "Flagged (50%+)"),
                 ui.tip_count("total", "Flagged, all services"),
                 ui.tip_count("scored", "Open cases scored"),
                 alt.Tooltip("share:N", title="Share flagged")],
        **({"yOffset": alt.YOffset("service_name:N", sort=services)} if two else {}),
    )
    bars = base.mark_bar(cornerRadiusEnd=4, height=alt.RelativeBandSize(0.68 / (2 if two else 1))
                         ).encode(color=ui.color_by_service(services))
    counts = base.mark_text(color=ui.INK, align="left", dx=6, fontSize=11).encode(
        text=alt.Text("flagged:Q", format=",.0f"))
    return alt.layer(bars, counts).properties(height=alt.Step(30 if two else 24))


def histogram_chart(bins: pd.DataFrame, services: list[str]) -> alt.LayerChart:
    """Open cases per score bin in the service's color; bins below the cut are lighter. A dashed
    neutral rule marks the 50% cut."""
    x = alt.X("x:Q", title=None, scale=alt.Scale(domain=[0, 1], nice=False),
              axis=alt.Axis(format=".0%", values=[i / 5 for i in range(6)], grid=False))
    bars = alt.Chart(bins).mark_bar(cornerRadiusEnd=4).encode(
        x=x, x2="x2:Q", y=ui.y_count("cases"), y2=alt.datum(0),
        color=ui.color_by_service(services),
        opacity=alt.when(alt.datum.flagged).then(alt.value(1)).otherwise(alt.value(0.45)),
        tooltip=[ui.tip_service(), alt.Tooltip("range:N", title="Score"),
                 ui.tip_count("cases", "Open cases")],
    )
    cut = alt.Chart(pd.DataFrame({"x": [CUT], "label": [f"Flagged: {CUT:.0%} and above"]})).encode(
        x=alt.X("x:Q"), tooltip=alt.Tooltip("label:N", title="Cut"))
    rule = cut.mark_rule(color=ui.GOAL, strokeDash=[4, 4], strokeWidth=1.5)
    label = cut.mark_text(color=ui.GOAL, align="left", baseline="top", dx=6, dy=2, fontSize=11,
                          fontWeight=500).encode(y=alt.value(0), text="label:N")
    return alt.layer(bars, rule, label)


# --- page --------------------------------------------------------------------------------------
scores, health, live = data.at_risk(), data.model_health(), data.live_eval()
now = data.now()
scored_on = scores["scored_date"].max()

ui.page_header(
    "Early Warning",
    "Which open cases does the model say are most likely to go overdue, and how far should we "
    "trust it?",
    scope=(f"Open cases scored {day(scored_on)}" if pd.notna(scored_on) else "Open cases scored daily"),
)

definitions = [
    ("Score", "the model's estimated chance that a case misses its target close date, from what was "
     "known when it opened. A logistic regression in BigQuery ML, built by the team's model side."),
    ("Flagged", f"a score of {CUT:.0%} or above. It ranks the queue; it is not a verdict on any one case."),
    ("What it predicts", f"{ui.RULE_311}. Target close date = open date + the service's target "
     "window (14 days for streetlight outages, about 1 day for potholes). Overdue = not closed by then."),
    ("When scoring runs", "daily, after the data load. Each open case keeps its latest score and "
     "leaves the queue once its outcome is known."),
    ("A missing service", f"potholes are usually absent: {ABSENT['Pothole']}. Both services appear "
     "on days when they have open scored cases."),
    ("Days to target", f"from now ({when(now)}) to the target close date. Below zero: already past "
     "target, so overdue if it is still open; the queue reflects the last data load."),
    ("AUC, precision, recall", "from the latest training run's validation cases. AUC 0.5 is a coin "
     "flip and 1.0 is perfect; the baseline is the comparison model the model team records with "
     "each run. Precision: flagged cases that went overdue. Recall: overdue cases that were flagged."),
    ("Live check", "cases scored in earlier runs whose outcome is now known; the share that went "
     "overdue comes from summed counts."),
]

if scores.empty and data.SOURCE == "local":
    with ui.card("No model scores to show", "Local sample from the public 311 API", key="empty"):
        st.info("The model's scores live only in BigQuery (the model team's mlops views), so local "
                "mode has none to show. Run the app against BigQuery to see the queue and how far "
                "to trust it.", icon=":material/info:")
    ui.definitions(definitions)
    st.stop()

rows = queue(scores, now)
present = [s for s in data.MODEL_SERVICES if s in set(rows["service_name"])]
services = present + sorted(s for s in set(rows["service_name"]) if s not in data.MODEL_SERVICES)
top = headline(rows)
run = latest_run(health)
checks = live_check(live)
note = absent_note(present)
runs_used = ", ".join(sorted(rows["training_run_id"].dropna().unique())) or "n/a"

# 1. The headline: how many open cases are scored and flagged, and how soon they come due.
with ui.card(f"{top['flagged']} of {top['scored']} open cases are flagged as likely to go overdue"
             if top["scored"] else "No open case is waiting on an outcome",
             f"Score {CUT:.0%} or above = flagged · scored {day(scored_on) if pd.notna(scored_on) else 'n/a'} "
             f"with model run {runs_used}", key="headline"):
    with ui.flow("headline-kpis", min_width=140):
        ui.kpi("Open cases scored", data.num(top["scored"]),
               note=" · ".join(f"{ui.SHORT_NAMES.get(s, s)} {data.num(n)}"
                               for s, n in sorted(top["by_service"].items(),
                                                  key=lambda kv: services.index(kv[0]))) or None,
               help="Open cases whose outcome isn't known yet, each with its latest daily score. "
                    "Scored cases that have since closed are left out.")
        ui.kpi(f"Flagged ({CUT:.0%}+)", data.num(top["flagged"]),
               note=f"{data.pct(top['flagged'] / top['scored'], 0)} of scored" if top["scored"] else None,
               help=f"Open cases the model scores at {CUT:.0%} or above.")
        ui.kpi(f"Flagged, due in {SOON_DAYS} days", data.num(top["soon"]),
               note=(f"incl. {top['past']} already past target" if top["past"]
                     else (f"of {data.num(top['flagged'])} flagged" if top["flagged"] else None)),
               help=f"Flagged cases whose target close date is within {SOON_DAYS} days of now "
                    f"({when(now)}), or already past it. These are the ones to act on first.")
    if note:
        st.caption(f":material/info: {note}")

# 2. How far to trust it: next to the headline, never in a footnote.
flagged_check, rest_check, all_check = (checks.loc[g] for g in ("Flagged (50%+)", "Not flagged", "All judged"))
live_known = live.dropna(subset=["actual"])
first, last = live_known["scored_date"].min(), live_known["scored_date"].max()
live_span = ("no scored case has a known outcome yet" if not len(live_known)
             else f"cases scored {day(first)}" if first == last
             else f"cases scored {day(first)} to {day(last)}")
with ui.card(trust_title(checks, run),
             (f"Validation: latest training run {run['run_id']} ({day(run['created_at'])}), "
              f"{data.num(run['val_rows'])} cases" if run is not None else "No training run recorded")
             + f" · live check: {live_span}, outcome now known", key="trust"):
    with ui.flow("trust-kpis", min_width=170):
        ui.kpi("AUC", "n/a" if run is None or pd.isna(run["auc"]) else f"{run['auc']:.3f}",
               note=None if run is None or pd.isna(run["baseline_auc"])
               else f"baseline {run['baseline_auc']:.3f}",
               help="How well the score ranks overdue cases above on-time ones, on the run's "
                    "validation cases: 0.5 is a coin flip, 1.0 perfect. The baseline is the "
                    "comparison model recorded with the same run.")
        ui.kpi("Precision", data.pct(None if run is None else run["prec"], 0),
               note="flagged that went overdue",
               help="Validation cases: of those scored 50%+, the share that went overdue.")
        ui.kpi("Recall", data.pct(None if run is None else run["rec"], 0),
               note="overdue that were flagged",
               help="Validation cases: of those that went overdue, the share the model scored 50%+.")
        ui.kpi("Live check, flagged", data.pct(flagged_check["rate"], 0),
               note=f"{data.num(flagged_check['overdue'])} of {data.num(flagged_check['cases'])} went overdue",
               help="Cases scored 50%+ in earlier daily runs whose outcome is now known.")
        ui.kpi("Live check, not flagged", data.pct(rest_check["rate"], 0),
               note=f"{data.num(rest_check['overdue'])} of {data.num(rest_check['cases'])} went overdue",
               help="Cases scored under 50% in earlier daily runs whose outcome is now known.")
    if all_check["cases"]:
        st.caption(
            f"Most cases go overdue either way ({data.pct(all_check['rate'], 0)} of the "
            f"{data.num(all_check['cases'])} judged so far), and the model is only modestly better "
            f"than its baseline. Use the score to decide which cases to look at first, not as a "
            f"prediction for any single case.")

# 3. The queue: flagged cases, most at risk first.
flagged_rows = rows[rows["flagged"]]


def queue_table(frame: pd.DataFrame) -> pd.DataFrame:
    return pd.DataFrame({
        "Case": frame["case_id"],
        "Service": frame["service_name"],
        "Neighborhood": frame["neighborhood"],
        "Team": frame["team_at_open"],
        "Opened": frame["open_date"].dt.tz_convert(data.TZ).dt.tz_localize(None),
        "Target date": frame["target_date"].dt.tz_convert(data.TZ).dt.tz_localize(None),
        "Days to target": frame["days_to_target"],
        "Risk": frame["overdue_prob"] * 100,
    })


QUEUE_CONFIG = {
    "Case": st.column_config.TextColumn(pinned=True),
    "Opened": st.column_config.DatetimeColumn(format="MMM D, h:mm a"),
    "Target date": st.column_config.DatetimeColumn(format="MMM D, h:mm a"),
    "Days to target": st.column_config.NumberColumn(format="%.1f"),
    "Risk": ui.share_column("Risk"),
}

with ui.card(f"The queue: {top['flagged']} flagged cases, most at risk first" if top["flagged"]
             else "The queue: no open case is flagged",
             f"Open cases scored {CUT:.0%} or above, sorted by score · days to target from now "
             f"({when(now)}); times in ET", key="queue"):
    if flagged_rows.empty:
        st.info("No open case scores 50% or above right now." if top["scored"]
                else "No open case is waiting on an outcome, so there is nothing to score.")
    else:
        st.dataframe(queue_table(flagged_rows), hide_index=True, placeholder="n/a", width="stretch",
                     height=min(420, 38 + 35 * len(flagged_rows)), column_config=QUEUE_CONFIG)

# 4. Where the flagged cases are, and the spread of scores.
places = by_neighborhood(rows, services)
bins = histogram(rows, services)
with ui.flow("where", weights=[3, 2]):
    if places.empty:
        with ui.card("Flagged cases by neighborhood", f"Open cases scored {CUT:.0%} or above",
                     key="neighborhoods"):
            st.info("No flagged cases to place.")
    else:
        with ui.card(neighborhood_title(places),
                     f"Flagged open cases (score {CUT:.0%}+) by the neighborhood on the 311 case · top "
                     f"{TOP_NEIGHBORHOODS}, most first", key="neighborhoods"):
            ui.chart(neighborhood_chart(places, services), id="neighborhoods", height=None,
                     alt_text="Neighborhoods with the most flagged open cases")
    if bins.empty:
        with ui.card("Spread of scores", "Open cases by model score", key="scores"):
            st.info("No open case has a score.")
    else:
        with ui.card(f"Scores run from {rows['overdue_prob'].min():.0%} to "
                     f"{rows['overdue_prob'].max():.0%}; {data.pct(top['flagged'] / top['scored'], 0)} "
                     f"sit at or above the cut",
                     f"Open cases per 5-point score band · darker bars are flagged ({CUT:.0%}+)",
                     key="scores"):
            ui.chart(histogram_chart(bins, services), id="scores", height=280,
                     alt_text="Histogram of open cases by model score, with the 50% cut marked")

# 5. How to read this.
ui.definitions(definitions)

# 6. The numbers behind every card.
teams = rows.groupby(["team_at_open", "service_name"], dropna=False).agg(
    scored=("case_id", "size"), flagged=("flagged", "sum")).reset_index() \
    .sort_values(["flagged", "scored"], ascending=False)
runs = health.sort_values("created_at", ascending=False)
ui.show_data([
    ("Every open scored case, most at risk first", queue_table(rows).assign(
        Flagged=rows["flagged"].map({True: "Yes", False: "No"}),
        District=rows["public_works_district"], Run=rows["training_run_id"]), QUEUE_CONFIG),
    ("Flagged cases by neighborhood (top neighborhoods)", pd.DataFrame({
        "Neighborhood": places["neighborhood"], "Service": places["service_name"],
        "Flagged": places["flagged"], "Flagged, all services": places["total"],
        "Open cases scored": places["scored"],
    }), {"Flagged": ui.COUNT_COLUMN, "Flagged, all services": ui.COUNT_COLUMN,
         "Open cases scored": ui.COUNT_COLUMN}),
    ("Open scored cases by team at open", pd.DataFrame({
        "Team": teams["team_at_open"], "Service": teams["service_name"],
        "Open cases scored": teams["scored"], "Flagged": teams["flagged"],
    }), {"Open cases scored": ui.COUNT_COLUMN, "Flagged": ui.COUNT_COLUMN}),
    ("Score bands", pd.DataFrame({
        "Service": bins["service_name"], "Score": bins["range"], "Open cases": bins["cases"],
        "Flagged": bins["flagged"].map({True: "Yes", False: "No"}),
    }), {"Open cases": ui.COUNT_COLUMN}),
    ("Live check: outcome of cases scored earlier", pd.DataFrame({
        "Group": checks.index, "Cases judged": checks["cases"].values,
        "Went overdue": checks["overdue"].values, "Share overdue": checks["rate"].values * 100,
    }), {"Cases judged": ui.COUNT_COLUMN, "Went overdue": ui.COUNT_COLUMN,
         "Share overdue": ui.PERCENT_COLUMN}),
    ("Training runs, newest first", pd.DataFrame({
        "Run": runs["run_id"], "Created": runs["created_at"].dt.tz_convert(data.TZ).dt.tz_localize(None),
        "Status": runs["status"], "AUC": runs["auc"], "Baseline AUC": runs["baseline_auc"],
        "Precision": runs["prec"] * 100, "Recall": runs["rec"] * 100,
        "Validation cases": runs["val_rows"],
    }), {"Created": st.column_config.DatetimeColumn(format="MMM D, YYYY, h:mm a"),
         "AUC": st.column_config.NumberColumn(format="%.3f"),
         "Baseline AUC": st.column_config.NumberColumn(format="%.3f"),
         "Precision": ui.PERCENT_COLUMN, "Recall": ui.PERCENT_COLUMN,
         "Validation cases": ui.COUNT_COLUMN}),
])

ui.footnote(
    f"Scores, training runs and the live check come from the model team's views in BigQuery "
    f"({data.MLOPS_DATASET}.v_at_risk_cases, v_model_health, live_eval_cases). This page only reads "
    "them, leaving out scored cases that have since closed; nothing here is estimated by the "
    "dashboard."
)
