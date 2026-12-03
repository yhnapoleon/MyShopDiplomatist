"""Procrastinate producer and consumer for the transactional refund queue."""

import asyncio
import os
from pathlib import Path

import psycopg
from procrastinate import App, PsycopgConnector, RetryStrategy, SyncPsycopgConnector
from procrastinate.exceptions import ConnectorException

QUEUE = "refund"
TASK = "refund.process"
producer = App(connector=SyncPsycopgConnector())


def init_queue(cur):
    cur.execute("SELECT pg_advisory_xact_lock(hashtext('service.refund.queue.install'))")
    cur.execute("SELECT to_regclass('procrastinate_jobs') IS NULL AS missing")
    if cur.fetchone()["missing"]:
        cur.execute(producer.schema_manager.get_schema())
    cur.execute(Path(__file__).with_name("refund_provider.sql").read_text(encoding="utf-8"))


def enqueue(cur, operation_id, *, delay=0):
    job = producer.configure_task(
        TASK,
        queue=QUEUE,
        connection=cur.connection,
        lock=f"refund:{operation_id}",
        schedule_in={"seconds": delay},
    )
    try:
        return job.defer(operation_id=str(operation_id))
    except ConnectorException as error:
        if isinstance(error.__cause__, psycopg.OperationalError):
            raise error.__cause__
        raise


def worker_app(process):
    app = App(connector=PsycopgConnector(conninfo=os.environ["SERVICE_DATABASE_URL"]))

    @app.task(
        name=TASK, queue=QUEUE, retry=RetryStrategy(wait=2, retry_exceptions=(psycopg.OperationalError,))
    )
    async def dispatch(operation_id):
        await asyncio.to_thread(process, operation_id)

    return app
