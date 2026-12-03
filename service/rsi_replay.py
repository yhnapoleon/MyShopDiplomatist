"""Run paired shopping episodes through admission, retrieval, A2UI and ticket commitment."""
from uuid import uuid4

from psycopg.types.json import Jsonb

from . import knowledge_store as kb, turns

QUESTION = "比较常规款 M 和联名款 M 的袖长"


def fit(key, question, mode, ask, *, target="collab", size="M", split="regression"):
    return dict(key=key, question=question, mode=mode, ask=ask, target=target, size=size,
                family="常规与联名上衣", split=split, kind="fit")


def cases(shop):
    if shop == "apparel":
        return [
            fit("guided", QUESTION, "guided", True, split="discovery"),
            fit("direct", QUESTION, "direct", False),
            fit("ambiguous", "比较两款袖长，两款都是 M", "direct", True),
            fit("role", QUESTION + "，联名款 M 作参照。", "direct", False, target="regular", split="diagnostic"),
        ]
    return [dict(key=key, question=q, expected=status, mode="merchant", family="同款充电宝",
                 kind="knowledge", split="discovery" if key == "negative" else "regression")
            for key, q, status in [
                ("negative", "Pixel 8 能用这款充电宝无线充电吗？", "unsupported"),
                ("positive", "iPhone 15 配 USB-C to USB-C 能用这款充电宝有线快充吗？", "supported"),
                ("unknown", "小米 14 Civi 可以用这款充电宝吗？", "missing")]]


def episode(store, cur, shop, spec):
    cid, buyer = uuid4(), "rsi-" + uuid4().hex
    actor = dict(merchant=shop, buyer=buyer)
    cur.execute("INSERT INTO conversation(id,merchant,buyer,request_key) VALUES (%s,%s,%s,%s)",
                (cid, shop, buyer, uuid4()))
    cur.execute("INSERT INTO buyer_preferences VALUES (%s,%s,'merchant',%s)", (shop, buyer, spec["mode"]))
    text, history = spec["question"], []
    for step in range(3):
        conv = turns.owned(cur, cid, actor)
        tid = turns.append_locked(store, cur, conv, actor, uuid4(), {"text": text}, legacy_replay=True)["turn_id"]
        cur.execute("""UPDATE turn SET status='running',lease_id=%s WHERE id=%s AND status='pending'
                       RETURNING *""", (uuid4(), tid))
        job = cur.fetchone()
        if job:
            job["work"]["_flow_proposal"] = {"status": "off"}
            turns.commit_prepared(store, cur, job, turns._prepare(cur, job))
        cur.execute("SELECT payload FROM conversation_event WHERE conversation_id=%s ORDER BY seq DESC LIMIT 1", (cid,))
        reply = cur.fetchone()["payload"]
        trace = reply.get("flow_trace", {})
        preset = (reply.get("ui") or {}).get("preset")
        history.append(dict(input=text, nodes=trace.get("nodes", []), reads=trace.get("reads", []),
                            ui=preset, status=reply.get("evidence_status"), reply=reply["text"]))
        if preset != "variant_picker" or spec["kind"] != "fit" or step == 2:
            break
        text = spec.get("choice") or ("1" if spec["target"] == "regular" else "2")

    cur.execute("""SELECT v.state->>'flow_target' AS target,v.owner,t.ref AS ticket,t.queue
                   FROM case_view v LEFT JOIN service_ticket t ON t.case_id=v.id
                   WHERE v.conversation_id=%s AND v.id=%s""", (cid, reply.get("case_id")))
    end = cur.fetchone() or dict(target=None, owner=None, ticket=None, queue=None)
    evidence = []
    for item in reply.get("evidence", []):
        original = kb.open_segment(cur, shop, item["segment_id"])
        evidence.append({**{k: item.get(k) for k in ("segment_id","revision","sku","size","fields","locator")},
                         "verified": bool(original and original["revision"] == item["revision"]
                                          and original["fields"] == item["fields"] and not original["revoked"])})
    status = history[-1]["status"]
    if spec["kind"] == "fit":
        size = spec["size"]
        expected = {"regular": 58, "collab": 60} if size == "M" else {"regular": 60, "collab": 63}
        expected = spec.get("measurements", expected)
        values = {e["sku"]: e["fields"].get("sleeve_cm", e["fields"].get("value")) for e in evidence
                  if e["size"] == size and e["fields"].get("unit") == "cm"}
        target = spec["target"]
        args = (history[-1]["reads"] or [{}])[-1].get("args", {})
        other = next(sku for sku in expected if sku != target)
        checks = dict(facts=values == expected and status == "supported" and
                      all(str(n) + " cm" in reply["text"] for n in expected.values()),
                      sources=len(evidence) == 2 and all(e["verified"] for e in evidence),
                      roles=end["target"] == target and args.get("sku") == target and args.get("reference_sku") == other,
                      outcome=end["owner"] == "bot" and not end["ticket"],
                      interaction=len(history) == (2 if spec["ask"] else 1) and
                      history[0]["ui"] == ("variant_picker" if spec["ask"] else "variant_compare"))
    else:
        expected = spec["expected"]
        missing = expected == "missing"
        device, result, protocol = (("Pixel 8","不支持","Qi") if expected == "unsupported"
                                    else ("iPhone 15","支持","USB PD"))
        device, result, protocol = spec.get("verdict", (device,result,protocol))
        facts = any([e["fields"].get(k) for k in ("device","result","protocol")] ==
                    [device,result,protocol] for e in evidence)
        verdict = f"{device} {result}"
        checks = dict(facts=status == expected and (not evidence if missing else facts and verdict in reply["text"]),
                      sources=all(e["verified"] for e in evidence) and (missing or bool(evidence)),
                      outcome=bool(end["ticket"] and end["ticket"] == reply.get("ticket_ref") and
                                   end["owner"] == "queue" and end["queue"]) if missing else
                              end["owner"] == "bot" and not end["ticket"] and not reply.get("ticket_ref"),
                      interaction=len(history) == 1)
        if "sku" in spec:
            reads = [r for turn in history for r in turn["reads"]]
            checks["product"] = bool(reads) and all(r["args"].get("sku")==spec["sku"] for r in reads) and all(
                e["sku"]==spec["sku"] for e in evidence)
    return dict(turns=history, evidence=evidence, **end, checks=checks, passed=all(checks.values()))


def replay(store, cur, shop, parent, config, specs):
    # REPEATABLE READ pins the world. The savepoint contains every simulated write,
    # including the release overlay, buyer choices, event streams and queue records.
    cur.execute("SAVEPOINT replay")
    try:
        cur.execute("UPDATE merchant_release SET config=%s WHERE merchant=%s AND release_id=%s",
                    (Jsonb(config), shop, parent["release_id"]))
        return {spec["key"]: episode(store, cur, shop, spec) for spec in specs}
    finally:
        cur.execute("ROLLBACK TO SAVEPOINT replay")
        cur.execute("RELEASE SAVEPOINT replay")
