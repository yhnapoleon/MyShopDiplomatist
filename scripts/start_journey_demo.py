"""Start a disposable digital-store database and a live customer-service worker for filming."""
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT)]
import check_m1
from check_module2 import stack

if __name__ == "__main__":
    folder = ROOT / os.getenv("JOURNEY_WORK",".local/journey")
    folder.mkdir(parents=True, exist_ok=True)
    stop = folder / "stop"
    stop.unlink(missing_ok=True)
    with stack(flow_model="deepseek", agent_mode="live") as (_, dsn):
        import psycopg
        with psycopg.connect(dsn) as conn:
            (folder / "database-name").write_text(conn.info.dbname,encoding="utf8")
        (folder / "origin").write_text(check_m1.ORIGIN, encoding="utf8")
        print(check_m1.ORIGIN, flush=True)
        try:
            while not stop.exists():
                time.sleep(1)
        except KeyboardInterrupt:
            pass

