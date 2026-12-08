"""
Step 3, exploratory (run AFTER seeing 02's results, so treat as a reading aid, not a test).

02 found no clear gain on validation but a small gain on test, mostly from the coldest-night
feature. Temperature falls steadily from September to December, so it could be standing in for
"later in the year" rather than for weather. This script asks:
  - does the gain come from rain, wind and thunder, or from the temperature features?
  - does a plain calendar trend (days since May 1) give the same gain as weather?
  - does weather add anything once that trend is in the model?

    python analysis/weather_ablation/03_posthoc.py sample_data/cases_with_weather.csv [results.json]
"""
import json
import sys

import numpy as np
import pandas as pd
from sklearn.compose import ColumnTransformer
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import roc_auc_score
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import OneHotEncoder, StandardScaler

SRC = sys.argv[1]
OUT = sys.argv[2] if len(sys.argv) > 2 else None
CAT = ["service_name", "team_at_open", "neighborhood", "public_works_district", "report_source", "open_dow", "open_hour"]
NUM = ["target_window_hours", "team_open_backlog"]
SHOCK = ["wx_prcp_3d_in", "wx_prcp_7d_in", "wx_wet_days_7d", "wx_max_gust_3d_mph", "wx_thunder_days_3d"]
TEMP = ["wx_freeze_thaw_days_30d", "wx_tmin_min_7d_f"]
N_BOOT, SEED = 2000, 882

df = pd.read_csv(SRC)
df = df[df["is_overdue"].notna()].copy()
df["is_overdue"] = df["is_overdue"].astype(int)
for c in CAT:
    df[c] = df[c].astype(str)
df["days_since_may1"] = (pd.to_datetime(df["as_of_date"]) - pd.Timestamp("2026-05-01")).dt.days
parts = {s: df[df["split"] == s].reset_index(drop=True) for s in ["train", "validation", "test"]}
train = parts["train"]


def fit(num_cols):
    pre = ColumnTransformer([("cat", OneHotEncoder(handle_unknown="ignore"), CAT), ("num", StandardScaler(), num_cols)])
    m = make_pipeline(pre, LogisticRegression(C=1.0, class_weight="balanced", max_iter=5000))
    m.fit(train[CAT + num_cols], train["is_overdue"])
    return {s: m.predict_proba(parts[s][CAT + num_cols])[:, 1] for s in ["validation", "test"]}


def delta(s, a, b):
    d = parts[s]
    y, days = d["is_overdue"].to_numpy(), d["as_of_date"].to_numpy()
    point = roc_auc_score(y, a) - roc_auc_score(y, b)
    groups = [np.flatnonzero(days == g) for g in np.unique(days)]
    rng = np.random.default_rng(SEED)
    out = []
    for _ in range(N_BOOT):
        t = np.concatenate([groups[i] for i in rng.integers(0, len(groups), len(groups))])
        out.append(roc_auc_score(y[t], a[t]) - roc_auc_score(y[t], b[t]))
    lo, hi = np.percentile(out, [2.5, 97.5])
    return round(float(point), 4), [round(float(lo), 4), round(float(hi), 4)]


arms = {"base": fit(NUM), "shock": fit(NUM + SHOCK), "temp": fit(NUM + TEMP), "all": fit(NUM + SHOCK + TEMP),
        "trend": fit(NUM + ["days_since_may1"]), "trend_all": fit(NUM + ["days_since_may1"] + SHOCK + TEMP),
        "trend_shock": fit(NUM + ["days_since_may1"] + SHOCK)}
tests = [("rain, wind, thunder only vs base", "shock", "base"),
         ("temperature features only vs base", "temp", "base"),
         ("all weather vs base (same as 02)", "all", "base"),
         ("calendar trend only vs base", "trend", "base"),
         ("all weather on top of the trend", "trend_all", "trend"),
         ("rain, wind, thunder on top of the trend", "trend_shock", "trend")]
res = {}
print(f"{'comparison':42s} {'validation':>26s} {'test':>26s}")
for label, a, b in tests:
    row = {}
    for s in ["validation", "test"]:
        p, ci = delta(s, arms[a][s], arms[b][s])
        row[s] = {"delta": p, "ci95": ci}
    res[label] = row
    print(f"{label:42s} " + " ".join(f"{row[s]['delta']:+.3f} [{row[s]['ci95'][0]:+.3f}, {row[s]['ci95'][1]:+.3f}]".rjust(26) for s in ["validation", "test"]))
print("\nAUC by arm:", {k: {s: round(float(roc_auc_score(parts[s]['is_overdue'], v[s])), 3) for s in v} for k, v in arms.items()})
t = parts["test"]
print("coldest night in the 7-day window (F), train range:", train["wx_tmin_min_7d_f"].min(), "to", train["wx_tmin_min_7d_f"].max(),
      "| test range:", t["wx_tmin_min_7d_f"].min(), "to", t["wx_tmin_min_7d_f"].max(),
      "| test rows colder than anything in train:", int((t["wx_tmin_min_7d_f"] < train["wx_tmin_min_7d_f"].min()).sum()), "of", len(t))
if OUT:
    json.dump(res, open(OUT, "w"), indent=2)
