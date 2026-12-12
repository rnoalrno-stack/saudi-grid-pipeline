"""TRANSFORM stage: run the SQL files bronze -> silver -> gold, in order."""
from . import config, db

SQL_FILES = ["10_silver.sql", "20_gold.sql", "30_gold_extras.sql"]


def run():
    for fname in SQL_FILES:
        with db.run_logged(f"transform:{fname}") as (conn, run_id, counter):
            cur = conn.cursor()
            print(f"  running sql/{fname} ...")
            db.run_sql_file(cur, config.SQL_DIR / fname)
    # print table sizes so the user sees what was built
    conn = db.connect()
    cur = conn.cursor()
    cur.execute("""SELECT table_schema, table_name FROM information_schema.tables
                   WHERE table_schema IN ('silver','gold') AND table_type='BASE TABLE'
                   ORDER BY 1, 2""")
    for schema, table in cur.fetchall():
        cur.execute(f'SELECT count(*) FROM {schema}."{table}"')
        print(f"    {schema}.{table:<32} {cur.fetchone()[0]:>10,} rows")
    conn.close()
    print_kapsarc_fields()


def print_kapsarc_fields():
    """Show the real field names + region labels found in KAPSARC data.
    If a KAPSARC table parses to 0 rows, send this printout to fix the SQL."""
    conn = db.connect()
    cur = conn.cursor()
    cur.execute("""SELECT dataset_id, string_agg(DISTINCT key, ', ' ORDER BY key)
                   FROM silver.kapsarc_kv GROUP BY 1 ORDER BY 1""")
    print("\n  KAPSARC fields found:")
    for ds, keys in cur.fetchall():
        print(f"    {ds}\n        {keys}")
    cur.execute("""SELECT dataset_id, key, string_agg(DISTINCT value, ' | ')
                   FROM silver.kapsarc_kv
                   WHERE key ~* 'region|regoin|area|classification|indicator'
                   GROUP BY 1, 2 ORDER BY 1, 2""")
    print("\n  KAPSARC label values (regions / indicators):")
    for ds, key, vals in cur.fetchall():
        print(f"    {ds}.{key}: {vals[:300]}")
    conn.close()
