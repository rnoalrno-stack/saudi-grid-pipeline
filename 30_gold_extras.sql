-- =====================================================================
-- GOLD extras: quarterly CDD, hourly CDD profile, heat anomalies,
-- grid-stress index, year-over-year sensitivity, hourly source check,
-- and indexes for fast analytical queries.
-- =====================================================================

-- ---------------------------------------------------------------- CDD by quarter (area x year x quarter)
DROP TABLE IF EXISTS gold.cdd_area_quarter CASCADE;
CREATE TABLE gold.cdd_area_quarter AS
WITH city_q AS (
    SELECT f.city_id, extract(year FROM f.d)::int AS year, extract(quarter FROM f.d)::int AS quarter,
           sum(f.cdd_18_3) AS cdd_18_3, sum(f.cdd_21) AS cdd_21, sum(f.cdd_24) AS cdd_24,
           avg(f.tmax_c) AS tmax_c, count(*) AS days
    FROM gold.fact_weather_daily f
    GROUP BY 1, 2, 3
),
w AS (
    SELECT w.area, w.weight, q.*
    FROM city_q q JOIN gold.city_weight_year w ON w.city_id = q.city_id AND w.year = q.year
    WHERE w.area IS NOT NULL
),
both_levels AS (
    SELECT * FROM w
    UNION ALL
    SELECT 'Total', weight, city_id, year, quarter, cdd_18_3, cdd_21, cdd_24, tmax_c, days FROM w
)
SELECT area, year, quarter,
       year || '-Q' || quarter                               AS period,
       round(sum(cdd_18_3 * weight) / sum(weight), 1)        AS cdd_18_3,
       round(sum(cdd_21 * weight) / sum(weight), 1)          AS cdd_21,
       round(sum(cdd_24 * weight) / sum(weight), 1)          AS cdd_24,
       round(sum(tmax_c * weight) / sum(weight), 2)          AS mean_tmax_c,
       min(days)                                             AS min_days
FROM both_levels
GROUP BY area, year, quarter;
ALTER TABLE gold.cdd_area_quarter ADD PRIMARY KEY (area, year, quarter);

-- ---------------------------------------------------------------- hourly CDD profile (when in the day is cooling needed?)
-- Average cooling degree-HOURS (base 21 C) for each hour of the day, summer vs rest of year.
DROP TABLE IF EXISTS gold.cdd_hourly_profile CASCADE;
CREATE TABLE gold.cdd_hourly_profile AS
WITH h AS (
    SELECT c.operating_area AS area, h.city_id,
           extract(hour FROM h.ts_local)::int AS hour_of_day,
           extract(month FROM h.ts_local) IN (6, 7, 8, 9) AS is_summer,
           greatest(h.temp_c - 21, 0) AS cdh_21,
           h.temp_c
    FROM silver.weather_hourly h
    JOIN silver.city c USING (city_id)
),
wt AS (SELECT city_id, weight FROM gold.city_weight_year WHERE year = 2022)
SELECT area, hour_of_day, is_summer,
       round(sum(cdh_21 * weight) / sum(weight), 3) AS avg_cooling_degree_hours_21,
       round(sum(temp_c * weight) / sum(weight), 2) AS avg_temp_c
FROM (SELECT h.*, wt.weight FROM h JOIN wt USING (city_id)) x
GROUP BY area, hour_of_day, is_summer;

-- ---------------------------------------------------------------- monthly heat anomaly vs NASA climatology normal
-- Same source on both sides (NASA daily vs NASA normal) so the anomaly is not
-- affected by differences between weather models.
CREATE OR REPLACE VIEW gold.v_monthly_heat_anomaly AS
SELECT n.city_id, c.operating_area AS area,
       extract(year FROM n.d)::int AS year, extract(month FROM n.d)::int AS month,
       round(avg(n.tmean_c), 2)                         AS tmean_c,
       cn.t2m_normal,
       round(avg(n.tmean_c) - cn.t2m_normal, 2)         AS anomaly_c,
       extract(month FROM n.d) IN (6, 7, 8, 9)          AS is_summer,
       -- heatwave month: a SUMMER month at least 1.5 C hotter than its long-term normal
       extract(month FROM n.d) IN (6, 7, 8, 9)
         AND avg(n.tmean_c) - cn.t2m_normal >= 1.5      AS is_heatwave_month
FROM gold.fact_weather_daily_nasa n
JOIN silver.city c USING (city_id)
JOIN silver.climate_normal_nasa cn ON cn.city_id = n.city_id AND cn.month = extract(month FROM n.d)
GROUP BY n.city_id, c.operating_area, extract(year FROM n.d), extract(month FROM n.d), cn.t2m_normal;

-- Heatwave summary per area and year (how many city-months were heatwaves)
CREATE OR REPLACE VIEW gold.v_summer_heatwaves AS
SELECT area, year,
       count(*) FILTER (WHERE is_heatwave_month)          AS heatwave_city_months,
       round(avg(anomaly_c) FILTER (WHERE is_summer), 2)   AS mean_summer_anomaly_c,
       round(max(anomaly_c) FILTER (WHERE is_summer), 2)   AS max_summer_anomaly_c
FROM gold.v_monthly_heat_anomaly
GROUP BY area, year;

-- ---------------------------------------------------------------- grid stress index (area x year)
-- utilisation = peak load / installed capacity in the same area.
--   > 100 %  : the area cannot cover its own peak and must import over the grid
--   85-100 % : high, 70-85 % : moderate, < 70 % : low
-- heat_z   = how unusual that year's CDD was for the area (z-score)
DROP TABLE IF EXISTS gold.grid_stress CASCADE;
CREATE TABLE gold.grid_stress AS
WITH base AS (
    SELECT area, year, peak_load_mw, capacity_mw, available_capacity_mw, cdd_21, load_factor_pct,
           round(peak_load_mw / NULLIF(capacity_mw, 0) * 100, 1)           AS utilisation_pct,
           round(peak_load_mw / NULLIF(available_capacity_mw, 0) * 100, 1) AS utilisation_available_pct,
           capacity_mw - peak_load_mw                                       AS headroom_mw,
           round(((cdd_21 - avg(cdd_21) OVER (PARTITION BY area))
                  / NULLIF(stddev_samp(cdd_21) OVER (PARTITION BY area), 0))::numeric, 2) AS heat_z
    FROM gold.fact_area_year
    WHERE area <> 'Total' AND peak_load_mw IS NOT NULL
)
SELECT *,
       CASE WHEN utilisation_pct > 100 THEN 'Critical (imports needed)'
            WHEN utilisation_pct >= 85 THEN 'High'
            WHEN utilisation_pct >= 70 THEN 'Moderate'
            WHEN utilisation_pct IS NOT NULL THEN 'Low'
       END AS stress_level,
       utilisation_pct >= 85 AND heat_z >= 0.5 AS heat_driven_stress
FROM base;
ALTER TABLE gold.grid_stress ADD PRIMARY KEY (area, year);

-- ---------------------------------------------------------------- year-over-year sensitivity (removes the growth trend)
-- Correlating raw levels mixes heat with population/economic growth.
-- Correlating CHANGES asks: in years that got hotter than the year before,
-- did peak load grow faster than usual?
CREATE OR REPLACE VIEW gold.v_yoy_sensitivity AS
WITH g AS (
    SELECT area, year, peak_yoy_pct, cdd21_change,
           peak_yoy_pct - avg(peak_yoy_pct) OVER (PARTITION BY area) AS peak_growth_vs_usual
    FROM gold.v_peak_growth
    WHERE peak_yoy_pct IS NOT NULL AND cdd21_change IS NOT NULL AND area <> 'Total'
)
SELECT area, count(*) AS n_years,
       round(corr(peak_yoy_pct, cdd21_change)::numeric, 3)             AS corr_peak_growth_vs_cdd_change,
       round(regr_slope(peak_yoy_pct, cdd21_change)::numeric * 100, 3) AS extra_growth_pct_per_100_cdd
FROM g GROUP BY area
UNION ALL
SELECT 'All areas', count(*),
       round(corr(peak_growth_vs_usual, cdd21_change)::numeric, 3),
       round(regr_slope(peak_growth_vs_usual, cdd21_change)::numeric * 100, 3)
FROM g;

-- ---------------------------------------------------------------- hourly cross-check: Open-Meteo vs NASA (same hours)
CREATE OR REPLACE VIEW gold.v_hourly_source_crosscheck AS
SELECT o.city_id, count(*) AS hours,
       round(avg(o.temp_c - n.t2m), 2)               AS mean_bias_c,
       round(avg(abs(o.temp_c - n.t2m)), 2)          AS mean_abs_diff_c,
       round(corr(o.temp_c, n.t2m)::numeric, 3)      AS corr
FROM silver.weather_hourly o
JOIN silver.weather_hourly_nasa n ON n.city_id = o.city_id AND n.ts_local = o.ts_local
GROUP BY o.city_id;

-- ---------------------------------------------------------------- indexes for analytical queries
CREATE INDEX IF NOT EXISTS ix_fwd_date      ON gold.fact_weather_daily (d);
CREATE INDEX IF NOT EXISTS ix_fwdn_date     ON gold.fact_weather_daily_nasa (d);
CREATE INDEX IF NOT EXISTS ix_dimdate_event ON gold.dim_date (is_hajj, is_ramadan, is_summer);
CREATE INDEX IF NOT EXISTS ix_fay_year      ON gold.fact_area_year (year);
CREATE INDEX IF NOT EXISTS ix_wh_ts         ON silver.weather_hourly (ts_local);
ANALYZE gold.fact_weather_daily;
ANALYZE gold.fact_area_year;
