"""
Step 2 of the weather ablation: the overdue model with and without the lagged weather features.

    pip install pandas scikit-learn
    python analysis/weather_ablation/02_ablation.py sample_data/cases_with_weather.csv [results.json]

Offline stand-in for the production model (BigQuery ML logistic regression, l2_reg=1.0,
auto_class_weights) with the same nine features, the same time split and the same label:
scikit-learn LogisticRegression, L2, class_weight="balanced", strings one-hot encoded, numbers
standardized. It is not the production model, so compare the two arms with each other, not with
the numbers in mlops.training_run.

Decided before looking at results:
- Metric: ROC AUC, the metric the pipeline promotes on.
- Weather "helps" only if AUC(with) - AUC(without) is above 0 on validation with a 95% interval
  that excludes 0, and has the same sign on test. Anything else is "no clear gain".
- Intervals resample whole open dates (weather is the same for every case opened that day), 2,000 times.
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
WX = ["wx_prcp_3d_in", "wx_prcp_7d_in", "wx_wet_days_7d", "wx_max_gust_3d_mph", "wx_thunder_days_3d",
      "wx_snow_7d_in", "wx_snow_30d_in", "wx_freeze_thaw_days_14d", "wx_freeze_thaw_days_30d",
      "wx_tmin_min_7d_f", "wx_icing_days_7d"]
N_BOOT, SEED = 2000, 882

df = pd.read_csv(SRC)
df = df[df["is_overdue"].notna()].copy()
df["is_overdue"] = df["is_overdue"].astype(int)
for c in CAT:
    df[c] = df[c].astype(str)
parts = {s: df[df["split"] == s].reset_index(drop=True) for s in ["train", "validation", "test"]}
train = parts["train"]

varying = [c for c in WX if train[c].nunique() > 1]
constant = [c for c in WX if c not in varying]
print(f"rows: train {len(train)}, validation {len(parts['validation'])}, test {len(parts['test'])}")
print(f"weather features that vary in train ({len(varying)}): {varying}")
print(f"constant in train, so dropped ({len(constant)}): {constant}")
for s in ["validation", "test"]:
    d = parts[s]
    print(f"  {s}: {d['as_of_date'].nunique()} open dates {d['as_of_date'].min()} to {d['as_of_date'].max()}; "
          f"rows with a freeze-thaw day in the 14-day window: {int((d['wx_freeze_thaw_days_14d'] > 0).sum())}")


def fit(num_cols, C=1.0, cat_cols=CAT):
    pre = ColumnTransformer([("cat", OneHotEncoder(handle_unknown="ignore"), cat_cols),
                             ("num", StandardScaler(), num_cols)] if num_cols else
                            [("cat", OneHotEncoder(handle_unknown="ignore"), cat_cols)])
    model = make_pipeline(pre, LogisticRegression(C=C, class_weight="balanced", max_iter=5000))
    model.fit(train[cat_cols + num_cols], train["is_overdue"])
    return {s: model.predict_proba(parts[s][cat_cols + num_cols])[:, 1] for s in ["validation", "test"]}, model


def boot_delta(d, p_with, p_without, mask=None):
    """AUC(with) - AUC(without) and a 95% interval from resampling whole open dates."""
    y = d["is_overdue"].to_numpy()
    idx = np.arange(len(d)) if mask is None else np.flatnonzero(mask)
    y, a, b, days = y[idx], p_with[idx], p_without[idx], d["as_of_date"].to_numpy()[idx]
    point = roc_auc_score(y, a) - roc_auc_score(y, b)
    groups = [np.flatnonzero(days == g) for g in np.unique(days)]
    rng = np.random.default_rng(SEED)
    deltas = []
    for _ in range(N_BOOT):
        take = np.concatenate([groups[i] for i in rng.integers(0, len(groups), len(groups))])
        if len(np.unique(y[take])) < 2:
            continue
        deltas.append(roc_auc_score(y[take], a[take]) - roc_auc_score(y[take], b[take]))
    lo, hi = np.percentile(deltas, [2.5, 97.5])
    return {"n": int(len(idx)), "days": len(groups), "auc_without": round(float(roc_auc_score(y, b)), 4),
            "auc_with": round(float(roc_auc_score(y, a)), 4), "delta": round(float(point), 4),
            "ci95": [round(float(lo), 4), round(float(hi), 4)]}


results = {"rows": {s: int(len(d)) for s, d in parts.items()}, "weather_features_used": varying, "dropped_constant": constant}

base, _ = fit(NUM)
full, full_model = fit(NUM + varying)
svc, _ = fit([], cat_cols=["service_name"])
print("\nservice-only baseline AUC:", {s: round(float(roc_auc_score(parts[s]["is_overdue"], svc[s])), 4) for s in svc})

print("\nMAIN RESULT (C=1.0): AUC without weather -> with weather, difference, 95% interval")
results["main"] = {}
for s in ["validation", "test"]:
    d = parts[s]
    r = boot_delta(d, full[s], base[s])
    results["main"][s] = {"all": r}
    print(f"  {s:10s} all                  n={r['n']:4d} days={r['days']:3d}  {r['auc_without']:.3f} -> {r['auc_with']:.3f}  "
          f"diff {r['delta']:+.3f}  [{r['ci95'][0]:+.3f}, {r['ci95'][1]:+.3f}]")
    for svc_name in ["Pothole", "Street Light Outage"]:
        r = boot_delta(d, full[s], base[s], mask=(d["service_name"] == svc_name).to_numpy())
        results["main"][s][svc_name] = r
        print(f"  {s:10s} {svc_name:20s} n={r['n']:4d} days={r['days']:3d}  {r['auc_without']:.3f} -> {r['auc_with']:.3f}  "
              f"diff {r['delta']:+.3f}  [{r['ci95'][0]:+.3f}, {r['ci95'][1]:+.3f}]")

print("\nSENSITIVITY to the regularization strength (difference in AUC, all cases)")
results["sensitivity_C"] = {}
for C in [0.01, 0.1, 1.0, 10.0]:
    b, _ = fit(NUM, C)
    f, _ = fit(NUM + varying, C)
    row = {s: round(float(roc_auc_score(parts[s]["is_overdue"], f[s]) - roc_auc_score(parts[s]["is_overdue"], b[s])), 4)
           for s in ["validation", "test"]}
    results["sensitivity_C"][str(C)] = row
    print(f"  C={C:<5}  validation {row['validation']:+.3f}   test {row['test']:+.3f}")

lr = full_model[-1]
names = full_model[0].get_feature_names_out()
coefs = {n.replace("num__", ""): round(float(c), 3) for n, c in zip(names, lr.coef_[0]) if n.replace("num__", "") in varying}
results["weather_coefficients_standardized"] = coefs
print("\nweather coefficients (per 1 standard deviation, log-odds):", coefs)

v = results["main"]["validation"]["all"]
t = results["main"]["test"]["all"]
helps = v["delta"] > 0 and v["ci95"][0] > 0 and t["delta"] > 0
results["verdict"] = "weather helps" if helps else "no clear gain"
print("\nVERDICT by the rule set before running:", results["verdict"])
if OUT:
    json.dump(results, open(OUT, "w"), indent=2)
