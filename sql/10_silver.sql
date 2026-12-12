-- =====================================================================
-- SILVER layer: clean, typed, de-duplicated tables built from bronze.
-- Re-runnable: every table is dropped and rebuilt.
-- =====================================================================
SET enable_memoize = off;   -- avoid hashing huge jsonb values

-- ---------------------------------------------------------------- helpers
-- Normalise any region / area label (English or Arabic) to one of
-- Central | Western | Eastern | Southern | Northern | Total, else NULL.
CREATE OR REPLACE FUNCTION silver.norm_area(raw text) RETURNS text
LANGUAGE sql IMMUTABLE AS $$
    SELECT CASE
        WHEN raw IS NULL THEN NULL
        WHEN lower(raw) ~ 'total|kingdom|saudi|all regions|المملكة|الإجمالي|المجموع' THEN 'Total'
        WHEN lower(raw) ~ 'central|الوسط'  THEN 'Central'
        WHEN lower(raw) ~ 'west|الغرب'     THEN 'Western'
        WHEN lower(raw) ~ 'east|الشرق'     THEN 'Eastern'
        WHEN lower(raw) ~ 'south|الجنوب'   THEN 'Southern'
        WHEN lower(raw) ~ 'north|الشمال'   THEN 'Northern'
        ELSE NULL
    END
$$;

-- Turn "1,234.5", " 1234 ", "-" into numeric (or NULL)
CREATE OR REPLACE FUNCTION silver.to_num(raw text) RETURNS numeric
LANGUAGE sql IMMUTABLE AS $$
    SELECT CASE
        WHEN raw ~ '^\s*-?[0-9][0-9,]*(\.[0-9]+)?\s*$'
        THEN replace(trim(raw), ',', '')::numeric
        ELSE NULL
    END
$$;

-- First 4-digit year inside a text ("2015", "2015-01-01", "2015 G")
CREATE OR REPLACE FUNCTION silver.to_year(raw text) RETURNS integer
LANGUAGE sql IMMUTABLE AS $$
    SELECT (regexp_match(raw, '(19[89][0-9]|20[0-9]{2})'))[1]::integer
$$;

-- Month number from "3", "03", "2005-03", "March", "Mar", "مارس"
CREATE OR REPLACE FUNCTION silver.to_month(raw text) RETURNS integer
LANGUAGE sql IMMUTABLE AS $$
    SELECT CASE
        WHEN raw ~ '^\d{4}-\d{2}'            THEN substr(raw, 6, 2)::int
        WHEN raw ~ '^\s*\d{1,2}\s*$'         THEN trim(raw)::int
        WHEN lower(raw) ~ '^jan|يناير'  THEN 1  WHEN lower(raw) ~ '^feb|فبراير' THEN 2
        WHEN lower(raw) ~ '^mar|مارس'   THEN 3  WHEN lower(raw) ~ '^apr|أبريل|ابريل' THEN 4
        WHEN lower(raw) ~ '^may|مايو'   THEN 5  WHEN lower(raw) ~ '^jun|يونيو' THEN 6
        WHEN lower(raw) ~ '^jul|يوليو'  THEN 7  WHEN lower(raw) ~ '^aug|أغسطس|اغسطس' THEN 8
        WHEN lower(raw) ~ '^sep|سبتمبر' THEN 9  WHEN lower(raw) ~ '^oct|أكتوبر|اكتوبر' THEN 10
        WHEN lower(raw) ~ '^nov|نوفمبر' THEN 11 WHEN lower(raw) ~ '^dec|ديسمبر' THEN 12
        ELSE NULL
    END
$$;

-- ---------------------------------------------------------------- reference
DROP TABLE IF EXISTS silver.region_area CASCADE;
CREATE TABLE silver.region_area AS
SELECT trim(admin_region)                  AS admin_region,
       trim(admin_region_ar)               AS admin_region_ar,
       silver.norm_area(operating_area)    AS operating_area,
       lower(trim(verified)) = 'yes'       AS verified
FROM bronze.seed_region_area;
ALTER TABLE silver.region_area ADD PRIMARY KEY (admin_region);

DROP TABLE IF EXISTS silver.city CASCADE;
CREATE TABLE silver.city AS
SELECT trim(c.city_id)              AS city_id,
       trim(c.city_name)            AS city_name,
       trim(c.admin_region)         AS admin_region,
       ra.operating_area,
       c.lat::numeric               AS lat,
       c.lon::numeric               AS lon,
       c.weight_in_region::numeric  AS weight_in_region
FROM bronze.seed_city c
LEFT JOIN silver.region_area ra ON ra.admin_region = trim(c.admin_region);
ALTER TABLE silver.city ADD PRIMARY KEY (city_id);

DROP TABLE IF EXISTS silver.region_population CASCADE;
CREATE TABLE silver.region_population AS
SELECT DISTINCT ON (trim(admin_region), year::int)
       trim(admin_region) AS admin_region,
       year::int          AS year,
       population::bigint AS population,
       source
FROM bronze.seed_population
ORDER BY trim(admin_region), year::int;

-- Population for EVERY region x year in the study window, taken from the
-- nearest year that has a figure (2011-2022 available; outside that we hold
-- the closest value constant — documented limitation).
DROP TABLE IF EXISTS silver.region_population_filled CASCADE;
CREATE TABLE silver.region_population_filled AS
SELECT ra.admin_region, y.year,
       p.population,
       p.year AS population_year_used
FROM silver.region_area ra
CROSS JOIN generate_series(1995, 2026) AS y(year)
CROSS JOIN LATERAL (
    SELECT population, year
    FROM silver.region_population rp
    WHERE rp.admin_region = ra.admin_region
    ORDER BY abs(rp.year - y.year), rp.year DESC
    LIMIT 1
) p;

-- ---------------------------------------------------------------- calendar
DROP TABLE IF EXISTS silver.calendar CASCADE;
CREATE TABLE silver.calendar AS
SELECT d,
       extract(year  FROM d)::int  AS year,
       extract(month FROM d)::int  AS month,
       extract(isodow FROM d)::int AS iso_dow,
       hijri_year, hijri_month, hijri_day,
       hijri_month = 9                                   AS is_ramadan,
       hijri_month = 12 AND hijri_day BETWEEN 8 AND 13   AS is_hajj,
       (hijri_month = 10 AND hijri_day BETWEEN 1 AND 3)
         OR (hijri_month = 12 AND hijri_day BETWEEN 10 AND 13) AS is_eid,
       extract(month FROM d) IN (6, 7, 8, 9)             AS is_summer
FROM bronze.calendar;
ALTER TABLE silver.calendar ADD PRIMARY KEY (d);

-- ---------------------------------------------------------------- weather: Open-Meteo hourly
-- Unnest the parallel arrays (time[], temperature_2m[], ...) into rows.
-- Physically impossible values become NULL (counted by the quality checks).
DROP TABLE IF EXISTS silver.weather_hourly CASCADE;
-- ROWS FROM(...) walks the five arrays side by side (zip), so each payload is
-- read once — much faster than looking values up by index.
CREATE TABLE silver.weather_hourly AS
SELECT DISTINCT ON (city_id, ts_local) *
FROM (
    SELECT r.city_id,
           z.ts::timestamp                                         AS ts_local,
           CASE WHEN z.temp::numeric BETWEEN -15 AND 60   THEN z.temp::numeric END AS temp_c,
           CASE WHEN z.app::numeric  BETWEEN -25 AND 75   THEN z.app::numeric  END AS apparent_c,
           CASE WHEN z.rh::numeric   BETWEEN 0   AND 100  THEN z.rh::numeric   END AS rh_pct,
           CASE WHEN z.rad::numeric  BETWEEN 0   AND 1500 THEN z.rad::numeric  END AS sw_rad_wm2
    FROM (SELECT regexp_replace(request_key, '_\d{4}$', '') AS city_id,
                 payload->'hourly' AS h
          FROM bronze.api_response WHERE source = 'open_meteo'
          OFFSET 0) r                       -- OFFSET 0: read each big payload only once
    CROSS JOIN LATERAL ROWS FROM (
        jsonb_array_elements_text(r.h->'time'),
        jsonb_array_elements_text(r.h->'temperature_2m'),
        jsonb_array_elements_text(r.h->'apparent_temperature'),
        jsonb_array_elements_text(r.h->'relative_humidity_2m'),
        jsonb_array_elements_text(r.h->'shortwave_radiation')
    ) AS z(ts, temp, app, rh, rad)
    WHERE z.ts IS NOT NULL
) x
ORDER BY city_id, ts_local;
ALTER TABLE silver.weather_hourly ADD PRIMARY KEY (city_id, ts_local);

-- ---------------------------------------------------------------- weather: NASA POWER daily
-- payload.properties.parameter.T2M = {"19950101": 22.4, ...}; -999 = missing
DROP TABLE IF EXISTS silver.weather_daily_nasa CASCADE;
CREATE TABLE silver.weather_daily_nasa AS
WITH kv AS (
    SELECT r.city_id, prm.name, e.key, e.value::text AS v
    FROM (SELECT regexp_replace(request_key, '_\d{4}_\d{4}$', '') AS city_id,
                 payload->'properties'->'parameter' AS p
          FROM bronze.api_response WHERE source = 'nasa_power'
          OFFSET 0) r                       -- OFFSET 0: read each big payload only once
    CROSS JOIN LATERAL jsonb_each(r.p) AS prm(name, obj)
    CROSS JOIN LATERAL jsonb_each(prm.obj) AS e(key, value)
)
SELECT city_id, to_date(key, 'YYYYMMDD') AS d,
       NULLIF(max(v) FILTER (WHERE name = 'T2M')::numeric, -999)               AS t2m,
       NULLIF(max(v) FILTER (WHERE name = 'T2M_MAX')::numeric, -999)           AS t2m_max,
       NULLIF(max(v) FILTER (WHERE name = 'T2M_MIN')::numeric, -999)           AS t2m_min,
       NULLIF(max(v) FILTER (WHERE name = 'RH2M')::numeric, -999)              AS rh2m,
       NULLIF(max(v) FILTER (WHERE name = 'ALLSKY_SFC_SW_DWN')::numeric, -999) AS sw_dwn_kwh_m2,
       NULLIF(max(v) FILTER (WHERE name = 'CDD18_3')::numeric, -999)           AS nasa_cdd18_3
FROM kv
WHERE key ~ '^\d{8}$'
GROUP BY city_id, key;
ALTER TABLE silver.weather_daily_nasa ADD PRIMARY KEY (city_id, d);

-- ---------------------------------------------------------------- KAPSARC records (generic)
DROP TABLE IF EXISTS silver.kapsarc_record CASCADE;
CREATE TABLE silver.kapsarc_record AS
SELECT r.request_key AS dataset_id, e.ord AS record_no, e.rec
FROM bronze.api_response r
CROSS JOIN LATERAL jsonb_array_elements(r.payload->'records') WITH ORDINALITY AS e(rec, ord)
WHERE r.source = 'kapsarc';

-- Key/value view of every record: helps when field names differ from the docs
DROP TABLE IF EXISTS silver.kapsarc_kv CASCADE;
CREATE TABLE silver.kapsarc_kv AS
SELECT k.dataset_id, k.record_no, kv.key, kv.value
FROM silver.kapsarc_record k
CROSS JOIN LATERAL jsonb_each_text(k.rec) AS kv(key, value);

-- ---------------------------------------------------------------- electricity by operating area (annual)
DROP TABLE IF EXISTS silver.electricity_area_annual CASCADE;
CREATE TABLE silver.electricity_area_annual (
    source      text    NOT NULL,
    year        integer NOT NULL,
    area        text    NOT NULL,
    metric      text    NOT NULL,   -- energy_sold_mwh | consumers | peak_load_mw | capacity_mw | available_capacity_mw | mwh_per_customer
    value       numeric,
    unit        text,
    PRIMARY KEY (source, year, area, metric)
);

-- (a) KAPSARC: energy sales + number of consumers by region (summed over SEC + MARAFIQ)
INSERT INTO silver.electricity_area_annual
SELECT 'kapsarc', year, area, metric,
       sum(value),
       max(unit)
FROM (
    SELECT silver.to_year(rec->>'year') AS year,
           COALESCE(silver.norm_area(COALESCE(rec->>'regoin', rec->>'region', rec->>'area')),
                    ra.operating_area) AS area,
           CASE
             WHEN lower(rec->>'classification') ~ 'consumer|subscriber|customer|مشترك|عدد' THEN 'consumers'
             WHEN lower(rec->>'classification') ~ 'sale|consum|energy|mwh|مبيعات|استهلاك'  THEN 'energy_sold_mwh'
           END AS metric,
           CASE
             WHEN lower(rec->>'classification') ~ 'consumer|subscriber|customer|مشترك|عدد' THEN 'count'
             ELSE 'MWh'
           END AS unit,
           -- the source reports sales in GWh ("Energy sales(GWh)") -> convert to MWh
           silver.to_num(rec->>'value')
             * CASE WHEN lower(rec->>'classification') ~ 'gwh' THEN 1000 ELSE 1 END AS value
    FROM silver.kapsarc_record k
    LEFT JOIN silver.region_area ra
           ON lower(COALESCE(k.rec->>'regoin', k.rec->>'region', '')) LIKE '%' || lower(ra.admin_region) || '%'
    WHERE dataset_id = 'energy-consumption-and-number-of-consumers-by-region'
) s
WHERE year IS NOT NULL AND area IS NOT NULL AND metric IS NOT NULL AND value IS NOT NULL
GROUP BY year, area, metric;

-- (b) KAPSARC: peak load + installed capacity by area (source unit GW -> MW)
INSERT INTO silver.electricity_area_annual
SELECT 'kapsarc', year, area, metric, avg(value_mw), 'MW'
FROM (
    SELECT silver.to_year(rec->>'year') AS year,
           silver.norm_area(COALESCE(rec->>'area', rec->>'region')) AS area,
           CASE
             WHEN lower(rec->>'indicator') ~ 'peak|حمل'      THEN 'peak_load_mw'
             WHEN lower(rec->>'indicator') ~ 'available|متاح' THEN 'available_capacity_mw'
             WHEN lower(rec->>'indicator') ~ 'capac|قدر'     THEN 'capacity_mw'
           END AS metric,
           silver.to_num(COALESCE(rec->>'value_gw', rec->>'value')) * 1000 AS value_mw
    FROM silver.kapsarc_record
    WHERE dataset_id = 'installed-generation-capacity-peak-load-in-mw-by-region-for-2014'
) s
WHERE year IS NOT NULL AND area IS NOT NULL AND metric IS NOT NULL AND value_mw IS NOT NULL
GROUP BY year, area, metric;

-- (c) KAPSARC: consumption per customer (MWh/customer)
INSERT INTO silver.electricity_area_annual
SELECT 'kapsarc', year, area, 'mwh_per_customer', avg(v), 'MWh/customer'
FROM (
    SELECT silver.to_year(rec->>'year') AS year,
           silver.norm_area(COALESCE(rec->>'region', rec->>'area')) AS area,
           silver.to_num(COALESCE(rec->>'value_mwhcustomer', rec->>'value')) AS v
    FROM silver.kapsarc_record
    WHERE dataset_id = 'electricity-consumption-indicators-by-region'
) s
WHERE year IS NOT NULL AND area IS NOT NULL AND v IS NOT NULL
GROUP BY year, area;

-- (d) GASTAT manual entries: operating-area rows directly, admin rows summed into areas
INSERT INTO silver.electricity_area_annual
SELECT 'gastat', year, area, metric, sum(value), max(unit)
FROM (
    SELECT silver.to_year(g.year) AS year,
           CASE WHEN lower(g.region_type) = 'admin' THEN ra.operating_area
                ELSE silver.norm_area(g.region) END AS area,
           lower(trim(g.metric)) AS metric,
           silver.to_num(g.value) AS value,
           g.unit
    FROM bronze.gastat_manual g
    LEFT JOIN silver.region_area ra ON lower(ra.admin_region) = lower(trim(g.region))
    WHERE NOT (lower(g.region_type) = 'admin' AND lower(trim(g.metric)) = 'peak_load_mw')
) s
WHERE year IS NOT NULL AND area IS NOT NULL AND value IS NOT NULL
GROUP BY year, area, metric;

-- ---------------------------------------------------------------- anomaly quarantine
-- A value is quarantined when it breaks sharply from BOTH neighbouring years of
-- the same series (or from its only neighbour at the ends of the series):
-- more than 1.8x or less than 0.55x the neighbours' average. These are almost
-- always typing / unit errors in the source (e.g. a capacity of 17,400 MW in an
-- area whose peak is 4,500 MW). Quarantined rows stay visible in silver.data_issue
-- but never reach the gold layer.
DROP TABLE IF EXISTS silver.data_issue CASCADE;
CREATE TABLE silver.data_issue AS
WITH s AS (
    SELECT source, area, metric, year, value,
           lag(value)  OVER w AS prev_v,
           lead(value) OVER w AS next_v,
           ARRAY[lag(value, 3) OVER w, lag(value, 2) OVER w, lag(value) OVER w,
                 lead(value) OVER w, lead(value, 2) OVER w, lead(value, 3) OVER w] AS nb
    FROM silver.electricity_area_annual
    WHERE value IS NOT NULL
    WINDOW w AS (PARTITION BY source, area, metric ORDER BY year)
),
r AS (
    -- median of up to three years on each side: one bad neighbour cannot
    -- make a good value look wrong, and a lasting level shift is not flagged
    SELECT s.*, (SELECT percentile_cont(0.5) WITHIN GROUP (ORDER BY x)
                 FROM unnest(s.nb) x WHERE x IS NOT NULL) AS neighbour_median
    FROM s
)
SELECT source, area, metric, year, value, prev_v, next_v,
       round((value / NULLIF(neighbour_median, 0))::numeric, 2) AS ratio_to_neighbours,
       'value breaks from neighbouring years (x' ||
           round((value / NULLIF(neighbour_median, 0))::numeric, 2) || ' of their median)' AS reason,
       now() AS detected_at
FROM r
WHERE neighbour_median > 0
  AND (value / neighbour_median > 1.8 OR value / neighbour_median < 0.55);

-- Clean series used by gold: everything except quarantined values
DROP VIEW IF EXISTS silver.electricity_area_clean CASCADE;
CREATE VIEW silver.electricity_area_clean AS
SELECT e.*
FROM silver.electricity_area_annual e
WHERE NOT EXISTS (SELECT 1 FROM silver.data_issue d
                  WHERE d.source = e.source AND d.area = e.area
                    AND d.metric = e.metric AND d.year = e.year);

-- GASTAT admin-region level kept as-is (13 regions; used for per-capita maps)
DROP TABLE IF EXISTS silver.electricity_admin_annual CASCADE;
CREATE TABLE silver.electricity_admin_annual AS
SELECT silver.to_year(g.year) AS year,
       ra.admin_region,
       ra.operating_area,
       lower(trim(g.metric)) AS metric,
       sum(silver.to_num(g.value)) AS value,
       max(g.unit) AS unit
FROM bronze.gastat_manual g
JOIN silver.region_area ra ON lower(ra.admin_region) = lower(trim(g.region))
WHERE lower(g.region_type) = 'admin'
GROUP BY 1, 2, 3, 4;

-- ---------------------------------------------------------------- national peak load
DROP TABLE IF EXISTS silver.national_peak_annual CASCADE;
CREATE TABLE silver.national_peak_annual AS
SELECT DISTINCT ON (year) year, total_mw, interconnected_mw, isolated_mw
FROM (
    SELECT silver.to_year(rec->>'year') AS year,
           silver.to_num(rec->>'total_mw') AS total_mw,
           silver.to_num(rec->>'interconnected_system') AS interconnected_mw,
           silver.to_num(rec->>'isolated_system') AS isolated_mw
    FROM silver.kapsarc_record
    WHERE dataset_id = 'electricity-peak-load'
) s
WHERE year IS NOT NULL AND total_mw IS NOT NULL
ORDER BY year, total_mw DESC;

-- National monthly peak 1995-2009. Field layout is not documented, so we
-- handle BOTH a long layout (year, month, value) and a wide layout
-- (year, jan, feb, ...) from the key/value table.
DROP TABLE IF EXISTS silver.national_peak_monthly CASCADE;
CREATE TABLE silver.national_peak_monthly AS
WITH kv AS (
    SELECT record_no, key, value FROM silver.kapsarc_kv
    WHERE dataset_id = 'peak-load-in-the-kingdom-during-years-1995-2009-g-by-month-mw'
),
yr AS (
    SELECT record_no, silver.to_year(max(value)) AS year
    FROM kv WHERE key ~* 'year|سنة|date|period' GROUP BY record_no
),
mon AS (
    SELECT record_no, silver.to_month(max(value)) AS month
    FROM kv WHERE key ~* 'month|شهر' OR (key ~* 'date|period' AND value ~ '^\d{4}-\d{2}')
    GROUP BY record_no
),
long_layout AS (
    SELECT y.year, m.month, max(silver.to_num(kv.value)) AS peak_mw
    FROM kv JOIN yr y USING (record_no) JOIN mon m USING (record_no)
    WHERE kv.key !~* 'year|month|سنة|شهر|date|period' AND silver.to_num(kv.value) IS NOT NULL
    GROUP BY y.year, m.month
),
wide_layout AS (
    SELECT y.year, silver.to_month(kv.key) AS month, max(silver.to_num(kv.value)) AS peak_mw
    FROM kv JOIN yr y USING (record_no)
    WHERE silver.to_month(kv.key) IS NOT NULL AND kv.key !~ '^\d+$'
      AND silver.to_num(kv.value) IS NOT NULL
      AND NOT EXISTS (SELECT 1 FROM mon)
    GROUP BY y.year, silver.to_month(kv.key)
)
SELECT year, month, peak_mw FROM long_layout WHERE year IS NOT NULL AND month BETWEEN 1 AND 12
UNION ALL
SELECT year, month, peak_mw FROM wide_layout WHERE year IS NOT NULL AND month BETWEEN 1 AND 12;

-- KAPSARC humidity-adjusted CDD by region (validation only). Layout unknown:
-- take the region field, the year field and any numeric field named like CDD/cooling.
DROP TABLE IF EXISTS silver.kapsarc_cdd CASCADE;
CREATE TABLE silver.kapsarc_cdd AS
WITH kv AS (
    SELECT record_no, key, value FROM silver.kapsarc_kv
    WHERE dataset_id = 'humidity-adjusted-cooling-and-heating-degree-days-in-saudi-arabia-s-regions'
),
base AS (
    SELECT record_no,
           silver.to_year(max(value) FILTER (WHERE key ~* 'year|date'))                AS year,
           silver.norm_area(max(value) FILTER (WHERE key ~* 'region|area'))             AS area,
           max(value) FILTER (WHERE key ~* 'indicator|type|variable|measure|degree')           AS indicator,
           max(silver.to_num(value)) FILTER (WHERE key ~* 'cdd|cool' AND key !~* 'heating') AS cdd_wide,
           max(silver.to_num(value)) FILTER (WHERE key ~* '^value')                     AS value_long
    FROM kv GROUP BY record_no
)
SELECT year, area,
       avg(COALESCE(cdd_wide, CASE WHEN indicator ~* 'cdd|cool' THEN value_long END)) AS kapsarc_cdd
FROM base
WHERE year IS NOT NULL AND area IS NOT NULL
GROUP BY year, area
HAVING avg(COALESCE(cdd_wide, CASE WHEN indicator ~* 'cdd|cool' THEN value_long END)) IS NOT NULL;

-- ---------------------------------------------------------------- anchor events
DROP TABLE IF EXISTS silver.anchor_event CASCADE;
CREATE TABLE silver.anchor_event AS
SELECT NULLIF(event_date, '')::date AS event_date, place,
       silver.norm_area(operating_area) AS area, metric,
       silver.to_num(value_mw) AS value_mw, note, source_url
FROM bronze.seed_anchor_event;

-- ---------------------------------------------------------------- NASA POWER hourly (one year, UTC -> Saudi time +3h)
DROP TABLE IF EXISTS silver.weather_hourly_nasa CASCADE;
CREATE TABLE silver.weather_hourly_nasa AS
WITH kv AS (
    SELECT r.city_id, prm.name, e.key, e.value::text AS v
    FROM (SELECT regexp_replace(request_key, '_\d{4}$', '') AS city_id,
                 payload->'properties'->'parameter' AS p
          FROM bronze.api_response WHERE source = 'nasa_hourly'
          OFFSET 0) r
    CROSS JOIN LATERAL jsonb_each(r.p) AS prm(name, obj)
    CROSS JOIN LATERAL jsonb_each(prm.obj) AS e(key, value)
    WHERE e.key ~ '^\d{10}$'
)
SELECT city_id,
       to_timestamp(key, 'YYYYMMDDHH24')::timestamp + interval '3 hours' AS ts_local,
       NULLIF(max(v) FILTER (WHERE name = 'T2M')::numeric, -999)  AS t2m,
       NULLIF(max(v) FILTER (WHERE name = 'RH2M')::numeric, -999) AS rh2m
FROM kv
GROUP BY city_id, key;
ALTER TABLE silver.weather_hourly_nasa ADD PRIMARY KEY (city_id, ts_local);

-- ---------------------------------------------------------------- NASA POWER climatology (monthly normals)
DROP TABLE IF EXISTS silver.climate_normal_nasa CASCADE;
CREATE TABLE silver.climate_normal_nasa AS
WITH kv AS (
    SELECT r.request_key AS city_id, prm.name, e.key, e.value::text AS v
    FROM bronze.api_response r
    CROSS JOIN LATERAL jsonb_each(r.payload->'properties'->'parameter') AS prm(name, obj)
    CROSS JOIN LATERAL jsonb_each(prm.obj) AS e(key, value)
    WHERE r.source = 'nasa_climatology'
)
SELECT city_id, silver.to_month(key) AS month,
       NULLIF(max(v) FILTER (WHERE name = 'T2M')::numeric, -999)     AS t2m_normal,
       NULLIF(max(v) FILTER (WHERE name = 'T2M_MAX')::numeric, -999) AS t2m_max_normal,
       NULLIF(max(v) FILTER (WHERE name = 'RH2M')::numeric, -999)    AS rh2m_normal,
       NULLIF(max(v) FILTER (WHERE name = 'CDD18_3')::numeric, -999) AS cdd18_3_normal
FROM kv
WHERE silver.to_month(key) BETWEEN 1 AND 12 AND key !~ '^\d+$'
GROUP BY city_id, silver.to_month(key);

-- ---------------------------------------------------------------- Saudi Open Data portal: file catalogue
DROP TABLE IF EXISTS silver.open_data_file CASCADE;
CREATE TABLE silver.open_data_file AS
SELECT file_name, sheet, count(*) AS rows,
       (SELECT string_agg(k, ', ') FROM jsonb_object_keys(min(row_data::text)::jsonb) k) AS columns
FROM bronze.open_data_row
GROUP BY file_name, sheet;
