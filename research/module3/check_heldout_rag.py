"""Run frozen retrieval questions against two independently published merchants.

python -m research.module3.check_heldout_rag [--output path]
SERVICE_DATABASE_URL may name any PostgreSQL database that permits schema creation.
The random schema, imported documents and publications all roll back together.
"""
import argparse
from collections import defaultdict
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import statistics
import time
from uuid import uuid4

import psycopg2
from psycopg2 import sql
from psycopg2.extras import RealDictCursor

from service import knowledge_rank as engine
from service.knowledge_search import search
from service.knowledge_store import DEMO_AS_OF, import_document, publish, revoke, open_segment

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]


def millis(start):
    return round((time.perf_counter() - start) * 1000, 2)


def publish_gold(cur, docs):
    catalog, per_store, withdraw = {}, defaultdict(list), []
    for d in docs:
        args = {k: d[k] for k in ("valid_from", "valid_until", "metadata") if k in d}
        preview = import_document(cur, d["merchant"], d["key"], d["filename"],
                                  d["body"].encode(), d["kind"], **args)
        if preview["issues"]:
            raise AssertionError(preview["issues"])
        for row in preview["segments"]:
            catalog[row["segment_id"]] = dict(row, shop=d["merchant"], doc=d)
        per_store[d["merchant"]].append(preview["revision"])
        if d.get("revoked"):
            withdraw.append((d["merchant"], preview["revision"]))
    for shop, revisions in per_store.items():
        publish(cur, shop, revisions, None, "独立评测资料维护人")
    for shop, revision in withdraw:
        revoke(cur, shop, revision, "旧资料停止使用", "独立评测资料维护人")
    return catalog


def territory(row, case):
    doc, scope = row["doc"], case["scope"]
    when = datetime.fromisoformat(scope.get("as_of", DEMO_AS_OF))
    errors = []
    if row["shop"] != case["merchant"]:
        errors.append("cross_merchant")
    if doc.get("revoked"):
        errors.append("revoked")
    if (doc.get("valid_from") and when < datetime.fromisoformat(doc["valid_from"]) or
            doc.get("valid_until") and when >= datetime.fromisoformat(doc["valid_until"])):
        errors.append("wrong_time")
    if doc["kind"] != scope.get("topic"):
        errors.append("wrong_kind")
    if any(row.get(k) and row[k] != scope.get(k) for k in ("sku", "event", "region", "activity")):
        errors.append("wrong_subject")
    if any(scope.get(k) and row.get(k) != scope[k] for k in ("device", "size")):
        errors.append("wrong_subject")
    return errors


def evaluate(cur, case, catalog):
    start = time.perf_counter()
    result = search(cur, case["merchant"], case["question"], **case["scope"])
    latency = millis(start)
    trace = result["trace"]
    evidence = result["evidence"]
    actual = [r["segment_id"] for r in evidence]
    channels = {k: [v["segment_id"] for v in trace[k]] for k in ("bm25", "dense", "fused")}
    gold = []
    for fact in case["gold"]:
        found = [key for key, row in catalog.items() if row["doc"]["key"] == fact["key"]
                 and fact["text"] in row["text"] and not territory(row, case)]
        if len(found) != 1:
            raise AssertionError(f"Invalid gold anchor: {case['id']} {fact} -> {found}")
        gold.append(found[0])
    inspected = set(actual + sum(channels.values(), []))
    violations = {kind for index in inspected for kind in territory(catalog[index], case)}
    # A fact must be attached to the same immutable, reopenable source and locator.
    grounded = 0
    for hit in evidence:
        source = open_segment(cur, case["merchant"], hit["segment_id"])
        if (hit["segment_id"] in gold and source["text"] == hit["text"]
                and source["locator"] == hit["locator"] and source["sha256"] == hit["sha256"]):
            grounded += 1
    retained_parents = sum(any(r["document_key"] == p["key"] and p["child_text"] in r["text"] and
                               any(parent["role"] == p["role"] and p["text"] in parent["text"]
                                   and bool(parent["locator"]) for parent in r["parents"]) for r in evidence)
                           for p in case["required_parents"])
    return dict(id=case["id"], merchant=case["merchant"], scenario=case["scenario"], question=case["question"],
                expected=case["status"], actual=result["evidence_status"], target_ids=gold, citations=actual,
                candidates=trace["eligible_count"], scope=trace["scope"],
                channels={k: trace[k] for k in channels}, grounded_facts=grounded,
                parents=[retained_parents, len(case["required_parents"])], violations=sorted(violations),
                latency_ms=latency,
                pass_case=result["evidence_status"] == case["status"] and set(actual) == set(gold)
                          and grounded == len(actual) and retained_parents == len(case["required_parents"])
                          and not violations)


def summary(rows):
    gold = [r for r in rows if r["target_ids"]]
    no_answer = [r for r in rows if not r["target_ids"]]
    def coverage(r):
        return set(r["target_ids"]) <= {v["segment_id"] for v in r["channels"]["fused"]}
    return dict(cases=len(rows), passed=sum(r["pass_case"] for r in rows),
                all_required_in_fused5=[sum(map(coverage, gold)), len(gold)],
                citation_support=[sum(r["grounded_facts"] for r in rows), sum(len(r["citations"]) for r in rows)],
                no_answer_false_answer=[sum(bool(r["citations"]) or r["actual"] in ("supported", "partial", "unsupported")
                                            for r in no_answer), len(no_answer)],
                required_parent_support=[sum(r["parents"][i] for r in rows) for i in (0, 1)],
                scope_violations={k: sum(k in r["violations"] for r in rows)
                                  for k in ("cross_merchant","wrong_time","revoked","wrong_subject","wrong_kind")})


def latency_summary(values):
    values = sorted(values)
    return dict(n=len(values), p50=round(statistics.median(values), 2),
                p95=values[(95 * len(values) + 99) // 100 - 1])


def run(output):
    gold_file = HERE / "heldout_rag_gold.json"
    fixture = json.loads(gold_file.read_text(encoding="utf-8"))
    t = time.perf_counter()
    engine.prewarm()
    cold = millis(t)
    hot = []
    dsn = os.getenv("SERVICE_DATABASE_URL")
    conn = (psycopg2.connect(dsn, cursor_factory=RealDictCursor) if dsn else
            psycopg2.connect(dbname="postgres", user="postgres", host="127.0.0.1", port=55439,
                             password=(ROOT/".local/pg-password").read_text().strip(), cursor_factory=RealDictCursor))
    schema = sql.Identifier("rag_eval_" + uuid4().hex)
    try:
        with conn.cursor() as cur:
            cur.execute(sql.SQL("CREATE SCHEMA {}").format(schema))
            cur.execute(sql.SQL("SET LOCAL search_path TO {}").format(schema))
            cur.execute((ROOT/"service/knowledge.sql").read_text(encoding="utf-8-sig"))
            catalog = publish_gold(cur, fixture["documents"])
            rows = [evaluate(cur, case, catalog) for case in fixture["questions"]]
            for case in fixture["questions"]:
                t = time.perf_counter()
                search(cur, case["merchant"], case["question"], **case["scope"])
                hot.append(millis(t))
            source_map = {k: dict(merchant=r["shop"], key=r["doc"]["key"], filename=r["doc"]["filename"],
                                  locator=r["locator"], text=r["text"]) for k, r in catalog.items()}
    finally:
        conn.rollback()
        conn.close()
        engine.close_encoder()
    report = dict(gold_sha256=hashlib.sha256(gold_file.read_bytes()).hexdigest(),
                  run_at=datetime.now().astimezone().isoformat(), index_version=engine.INDEX_VERSION,
                  totals=summary(rows), by_merchant={}, by_scenario={},
                  latency_ms=dict(cold_prewarm=cold, first_pass=latency_summary([r["latency_ms"] for r in rows]),
                                  repeat=latency_summary(hot)), sources=source_map, cases=rows)
    for field, target in (("merchant","by_merchant"), ("scenario","by_scenario")):
        for value in sorted({r[field] for r in rows}):
            report[target][value] = summary([r for r in rows if r[field] == value])
    if output:
        output.write_text(json.dumps(report, ensure_ascii=False, indent=2)+"\n",encoding="utf-8")
    print(json.dumps({k: report[k] for k in ("totals", "latency_ms")}, ensure_ascii=False))
    for row in rows:
        if not row["pass_case"]:
            print(row["id"], row["question"], row["expected"], row["actual"],
                  [source_map[k]["text"] for k in row["citations"]])
    return report["totals"]["passed"] == len(rows)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--output", type=Path)
    raise SystemExit(0 if run(ap.parse_args().output) else 1)
