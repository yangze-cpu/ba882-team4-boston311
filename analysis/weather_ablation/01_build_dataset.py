"""
Step 1 of the weather ablation: one row per model case with weather features for EVERY case.

The warehouse only has weather for recent cases (no backfill yet), so the wx_* columns are rebuilt
here from the team's own SQL run locally:

    pip install requests duckdb sqlglot pyyaml pandas google-cloud-bigquery db-dtypes
    python -m include.weather --start 2025-06-01 --out sample_data
    python tests/run_dbt_locally.py --data sample_data --save sample_data/warehouse.duckdb
    python analysis/weather_ablation/01_build_dataset.py sample_data/warehouse.duckdb sample_data/cases_with_weather.csv

Reads BigQuery with SELECT only. Writes nothing to BigQuery. Needs application-default credentials
(`gcloud auth application-default login`) or GOOGLE_APPLICATION_CREDENTIALS.

It also checks the local weather against the warehouse's: the daily values on every day the warehouse
has, and the lagged features wherever the warehouse's window is whole. Until the weather history is
backfilled the warehouse starts on 11/17/2026, so its earliest windows are cut short and can differ.
"""
import sys
from zoneinfo import ZoneInfo

import duckdb
import pandas as pd
from google.cloud import bigquery

WAREHOUSE, OUT = sys.argv[1], sys.argv[2]
PROJECT = "ba882-team4-boston311"
WX = ["wx_prcp_3d_in", "wx_prcp_7d_in", "wx_wet_days_7d", "wx_max_gust_3d_mph", "wx_thunder_days_3d",
      "wx_snow_7d_in", "wx_snow_30d_in", "wx_freeze_thaw_days_14d", "wx_freeze_thaw_days_30d",
      "wx_tmin_min_7d_f", "wx_icing_days_7d"]

bq = bigquery.Client(project=PROJECT)
cases = bq.query(f"select * from `{PROJECT}.boston311.fct_case_features`").result().to_dataframe()
print(f"fct_case_features: {len(cases)} rows; splits: {cases['split'].value_counts(dropna=False).to_dict()}")

con = duckdb.connect(WAREHOUSE, read_only=True)
local = con.sql("select * from main.int_weather__as_of").df()
local["as_of_date"] = pd.to_datetime(local["as_of_date"]).dt.date
print(f"local int_weather__as_of: {len(local)} as-of dates, {local['as_of_date'].min()} to {local['as_of_date'].max()}")

# same join key as fct_case_features: date(open_date, 'America/New_York')
cases["as_of_date"] = pd.to_datetime(cases["open_date"], utc=True).dt.tz_convert(ZoneInfo("America/New_York")).dt.date
local = local.rename(columns={c: "l_" + c for c in local.columns if c != "as_of_date"})
df = cases.merge(local, on="as_of_date", how="left")
assert len(df) == len(cases)

# ---- check 1: local daily weather equals the warehouse's dim_weather_daily on the days it has
wh = bq.query(f"select weather_date, tmax_f, tmin_f, prcp_in, snow_in, max_gust_mph from `{PROJECT}.boston311.dim_weather_daily`").result().to_dataframe()
ld = con.sql("select weather_date, tmax_f, tmin_f, prcp_in, snow_in, max_gust_mph from main.dim_weather_daily").df()
wh["weather_date"] = pd.to_datetime(wh["weather_date"]).dt.date
ld["weather_date"] = pd.to_datetime(ld["weather_date"]).dt.date
m = wh.merge(ld, on="weather_date", suffixes=("_wh", "_local"))
diffs = {c: int((~((m[c + "_wh"].astype("float64") - m[c + "_local"].astype("float64")).abs() <= 1e-6)
                 & ~(m[c + "_wh"].isna() & m[c + "_local"].isna())).sum())
         for c in ["tmax_f", "tmin_f", "prcp_in", "snow_in", "max_gust_mph"]}
print(f"\nCHECK 1 dim_weather_daily: {len(m)} of {len(wh)} warehouse days found locally; value mismatches {diffs}")
assert len(m) == len(wh) and not any(diffs.values()), "local daily weather differs from the warehouse"

# ---- check 2: local features equal the warehouse's wherever the warehouse's window is whole.
# The warehouse starts on its first loaded day, so a window reaching back before that day is cut short there.
first_day = pd.Timestamp(wh["weather_date"].min())
has = df["wx_through_date"].notna()
through = pd.to_datetime(df["wx_through_date"])
print(f"warehouse has weather for {int(has.sum())} rows (first day {first_day.date()}); local has it for {int(df['l_wx_through_date'].notna().sum())} of {len(df)}")
same_date = pd.to_datetime(df.loc[has, "wx_through_date"]).dt.date == pd.to_datetime(df.loc[has, "l_wx_through_date"]).dt.date
assert bool(same_date.all()), "wx_through_date differs from the warehouse"
bad_whole = 0
for c in WX:
    days = int(c.split("_")[-2].rstrip("d")) if c.endswith("_in") or c.endswith("_mph") or c.endswith("_f") else int(c.split("_")[-1].rstrip("d"))
    whole = has & (through >= first_day + pd.Timedelta(days=days - 1))
    a, b = df[c].astype("float64"), df["l_" + c].astype("float64")
    bad = ~((a - b).abs() <= 1e-6) & ~(a.isna() & b.isna())
    bad_whole += int((bad & whole).sum())
    print(f"  {c}: {days}-day window, whole on {int(whole.sum())} rows, mismatches there {int((bad & whole).sum())}; "
          f"mismatches on the {int((has & ~whole).sum())} cut-short rows {int((bad & has & ~whole).sum())}")
print("CHECK 2", "PASS" if bad_whole == 0 else f"FAIL ({bad_whole} mismatches where the warehouse window is whole)")
assert bad_whole == 0

keep = ["case_id", "open_date", "as_of_date", "is_overdue", "split", "service_name", "team_at_open", "neighborhood",
        "public_works_district", "report_source", "target_window_hours", "open_dow", "open_hour", "open_month",
        "team_open_backlog", "l_wx_through_date", "l_wx_is_window_complete"] + ["l_" + c for c in WX]
out = df[keep].rename(columns={c: c[2:] for c in keep if c.startswith("l_")})
out.to_csv(OUT, index=False)
lab = out[out["is_overdue"].notna()]
print(f"\nwrote {OUT}: {len(out)} rows, {len(lab)} labeled; weather missing on {int(lab['wx_through_date'].isna().sum())} labeled rows; "
      f"window incomplete on {int((lab['wx_is_window_complete'] == False).sum())}")
print(lab.groupby(["split", "service_name"]).agg(n=("is_overdue", "size"), overdue=("is_overdue", "mean")).round(3).to_string())
