"""
Run the weather dbt models and tests in DuckDB on real NOAA data, with no GCP account.

This is a logic check, not a replacement for `dbt build` on BigQuery: the BigQuery SQL is
translated to DuckDB by sqlglot. Same approach as the MBTA repo's check. It builds only the weather
models and tests in include/dbt; the 311 models (incremental merge on raw_311) need BigQuery.

    pip install requests duckdb sqlglot pyyaml
    python -m include.weather --start 2025-06-01 --out sample_data   # one API call, ~500 days
    python tests/run_dbt_locally.py --data sample_data

Besides the dbt tests it:
- loads the newest 10 days a second time, a day EARLIER and with made-up values, like a pull NOAA
  later revised, and loads the real latest pull twice, like a retried Airflow task. Staging must keep
  exactly one row per date, with the real (latest) values.
- recomputes row counts, freeze-thaw days, rain totals and the lagged features straight from the
  JSON file in Python and checks the warehouse tables agree.
- rebuilds with one day deleted, to check the date spine marks it and flags the windows around it.

Exits with code 1 if any error-severity check fails.
"""

import argparse
import glob
import json
import os
import re
import sys
from datetime import date, timedelta

import duckdb
import sqlglot
import yaml

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from include.weather import RAW_COLUMNS  # noqa: E402

DBT_DIR = os.path.join(ROOT, "include", "dbt")


def load_raw(con, path: str, drop_date: str | None = None) -> None:
    cols = "{" + ", ".join(f"{c}: 'varchar'" for c in RAW_COLUMNS) + ", _loaded_at: 'timestamptz', _source: 'varchar'}"
    con.execute("create schema if not exists raw")
    con.execute(f"create table raw.raw_weather as select * from read_json('{path}', format = 'newline_delimited', columns = {cols})")
    # an earlier pull of the newest 10 days with different values, as if NOAA revised them since
    con.execute("""insert into raw.raw_weather
        select * replace (_loaded_at - interval 1 day as _loaded_at, '999' as tmax, '9.99' as prcp)
        from raw.raw_weather where date::date > (select max(date::date) from raw.raw_weather) - 10""")
    # the latest pull loaded twice, like a retried task
    con.execute("""insert into raw.raw_weather
        select * from raw.raw_weather
        where date::date > (select max(date::date) from raw.raw_weather) - 10
          and _loaded_at = (select max(_loaded_at) from raw.raw_weather)""")
    if drop_date:
        con.execute(f"delete from raw.raw_weather where date = '{drop_date}'")
    # BigQuery functions sqlglot doesn't translate faithfully
    con.execute("create macro bq_date_add(d, n) as cast(d + to_days(cast(n as integer)) as date)")


def render(sql: str, variables: dict) -> str:
    """Just enough Jinja for these models: config(), source(), ref(), var()."""
    sql = re.sub(r"\{\{\s*config\(.*?\)\s*\}\}", "", sql, flags=re.S)
    sql = re.sub(r"\{\{\s*source\('\w+',\s*'(\w+)'\)\s*\}\}", r"raw.\1", sql)
    sql = re.sub(r"\{\{\s*ref\('(\w+)'\)\s*\}\}", r"\1", sql)
    sql = re.sub(r"\{\{\s*var\('(\w+)'\)\s*\}\}", lambda m: str(variables[m.group(1)]), sql)
    if "{{" in sql or "{%" in sql:
        raise ValueError("unsupported Jinja in model; extend render()")
    return sql


def to_duckdb(sql: str) -> str:
    # BigQuery's date_add returns a DATE; sqlglot's DuckDB version (date + interval) returns a
    # TIMESTAMP, so route it through a macro that keeps it a DATE
    sql = re.sub(r"\bdate_add\(([^(),]+),\s*interval\s+(\d+)\s+day\)", r"bq_date_add(\1, \2)", sql, flags=re.I)
    return sqlglot.transpile(sql, read="bigquery", write="duckdb")[0]


def build_order(models: dict) -> list[str]:
    """Topological sort on ref() so new models just work."""
    deps = {m: set(re.findall(r"ref\('(\w+)'\)", sql)) & set(models) for m, sql in models.items()}
    order, done = [], set()
    while len(order) < len(models):
        ready = sorted(m for m in models if m not in done and deps[m] <= done)
        if not ready:
            raise ValueError(f"circular refs among {set(models) - done}")
        order += ready
        done |= set(ready)
    return order


def generic_test_sql(name: str, model: str, column: str, args: dict) -> str:
    if name == "unique":
        return f"select {column} from {model} where {column} is not null group by {column} having count(*) > 1"
    if name == "not_null":
        return f"select * from {model} where {column} is null"
    if name == "accepted_values":
        values = ", ".join(f"'{v}'" for v in args["values"])
        return f"select * from {model} where {column} not in ({values})"
    raise ValueError(f"no local version of test '{name}'")


def build(con, variables: dict, quiet: bool = False) -> None:
    models = {os.path.basename(p)[:-4]: open(p).read() for p in glob.glob(f"{DBT_DIR}/models/**/weather/*.sql", recursive=True)}
    if not quiet:
        print("models")
    for m in build_order(models):
        con.execute(f"create table {m} as {to_duckdb(render(models[m], variables))}")
        if not quiet:
            print(f"  {m:24} {con.execute(f'select count(*) from {m}').fetchone()[0]:>7,} rows")


def run_dbt_tests(con, variables: dict) -> int:
    print("dbt tests")
    failures = 0
    for path in glob.glob(f"{DBT_DIR}/models/**/weather/*.yml", recursive=True):
        for model in (yaml.safe_load(open(path)) or {}).get("models", []):
            for column in model.get("columns", []):
                for test in column.get("tests", []):
                    name, spec = (test, {}) if isinstance(test, str) else next(iter(test.items()))
                    spec = spec or {}
                    severity = (spec.get("config") or {}).get("severity", "error")
                    sql = generic_test_sql(name, model["name"], column["name"], spec.get("arguments", spec))
                    n = con.execute(f"select count(*) from ({sql})").fetchone()[0]
                    status = "PASS" if n == 0 else ("WARN" if severity == "warn" else "FAIL")
                    failures += status == "FAIL"
                    print(f"  {status}  {name:16} {model['name']}.{column['name']}" + (f"  ({n:,} rows)" if n else ""))
    for path in sorted(glob.glob(f"{DBT_DIR}/tests/assert_weather_*.sql")):
        sql = open(path).read()
        severity = "warn" if re.search(r"severity\s*=\s*'warn'", sql) else "error"
        n = con.execute(f"select count(*) from ({to_duckdb(render(sql, variables))})").fetchone()[0]
        status = "PASS" if n == 0 else ("WARN" if severity == "warn" else "FAIL")
        failures += status == "FAIL"
        print(f"  {status}  singular         {os.path.basename(path)}" + (f"  ({n:,} rows)" if n else ""))
    return failures


def check(label: str, ok: bool, detail: str = "") -> int:
    print(f"  {'PASS' if ok else 'FAIL'}  {label}" + (f"  ({detail})" if detail and not ok else ""))
    return 0 if ok else 1


def cross_checks(con, records: list[dict], lag: int) -> int:
    """Recompute key numbers from the JSON file in plain Python and compare with the warehouse."""
    print("cross-checks against the raw file")
    num = lambda r, k: float(r[k]) if r.get(k) not in (None, "") else None  # noqa: E731
    by_date = {r["DATE"]: r for r in records}
    first, last = date.fromisoformat(min(by_date)), date.fromisoformat(max(by_date))
    span = (last - first).days + 1
    q = lambda sql: con.execute(sql).fetchone()  # noqa: E731

    failures = 0
    failures += check(f"stg_weather__daily has one row per date ({len(by_date)})",
                      q("select count(*), count(distinct weather_date) from stg_weather__daily") == (len(by_date), len(by_date)))
    failures += check(f"dim_weather_daily covers every calendar day {first}..{last} ({span})",
                      q("select count(*), min(weather_date), max(weather_date) from dim_weather_daily") == (span, first, last))
    real = by_date[max(by_date)]
    got = q(f"select tmax_f, prcp_in from stg_weather__daily where weather_date = '{last}'")
    failures += check("latest load wins over the earlier, revised pull", got == (num(real, "TMAX"), num(real, "PRCP")), f"got {got}")

    ft = sum(1 for r in records if num(r, "TMIN") <= 32 < num(r, "TMAX"))
    failures += check(f"freeze-thaw days match ({ft})", q("select count_if(is_freeze_thaw) from dim_weather_daily")[0] == ft)
    prcp = round(sum(num(r, "PRCP") for r in records), 2)
    failures += check(f"total precipitation matches ({prcp} in)", round(q("select sum(prcp_in) from dim_weather_daily")[0], 2) == prcp)

    # pick a date with rain in the window and recompute its lagged features by hand
    as_of = last
    through = as_of - timedelta(days=lag)
    window7 = [by_date.get((through - timedelta(days=i)).isoformat()) for i in range(7)]
    prcp7 = round(sum(num(r, "PRCP") for r in window7 if r), 2)
    ft30 = sum(1 for i in range(30) if (r := by_date.get((through - timedelta(days=i)).isoformat()))
               and num(r, "TMIN") <= 32 < num(r, "TMAX"))
    got = q(f"select wx_through_date, round(wx_prcp_7d_in, 2), wx_freeze_thaw_days_30d from int_weather__as_of where as_of_date = '{as_of}'")
    failures += check(f"as-of {as_of} uses weather through {through} ({prcp7} in over 7 days, {ft30} freeze-thaw in 30)",
                      tuple(got) == (through, prcp7, ft30), f"got {got}")
    newest = q("select max(as_of_date) from int_weather__as_of")[0]
    failures += check(f"features exist up to {last + timedelta(days=lag)} (newest weather + lag)", newest == last + timedelta(days=lag), f"got {newest}")
    return failures


def gap_check(path: str, variables: dict, records: list[dict]) -> int:
    """Rebuild with one day missing and check the spine and the completeness flags."""
    print("gap check (one day deleted from raw)")
    dates = sorted(r["DATE"] for r in records)
    gone = dates[len(dates) // 2]
    con = duckdb.connect(":memory:")
    con.execute("set TimeZone = 'UTC'")
    load_raw(con, path, drop_date=gone)
    build(con, variables, quiet=True)
    lag = variables["weather_lag_days"]
    q = lambda sql: con.execute(sql).fetchone()  # noqa: E731
    failures = check(f"{gone} still has a row in dim_weather_daily, marked not observed",
                     q(f"select count(*), bool_and(not is_observed) from dim_weather_daily where weather_date = '{gone}'") == (1, True))
    # it sits in the 30-day window of the 30 as-of dates from gone+lag to gone+lag+29
    n = q(f"""select count(*) from int_weather__as_of
              where not wx_is_window_complete
                and as_of_date between date '{gone}' + {lag} and date '{gone}' + {lag + 29}""")[0]
    failures += check("the 30 as-of dates whose windows include it are flagged incomplete", n == 30, f"got {n}")
    return failures


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--data", default="sample_data", help="folder written by `python -m include.weather`")
    parser.add_argument("--save", help="write the built tables to this DuckDB file")
    args = parser.parse_args()

    path = os.path.abspath(os.path.join(args.data, "weather_daily.json"))
    records = [{k.upper(): v for k, v in json.loads(line).items()} for line in open(path)]
    variables = yaml.safe_load(open(os.path.join(DBT_DIR, "dbt_project.yml")))["vars"]

    if args.save and os.path.exists(args.save):
        os.remove(args.save)
    con = duckdb.connect(args.save or ":memory:")
    con.execute("set TimeZone = 'UTC'")
    load_raw(con, path)
    print(f"raw.raw_weather {con.execute('select count(*) from raw.raw_weather').fetchone()[0]:>15,} rows "
          f"({len(records)} from the file + 20 simulated reloads)")
    build(con, variables)

    failures = run_dbt_tests(con, variables)
    failures += cross_checks(con, records, variables["weather_lag_days"])
    failures += gap_check(path, variables, records)

    print(f"\n{failures} failing check(s)")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
