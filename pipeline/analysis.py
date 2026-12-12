"""
ANALYSIS stage: read the gold layer, export summary tables (CSV) and charts (PNG)
into outputs/. These files go straight into the report and the presentation.
"""
import warnings

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd

from . import config, db

warnings.filterwarnings("ignore", category=UserWarning)   # pandas + psycopg2 notice

AREA_COLORS = {"Central": "#2a6fdb", "Western": "#e4572e", "Eastern": "#17a398",
               "Southern": "#f3a712", "Northern": "#7b4fa0", "Total": "#444444"}
CHARTS = config.OUTPUTS / "charts"
REPORTS = config.OUTPUTS / "reports"


def q(conn, sql):
    return pd.read_sql(sql, conn)


def _save(fig, name):
    CHARTS.mkdir(parents=True, exist_ok=True)
    fig.tight_layout()
    fig.savefig(CHARTS / name, dpi=150)
    plt.close(fig)
    print(f"  chart  outputs/charts/{name}")


def _lines(df, value, title, ylabel, fname, areas_only=True):
    d = df.dropna(subset=[value])
    if areas_only:
        d = d[d.area != "Total"]
    if d.empty:
        print(f"  (skip {fname}: no data for {value})")
        return
    fig, ax = plt.subplots(figsize=(9, 5))
    for area, g in d.groupby("area"):
        ax.plot(g.year, g[value], marker="o", ms=3, label=area, color=AREA_COLORS.get(area))
    ax.set_title(title)
    ax.set_xlabel("Year")
    ax.set_ylabel(ylabel)
    ax.grid(alpha=.3)
    ax.legend()
    _save(fig, fname)


def run():
    REPORTS.mkdir(parents=True, exist_ok=True)
    with db.run_logged("analysis") as (conn, run_id, counter):
        # ---------------------------------------------------- export tables
        exports = {
            "fact_area_year": "SELECT * FROM gold.fact_area_year ORDER BY area, year",
            "area_sensitivity": "SELECT * FROM gold.v_area_sensitivity ORDER BY area",
            "peak_growth": "SELECT * FROM gold.v_peak_growth ORDER BY area, year",
            "national_monthly": "SELECT * FROM gold.v_national_monthly ORDER BY year, month",
            "monthly_correlation": "SELECT * FROM gold.v_monthly_correlation",
            "event_heat": "SELECT * FROM gold.v_event_heat ORDER BY hijri_year, event, city_id",
            "cdd_validation": "SELECT * FROM gold.v_cdd_validation ORDER BY area, year",
            "weather_crosscheck": "SELECT * FROM gold.v_weather_source_crosscheck ORDER BY city_id, year",
            "climate_area_year": "SELECT * FROM gold.climate_area_year ORDER BY area, year",
            "anchor_context": "SELECT * FROM gold.v_anchor_context",
            "cdd_area_quarter": "SELECT * FROM gold.cdd_area_quarter ORDER BY area, year, quarter",
            "cdd_hourly_profile": "SELECT * FROM gold.cdd_hourly_profile ORDER BY area, is_summer, hour_of_day",
            "grid_stress": "SELECT * FROM gold.grid_stress ORDER BY area, year",
            "yoy_sensitivity": "SELECT * FROM gold.v_yoy_sensitivity",
            "heatwave_months": "SELECT * FROM gold.v_monthly_heat_anomaly WHERE is_heatwave_month ORDER BY anomaly_c DESC",
            "summer_heatwaves": "SELECT * FROM gold.v_summer_heatwaves ORDER BY area, year",
            "data_issues": "SELECT * FROM silver.data_issue ORDER BY area, metric, year",
            "model_coefficients": "SELECT * FROM gold.model_coefficient",
            "model_validation": "SELECT * FROM gold.model_validation",
            "model_fit_monthly": "SELECT * FROM gold.model_fit_monthly ORDER BY year, month",
            "peak_scenarios": "SELECT * FROM gold.peak_scenario ORDER BY year, scenario",
            "hourly_crosscheck": "SELECT * FROM gold.v_hourly_source_crosscheck ORDER BY city_id",
            "open_data_files": "SELECT * FROM silver.open_data_file ORDER BY file_name",
        }
        frames = {}
        for name, sql in exports.items():
            frames[name] = df = q(conn, sql)
            df.to_csv(REPORTS / f"{name}.csv", index=False, encoding="utf-8-sig")
            counter["rows"] += len(df)
            print(f"  table  outputs/reports/{name}.csv  ({len(df)} rows)")

        fa = frames["fact_area_year"]
        clim = frames["climate_area_year"]

        # ---------------------------------------------------- charts
        _lines(fa, "peak_load_mw", "Peak load by operating area", "MW", "01_peak_load_by_area.png")
        _lines(clim, "cdd_21", "Cooling Degree Days (base 21 °C), population-weighted",
               "°C-days per year", "02_cdd21_by_area.png")
        _lines(fa, "energy_sold_mwh", "Electricity sold by operating area", "MWh",
               "03_energy_sold_by_area.png")
        _lines(fa, "mwh_per_capita", "Electricity sold per person", "MWh / person",
               "04_mwh_per_capita.png")

        # scatter peak vs CDD
        d = fa.dropna(subset=["peak_load_mw", "cdd_21"])
        d = d[d.area != "Total"]
        if not d.empty:
            fig, ax = plt.subplots(figsize=(8, 5.5))
            for area, g in d.groupby("area"):
                ax.scatter(g.cdd_21, g.peak_load_mw, label=area, color=AREA_COLORS.get(area))
                if len(g) >= 3:
                    m, b = np.polyfit(g.cdd_21.astype(float), g.peak_load_mw.astype(float), 1)
                    xs = sorted(g.cdd_21.astype(float))
                    ax.plot(xs, [m * x + b for x in xs], color=AREA_COLORS.get(area), alpha=.6)
            ax.set_title("Peak load vs cooling degree days (each dot = one year)")
            ax.set_xlabel("CDD base 21 °C (°C-days / year)")
            ax.set_ylabel("Peak load (MW)")
            ax.grid(alpha=.3)
            ax.legend()
            _save(fig, "05_peak_vs_cdd_scatter.png")

        # national monthly peak vs CDD
        nm = frames["national_monthly"]
        if not nm.empty:
            nm["month_start"] = pd.to_datetime(nm.month_start)
            fig, ax1 = plt.subplots(figsize=(11, 5))
            ax1.plot(nm.month_start, nm.peak_mw, color="#2a6fdb", label="Peak load (MW)")
            ax1.set_ylabel("National peak load (MW)", color="#2a6fdb")
            ax2 = ax1.twinx()
            ax2.bar(nm.month_start, nm.cdd_18_3, width=20, alpha=.35, color="#e4572e",
                    label="CDD 18.3 °C")
            ax2.set_ylabel("Monthly CDD (°C-days)", color="#e4572e")
            ax1.set_title("Kingdom monthly peak load vs monthly cooling degree days")
            ax1.grid(alpha=.3)
            _save(fig, "06_national_monthly_peak_vs_cdd.png")

        # Hajj / Ramadan heat in Makkah
        ev = frames["event_heat"]
        ev = ev[ev.city_id == "makkah"]
        if not ev.empty:
            p = ev.pivot_table(index="hijri_year", columns="event", values="avg_tmax_c")
            fig, ax = plt.subplots(figsize=(11, 5))
            p.plot(kind="bar", ax=ax, color={"Hajj": "#e4572e", "Ramadan": "#17a398"})
            ax.set_title("Makkah: average daily max temperature during Hajj and Ramadan, by Hijri year")
            ax.set_xlabel("Hijri year")
            ax.set_ylabel("°C")
            ax.grid(axis="y", alpha=.3)
            _save(fig, "07_makkah_hajj_ramadan_heat.png")

        # validation vs KAPSARC CDD
        v = frames["cdd_validation"].dropna(subset=["kapsarc_cdd"])
        if not v.empty:
            fig, ax = plt.subplots(figsize=(6.5, 6))
            for area, g in v.groupby("area"):
                ax.scatter(g.kapsarc_cdd, g.cdd_apparent_21, label=area, color=AREA_COLORS.get(area))
            lo = float(min(v.kapsarc_cdd.min(), v.cdd_apparent_21.min()))
            hi = float(max(v.kapsarc_cdd.max(), v.cdd_apparent_21.max()))
            ax.plot([lo, hi], [lo, hi], "k--", lw=1, label="y = x")
            ax.set_xlabel("KAPSARC published CDD (humidity-adjusted)")
            ax.set_ylabel("Our CDD (apparent temperature, base 21 °C)")
            ax.set_title("Validation of our CDD against KAPSARC")
            ax.legend()
            ax.grid(alpha=.3)
            _save(fig, "08_cdd_validation.png")

        # weather source cross-check
        wc = frames["weather_crosscheck"]
        if not wc.empty:
            fig, ax = plt.subplots(figsize=(9, 4.5))
            g = wc.groupby("city_id").mean_abs_diff_c.mean().sort_values()
            g.plot(kind="barh", ax=ax, color="#2a6fdb")
            ax.set_title("Open-Meteo vs NASA POWER: mean absolute difference in daily mean temperature")
            ax.set_xlabel("°C")
            ax.grid(axis="x", alpha=.3)
            _save(fig, "09_weather_source_crosscheck.png")

        # year-over-year: peak growth vs change in CDD
        pg = frames["peak_growth"].dropna(subset=["peak_yoy_pct", "cdd21_change"])
        pg = pg[pg.area != "Total"]
        if not pg.empty:
            fig, ax = plt.subplots(figsize=(8, 5.5))
            for area, g in pg.groupby("area"):
                ax.scatter(g.cdd21_change, g.peak_yoy_pct, label=area, color=AREA_COLORS.get(area))
            ax.axhline(0, color="k", lw=.6)
            ax.axvline(0, color="k", lw=.6)
            ax.set_title("Year-over-year: change in CDD vs peak-load growth (trend removed)")
            ax.set_xlabel("Change in CDD base 21 °C vs previous year")
            ax.set_ylabel("Peak load growth (%)")
            ax.grid(alpha=.3)
            ax.legend()
            _save(fig, "10_yoy_peak_growth_vs_cdd_change.png")

        # quarterly CDD (Kingdom)
        qd = frames["cdd_area_quarter"]
        qd = qd[(qd.area == "Total")]
        if not qd.empty:
            p = qd.pivot_table(index="year", columns="quarter", values="cdd_21")
            fig, ax = plt.subplots(figsize=(10, 5))
            p.plot(kind="bar", stacked=True, ax=ax,
                   color=["#9ecae1", "#fdae6b", "#e4572e", "#f3a712"])
            ax.set_title("Kingdom cooling degree days by quarter (base 21 °C, population-weighted)")
            ax.set_xlabel("Year")
            ax.set_ylabel("°C-days")
            ax.legend(title="Quarter", labels=["Q1", "Q2", "Q3", "Q4"])
            ax.grid(axis="y", alpha=.3)
            _save(fig, "11_quarterly_cdd.png")

        # hourly profile (summer)
        hp = frames["cdd_hourly_profile"]
        hp = hp[hp.is_summer == True]
        if not hp.empty:
            fig, ax = plt.subplots(figsize=(9, 5))
            for area, g in hp.groupby("area"):
                ax.plot(g.hour_of_day, g.avg_cooling_degree_hours_21, marker="o", ms=3,
                        label=area, color=AREA_COLORS.get(area))
            ax.set_title("Summer cooling need by hour of day (cooling degree-hours, base 21 °C)")
            ax.set_xlabel("Hour of day (Saudi time)")
            ax.set_ylabel("°C above 21")
            ax.set_xticks(range(0, 24, 2))
            ax.grid(alpha=.3)
            ax.legend()
            _save(fig, "12_hourly_cooling_profile.png")

        # grid stress
        gs = frames["grid_stress"].dropna(subset=["utilisation_pct"])
        if not gs.empty:
            fig, ax = plt.subplots(figsize=(9, 5))
            for area, g in gs.groupby("area"):
                ax.plot(g.year, g.utilisation_pct, marker="o", ms=3, label=area,
                        color=AREA_COLORS.get(area))
            ax.axhline(100, color="#c00", ls="--", lw=1)
            ax.axhspan(85, 100, color="#f3a712", alpha=.12)
            ax.text(gs.year.min(), 101, "peak > installed capacity: area must import", fontsize=8, color="#c00")
            ax.set_title("Grid stress: peak load as % of installed capacity in the area")
            ax.set_xlabel("Year")
            ax.set_ylabel("%")
            ax.grid(alpha=.3)
            ax.legend()
            _save(fig, "13_grid_stress.png")

        # model fit: actual vs fitted monthly peak (train / test)
        mf = frames["model_fit_monthly"]
        if not mf.empty:
            mf["date"] = pd.to_datetime(dict(year=mf.year, month=mf.month, day=1))
            fig, ax = plt.subplots(figsize=(11, 5))
            ax.plot(mf.date, mf.actual_mw, color="#444", lw=1.4, label="Actual peak")
            tr, te = mf[mf["sample"] == "train"], mf[mf["sample"] == "test"]
            ax.plot(tr.date, tr.fitted_mw, color="#2a6fdb", lw=1.2, ls="--", label="Model (training months)")
            ax.plot(te.date, te.fitted_mw, color="#e4572e", lw=1.8, ls="--", label="Model (unseen test months)")
            val = frames["model_validation"].set_index("metric").value
            ax.set_title(f"Monthly peak = growth trend + cooling degree days   "
                         f"(R² = {float(val.get('r2_all_months', float('nan'))):.2f}, "
                         f"test error = {float(val.get('mape_test_pct', float('nan'))):.1f}%)")
            ax.set_ylabel("MW")
            ax.grid(alpha=.3)
            ax.legend()
            _save(fig, "14_model_fit.png")

        # projection scenarios
        ps = frames["peak_scenarios"]
        if not ps.empty:
            fig, ax = plt.subplots(figsize=(10, 5.5))
            colors = {"Actual": "#444", "Baseline (normal summer)": "#2a6fdb",
                      "+1 °C hotter summer": "#f3a712", "+2 °C hotter summer": "#e4572e"}
            for sc, g in ps.groupby("scenario"):
                ax.plot(g.year, g.peak_mw, marker="o" if sc == "Actual" else None, ms=3,
                        ls="-" if sc == "Actual" else "--", color=colors.get(sc), label=sc)
            ax.set_title("Kingdom peak load: history and projection under warmer summers")
            ax.set_xlabel("Year")
            ax.set_ylabel("MW")
            ax.grid(alpha=.3)
            ax.legend()
            _save(fig, "15_peak_projection_scenarios.png")
