-- =====================================================================
-- GOLD layer: star schema + analysis views (what the report/charts read)
--
--   dimensions : gold.dim_area, gold.dim_city, gold.dim_date
--   facts      : gold.fact_weather_daily        (city x day, Open-Meteo hourly -> daily, CDD)
--                gold.fact_weather_daily_nasa   (city x day, NASA POWER)
--                gold.fact_area_year            (operating area x year: electricity + climate)
--                gold.fact_national_month       (Kingdom x month: peak load + climate)
--   views      : gold.v_* (analysis questions)
-- =====================================================================

-- ---------------------------------------------------------------- dimensions
DROP TABLE IF EXISTS gold.dim_area CASCADE;
CREATE TABLE gold.dim_area (area text PRIMARY KEY, area_ar text, sort_order int);
INSERT INTO gold.dim_area VALUES
  ('Central','الوسطى',1), ('Western','الغربية',2), ('Eastern','الشرقية',3),
  ('Southern','الجنوبية',4), ('Northern','الشمالية',5), ('Total','المملكة',9);

DROP TABLE IF EXISTS gold.dim_city CASCADE;
CREATE TABLE gold.dim_city AS SELECT * FROM silver.city;
ALTER TABLE gold.dim_city ADD PRIMARY KEY (city_id);

DROP TABLE IF EXISTS gold.dim_date CASCADE;
CREATE TABLE gold.dim_date AS SELECT * FROM silver.calendar;
ALTER TABLE gold.dim_date ADD PRIMARY KEY (d);

-- ---------------------------------------------------------------- daily weather facts
-- Hourly CDD method: CDD_day = sum over 24 hours of max(T_hour - base, 0) / 24
DROP TABLE IF EXISTS gold.fact_weather_daily CASCADE;
CREATE TABLE gold.fact_weather_daily AS
SELECT city_id,
       ts_local::date                                       AS d,
       count(temp_c)                                        AS hours_present,
       round(avg(temp_c), 2)                                AS tmean_c,
       max(temp_c)                                          AS tmax_c,
       min(temp_c)                                          AS tmin_c,
       round(avg(apparent_c), 2)                            AS apparent_mean_c,
       max(apparent_c)                                      AS apparent_max_c,
       round(avg(rh_pct), 1)                                AS rh_mean_pct,
       round(sum(sw_rad_wm2) / 1000.0, 3)                   AS sw_rad_kwh_m2,
       round(sum(greatest(temp_c - 18.3, 0)) / 24.0, 3)     AS cdd_18_3,
       round(sum(greatest(temp_c - 21.0, 0)) / 24.0, 3)     AS cdd_21,
       round(sum(greatest(temp_c - 24.0, 0)) / 24.0, 3)     AS cdd_24,
       round(sum(greatest(apparent_c - 21.0, 0)) / 24.0, 3) AS cdd_apparent_21,
       round(greatest(avg(temp_c) - 18.3, 0), 3)            AS cdd_18_3_dailymean
FROM silver.weather_hourly
GROUP BY city_id, ts_local::date;
ALTER TABLE gold.fact_weather_daily ADD PRIMARY KEY (city_id, d);

-- NASA POWER daily: CDD with NASA's own formula (Tmax+Tmin)/2
DROP TABLE IF EXISTS gold.fact_weather_daily_nasa CASCADE;
CREATE TABLE gold.fact_weather_daily_nasa AS
SELECT city_id, d, t2m AS tmean_c, t2m_max AS tmax_c, t2m_min AS tmin_c,
       rh2m AS rh_mean_pct, sw_dwn_kwh_m2,
       round(greatest((t2m_max + t2m_min) / 2 - 18.3, 0), 3) AS cdd_18_3,
       round(greatest((t2m_max + t2m_min) / 2 - 21.0, 0), 3) AS cdd_21,
       -- warming scenarios: same days, every temperature +1 C / +2 C
       round(greatest((t2m_max + t2m_min) / 2 + 1 - 18.3, 0), 3) AS cdd_18_3_plus1,
       round(greatest((t2m_max + t2m_min) / 2 + 2 - 18.3, 0), 3) AS cdd_18_3_plus2,
       nasa_cdd18_3
FROM silver.weather_daily_nasa;
ALTER TABLE gold.fact_weather_daily_nasa ADD PRIMARY KEY (city_id, d);

-- ---------------------------------------------------------------- population weights
-- Each city represents (part of) its admin region; weight = region population x share.
DROP TABLE IF EXISTS gold.city_weight_year CASCADE;
CREATE TABLE gold.city_weight_year AS
SELECT c.city_id, c.operating_area AS area, p.year,
       p.population * c.weight_in_region AS weight
FROM silver.city c
JOIN silver.region_population_filled p ON p.admin_region = c.admin_region;

-- ---------------------------------------------------------------- area x year climate (Open-Meteo)
DROP TABLE IF EXISTS gold.climate_area_year CASCADE;
CREATE TABLE gold.climate_area_year AS
WITH city_year AS (
    SELECT f.city_id, extract(year FROM f.d)::int AS year,
           count(*)                                   AS days,
           avg(f.tmean_c)                             AS tmean_c,
           avg(f.tmax_c) FILTER (WHERE dd.is_summer)  AS summer_tmax_c,
           sum(f.cdd_18_3)                            AS cdd_18_3,
           sum(f.cdd_21)                              AS cdd_21,
           sum(f.cdd_24)                              AS cdd_24,
           sum(f.cdd_apparent_21)                     AS cdd_apparent_21,
           sum(f.cdd_21) FILTER (WHERE dd.is_ramadan) AS cdd_21_ramadan,
           sum(f.cdd_21) FILTER (WHERE dd.is_hajj)    AS cdd_21_hajj
    FROM gold.fact_weather_daily f
    JOIN gold.dim_date dd ON dd.d = f.d
    GROUP BY f.city_id, extract(year FROM f.d)
),
weighted AS (
    SELECT w.area, w.weight, cy.*
    FROM city_year cy
    JOIN gold.city_weight_year w ON w.city_id = cy.city_id AND w.year = cy.year
    WHERE w.area IS NOT NULL
),
both_levels AS (
    SELECT * FROM weighted
    UNION ALL
    SELECT 'Total' AS area, weight, city_id, year, days, tmean_c, summer_tmax_c, cdd_18_3,
           cdd_21, cdd_24, cdd_apparent_21, cdd_21_ramadan, cdd_21_hajj
    FROM weighted
)
SELECT area, year,
       min(days)                                              AS min_city_days,
       count(*)                                               AS cities,
       round(sum(tmean_c * weight) / sum(weight), 2)          AS tmean_c,
       round(sum(summer_tmax_c * weight) / sum(weight), 2)    AS summer_tmax_c,
       round(sum(cdd_18_3 * weight) / sum(weight), 1)         AS cdd_18_3,
       round(sum(cdd_21 * weight) / sum(weight), 1)           AS cdd_21,
       round(sum(cdd_24 * weight) / sum(weight), 1)           AS cdd_24,
       round(sum(cdd_apparent_21 * weight) / sum(weight), 1)  AS cdd_apparent_21,
       round(sum(cdd_21_ramadan * weight) / sum(weight), 1)   AS cdd_21_ramadan,
       round(sum(cdd_21_hajj * weight) / sum(weight), 1)      AS cdd_21_hajj
FROM both_levels
GROUP BY area, year;
ALTER TABLE gold.climate_area_year ADD PRIMARY KEY (area, year);

-- ---------------------------------------------------------------- FACT: area x year
-- Electricity source priority: KAPSARC for <=2019, GASTAT for later years.
DROP TABLE IF EXISTS gold.fact_area_year CASCADE;
CREATE TABLE gold.fact_area_year AS
WITH best AS (
    SELECT DISTINCT ON (year, area, metric) year, area, metric, value, source
    FROM silver.electricity_area_clean          -- quarantined anomalies excluded
    ORDER BY year, area, metric,
             CASE WHEN (source = 'kapsarc' AND year <= 2019) OR (source = 'gastat' AND year > 2019)
                  THEN 0 ELSE 1 END
),
elec AS (
    SELECT year, area,
           round(max(value) FILTER (WHERE metric = 'energy_sold_mwh'))  AS energy_sold_mwh,
           round(max(value) FILTER (WHERE metric = 'consumers'))        AS consumers,
           round(max(value) FILTER (WHERE metric = 'peak_load_mw'))     AS peak_load_mw,
           round(max(value) FILTER (WHERE metric = 'capacity_mw'))      AS capacity_mw,
           round(max(value) FILTER (WHERE metric = 'available_capacity_mw')) AS available_capacity_mw,
           round(max(value) FILTER (WHERE metric = 'mwh_per_customer'), 2) AS mwh_per_customer_reported,
           string_agg(DISTINCT source, '+')                      AS elec_source
    FROM best GROUP BY year, area
),
pop AS (
    SELECT ra.operating_area AS area, p.year, sum(p.population) AS population
    FROM silver.region_population_filled p
    JOIN silver.region_area ra USING (admin_region)
    GROUP BY 1, 2
    UNION ALL
    SELECT 'Total', year, sum(population) FROM silver.region_population_filled GROUP BY year
)
SELECT e.year, e.area,
       e.energy_sold_mwh, e.consumers, e.peak_load_mw, e.capacity_mw, e.available_capacity_mw,
       round(e.energy_sold_mwh / NULLIF(e.consumers, 0), 2)              AS mwh_per_consumer,
       e.mwh_per_customer_reported,
       round((e.capacity_mw - e.peak_load_mw) / NULLIF(e.peak_load_mw, 0) * 100, 1) AS reserve_margin_pct,
       round((e.available_capacity_mw - e.peak_load_mw) / NULLIF(e.peak_load_mw, 0) * 100, 1) AS available_margin_pct,
       round(e.energy_sold_mwh / NULLIF(e.peak_load_mw * 8760, 0) * 100, 1) AS load_factor_pct,
       p.population,
       round(e.energy_sold_mwh / NULLIF(p.population, 0), 3)            AS mwh_per_capita,
       c.tmean_c, c.summer_tmax_c, c.cdd_18_3, c.cdd_21, c.cdd_24, c.cdd_apparent_21,
       c.cdd_21_ramadan, c.cdd_21_hajj,
       e.elec_source
FROM elec e
LEFT JOIN gold.climate_area_year c ON c.area = e.area AND c.year = e.year
LEFT JOIN pop p ON p.area = e.area AND p.year = e.year;
ALTER TABLE gold.fact_area_year ADD PRIMARY KEY (area, year);

-- ---------------------------------------------------------------- FACT: Kingdom x month (NASA, from 1995)
DROP TABLE IF EXISTS gold.fact_national_month CASCADE;
CREATE TABLE gold.fact_national_month AS
WITH city_month AS (
    SELECT n.city_id, extract(year FROM n.d)::int AS year, extract(month FROM n.d)::int AS month,
           avg(n.tmean_c) AS tmean_c, avg(n.tmax_c) AS tmax_c,
           sum(n.cdd_18_3) AS cdd_18_3, sum(n.cdd_21) AS cdd_21,
           sum(n.cdd_18_3_plus1) AS cdd_18_3_plus1, sum(n.cdd_18_3_plus2) AS cdd_18_3_plus2
    FROM gold.fact_weather_daily_nasa n
    GROUP BY 1, 2, 3
),
clim AS (
    SELECT cm.year, cm.month,
           round(sum(cm.tmean_c * w.weight) / sum(w.weight), 2) AS tmean_c,
           round(sum(cm.tmax_c  * w.weight) / sum(w.weight), 2) AS tmax_c,
           round(sum(cm.cdd_18_3 * w.weight) / sum(w.weight), 1) AS cdd_18_3,
           round(sum(cm.cdd_21  * w.weight) / sum(w.weight), 1) AS cdd_21,
           round(sum(cm.cdd_18_3_plus1 * w.weight) / sum(w.weight), 1) AS cdd_18_3_plus1,
           round(sum(cm.cdd_18_3_plus2 * w.weight) / sum(w.weight), 1) AS cdd_18_3_plus2
    FROM city_month cm
    JOIN gold.city_weight_year w ON w.city_id = cm.city_id AND w.year = cm.year
    GROUP BY cm.year, cm.month
),
ev AS (
    SELECT year, month,
           count(*) FILTER (WHERE is_ramadan) AS ramadan_days,
           count(*) FILTER (WHERE is_hajj)    AS hajj_days
    FROM gold.dim_date GROUP BY year, month
)
SELECT c.year, c.month, make_date(c.year, c.month, 1) AS month_start,
       p.peak_mw, c.tmean_c, c.tmax_c, c.cdd_18_3, c.cdd_21, c.cdd_18_3_plus1, c.cdd_18_3_plus2,
       ev.ramadan_days, ev.hajj_days
FROM clim c
LEFT JOIN silver.national_peak_monthly p ON p.year = c.year AND p.month = c.month
LEFT JOIN ev ON ev.year = c.year AND ev.month = c.month;
ALTER TABLE gold.fact_national_month ADD PRIMARY KEY (year, month);

-- =====================================================================
-- ANALYSIS VIEWS
-- =====================================================================

-- Q1. How sensitive is each area's peak load / energy to cooling demand?
--     slope = extra MW of peak per extra CDD (base 21 C), across years.
CREATE OR REPLACE VIEW gold.v_area_sensitivity AS
SELECT area,
       count(*) FILTER (WHERE peak_load_mw IS NOT NULL AND cdd_21 IS NOT NULL) AS n_years_peak,
       round(corr(peak_load_mw, cdd_21)::numeric, 3)             AS corr_peak_cdd21,
       round(regr_slope(peak_load_mw, cdd_21)::numeric, 2)       AS mw_per_cdd21,
       round(corr(energy_sold_mwh, cdd_21)::numeric, 3)          AS corr_energy_cdd21,
       round(corr(mwh_per_capita, cdd_21)::numeric, 3)           AS corr_percapita_cdd21,
       min(year) AS first_year, max(year) AS last_year
FROM gold.fact_area_year
WHERE area <> 'Total'
GROUP BY area;

-- Q2. Peak-load growth per area, year over year
CREATE OR REPLACE VIEW gold.v_peak_growth AS
SELECT area, year, peak_load_mw,
       round((peak_load_mw / NULLIF(lag(peak_load_mw) OVER w, 0) - 1) * 100, 1) AS peak_yoy_pct,
       cdd_21,
       round(cdd_21 - lag(cdd_21) OVER w, 1) AS cdd21_change
FROM gold.fact_area_year
WINDOW w AS (PARTITION BY area ORDER BY year);

-- Q3. Seasonality: national monthly peak vs monthly CDD (1995-2009 overlap)
CREATE OR REPLACE VIEW gold.v_national_monthly AS
SELECT * FROM gold.fact_national_month WHERE peak_mw IS NOT NULL;

CREATE OR REPLACE VIEW gold.v_monthly_correlation AS
SELECT count(*) AS months,
       round(corr(peak_mw, cdd_18_3)::numeric, 3) AS corr_peak_cdd18,
       round(corr(peak_mw, tmax_c)::numeric, 3)   AS corr_peak_tmax,
       round(regr_slope(peak_mw, cdd_18_3)::numeric, 2) AS mw_per_monthly_cdd18
FROM gold.fact_national_month WHERE peak_mw IS NOT NULL;

-- Q4. Heat exposure during Hajj and Ramadan (climate, not measured load)
CREATE OR REPLACE VIEW gold.v_event_heat AS
SELECT dd.hijri_year,
       CASE WHEN dd.is_hajj THEN 'Hajj' ELSE 'Ramadan' END AS event,
       min(dd.d) AS start_date, max(dd.d) AS end_date,
       f.city_id,
       round(avg(f.tmax_c), 1)          AS avg_tmax_c,
       round(avg(f.apparent_max_c), 1)  AS avg_apparent_max_c,
       round(avg(f.cdd_21), 2)          AS cdd21_per_day
FROM gold.fact_weather_daily f
JOIN gold.dim_date dd ON dd.d = f.d
WHERE (dd.is_hajj OR dd.is_ramadan) AND f.city_id IN ('makkah', 'jeddah', 'madinah', 'riyadh', 'dammam')
GROUP BY dd.hijri_year, CASE WHEN dd.is_hajj THEN 'Hajj' ELSE 'Ramadan' END, f.city_id;

-- Q5. Our CDD vs KAPSARC's published humidity-adjusted CDD (validation)
CREATE OR REPLACE VIEW gold.v_cdd_validation AS
SELECT c.area, c.year, c.cdd_21, c.cdd_apparent_21, k.kapsarc_cdd,
       round(c.cdd_apparent_21 - k.kapsarc_cdd, 1) AS diff_apparent_vs_kapsarc
FROM gold.climate_area_year c
JOIN silver.kapsarc_cdd k ON k.area = c.area AND k.year = c.year;

-- Q6. Source cross-check: Open-Meteo vs NASA POWER daily mean temperature
CREATE OR REPLACE VIEW gold.v_weather_source_crosscheck AS
SELECT o.city_id, extract(year FROM o.d)::int AS year, count(*) AS days,
       round(avg(o.tmean_c - n.tmean_c), 2)      AS mean_bias_c,
       round(avg(abs(o.tmean_c - n.tmean_c)), 2) AS mean_abs_diff_c,
       round(corr(o.tmean_c, n.tmean_c)::numeric, 3) AS corr
FROM gold.fact_weather_daily o
JOIN gold.fact_weather_daily_nasa n ON n.city_id = o.city_id AND n.d = o.d
GROUP BY 1, 2;

-- Q7. Published grid records next to our climate numbers
CREATE OR REPLACE VIEW gold.v_anchor_context AS
SELECT a.*, f.tmax_c AS makkah_tmax_c, f.apparent_max_c AS makkah_apparent_max_c
FROM silver.anchor_event a
LEFT JOIN gold.fact_weather_daily f ON f.city_id = 'makkah' AND f.d = a.event_date;
