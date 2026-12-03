import os
from contextlib import contextmanager
from pathlib import Path

import psycopg2
from psycopg2.extras import RealDictCursor


@contextmanager
def transaction():
    conn = psycopg2.connect(os.environ["SERVICE_DATABASE_URL"], cursor_factory=RealDictCursor)
    try:
        with conn, conn.cursor() as cur:
            yield cur
    finally:
        conn.close()


def initialise():
    with transaction() as cur:
        for name in ("schema.sql", "demo.sql"):
            cur.execute(Path(__file__).with_name(name).read_text(encoding="utf-8"))

