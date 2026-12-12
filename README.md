# Saudi Arabia Regional Grid Electricity Demand & Cooling Load Data Pipeline

Data Engineering course project — Umm Al-Qura University — New Group 3.

An end-to-end batch pipeline that ingests Saudi electricity statistics (KAPSARC, GASTAT) and weather
data (Open-Meteo hourly, NASA POWER daily / hourly / climatology), cleans and transforms them with SQL
in PostgreSQL, derives Cooling Degree Days (CDD), runs 33 data-quality checks, fits a small predictive
model, and publishes analysis tables, charts and a Metabase dashboard.

## Team

| Member | Student ID | Part of the project |
|--------|-----------|---------------------|
| Ahd Ibrahim Al-Harazi | 445001823 | Infrastructure (Docker, database schema, configuration, pipeline runner) and the Metabase dashboard |
| Amira Ahmed Al-Barakati | 445006617 | Data ingestion: API extractors, bronze loader, reference data, GASTAT manual input |
| Mashael Salah Al-Sulami | 444001399 | SQL transformations: silver cleaning layer and gold star schema |
| Renad Hamdi Al-Aqili | 44510626 | Data quality checks, analysis extras, predictive model, charts and reports |

## Architecture

```
 KAPSARC API ─┐                    ┌─────────── PostgreSQL 16 (Docker) ───────────┐
 Open-Meteo ──┼─► extract ─► data/raw/*.json ─► bronze ─► silver ─► gold ─► model / analysis
 NASA POWER ──┤   (Python)          (cache)     (jsonb)   (SQL)    (star)        │
 Open Data ───┘                                                                  ├─► outputs/ (charts, CSV)
 GASTAT Excel ─► data/manual/gastat_regional.csv ─┘                              └─► Metabase dashboard
 Seeds (cities, population, region map) ─► bronze          ops: run log + quality results
```

| Layer  | What it holds |
|--------|---------------|
| bronze | Raw API payloads exactly as received (`bronze.api_response`, jsonb), manual GASTAT rows, seed CSVs, Hijri calendar |
| silver | Typed, cleaned, de-duplicated tables; anomalies quarantined in `silver.data_issue` |
| gold   | Star schema (`dim_area`, `dim_city`, `dim_date`, `fact_weather_daily`, `fact_area_year`, `fact_national_month`), CDD by quarter and hour, grid stress, model outputs, `v_*` analysis views |
| ops    | `pipeline_run` (every stage logged) and `quality_result` (every check logged) |

Orchestration is a plain Python runner (`run_pipeline.py`); Airflow/Prefect and data contracts were
out of scope for this course (instructor feedback), so 33 SQL quality checks are used instead.

## Data sources

| Source | Access | Used for |
|--------|--------|----------|
| KAPSARC Data Portal (Opendatasoft Explore API v2.1) | `/catalog/datasets/{id}/exports/json`, no key | Regional sales, consumers, peak load, capacity (2005–2019); national peak (1990–2020); national monthly peak (1995–2009); KAPSARC CDD for validation |
| GASTAT Electrical Energy Statistics, 2025 edition | Excel → `data/manual/gastat_regional.csv` | Peak load by operating area 2020–2025; national peak 2019–2025; energy sold by 13 regions 2024–2025 |
| Open-Meteo Historical Weather API (ERA5) | no key, CC BY 4.0 | Hourly temperature, apparent temperature, humidity, radiation, 15 cities, 2005–2024 |
| NASA POWER (community SB) | daily, hourly and climatology endpoints, no key | Daily weather 1995–2024, hourly 2024 cross-check, monthly climate normals |
| Saudi Open Data portal via `open-ksa` | package search + download | Loader ready; the portal is geo-blocked outside Saudi Arabia |
| hijridate (Umm al-Qura) | Python package, offline | Ramadan / Hajj / Eid flags in the date dimension |

## How to run

```bash
copy .env.example .env            # Windows (cp on Linux/macOS)
pip install -r requirements.txt
docker compose up -d db           # PostgreSQL on localhost:5434

python run_pipeline.py            # extract → load → transform → model → quality → analysis
# or one stage at a time:
python run_pipeline.py load transform model quality analysis

docker compose --profile dashboard up -d metabase
docker compose --profile dashboard build metabase_setup
docker compose --profile dashboard run --rm metabase_setup
# dashboard: http://localhost:3013  (login printed by the setup script)
```

Results: `outputs/charts/*.png` (15 charts), `outputs/reports/*.csv` (incl. `quality_report.csv`).

## Key results

* Monthly national peak = growth trend + 22.4 MW per cooling degree day: R² = 0.92 over 180 months;
  error on unseen months 13.1% (17.0% without weather).
* Trained on data to 2020, the model projected 75,366 MW for 2025; the actual peak was 77,100 MW (−2.2%).
* A summer 1 °C hotter adds about 2.8% to the annual peak (≈ 1,720 MW on the 2020 grid).
* Hajj moved from winter (24 °C average daily maximum in Makkah, 2005) into summer (42 °C, 2023).
* The Central area's peak exceeds its own installed capacity every year (107–134%): it imports over the grid.

## Known limitations

* Public regional electricity data is annual only; no public daily or hourly load exists, so Hajj and
  Ramadan are analysed as heat exposure.
* Installed capacity by area is published only to 2019, so the grid-stress index stops there.
* GASTAT's 2024–2025 consumer counts by region look misaligned in the source and were not used.
* The region → operating-area mapping (`data/seed/region_area_map.csv`) is not officially published.
