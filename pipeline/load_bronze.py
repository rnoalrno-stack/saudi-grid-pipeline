"""
LOAD stage: put everything into the bronze layer exactly as received.
  - data/raw/<source>/*.json  -> bronze.api_response (jsonb)
  - data/seed/*.csv           -> bronze.seed_*
  - data/manual/gastat_regional.csv -> bronze.gastat_manual
  - Hijri calendar (hijridate, Umm al-Qura) -> bronze.calendar
"""
import csv
import datetime as dt
import json

from hijridate import Gregorian

from . import config, db

SEEDS = {
    "cities.csv": "bronze.seed_city",
    "region_area_map.csv": "bronze.seed_region_area",
    "region_population.csv": "bronze.seed_population",
    "grid_anchor_events.csv": "bronze.seed_anchor_event",
}


def _load_csv(cur, path, table):
    with open(path, encoding="utf-8") as f:
        rows = list(csv.reader(f))
    header, data = rows[0], [r for r in rows[1:] if any(x.strip() for x in r)]
    cur.execute(f"TRUNCATE {table}")
    if data:
        cols = ",".join(header)
        ph = ",".join(["%s"] * len(header))
        cur.executemany(f"INSERT INTO {table}({cols}) VALUES ({ph})", data)
    return len(data)


def _calendar_rows():
    d = dt.date(min(config.DAILY_START_YEAR, config.HOURLY_START_YEAR), 1, 1)
    end = dt.date(max(config.DAILY_END_YEAR, config.HOURLY_END_YEAR), 12, 31)
    while d <= end:
        h = Gregorian(d.year, d.month, d.day).to_hijri()
        yield (d, h.year, h.month, h.day)
        d += dt.timedelta(days=1)


def _load_open_data(cur):
    """Every CSV/XLSX under data/raw/open_data -> bronze.open_data_row (jsonb per row)."""
    import pandas as pd
    cur.execute("TRUNCATE bronze.open_data_row")
    n = 0
    folder = config.RAW / "open_data"
    if not folder.exists():
        return 0
    for f in sorted(folder.rglob("*")):
        if f.suffix.lower() not in (".csv", ".xlsx", ".xls"):
            continue
        try:
            if f.suffix.lower() == ".csv":
                sheets = {"csv": pd.read_csv(f, dtype=str, encoding_errors="replace")}
            else:
                sheets = pd.read_excel(f, sheet_name=None, dtype=str)
        except Exception as exc:
            print(f"    could not read {f.name}: {exc}")
            continue
        for sheet, df in sheets.items():
            df = df.fillna("")
            rows = [(str(f.relative_to(folder)), sheet, i, json.dumps(r, ensure_ascii=False))
                    for i, r in enumerate(df.to_dict(orient="records"), 1)]
            cur.executemany("INSERT INTO bronze.open_data_row(file_name, sheet, row_no, row_data) "
                            "VALUES (%s,%s,%s,%s)", rows)
            n += len(rows)
    return n


def run():
    with db.run_logged("load_bronze") as (conn, run_id, counter):
        cur = conn.cursor()
        # make sure every bronze/ops table exists (safe to re-run on an old database)
        db.run_sql_file(cur, config.ROOT / "db" / "init" / "01_schema.sql")
        # API payloads
        for source in ("kapsarc", "nasa_power", "nasa_hourly", "nasa_climatology", "open_meteo"):
            files = sorted((config.RAW / source).glob("*.json"))
            for p in files:
                payload = json.loads(p.read_text(encoding="utf-8"))
                db.upsert_payload(cur, source, p.stem, payload)
            counter["rows"] += len(files)
            print(f"  bronze.api_response  {source:<11} {len(files)} payloads")
        # seeds
        for fname, table in SEEDS.items():
            n = _load_csv(cur, config.SEED / fname, table)
            counter["rows"] += n
            print(f"  {table:<28} {n} rows")
        # manual GASTAT
        n = _load_csv(cur, config.MANUAL / "gastat_regional.csv", "bronze.gastat_manual")
        counter["rows"] += n
        print(f"  bronze.gastat_manual         {n} rows")
        # Saudi Open Data files
        n = _load_open_data(cur)
        counter["rows"] += n
        print(f"  bronze.open_data_row         {n} rows")
        # calendar
        cur.execute("TRUNCATE bronze.calendar")
        rows = list(_calendar_rows())
        cur.executemany("INSERT INTO bronze.calendar VALUES (%s,%s,%s,%s)", rows)
        counter["rows"] += len(rows)
        print(f"  bronze.calendar              {len(rows)} days")
