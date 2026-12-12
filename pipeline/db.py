"""Database helpers: connection, run logging, running .sql files."""
import contextlib
import json

import psycopg2
import psycopg2.extras

from . import config


def connect():
    return psycopg2.connect(**config.DB)


@contextlib.contextmanager
def run_logged(stage):
    """Log a pipeline stage into ops.pipeline_run. Yields (conn, run_id, counter)."""
    conn = connect()
    conn.autocommit = False
    with conn.cursor() as cur:
        cur.execute("INSERT INTO ops.pipeline_run(stage) VALUES (%s) RETURNING run_id", (stage,))
        run_id = cur.fetchone()[0]
    conn.commit()
    counter = {"rows": 0, "message": None}
    try:
        yield conn, run_id, counter
        conn.commit()
        status = "ok"
    except Exception as exc:
        conn.rollback()
        status, counter["message"] = "failed", f"{type(exc).__name__}: {exc}"
        raise
    finally:
        with conn.cursor() as cur:
            cur.execute(
                """UPDATE ops.pipeline_run
                   SET finished_at = now(), status = %s, rows_written = %s, message = %s
                   WHERE run_id = %s""",
                (status, counter["rows"], counter["message"], run_id))
        conn.commit()
        conn.close()


def upsert_payload(cur, source, request_key, payload):
    cur.execute(
        """INSERT INTO bronze.api_response(source, request_key, payload)
           VALUES (%s, %s, %s)
           ON CONFLICT (source, request_key)
           DO UPDATE SET payload = EXCLUDED.payload, fetched_at = now()""",
        (source, request_key, json.dumps(payload)))


def run_sql_file(cur, path):
    cur.execute(path.read_text(encoding="utf-8"))
