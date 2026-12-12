"""
QUALITY stage: data-quality checks on every layer.
Each check is a SQL query that returns the NUMBER OF BAD ROWS (0 = pass).
Results go to ops.quality_result and to outputs/reports/quality_report.csv.
Severity "error" stops the pipeline; "warn" is reported only.
"""
import csv

from . import config, db

CHECKS = [
    # ------------------------------------------------------------ completeness
    ("bronze_kapsarc_present", "bronze", "error",
     "Every configured KAPSARC dataset was downloaded",
     f"""SELECT count(*) FROM unnest(ARRAY{list(config.KAPSARC_DATASETS)}::text[]) ds
         WHERE ds NOT IN (SELECT request_key FROM bronze.api_response WHERE source='kapsarc')"""),
    ("bronze_weather_present", "bronze", "error",
     "Both weather sources have at least one payload",
     """SELECT 2 - count(DISTINCT source) FROM bronze.api_response
        WHERE source IN ('open_meteo','nasa_power')"""),
    ("kapsarc_datasets_parsed", "silver", "warn",
     "Each KAPSARC electricity dataset produced rows after parsing (0 rows = field names changed)",
     """SELECT (SELECT count(*) = 0 FROM silver.electricity_area_annual WHERE source='kapsarc' AND metric IN ('energy_sold_mwh','consumers'))::int
             + (SELECT count(*) = 0 FROM silver.electricity_area_annual WHERE source='kapsarc' AND metric IN ('peak_load_mw','capacity_mw'))::int
             + (SELECT count(*) = 0 FROM silver.national_peak_annual)::int
             + (SELECT count(*) = 0 FROM silver.national_peak_monthly)::int
             + (SELECT count(*) = 0 FROM silver.kapsarc_cdd)::int"""),
    ("hourly_completeness", "silver", "error",
     "Each city-year of hourly weather has >= 99% of its hours",
     """SELECT count(*) FROM (
            SELECT city_id, extract(year FROM ts_local) y, count(temp_c) n
            FROM silver.weather_hourly GROUP BY 1, 2) t
        WHERE n < 0.99 * (CASE WHEN (y::int % 4 = 0) THEN 8784 ELSE 8760 END)"""),
    ("nasa_missing_days", "silver", "warn",
     "NASA POWER days with missing temperature (-999 fill value)",
     "SELECT count(*) FROM silver.weather_daily_nasa WHERE t2m IS NULL OR t2m_max IS NULL OR t2m_min IS NULL"),
    ("calendar_continuous", "silver", "error",
     "Date dimension has exactly one row per day, no gaps",
     """SELECT (max(d) - min(d) + 1) - count(*) FROM silver.calendar"""),
    ("ramadan_length", "silver", "error",
     "Every Hijri year has a Ramadan of 29 or 30 days",
     """SELECT count(*) FROM (SELECT hijri_year, count(*) n FROM silver.calendar
                               WHERE is_ramadan GROUP BY hijri_year) t
        WHERE n NOT IN (29, 30)
          AND hijri_year > (SELECT min(hijri_year) FROM silver.calendar)
          AND hijri_year < (SELECT max(hijri_year) FROM silver.calendar)"""),
    # ------------------------------------------------------------ validity / ranges
    ("raw_temp_out_of_range", "bronze", "warn",
     "Hourly temperatures outside -15..60 C in the raw payload (set to NULL in silver)",
     """SELECT count(*) FROM bronze.api_response r,
               jsonb_array_elements_text(r.payload->'hourly'->'temperature_2m') v
        WHERE r.source='open_meteo' AND v IS NOT NULL AND v <> 'null'
          AND (v::numeric < -15 OR v::numeric > 60)"""),
    ("tmax_ge_tmin", "gold", "error",
     "Daily max temperature is not below daily min",
     "SELECT count(*) FROM gold.fact_weather_daily WHERE tmax_c < tmin_c"),
    ("cdd_non_negative", "gold", "error",
     "Cooling degree days are never negative",
     """SELECT count(*) FROM gold.fact_weather_daily
        WHERE cdd_18_3 < 0 OR cdd_21 < 0 OR cdd_24 < 0"""),
    ("cdd_base_order", "gold", "error",
     "A lower base always gives more CDD (18.3 >= 21 >= 24)",
     "SELECT count(*) FROM gold.fact_weather_daily WHERE cdd_18_3 < cdd_21 OR cdd_21 < cdd_24"),
    ("electricity_non_negative", "silver", "error",
     "Electricity values (MWh, MW, consumers) are not negative",
     "SELECT count(*) FROM silver.electricity_area_annual WHERE value < 0"),
    ("electricity_known_area", "silver", "error",
     "Every electricity row maps to a known operating area",
     """SELECT count(*) FROM silver.electricity_area_annual
        WHERE area NOT IN ('Central','Western','Eastern','Southern','Northern','Total')"""),
    ("electricity_year_range", "silver", "error",
     "Electricity years are within 1990-2025",
     "SELECT count(*) FROM silver.electricity_area_annual WHERE year NOT BETWEEN 1990 AND 2025"),
    # ------------------------------------------------------------ consistency
    ("peak_below_capacity", "gold", "warn",
     "Peak load does not exceed installed capacity in the same area-year",
     "SELECT count(*) FROM gold.fact_area_year WHERE peak_load_mw > capacity_mw"),
    ("peak_yoy_jump", "gold", "warn",
     "Peak load does not jump more than +/-30% year over year (possible unit error)",
     "SELECT count(*) FROM gold.v_peak_growth WHERE abs(peak_yoy_pct) > 30"),
    ("energy_yoy_jump", "gold", "warn",
     "Energy sold does not jump more than +/-40% year over year",
     """SELECT count(*) FROM (
            SELECT energy_sold_mwh / NULLIF(lag(energy_sold_mwh) OVER (PARTITION BY area ORDER BY year), 0) r
            FROM gold.fact_area_year) t
        WHERE r > 1.4 OR r < 0.6"""),
    ("areas_sum_to_total", "gold", "warn",
     "Sum of the four areas' energy sold is within 5% of the Kingdom total (when a total row exists)",
     """SELECT count(*) FROM (
            SELECT year,
                   sum(energy_sold_mwh) FILTER (WHERE area <> 'Total') s,
                   max(energy_sold_mwh) FILTER (WHERE area = 'Total') t
            FROM gold.fact_area_year GROUP BY year) x
        WHERE t IS NOT NULL AND abs(s - t) / t > 0.05"""),
    ("weather_sources_agree", "gold", "warn",
     "Open-Meteo and NASA POWER daily mean temperature differ by < 2.5 C on average per city-year",
     "SELECT count(*) FROM gold.v_weather_source_crosscheck WHERE mean_abs_diff_c >= 2.5"),
    ("climate_full_year", "gold", "warn",
     "Area-year climate rows are built from full years (>= 360 days per city)",
     "SELECT count(*) FROM gold.climate_area_year WHERE min_city_days < 360"),
    # ------------------------------------------------------------ uniqueness
    ("unique_area_year", "gold", "error",
     "One row per area-year in the fact table",
     "SELECT count(*) - count(DISTINCT (area, year)) FROM gold.fact_area_year"),
    ("unique_city_day", "gold", "error",
     "One row per city-day in the daily weather fact",
     "SELECT count(*) - count(DISTINCT (city_id, d)) FROM gold.fact_weather_daily"),
    ("quarters_sum_to_year", "gold", "error",
     "Quarterly CDD adds up to the annual CDD for every area-year (within 1 degree-day)",
     """SELECT count(*) FROM (
            SELECT q.area, q.year, sum(q.cdd_21) s, max(a.cdd_21) a
            FROM gold.cdd_area_quarter q
            JOIN gold.climate_area_year a USING (area, year)
            GROUP BY q.area, q.year) t
        WHERE abs(s - a) > 1"""),
    ("nasa_hourly_present", "silver", "warn",
     "NASA hourly data loaded for every city (hour-by-hour cross-check)",
     """SELECT count(*) FROM silver.city c
        WHERE NOT EXISTS (SELECT 1 FROM silver.weather_hourly_nasa n WHERE n.city_id = c.city_id)"""),
    ("climatology_12_months", "silver", "warn",
     "Each city has 12 monthly climate normals",
     """SELECT count(*) FROM silver.city c
        WHERE (SELECT count(*) FROM silver.climate_normal_nasa n WHERE n.city_id = c.city_id) <> 12"""),
    ("hourly_sources_agree", "gold", "warn",
     "Open-Meteo and NASA hourly temperatures correlate >= 0.9 per city",
     "SELECT count(*) FROM gold.v_hourly_source_crosscheck WHERE corr < 0.9"),
    ("open_data_loaded", "bronze", "warn",
     "At least one Saudi Open Data file was loaded (portal is geo-blocked outside KSA)",
     "SELECT (count(*) = 0)::int FROM bronze.open_data_row"),
    ("anomalies_quarantined", "silver", "warn",
     "Source values that break sharply from neighbouring years (quarantined in silver.data_issue)",
     "SELECT count(*) FROM silver.data_issue"),
    ("no_anomaly_in_gold", "gold", "error",
     "No quarantined value reaches the gold fact table",
     """SELECT count(*) FROM silver.data_issue d
        JOIN gold.fact_area_year f ON f.area = d.area AND f.year = d.year
        WHERE (d.metric = 'peak_load_mw' AND f.peak_load_mw = round(d.value))
           OR (d.metric = 'capacity_mw' AND f.capacity_mw = round(d.value))
           OR (d.metric = 'available_capacity_mw' AND f.available_capacity_mw = round(d.value))
           OR (d.metric = 'energy_sold_mwh' AND f.energy_sold_mwh = round(d.value))
           OR (d.metric = 'consumers' AND f.consumers = round(d.value))"""),
    ("model_explains_peak", "gold", "warn",
     "The monthly peak model explains at least 70% of the variation (R-squared)",
     "SELECT count(*) FROM gold.model_validation WHERE metric = 'r2_all_months' AND value < 0.7"),
    ("model_beats_trend_only", "gold", "warn",
     "Adding weather lowers the out-of-sample error compared with a trend-only model",
     """SELECT (max(value) FILTER (WHERE metric='mape_test_pct')
              >= max(value) FILTER (WHERE metric='mape_test_trend_only_pct'))::int
        FROM gold.model_validation"""),
    ("heatwaves_summer_only", "gold", "error",
     "Heatwave months are June-September only",
     "SELECT count(*) FROM gold.v_monthly_heat_anomaly WHERE is_heatwave_month AND month NOT IN (6,7,8,9)"),
    ("region_map_complete", "silver", "error",
     "Every city maps to an operating area",
     "SELECT count(*) FROM silver.city WHERE operating_area IS NULL"),
]


def run():
    rows_out, errors = [], 0
    with db.run_logged("quality") as (conn, run_id, counter):
        cur = conn.cursor()
        for name, layer, severity, desc, sql in CHECKS:
            try:
                cur.execute(sql)
                failed = int(cur.fetchone()[0] or 0)
            except Exception as exc:          # a broken check counts as a failure
                conn.rollback()
                print(f"  !! {name}: could not run ({exc})")
                failed = -1
            passed = failed == 0
            if not passed and severity == "error":
                errors += 1
            cur.execute(
                """INSERT INTO ops.quality_result(run_id, check_name, layer, severity,
                                                 failed_rows, passed, description)
                   VALUES (%s,%s,%s,%s,%s,%s,%s)""",
                (run_id, name, layer, severity, failed, passed, desc))
            conn.commit()
            mark = "PASS" if passed else ("FAIL" if severity == "error" else "WARN")
            print(f"  [{mark}] {name:<26} bad rows = {failed:<6} {desc}")
            rows_out.append(dict(check=name, layer=layer, severity=severity,
                                 failed_rows=failed, result=mark, description=desc))
        counter["rows"] = len(rows_out)
    out = config.OUTPUTS / "reports" / "quality_report.csv"
    out.parent.mkdir(parents=True, exist_ok=True)
    with open(out, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=list(rows_out[0]))
        w.writeheader()
        w.writerows(rows_out)
    print(f"\n  {len(rows_out)} checks, {errors} blocking failures -> {out}")
    return errors
