# Data notes

What we checked about each source before modeling it. Re-run the checks when something looks off.
The 311 section is owned by the 311 ingestion work; this file currently holds the weather notes.

## NOAA weather (Boston Logan, GHCN USW00014739)

Checked 10/20/2026 against the live NCEI Access Data Service
(`https://www.ncei.noaa.gov/access/services/data/v1?dataset=daily-summaries&stations=USW00014739&...`).

### Claims from the scope doc, verified

| Claim | Result |
|---|---|
| Station USW00014739 returns JSON with no token | **Confirmed.** HTTP 200, no key or token, CORS open. |
| About 3 days late | **Roughly.** At 5:24pm ET on Tue 10/20 the newest day was **10/16** (today − 4, or run date − 3 when the run date is yesterday). The station file was last rebuilt 10/20 00:15 UTC, so a 9am ET run sees the same thing. |
| Re-pull recent days each run | **Done.** NOAA revises recent days (see source flags below). Since 10/26 the DAG runs weekly and pulls 14 days, which returns ~10 (it was a daily 10-day pull returning ~7). |
| Keep the same lagged window in training and scoring | **Done** with the dbt var `weather_lag_days: 4` and `int_weather__as_of`. A case opened on day D gets weather through D − 4 in training and in scoring. The weekly Tuesday afternoon run sees NOAA through about Friday, so every case opened through Monday has its full window, with a day of slack. |

### How the API behaves

- **One call covers any range.** 2025-06-01 to 2026-10-19 is 503 rows, ~200 KB, under a second. No pagination is needed, so the weather pull stays in Airflow (Pattern A).
- **Empty means "nothing", not "error".** A future date range and a wrong station ID both return HTTP 200 with `[]`. So the DAG fails a pull that returns fewer than 70% of the days NOAA should already have, instead of skipping it.
- **A bad request is a 400** with a JSON body (e.g. `"The start date can not be after the end date."`).
- **Unknown data types are silently ignored** (asking for `ZZZZ` doesn't error).
- **Units:** without `units=standard` the values are GHCN's tenths of °C and tenths of mm (`"TMAX": "  261"`). With it they're °F, inches and mph (`"79"`), the units Logan's ASOS actually measures in. Values are strings, some space-padded (`"WDF2": "  230"`), so raw keeps strings and staging trims and casts.
- **Fields present** (473 days, 7/1/2025–10/16/2026): TMAX, TMIN, PRCP, AWND, WSF2, WDF2 on every day; SNOW on all but one (10/4/2026); WSF5 missing on 5 days. **No SNWD (snow depth) and no TAVG** at this station, so we don't request them. Weather-type flags only appear on days the event happened: fog 159 days, haze 25, thunder 21, heavy fog 18, ice pellets 7, blowing snow 5, glaze 4, hail 2.
- **Attributes** are `"measurement,quality,source[,time]"`:
  - Measurement `T` = trace: precipitation recorded as 0.00 (67 days) or snow as 0.0 (23 days). Staging exposes `prcp_is_trace` and `snow_is_trace`.
  - Quality flags were blank on every value. Staging still exposes them, and the intermediate model drops any flagged value.
  - Source `1` = NWS CF6 preliminary summaries, on every day from 8/27/2025 on. Source `W` = the ASOS summary from ISD, on 6/1–8/26/2025. NOAA appears to swap the preliminary values for the ISD ones about 14 months later (the boundary sits at 8/26/2025). The 14-day re-pull doesn't catch that swap; a backfill run re-pulls everything if we ever want the final values.
- **Observation day** is midnight to midnight local standard time (PRCP time `2400`).

### Numbers to check against (pulled 10/20/2026, 2025-06-01 to 2026-10-16)

| What | Value |
|---|---|
| Days | 503, no gaps, no duplicates |
| Hottest / coldest | 102°F on 6/24/2025 (the June 2025 heat wave) / 4°F on 2/8/2026 |
| Precipitation, 10/2025–9/2026 | 32.01 in (Boston's normal is ~44 in, so a dry year), 132 wet days, 53 trace days |
| Snow, 2025–26 season | 62.8 in over 23 days. Biggest day: 17.1 in on 2/23/2026 |
| Freeze-thaw days (low ≤ 32°F, high > 32°F) | 75, all between 11/20/2025 and 4/9/2026: Nov 3, Dec 24, Jan 12, Feb 21, Mar 13, Apr 2 |
| Gusts ≥ 46 mph (NWS wind-advisory level) | 25 days, max 68 mph |
| Heavy rain (≥ 1 in) | 11 days |

### What this means for the 311 model (first look, `analysis/weather_first_look.py`)

Rules from the team starter's `fct_case_features`:
- Label from dates: null until the target date has passed; a closed case is overdue if it closed after its target; a case not closed by then is overdue.
- Model window: Pothole and Street Light Outage cases opened on or after **5/1/2026** (`model_start_date`, "one stable target rule per service from here").
- Split: train before 9/1, validation 9/1–9/20, test from 9/21.
- Joined to `int_weather__as_of` with the 4-day lag, complete windows only.

Labeled cases on 10/20/2026:

| Service | Train | Validation | Test |
|---|---|---|---|
| Pothole | 1,518 (71.9% overdue) | 356 (69.4%) | 427 (68.1%) |
| Street Light Outage | 1,275 (53.2%) | 235 (48.1%) | 272 (48.9%) |

**No winter weather in the model window.** From 5/1/2026 to now, every case has zero freeze-thaw days, zero snow and zero icing in its lagged window: the last freeze-thaw day was 4/9/2026. Only rain (24 days with 0.5+ in over 3 days), gusts of 40+ mph (32 days) and thunder (15 days) vary. So this semester the model can learn from rain, wind and thunder only. The winter features stay in `fct_case_features` but carry no information until this winter's cases are labeled (December at the earliest, and only if `model_start_date` stays put). Separately, Pothole cases only start on **6/23/2026** in NEW SYSTEM (Street Light Outage from 10/22/2025), so potholes have never had a freeze-thaw season in this dataset.

**Rain and wind barely move the overdue rate within a month; thunder shows a small, uncertain lift.**

| Service | Window condition | Overdue (yes / no) | Gap within month |
|---|---|---|---|
| Pothole | ≥ 0.5 in rain in prior 3 days | 72.5% / 70.4% | +2.6 pts (5 months) |
| Pothole | ≥ 1 in rain in prior 7 days | 71.3% / 70.5% | +0.7 pts (4 months) |
| Pothole | 3+ wet days in prior 7 days | 72.3% / 70.1% | +2.5 pts (5 months) |
| Pothole | thunder in prior 3 days | 75.2% / 70.5% | +5.3 pts (2 months; n = 165 with thunder) |
| Street Light Outage | ≥ 0.5 in rain in prior 3 days | 48.3% / 52.4% | −2.3 pts (5 months) |
| Street Light Outage | gust ≥ 40 mph in prior 3 days | 52.7% / 51.6% | +0.9 pts (5 months) |
| Street Light Outage | thunder in prior 3 days | 55.3% / 51.5% | +4.4 pts (3 months; n = 170 with thunder) |

"Gap within month" compares cases with and without the condition inside each calendar month, then averages the gaps, weighted by the smaller group. That way a drift in the overdue rate over time can't create a gap.

**Why the 5/1 cutoff matters.** Over all of NEW SYSTEM (`--since 2025-08-01`), winter weather looked strongly tied to street-light overdue rates: 75.8% vs. 58.7% after a freeze-thaw day, and 74.9% vs. 63.6% after snow. Within a month those gaps shrink to −0.3 and −1.2 points. The raw gap came from the street-light overdue rate dropping from ~80% (Oct–Dec 2025) to ~50% from June 2026 on. The starter's comment points to a change in how the city sets target dates in the spring, which is why the model starts on 5/1. The overdue rule matters too: counting only cases whose target date has passed avoids the bias toward fast closes in recent months. Under that rule, October 2026 street lights are 57.6% overdue; the earlier draft of this analysis, which kept cases closed before their target date, showed 38%.

What we take from it for Phase 2:
- Judge weather by an ablation (the model with vs. without `wx_*`) on the starter's time split, per service with bootstrap CIs. With ~235–430 cases per service in validation and test, a 2–5 point effect will be hard to separate from noise. Report that honestly rather than overselling.
- For now, train on the rain, wind and thunder features. Re-check the winter features once winter cases are labeled.
- Done on 12/8/2026: the ablation found no clear gain on validation and a small gain on the later test period. See [weather/README.md](weather/README.md#ablation-the-model-with-and-without-weather-1282026).
- Weather probably acts through **volume**: storms bring bursts of cases, bursts create backlog, and backlog makes cases overdue. The starter's `team_open_backlog` feature already captures that path, so weather may add little on top of it.
