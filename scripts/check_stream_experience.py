"""Join Edge's foreground progress timings to per-call stream observations."""
import argparse
from collections import Counter
from contextlib import contextmanager
import io
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import threading
import time
from unittest.mock import patch
from uuid import uuid4

import psycopg
from psycopg import sql
from psycopg.rows import dict_row
import uvicorn

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import check_m1
from business_metrics import calculate
from check_module2 import stack


@contextmanager
def controlled():
    from check_business_observation import frame
    from service import customer_agent, customer_model
    from service.app import app

    # This provider is mounted only in the isolated test service.
    attempts = Counter()
    def provider(req, timeout):
        payload = json.loads(req.data)
        assert payload["stream"] and payload["stream_options"]["include_usage"]
        query = json.dumps(payload["messages"], ensure_ascii=False)
        probe = next((k for k in ("看下包裹扫描","查另一行包裹","网页断线后再查包裹") if k in query), None)
        label = next((s for s in ("买东西之前可以问问题吗", "现在可以咨询吗") if s in query), "slow")
        attempts[label] += 1
        interrupted = label == "现在可以咨询吗" or (label != "slow" and attempts[label] == 1)
        class Stream(io.BytesIO):
            def __iter__(self):
                rid = str(uuid4())
                required = (payload.get("tool_choice") or {})
                inspection = isinstance(required,dict) and required.get("function",{}).get("name")=="inspect_return"
                if inspection or (probe and not any(m["role"]=="tool" for m in payload["messages"])):
                    args = dict(order_ref="E-1001",line="9" if probe=="查另一行包裹" else "1")
                    call = dict(index=0,id=rid,function=dict(name="inspect_return" if inspection else "get_shipment",arguments="{}" if inspection else json.dumps(args)))
                    yield frame(rid,{"tool_calls":[call]},"tool_calls")
                    yield frame(rid,usage=dict(prompt_tokens=10,completion_tokens=5,total_tokens=15,
                                              prompt_cache_hit_tokens=0,prompt_cache_miss_tokens=10))
                    yield b"data: [DONE]\n"
                    return
                time.sleep(0.55)
                yield frame(rid, {"content":"未完成草稿标记" if interrupted else "您好"})
                time.sleep(1.7)
                if interrupted:
                    return
                content = ("，已查到最近的包裹扫描。" if probe and probe!="查另一行包裹" else
                           "，这行商品没有查到。" if probe else "，可以告诉我您需要什么。")
                yield frame(rid, {"content":content}, "stop")
                yield frame(rid, usage=dict(prompt_tokens=10,completion_tokens=5,total_tokens=15,
                                            prompt_cache_hit_tokens=0,prompt_cache_miss_tokens=10))
                yield b"data: [DONE]\n"
        return Stream()

    name = "stream_test_" + uuid4().hex
    admin_dsn = os.environ["MODULE2_TEST_ADMIN_DSN"]
    with psycopg.connect(admin_dsn, autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
        try:
            dsn = psycopg.conninfo.make_conninfo(admin_dsn, dbname=name)
            with socket.socket() as sock:
                sock.bind(("127.0.0.1",0))
                port = sock.getsockname()[1]
            server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error"))
            env = dict(SERVICE_DATABASE_URL=dsn, SERVICE_TEST_FIXTURES="1", SERVICE_AGENT_MODE="live",
                       SERVICE_FLOW_MODEL="deepseek", DEEPSEEK_API_KEY="offline-fixture")
            dispatch = customer_agent.operate
            def delayed_dispatch(store,cur,conv,job,case,name,*args,**kwargs):
                if name=="get_shipment":
                    time.sleep(1.6)
                return dispatch(store,cur,conv,job,case,name,*args,**kwargs)
            with patch.dict(os.environ, env), patch.object(customer_model,"urlopen",provider), patch("service.app.prewarm"), patch.object(customer_agent,"operate",delayed_dispatch):
                thread = threading.Thread(target=server.run,daemon=True)
                thread.start()
                try:
                    deadline = time.monotonic()+60
                    while not server.started:
                        assert thread.is_alive() and time.monotonic()<deadline
                        time.sleep(0.1)
                    yield f"http://127.0.0.1:{port}", dsn
                finally:
                    server.should_exit=True
                    thread.join(20)
        finally:
            admin.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(name)))


def run(mode, origin, dsn, output, only=None):
    cmd = ["node","scripts/check_stream_browser.mjs",origin,mode]
    if only:
        cmd.append(only)
    proc = subprocess.run(cmd,cwd=ROOT,
                          stdout=subprocess.PIPE,encoding="utf8",check=True,timeout=550)
    rows = json.loads(proc.stdout)
    assert rows
    with psycopg.connect(dsn,row_factory=dict_row) as db:
        for row in rows:
            turn = db.execute("""SELECT id,attempts,status FROM turn WHERE
                conversation_id=%s AND request_key=%s""",(row["cid"],row["request_key"])).fetchone()
            assert turn["status"] == row["status"]
            calls = db.execute("""SELECT request_id,model,outcome,usage,
                round(1000*extract(epoch FROM first_delta_at-started_at))::int AS first_delta_ms,
                round(1000*extract(epoch FROM finished_at-started_at))::int AS duration_ms
                FROM turn_model_observation WHERE turn_id=%s ORDER BY started_at""",(turn["id"],)).fetchall()
            assert calls and all(c["first_delta_ms"] is not None for c in calls
                                 if c["outcome"] in ("stop","tool_calls"))
            row.update(attempts=turn["attempts"],calls=calls,known_usage=dict(calculate(calls)))
            if mode=="controlled":
                outcomes={"slow":["stop"],"late_delivery":["stop"],"retry":["interrupted","stop"],"exhausted":["interrupted","interrupted"]}
                if row["scenario"].startswith("tool_"):
                    assert [c["outcome"] for c in calls] == ["tool_calls","stop"]
                else:
                    assert [c["outcome"] for c in calls] == outcomes[row["scenario"]]
                    assert len(calls) == turn["attempts"]
    output.write_text(json.dumps(dict(mode=mode,viewport=[1440,900],rows=rows),
                      indent=2,ensure_ascii=False)+"\n",encoding="utf8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode",choices=["controlled","live"],default="controlled")
    parser.add_argument("--result",type=Path,required=True)
    parser.add_argument("--scenario",help="Run one named scenario from the selected mode")
    args=parser.parse_args()
    if args.mode=="live":
        with stack(flow_model="deepseek",agent_mode="live") as (_,dsn):
            run(args.mode,check_m1.ORIGIN,dsn,args.result,args.scenario)
    else:
        with controlled() as (origin,dsn):
            run(args.mode,origin,dsn,args.result,args.scenario)
