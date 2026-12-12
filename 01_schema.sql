-- =====================================================================
-- Saudi Regional Grid Electricity Demand & Cooling Load — database layout
-- PostgreSQL 16. Runs automatically the first time the container starts.
--
--   bronze : raw API payloads / raw files exactly as received (jsonb)
--   silver : cleaned, typed, de-duplicated tables
--   gold   : star schema + analysis views
--   ops    : pipeline run log + data-quality results
-- =====================================================================

CREATE SCHEMA IF NOT EXISTS bronze;
CREATE SCHEMA IF NOT EXISTS silver;
CREATE SCHEMA IF NOT EXISTS gold;
CREATE SCHEMA IF NOT EXISTS ops;

-- ---------------------------------------------------------------- ops
CREATE TABLE IF NOT EXISTS ops.pipeline_run (
    run_id       bigserial PRIMARY KEY,
    stage        text        NOT NULL,
    started_at   timestamptz NOT NULL DEFAULT now(),
    finished_at  timestamptz,
    status       text        NOT NULL DEFAULT 'running',   -- running | ok | failed
    rows_written integer,
    message      text
);

CREATE TABLE IF NOT EXISTS ops.quality_result (
    check_id     bigserial PRIMARY KEY,
    run_id       bigint REFERENCES ops.pipeline_run(run_id),
    check_name   text    NOT NULL,
    layer        text    NOT NULL,
    severity     text    NOT NULL,      -- error | warn
    failed_rows  integer NOT NULL,
    passed       boolean NOT NULL,
    description  text,
    checked_at   timestamptz NOT NULL DEFAULT now()
);

-- ---------------------------------------------------------------- bronze
-- One row per API response / raw file. Payload kept untouched for audit + replay.
CREATE TABLE IF NOT EXISTS bronze.api_response (
    response_id  bigserial PRIMARY KEY,
    source       text        NOT NULL,      -- kapsarc | open_meteo | nasa_power
    request_key  text        NOT NULL,      -- dataset id, or city_year
    payload      jsonb       NOT NULL,
    fetched_at   timestamptz NOT NULL DEFAULT now(),
    UNIQUE (source, request_key)
);

-- Manually entered GASTAT regional statistics (no API exists)
CREATE TABLE IF NOT EXISTS bronze.gastat_manual (
    year         text,
    region       text,
    region_type  text,
    metric       text,
    value        text,
    unit         text,
    source_table text,
    loaded_at    timestamptz NOT NULL DEFAULT now()
);

-- Reference CSVs (cities, region map, population, anchor events)
CREATE TABLE IF NOT EXISTS bronze.seed_city (
    city_id text, city_name text, admin_region text,
    lat text, lon text, weight_in_region text
);
CREATE TABLE IF NOT EXISTS bronze.seed_region_area (
    admin_region text, admin_region_ar text, operating_area text, verified text
);
CREATE TABLE IF NOT EXISTS bronze.seed_population (
    admin_region text, year text, population text, source text
);
CREATE TABLE IF NOT EXISTS bronze.seed_anchor_event (
    event_date text, place text, operating_area text, metric text,
    value_mw text, note text, source_url text
);

-- Calendar built in Python (hijridate, Umm al-Qura)
CREATE TABLE IF NOT EXISTS bronze.calendar (
    d            date PRIMARY KEY,
    hijri_year   integer,
    hijri_month  integer,
    hijri_day    integer
);

-- Files from the Saudi Open Data portal (structure varies per file):
-- one row per spreadsheet row, stored as jsonb
CREATE TABLE IF NOT EXISTS bronze.open_data_row (
    file_name   text    NOT NULL,
    sheet       text,
    row_no      integer NOT NULL,
    row_data    jsonb   NOT NULL,
    loaded_at   timestamptz NOT NULL DEFAULT now()
);
