"""
First look: do the lagged weather features say anything about which cases go overdue?

Univariate and confounded with season and crew backlog, so it's a reason to keep weather in the
Phase 2 feature set (and test it by ablation), not a result.

Uses the team's rules (include/dbt/models/marts/fct_case_features.sql):
- label from dates: null until the target date has passed; closed -> closed after target;
  not closed -> overdue
- model window: services in model_services, opened on or after model_start_date (2026-05-01,
  "one stable target rule per service from here")
- split: train before 2026-09-01, validation to 2026-09-20, test after

    python tests/run_dbt_locally.py --data sample_data --save sample_data/warehouse.duckdb
    python analysis/weather_first_look.py                    # the model window
    python analysis/weather_first_look.py --since 2025-08-01 # all of NEW SYSTEM, both target rules
"""

import argparse
import math
from datetime import datetime, timezone

import duckdb
import requests

CKAN_SQL = "https://data.boston.gov/api/3/action/datastore_search_sql"
RESOURCE = "254adca6-64ab-4c5c-9fc0-a6da622be185"  # 311 NEW SYSTEM
SERVICES = ("Pothole", "Street Light Outage")       # model_services
MODEL_START = "2026-05-01"                          # model_start_date
VALIDATION_START, TEST_START = "2026-09-01", "2026-09-21"
PAGE = 5000

# Conditions on the lagged window. The winter ones are listed to show they never happen after 5/1.
SPLITS = {
    "Pothole": [
        ("0.5+ in of rain in the 3 days", "wx_prcp_3d_in >= 0.5"),
        ("1+ in of rain in the 7 days", "wx_prcp_7d_in >= 1"),
        ("3+ wet days in the 7 days", "wx_wet_days_7d >= 3"),
        ("thunder in the 3 days", "wx_thunder_days_3d > 0"),
        ("freeze-thaw day in the 14 days", "wx_freeze_thaw_days_14d > 0"),
    ],
    "Street Light Outage": [
        ("0.5+ in of rain in the 3 days", "wx_prcp_3d_in >= 0.5"),
        ("gust of 40+ mph in the 3 days", "wx_max_gust_3d_mph >= 40"),
        ("thunder in the 3 days", "wx_thunder_days_3d > 0"),
        ("freeze-thaw day in the 14 days", "wx_freeze_thaw_days_14d > 0"),
        ("snow in the 7 days", "wx_snow_7d_in > 0"),
        ("icing (glaze/sleet) in the 7 days", "wx_icing_days_7d > 0"),
    ],
}


def pull_cases() -> list[dict]:
    rows, offset = [], 0
    while True:
        sql = (f'SELECT case_id, service_name, case_status, open_date, close_date, target_close_date FROM "{RESOURCE}" '
               f"WHERE service_name IN {SERVICES} ORDER BY _id LIMIT {PAGE} OFFSET {offset}")
        resp = requests.get(CKAN_SQL, params={"sql": sql}, timeout=120)
        resp.raise_for_status()
        page = resp.json()["result"]["records"]
        rows += page
        if len(page) < PAGE:
            return rows
        offset += PAGE


def wilson(k: int, n: int, z: float = 1.96) -> tuple[float, float]:
    if n == 0:
        return (float("nan"), float("nan"))
    p = k / n
    centre = (p + z * z / (2 * n)) / (1 + z * z / n)
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / (1 + z * z / n)
    return centre - half, centre + half


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--since", default=MODEL_START, help="earliest open date (default: model_start_date)")
    args = parser.parse_args()

    con = duckdb.connect("sample_data/warehouse.duckdb")
    cases = pull_cases()
    con.execute("create or replace temp table cases as select * from (select unnest($1, recursive := true))", [cases])
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    con.execute(f"""
        create or replace temp table labeled as
        with c as (
            select
                case_id, service_name, case_status,
                cast(open_date as timestamptz)         as open_date,
                cast(close_date as timestamptz)        as close_date,
                cast(target_close_date as timestamptz) as target_close_date
            from cases
        )
        select
            c.*,
            case when case_status = 'Closed' then close_date > target_close_date else true end as is_overdue,
            case
                when open_date < timestamptz '{VALIDATION_START} 00:00:00+00' then 'train'
                when open_date < timestamptz '{TEST_START} 00:00:00+00' then 'validation'
                else 'test'
            end as split,
            w.*
        from c
        join int_weather__as_of w
          on w.as_of_date = cast(timezone('America/New_York', open_date) as date)
        where open_date >= timestamptz '{args.since} 00:00:00+00'
          and target_close_date < timestamptz '{now}+00'   -- label known (the starter's eligibility rule)
          and w.wx_is_window_complete
    """)

    print(f"{len(cases):,} cases pulled; opened since {args.since}, labeled, joined to complete weather windows:")
    for svc, split, n, rate in con.execute("""
        select service_name, split, count(*), avg(is_overdue::int) from labeled
        group by 1, 2 order by 1, case split when 'train' then 1 when 'validation' then 2 else 3 end
    """).fetchall():
        print(f"  {svc:22} {split:10} {n:>6,} cases, {rate:.1%} overdue")

    print("\noverdue rate when the lagged window had ... (95% Wilson CI)")
    print("'within month' compares yes vs no inside each calendar month, then averages the gaps")
    print("weighted by the smaller group, so drift in the rate over time can't drive it")
    for svc, tests in SPLITS.items():
        print(f"\n{svc}")
        for label, cond in tests:
            groups = con.execute(f"""
                select ({cond}) as flag, sum(is_overdue::int), count(*)
                from labeled where service_name = '{svc}' group by 1 order by 1 desc
            """).fetchall()
            if len(groups) == 1:
                print(f"  {label:36} never true or never false here (n={groups[0][2]:,}): no signal to learn")
                continue
            for flag, k, n in groups:
                lo, hi = wilson(int(k), n)
                print(f"  {label:36} {'yes' if flag else 'no ':3}  {k / n:6.1%}  [{lo:5.1%}, {hi:5.1%}]  n={n:,}")
            gap, months = con.execute(f"""
                with m as (
                    select strftime(open_date, '%Y-%m') as month,
                           avg(is_overdue::int) filter (where {cond})       as rate_yes,
                           avg(is_overdue::int) filter (where not ({cond})) as rate_no,
                           least(count(*) filter (where {cond}), count(*) filter (where not ({cond}))) as w
                    from labeled where service_name = '{svc}' group by 1
                )
                select sum((rate_yes - rate_no) * w) / sum(w), count(*) from m where w >= 10
            """).fetchone()
            if gap is not None:
                print(f"  {'':36} within month: {gap:+.1%} points ({months} months with 10+ cases each way)")

    print("\nby month")
    for row in con.execute("""
        select service_name, strftime(open_date, '%Y-%m') m, count(*), avg(is_overdue::int)
        from labeled group by 1, 2 order by 1, 2
    """).fetchall():
        print(f"  {row[0]:22} {row[1]}  n={row[2]:>4}  {row[3]:.1%}")


if __name__ == "__main__":
    main()
