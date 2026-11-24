"""queries/*.sql are generated from the dbt marts; fail when someone edits a mart and forgets them."""

import importlib.util
from pathlib import Path

import pytest

APP = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("build_local_data", APP / "dev" / "build_local_data.py")
build = importlib.util.module_from_spec(spec)
spec.loader.exec_module(build)


@pytest.mark.parametrize("mart", build.FALLBACK_MARTS)
def test_fallback_query_matches_the_dbt_model(mart):
    on_disk = (APP / "queries" / f"{mart}.sql").read_text()
    assert on_disk == build.fallback_query(mart), "re-run: python dev/build_local_data.py --queries-only"


@pytest.mark.parametrize("mart", build.FALLBACK_MARTS)
def test_fallback_query_is_fully_rendered(mart):
    sql = build.fallback_query(mart)
    assert "{{" not in sql and "ref(" not in sql
    assert "`__DATASET__.fct_cases`" in sql


def test_weekend_flag_survives_the_duckdb_translation():
    # BigQuery's Sunday is day 1 and DuckDB's is 0; to_duckdb() has to shift it.
    duckdb = pytest.importorskip("duckdb")
    sql = build.to_duckdb("select extract(dayofweek from d) in (1, 7) as is_weekend from days")
    con = duckdb.connect()
    con.execute("create table days as select unnest([date '2026-10-31', date '2026-11-01', date '2026-11-02']) as d")
    assert [row[0] for row in con.execute(sql).fetchall()] == [True, True, False]
