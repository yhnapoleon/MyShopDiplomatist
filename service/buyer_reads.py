"""Deadline for read-only buyer requests that can be repeated by the browser."""

from contextlib import contextmanager

from fastapi import HTTPException
from psycopg.errors import QueryCanceled
from psycopg2.errors import QueryCanceled as LegacyQueryCanceled


@contextmanager
def buyer_read(cur, subject):
    # Cap each SQL statement inside this request. Keep a stricter deployment limit.
    cur.execute("""SELECT set_config('statement_timeout',
        LEAST(NULLIF(setting::int,0),3000)::text,true)
        FROM pg_settings WHERE name='statement_timeout'""")
    try:
        yield
    except (QueryCanceled, LegacyQueryCanceled) as exc:
        raise HTTPException(504, f"{subject}查询超时，可继续核查。") from exc
