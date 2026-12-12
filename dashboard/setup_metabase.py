"""
Builds the project dashboard in Metabase through its REST API (re-runnable).

  1. waits until Metabase is up
  2. first run: creates the admin user; later runs: logs in
  3. creates a READ-ONLY PostgreSQL role (grid_reader) and connects Metabase with it,
     so the dashboard can never modify pipeline data
  4. creates the questions (SQL cards) in a collection "Group 3 - Saudi Grid"
  5. creates / refreshes the dashboard "Saudi grid: demand vs cooling load"

Env: MB_URL, MB_ADMIN_EMAIL, MB_ADMIN_PASSWORD, MB_DB_READER_PASSWORD,
     POSTGRES_DB / POSTGRES_USER / POSTGRES_PASSWORD (owner, only to create the role)
"""
import os
import sys
import time

import psycopg2
import requests

MB = os.getenv("MB_URL", "http://metabase:3000")
EMAIL = os.getenv("MB_ADMIN_EMAIL", "group3@uqu-project.local")
PASSWORD = os.getenv("MB_ADMIN_PASSWORD", "Grid3-Dashboard-2026")
READER_PASSWORD = os.getenv("MB_DB_READER_PASSWORD", "grid_reader_2026")
OWNER = {"host": os.getenv("POSTGRES_HOST", "db"), "port": int(os.getenv("POSTGRES_PORT", "5432")),
         "dbname": os.getenv("POSTGRES_DB", "saudi_grid"),
         "user": os.getenv("POSTGRES_USER", "grid"), "password": os.getenv("POSTGRES_PASSWORD")}
DB_NAME = "Saudi Grid (PostgreSQL)"
COLLECTION = "Group 3 - Saudi Grid"
DASHBOARD = "Saudi grid: electricity demand vs cooling load"

S = requests.Session()


def call(method, path, **kw):
    r = S.request(method, f"{MB}{path}", timeout=120, **kw)
    if r.status_code >= 400:
        print(f"  ! {method} {path} -> HTTP {r.status_code}: {r.text[:400]}")
        r.raise_for_status()
    return r.json() if r.content else None


# ---------------------------------------------------------------- 1-2
def wait_for_metabase(minutes=15):
    print(f"waiting for Metabase at {MB} ...")
    deadline = time.time() + minutes * 60
    while time.time() < deadline:
        try:
            if S.get(f"{MB}/api/health", timeout=10).json().get("status") == "ok":
                print("  Metabase is up")
                return
        except (requests.RequestException, ValueError):
            pass
        time.sleep(10)
    sys.exit("Metabase did not start in time")


def login():
    props = call("GET", "/api/session/properties")
    token = props.get("setup-token")
    if token and not props.get("has-user-setup"):
        print("first run: creating the admin user")
        res = call("POST", "/api/setup", json={
            "token": token,
            "user": {"first_name": "Group", "last_name": "Three", "email": EMAIL,
                     "password": PASSWORD, "site_name": "Saudi Grid Pipeline"},
            "prefs": {"site_name": "Saudi Grid Pipeline", "site_locale": "en",
                      "allow_tracking": False},
        })
        session = res["id"]
    else:
        print("Metabase already set up: logging in")
        session = call("POST", "/api/session", json={"username": EMAIL, "password": PASSWORD})["id"]
    S.headers["X-Metabase-Session"] = session


# ---------------------------------------------------------------- 3
def ensure_reader_role():
    """Read-only login: SELECT on silver, gold and ops only (no bronze, no writes)."""
    conn = psycopg2.connect(**OWNER)
    conn.autocommit = True
    cur = conn.cursor()
    cur.execute("SELECT 1 FROM pg_roles WHERE rolname = 'grid_reader'")
    if cur.fetchone():
        cur.execute("ALTER ROLE grid_reader WITH LOGIN PASSWORD %s", (READER_PASSWORD,))
    else:
        cur.execute("CREATE ROLE grid_reader WITH LOGIN PASSWORD %s", (READER_PASSWORD,))
    for schema in ("silver", "gold", "ops"):
        cur.execute(f"GRANT USAGE ON SCHEMA {schema} TO grid_reader")
        cur.execute(f"GRANT SELECT ON ALL TABLES IN SCHEMA {schema} TO grid_reader")
        cur.execute(f"ALTER DEFAULT PRIVILEGES IN SCHEMA {schema} GRANT SELECT ON TABLES TO grid_reader")
    conn.close()
    print("  read-only role grid_reader ready")


def database_id():
    found = call("GET", "/api/database")
    items = found["data"] if isinstance(found, dict) else found
    for d in items:
        if d["name"] == DB_NAME:
            print(f"  database already connected (id {d['id']})")
            return d["id"]
    d = call("POST", "/api/database", json={
        "name": DB_NAME, "engine": "postgres",
        "details": {"host": OWNER["host"], "port": OWNER["port"], "dbname": OWNER["dbname"],
                    "user": "grid_reader", "password": READER_PASSWORD, "ssl": False}})
    print(f"  database connected (id {d['id']})")
    return d["id"]


def collection_id():
    for c in call("GET", "/api/collection"):
        if c.get("name") == COLLECTION and not c.get("archived"):
            return c["id"]
    return call("POST", "/api/collection", json={"name": COLLECTION, "color": "#2a6fdb"})["id"]


# ---------------------------------------------------------------- 4 questions
# (name, display, sql, visualization_settings, (col, row, size_x, size_y))
def line(dims, metrics, **extra):
    return {"graph.dimensions": dims, "graph.metrics": metrics, **extra}


QUESTIONS = [
    ("Kingdom peak load, latest year (MW)", "scalar",
     "SELECT peak_load_mw AS peak_mw FROM gold.fact_area_year WHERE area = 'Total' AND peak_load_mw IS NOT NULL ORDER BY year DESC LIMIT 1",
     {}, (0, 0, 6, 3)),
    ("Hottest Hajj in Makkah (avg daily max, °C)", "scalar",
     "SELECT max(avg_tmax_c) AS tmax FROM gold.v_event_heat WHERE event='Hajj' AND city_id='makkah'",
     {}, (6, 0, 6, 3)),
    ("Monthly peak vs CDD correlation", "scalar",
     "SELECT corr_peak_cdd18 FROM gold.v_monthly_correlation",
     {}, (12, 0, 6, 3)),
    ("Data-quality checks passed (latest run)", "scalar",
     """SELECT count(*) FILTER (WHERE passed) || ' / ' || count(*) AS checks
        FROM ops.quality_result WHERE run_id = (SELECT max(run_id) FROM ops.quality_result)""",
     {}, (18, 0, 6, 3)),
    ("Peak load by operating area (MW)", "line",
     "SELECT year::text AS year, area, peak_load_mw FROM gold.fact_area_year "
     "WHERE area <> 'Total' AND peak_load_mw IS NOT NULL ORDER BY year",
     line(["year", "area"], ["peak_load_mw"]), (0, 3, 12, 7)),
    ("Cooling degree days by area (base 21 °C)", "line",
     "SELECT year::text AS year, area, cdd_21 FROM gold.climate_area_year WHERE area <> 'Total' ORDER BY year",
     line(["year", "area"], ["cdd_21"]), (12, 3, 12, 7)),
    ("Kingdom monthly peak load vs monthly CDD (1995-2009)", "combo",
     "SELECT month_start, peak_mw, cdd_18_3 FROM gold.v_national_monthly ORDER BY month_start",
     line(["month_start"], ["peak_mw", "cdd_18_3"],
          **{"series_settings": {"cdd_18_3": {"display": "bar", "axis": "right"},
                                 "peak_mw": {"display": "line", "axis": "left"}}}),
     (0, 10, 24, 7)),
    ("Grid stress: peak as % of installed capacity", "line",
     "SELECT year::text AS year, area, utilisation_pct FROM gold.grid_stress ORDER BY year",
     line(["year", "area"], ["utilisation_pct"]), (0, 17, 12, 7)),
    ("Quarterly CDD, Kingdom (base 21 °C)", "bar",
     "SELECT period, cdd_21 FROM gold.cdd_area_quarter WHERE area='Total' ORDER BY year, quarter",
     line(["period"], ["cdd_21"]), (12, 17, 12, 7)),
    ("Makkah: heat during Hajj and Ramadan (avg daily max °C)", "bar",
     "SELECT hijri_year::text AS hijri_year, event, avg_tmax_c FROM gold.v_event_heat "
     "WHERE city_id='makkah' ORDER BY hijri_year",
     line(["hijri_year", "event"], ["avg_tmax_c"]), (0, 24, 12, 7)),
    ("Summer cooling need by hour of day", "line",
     "SELECT hour_of_day, area, avg_cooling_degree_hours_21 FROM gold.cdd_hourly_profile "
     "WHERE is_summer ORDER BY hour_of_day",
     line(["hour_of_day", "area"], ["avg_cooling_degree_hours_21"]), (12, 24, 12, 7)),
    ("Energy sold per person (MWh)", "line",
     "SELECT year::text AS year, area, mwh_per_capita FROM gold.fact_area_year "
     "WHERE area <> 'Total' AND mwh_per_capita IS NOT NULL ORDER BY year",
     line(["year", "area"], ["mwh_per_capita"]), (0, 31, 12, 7)),
    ("Sensitivity of each area to heat", "table",
     "SELECT * FROM gold.v_area_sensitivity ORDER BY corr_peak_cdd21 DESC",
     {}, (12, 31, 12, 7)),
    ("Extra peak load if summers are 1 °C hotter (%)", "scalar",
     "SELECT round(value, 1) AS pct FROM gold.model_coefficient WHERE term = 'pct_peak_per_plus1C'",
     {}, (0, 38, 8, 3)),
    ("Model accuracy on unseen months (error %)", "scalar",
     "SELECT round(value, 1) AS mape FROM gold.model_validation WHERE metric = 'mape_test_pct'",
     {}, (8, 38, 8, 3)),
    ("Source anomalies quarantined", "scalar",
     "SELECT count(*) AS issues FROM silver.data_issue",
     {}, (16, 38, 8, 3)),
    ("Kingdom peak load projection under warmer summers (MW)", "line",
     "SELECT year::text AS year, scenario, peak_mw FROM gold.peak_scenario ORDER BY year",
     line(["year", "scenario"], ["peak_mw"]), (0, 41, 12, 7)),
    ("Model: actual vs fitted monthly peak", "line",
     "SELECT make_date(year, month, 1) AS month, actual_mw, fitted_mw FROM gold.model_fit_monthly ORDER BY 1",
     line(["month"], ["actual_mw", "fitted_mw"]), (12, 41, 12, 7)),
    ("Summer heatwave months per area", "bar",
     "SELECT year::text AS year, area, heatwave_city_months FROM gold.v_summer_heatwaves ORDER BY year",
     line(["year", "area"], ["heatwave_city_months"], **{"stackable.stack_type": "stacked"}),
     (0, 48, 12, 7)),
    ("Quarantined source anomalies", "table",
     "SELECT area, metric, year, value, prev_v, next_v, ratio_to_neighbours, reason "
     "FROM silver.data_issue ORDER BY area, metric, year",
     {}, (12, 48, 12, 7)),
    ("Data-quality results (latest run)", "table",
     """SELECT check_name, layer, severity, failed_rows,
               CASE WHEN passed THEN 'PASS' WHEN severity='error' THEN 'FAIL' ELSE 'WARN' END AS result,
               description
        FROM ops.quality_result WHERE run_id = (SELECT max(run_id) FROM ops.quality_result)
        ORDER BY passed, severity""",
     {}, (0, 55, 24, 8)),
]


def upsert_cards(db_id, coll_id):
    existing = {c["name"]: c for c in call("GET", "/api/card")
                if c.get("collection_id") == coll_id and not c.get("archived")}
    ids = []
    for name, display, sql, viz, pos in QUESTIONS:
        body = {"name": name, "display": display, "collection_id": coll_id,
                "visualization_settings": viz,
                "dataset_query": {"type": "native", "database": db_id, "native": {"query": sql}}}
        if name in existing:
            cid = existing[name]["id"]
            call("PUT", f"/api/card/{cid}", json=body)
        else:
            cid = call("POST", "/api/card", json=body)["id"]
        ids.append((cid, pos))
        print(f"  card ready: {name}")
    return ids


# ---------------------------------------------------------------- 5 dashboard
def upsert_dashboard(coll_id, cards):
    dash = None
    for d in call("GET", "/api/dashboard"):
        if d.get("name") == DASHBOARD and not d.get("archived"):
            dash = d
    if dash is None:
        dash = call("POST", "/api/dashboard", json={
            "name": DASHBOARD, "collection_id": coll_id,
            "description": "KAPSARC electricity + Open-Meteo / NASA POWER weather, "
                           "PostgreSQL gold layer. Group 3, Data Engineering."})
    dashcards = [{"id": -(i + 1), "card_id": cid, "col": c, "row": r, "size_x": w, "size_y": h,
                  "parameter_mappings": [], "visualization_settings": {}}
                 for i, (cid, (c, r, w, h)) in enumerate(cards)]
    call("PUT", f"/api/dashboard/{dash['id']}", json={"dashcards": dashcards})
    print(f"\nDashboard ready: {MB.replace('metabase', 'localhost').replace(':3000', ':' + os.getenv('MB_PORT', '3013'))}"
          f"/dashboard/{dash['id']}")


def main():
    wait_for_metabase()
    login()
    ensure_reader_role()
    db_id = database_id()
    try:
        call("POST", f"/api/database/{db_id}/sync_schema")
    except Exception:
        pass
    coll = collection_id()
    cards = upsert_cards(db_id, coll)
    upsert_dashboard(coll, cards)
    print(f"Login: {EMAIL}  /  {PASSWORD}")


if __name__ == "__main__":
    main()
