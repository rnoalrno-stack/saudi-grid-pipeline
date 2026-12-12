"""
MODEL stage: a small, explainable model to ANTICIPATE grid strain.

Step 1 - heat sensitivity (monthly data, the only public series where heat
         and load can be separated from growth):
             peak_mw(month) = b0 + b1 * months_since_1995 + b2 * CDD_18.3(month)
         b1 captures growth (population, economy); b2 = extra MW per extra
         cooling degree day. Fitted on 1995-2006, tested on 2007-2009
         (out-of-sample error reported), then refitted on all months.

Step 2 - warming effect: we recompute every day's CDD with temperatures
         +1 C and +2 C (gold.fact_national_month.cdd_18_3_plus1/plus2).
         Extra peak in the hottest month = b2 * (CDD_plus - CDD), expressed
         as a % of that year's peak so it can be scaled to today's grid.

Step 3 - projection: annual national peak 2011-2020 -> log-linear growth
         trend -> 2021-2030 baseline, plus the +1 C / +2 C scenarios.

Outputs (gold schema): model_coefficient, model_validation,
                       model_fit_monthly, peak_scenario
"""
import numpy as np
import pandas as pd
import psycopg2.extras

from . import db


def _ols(X, y):
    beta, *_ = np.linalg.lstsq(X, y, rcond=None)
    pred = X @ beta
    ss_res = float(((y - pred) ** 2).sum())
    ss_tot = float(((y - y.mean()) ** 2).sum())
    return beta, pred, 1 - ss_res / ss_tot


def _design(df):
    t = (df.year - 1995) * 12 + (df.month - 1)
    return np.column_stack([np.ones(len(df)), t, df.cdd_18_3.astype(float)])


def run():
    with db.run_logged("model") as (conn, run_id, counter):
        nm = pd.read_sql("""SELECT year, month, peak_mw, cdd_18_3, cdd_18_3_plus1, cdd_18_3_plus2
                            FROM gold.fact_national_month
                            WHERE peak_mw IS NOT NULL ORDER BY year, month""", conn)
        nat = pd.read_sql("SELECT year, total_mw FROM silver.national_peak_annual ORDER BY year", conn)
        cur = conn.cursor()
        for t in ("model_coefficient", "model_validation", "model_fit_monthly", "peak_scenario"):
            cur.execute(f"DROP TABLE IF EXISTS gold.{t}")
        cur.execute("""CREATE TABLE gold.model_coefficient (term text PRIMARY KEY, value numeric, meaning text)""")
        cur.execute("""CREATE TABLE gold.model_validation (metric text PRIMARY KEY, value numeric, note text)""")
        cur.execute("""CREATE TABLE gold.model_fit_monthly (year int, month int, actual_mw numeric,
                       fitted_mw numeric, sample text, PRIMARY KEY (year, month))""")
        cur.execute("""CREATE TABLE gold.peak_scenario (year int, scenario text, peak_mw numeric,
                       is_projection boolean, PRIMARY KEY (year, scenario))""")

        if len(nm) < 24 or nm.cdd_18_3.isna().all():
            print("  not enough monthly data to fit the model - skipped")
            return

        nm = nm.dropna(subset=["cdd_18_3"]).reset_index(drop=True)
        y = nm.peak_mw.astype(float).values

        # ---- step 1a: out-of-sample test (train <= 2006, test 2007-2009)
        train = nm.year <= 2006
        b_tr, _, r2_tr = _ols(_design(nm[train]), y[train])
        pred_test = _design(nm[~train]) @ b_tr
        mape = float(np.mean(np.abs(pred_test - y[~train]) / y[~train]) * 100)
        # same test for a model WITHOUT weather (trend only) -> shows what heat adds
        b_tr0, _, _ = _ols(_design(nm[train])[:, :2], y[train])
        pred_test0 = _design(nm[~train])[:, :2] @ b_tr0
        mape0 = float(np.mean(np.abs(pred_test0 - y[~train]) / y[~train]) * 100)

        # ---- step 1b: final fit on all months
        X = _design(nm)
        beta, fitted, r2 = _ols(X, y)
        b0, b1, b2 = map(float, beta)

        # ---- step 2: warming effect in the peak month of each year
        nm["fitted"] = fitted
        peak_months = nm.loc[nm.groupby("year").peak_mw.idxmax()]
        d1 = b2 * (peak_months.cdd_18_3_plus1 - peak_months.cdd_18_3)
        d2 = b2 * (peak_months.cdd_18_3_plus2 - peak_months.cdd_18_3)
        pct1 = float((d1 / peak_months.peak_mw).mean() * 100)
        pct2 = float((d2 / peak_months.peak_mw).mean() * 100)

        # ---- step 3: projection from the annual national peak
        recent = nat[(nat.year >= nat.year.max() - 9)].dropna()
        g, a = np.polyfit(recent.year, np.log(recent.total_mw.astype(float)), 1)
        last_year = int(nat.year.max())
        scen = []
        for _, r in nat.iterrows():
            scen.append((int(r.year), "Actual", float(r.total_mw), False))
        for yr in range(last_year + 1, last_year + 11):
            base = float(np.exp(a + g * yr))
            scen += [(yr, "Baseline (normal summer)", float(round(base)), True),
                     (yr, "+1 °C hotter summer", float(round(base * (1 + pct1 / 100))), True),
                     (yr, "+2 °C hotter summer", float(round(base * (1 + pct2 / 100))), True)]

        latest_peak = float(nat.total_mw.iloc[-1])
        coef = [
            ("intercept_mw", b0, "Baseline monthly peak in Jan 1995 with zero cooling demand"),
            ("growth_mw_per_month", b1, "Underlying growth of the peak per month (population, economy)"),
            ("mw_per_cdd", b2, "Extra MW of monthly peak for each extra cooling degree day (base 18.3 C)"),
            ("pct_peak_per_plus1C", pct1, "Extra annual peak (%) if every summer day were 1 C hotter"),
            ("pct_peak_per_plus2C", pct2, "Extra annual peak (%) if every summer day were 2 C hotter"),
            ("mw_today_per_plus1C", latest_peak * pct1 / 100,
             f"+1 C applied to the latest national peak ({last_year}: {latest_peak:,.0f} MW)"),
            ("annual_peak_growth_pct", (np.exp(g) - 1) * 100,
             f"Trend growth of the national peak, {int(recent.year.min())}-{last_year}"),
        ]
        valid = [
            ("r2_all_months", r2, f"Share of monthly peak variation explained ({len(nm)} months)"),
            ("r2_train", r2_tr, "R-squared on the training months (1995-2006)"),
            ("mape_test_pct", mape, "Mean absolute % error on unseen months 2007-2009 (trend + heat)"),
            ("mape_test_trend_only_pct", mape0, "Same test with a trend-only model (no weather)"),
        ]
        psycopg2.extras.execute_values(cur, "INSERT INTO gold.model_coefficient VALUES %s",
                                       [(t, round(float(v), 4), m) for t, v, m in coef])
        psycopg2.extras.execute_values(cur, "INSERT INTO gold.model_validation VALUES %s",
                                       [(t, round(float(v), 4), m) for t, v, m in valid])
        psycopg2.extras.execute_values(
            cur, "INSERT INTO gold.model_fit_monthly VALUES %s",
            [(int(r.year), int(r.month), float(r.peak_mw), round(float(r.fitted), 1),
              "train" if r.year <= 2006 else "test") for r in nm.itertuples()])
        psycopg2.extras.execute_values(cur, "INSERT INTO gold.peak_scenario VALUES %s", scen)
        counter["rows"] = len(scen) + len(nm)

        print(f"  monthly model: R2 = {r2:.3f}; test error {mape:.1f}% "
              f"(trend-only {mape0:.1f}%)")
        print(f"  {b2:.1f} MW per extra CDD  ->  +1 C = +{pct1:.1f}% peak "
              f"(~{latest_peak * pct1 / 100:,.0f} MW on today's grid), +2 C = +{pct2:.1f}%")
        print(f"  national peak trend {(np.exp(g) - 1) * 100:.1f}%/year -> projections to {last_year + 10}")
