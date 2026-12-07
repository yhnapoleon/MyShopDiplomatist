"""Hold actual data-source locks while Edge uses the buyer's read-only order tools."""

import argparse
import json
import subprocess
import time
from pathlib import Path


def run(output):
    import psycopg
    from check_stream_experience import ROOT, controlled

    with controlled() as (origin, dsn), psycopg.connect(dsn, autocommit=True) as lock:
        pid = lock.info.backend_pid
        with (
            psycopg.connect(dsn, autocommit=True) as monitor,
            subprocess.Popen(
                ["node", "scripts/check_tool_timeouts.mjs", origin],
                cwd=ROOT,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                text=True,
                encoding="utf8",
            ) as browser,
        ):
            observed = []
            additional_calls = []
            count_calls = "SELECT count(*) FROM turn_model_observation"
            report = None
            try:
                for line in browser.stdout:
                    msg = json.loads(line)
                    if "result" in msg:
                        report = msg["result"]
                        break
                    op = msg["op"]
                    if op in ("parcel_journey", "knowledge_original"):
                        start_calls = monitor.execute(count_calls).fetchone()[0]
                        lock.execute("BEGIN")
                        lock.execute("LOCK TABLE " + op + " IN ACCESS EXCLUSIVE MODE")
                    elif op == "blocked":
                        deadline = time.monotonic() + 5
                        while time.monotonic() < deadline:
                            row = monitor.execute(
                                """SELECT query FROM pg_stat_activity
                                WHERE %s = ANY(pg_blocking_pids(pid)) AND query ILIKE %s LIMIT 1""",
                                (pid, "%" + msg["table"] + "%"),
                            ).fetchone()
                            if row:
                                observed.append(msg["table"])
                                break
                            time.sleep(0.04)
                        else:
                            raise AssertionError(
                                "Expected a real blocked database read of "
                                + msg["table"]
                            )
                    elif op == "release":
                        lock.execute("ROLLBACK")
                    elif op == "finished":
                        additional_calls.append(
                            monitor.execute(count_calls).fetchone()[0] - start_calls
                        )
                    else:
                        raise ValueError(op)
                    browser.stdin.write("ok\n")
                    browser.stdin.flush()
            finally:
                lock.execute("ROLLBACK")
                browser.stdin.close()
                if report is None and browser.poll() is None:
                    browser.terminate()
            assert browser.wait(timeout=20) == 0 and report
            report["blocked_relations"] = observed
            report["additional_model_calls_per_fault"] = additional_calls
            report["refund_operations"] = monitor.execute(
                "SELECT count(*) FROM refund_operation WHERE order_ref=%s",
                (report["order"],),
            ).fetchone()[0]
            report["refund_previews"] = monitor.execute(
                "SELECT count(*) FROM refund_preview WHERE conversation_id=%s",
                (report["cid"],),
            ).fetchone()[0]
            verify(report)
    output.write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf8"
    )


def verify(report):
    assert (
        report["blocked_relations"]
        == ["parcel_journey"] * 2 + ["knowledge_original"] * 3
    )
    ticket = report["handoff"]
    assert report["additional_model_calls_per_fault"] == [0] * 5
    assert ticket["replayed_ref"] == ticket["ref"]
    assert (
        ticket["ref"] and ticket["order"] == report["order"] and ticket["line"] == "1"
    )
    assert (
        ticket["verified_steps"] == ["purchase", "consultation"]
        and "退货条款" in ticket["pending"]
    )
    assert report["refund_operations"] == report["refund_previews"] == 0
    for case in report["cases"]:
        responses = case["requests"]
        expected = [504, 200] if case["fault"] == "transient" else [504, 504, 200]
        assert [r["status"] for r in responses] == expected
        assert all(len({r[k] for r in responses}) == 1 for k in ("path", "body"))
        assert all("超时" in r["detail"] for r in responses if r["status"] == 504)
        assert "重查" in case["retry"]
        if case["tool"] == "shipment":
            assert (
                report["parcel"] in case["path_heading"]
                and "已签收" in case["last_known"]
            )
            assert "东莞仓" in case["completed"]
        else:
            assert case["step_requests"] == [
                "purchase",
                "consultation",
                *(["policy"] * (len(expected))),
                "settlement",
            ]
            assert "七日" in case["completed"] and case["line"] == "1"
    assert {(c["tool"], c["fault"]) for c in report["cases"]} == {
        (tool, fault)
        for tool in ("shipment", "policy")
        for fault in ("transient", "persistent")
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--result", type=Path, required=True)
    run(parser.parse_args().result)
