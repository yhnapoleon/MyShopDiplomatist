"""Exercise buyer knowledge citations and operator releases via the local HTTP entry points."""
import argparse
import base64
import math
from time import perf_counter
from urllib.request import HTTPCookieProcessor, build_opener

import check_m1
from check_module2 import key, stack

ADMIN = "/v1/merchant/knowledge"


def client():
    return build_opener(HTTPCookieProcessor())


def scenario():
    request = check_m1.request
    def conversation(buyer):
        return "/v1/conversations/" + request(buyer, "/v1/conversations", key(), 201)["conversation_id"]

    def chat(buyer, path, text):
        reply = request(buyer, path + "/messages", key(text=text), 202)
        turn = request(buyer, path + "/turns/" + reply["turn_id"])
        assert turn["status"] == "completed", (text, turn)
        return request(buyer, path + "/messages")["events"][-1]

    def ask(buyer, path, question, **args):
        return request(buyer, path + "/tools/search_knowledge", dict(question=question, **args))

    def operator(shop):
        c = client()
        request(c, "/v1/demo/knowledge-session", {"merchant": shop})
        return c

    def draft(op, doc_key, kind, filename, content, **fields):
        data = dict(document_key=doc_key, kind=kind, filename=filename, title=doc_key,
                    valid_from="2026-11-30T00:00:00+08:00",
                    content_base64=base64.b64encode(content.encode()).decode())
        return request(op, ADMIN + "/imports", dict(data, **fields), 201)

    def publish(op, doc, parent, status=201):
        return request(op, ADMIN + "/releases", {"revisions":[doc["revision"]], "expected_parent":parent}, status)

    buyer = check_m1.buyer("apparel", "buyer-a")
    path = conversation(buyer)
    guest = client()
    request(guest, "/v1/demo/guest", {"merchant":"apparel"})
    public = conversation(guest)
    observer = check_m1.buyer("apparel", "buyer-b")
    stranger = conversation(observer)
    other = check_m1.buyer("electronics","buyer-a")
    electro = conversation(other)
    request(buyer, ADMIN, status=401)
    fit = chat(guest, public, "比较常规款 M 和联名款 M 的袖长")
    assert "58 cm" in fit["text"] and "60 cm" in fit["text"] and len(fit["evidence"]) == 2, fit
    row = fit["evidence"][1]
    url = "/sources/" + row["segment_id"]
    original = request(guest, public + url)
    assert original["text"] == row["text"] and original["revision"] == row["revision"]
    request(observer, public + url, status=404)
    request(observer, stranger + url, status=404)
    changed = chat(guest, public, "联名改成 L")
    assert "63 cm" in changed["text"] and changed["evidence"][0]["source_seq"] == fit["evidence"][0]["source_seq"]
    old = chat(buyer, path, "订单 A-1001 送杯子吗？")
    new = chat(buyer, path, "现在买这款送杯子吗？")
    assert "99 元" in old["text"] and "199 元" not in old["text"] and "预售" in old["text"], old
    assert old["event_scope"]["source"]=="get_order.placed_at" and old["event_scope"]["line"]=="1"
    assert "199 元" in new["text"] and new["evidence"][0]["revision"] != old["evidence"][0]["revision"], new
    request(observer, stranger + "/tools/search_knowledge", {"question":"订单 A-1001 送杯子吗？"},404)
    request(guest, public + "/tools/search_knowledge", {"question":"订单 A-1001 送杯子吗？"},403)
    request(buyer, path+"/tools/search_knowledge", {"question":"赠杯门槛","as_of":"2026-11-29"},422)
    how = chat(other,electro,"这款充电宝能给手机快充吗？")
    assert "型号" in how["text"], how
    model = chat(other,electro,"iPhone 15")
    assert model["evidence_status"] == "needs_cable", model
    yes = chat(other,electro,"USB-C to USB-C")
    assert yes["evidence_status"]=="supported" and any("iPhone 15" in x["text"] for x in yes["evidence"]), yes

    conflict = chat(buyer,path,"定制印花下单后可以取消吗？")
    assert conflict["evidence_status"]=="conflict" and len(conflict["evidence"]) >= 2, conflict
    cases = request(buyer,path+"/current?view=instances")["cases"]
    assert next(c for c in cases if c["id"] == conflict["case_id"])["owner"]=="queue"

    op, foreign_op = operator("apparel"), operator("electronics")
    head = request(op,ADMIN)["release_id"]
    foreign_head = request(foreign_op,ADMIN)["release_id"]
    request(foreign_op,ADMIN,status=409,headers={"X-Knowledge-Shop":"apparel"})
    # Held-out document and two closely named devices. Expected source is a specific data row.
    header = "SKU,设备型号,用途,协议,线材要求,兼容结果\n"
    csv = header + "K-37,Nova 7,有线传输,USB 3.2,,支持\nK-37,Nova 7 Pro,有线传输,USB 2.0,,不支持"
    doc = draft(op,"实验扩展底座","compatibility","dock.csv",csv)
    assert doc["issues"]==[] and len(doc["segments"])==2, doc
    where = "/imports/"+doc["revision"]
    request(foreign_op, ADMIN+where, status=404)
    with op.open(check_m1.ORIGIN+ADMIN+where+"/original") as response:
        assert response.read()==csv.encode()
    def dock(device):
        return ask(buyer,path,"这个底座能用来有线传输吗？", topic="compatibility", sku="K-37", device=device)
    assert not dock("Nova 7")["evidence"]
    head2 = publish(op,doc,head)["release_id"]
    publish(op,doc,head,409)
    durations, hits, claim_support = [], [], []
    for device, label, ver, loc in (("Nova 7","supported","USB 3.2","A2:F2"),("Nova 7 Pro","unsupported","USB 2.0","A3:F3")):
        start = perf_counter()
        result = dock(device)
        durations.append(1000*(perf_counter()-start))
        assert result["evidence_status"]==label and len(result["evidence"])==1,(device,result)
        citation = result["evidence"][0]
        gold_id = next(s["segment_id"] for s in doc["segments"] if s["locator"].endswith(loc))
        hits.append(gold_id in [x["segment_id"] for x in result["trace"]["fused"]])
        source = request(buyer,path+"/sources/"+citation["segment_id"])
        claim_support.append(source["text"]==citation["text"] and ver in source["text"] and
                             source["locator"].endswith(loc) and source["revision"]==doc["revision"])
    assert all(hits) and all(claim_support)
    unknown = dock("Nova 8")
    assert unknown["evidence_status"] in ("missing","clarify") and not unknown["evidence"], unknown
    assert not ask(other,electro,"支持有线传输吗？", topic="compatibility", sku="K-37",device="Nova 7")["evidence"]

    # Different revision at identical effective time. A rollback must select the old content.
    replacement = draft(op,"实验扩展底座","compatibility","dock.csv",csv.replace("USB 3.2","USB 4.0"))
    head3 = publish(op,replacement,head2)["release_id"]
    item = dock("Nova 7")["evidence"][0]
    assert item["revision"] == replacement["revision"] and "USB 4.0" in item["text"]
    reversion = request(op,ADMIN+"/releases/"+head2+"/rollback",{"expected_parent":head3})["release_id"]
    assert dock("Nova 7")["evidence"][0]["revision"] == doc["revision"]
    request(op,ADMIN+where+"/revoke",{"reason":"供应商修正规格"})
    assert not dock("Nova 7")["evidence"]
    request(op,ADMIN+"/releases/"+head2+"/rollback",{"expected_parent":request(op,ADMIN)["release_id"]})
    assert not dock("Nova 7")["evidence"]
    old_source = request(buyer,path+"/sources/"+doc["segments"][0]["segment_id"])
    assert old_source["revoked"] and request(foreign_op,ADMIN)["release_id"]==foreign_head and reversion
    malformed = draft(op,"待核尺码","size","bad.csv","SKU,款式,尺码,袖长（cm）,测量口径\nX,实验款,M,,沿肩缝测量")
    parent = request(op,ADMIN)["release_id"]
    assert malformed["issues"]
    publish(op,malformed,parent,422)
    assert request(op,ADMIN)["release_id"] == parent
    campaign_text = "# 春日贴纸\n\n## P-3 春日贴纸活动\n购买帆布包满 39 元赠一张春日贴纸。\n\n例外：预售款除外。"
    promo = draft(op,"spring-stickers","activity","春日贴纸.md",campaign_text,
                 metadata={"activity":"spring-stickers","event":"ordered"}, title="春日贴纸活动")
    publish(op,promo,parent)
    campaign = ask(buyer,path,"春日贴纸活动满多少送贴纸？",topic="activity",activity="spring-stickers")
    assert campaign["evidence_status"] == "supported" and campaign["evidence"][0]["revision"]==promo["revision"],campaign
    natural = chat(buyer,conversation(buyer),"春日贴纸活动满多少送贴纸？")
    assert "39 元" in natural["text"] and "预售" in natural["text"],natural
    print("PASS buyer chat, sources, order-time rules, cable clarification, conflict handoff, operator lifecycle and tenant isolation")
    print(f"Held-out two device rows: required segments in fused top5 {sum(hits)}/2, original-row claim checks {sum(claim_support)}/2; unknown model 0/1 false answers.")
    print("Held-out tool latency ms (2 warm requests):", [math.ceil(t) for t in durations])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--isolated-origin", help="reuse a disposable test service; this test publishes fixtures")
    args = parser.parse_args()
    if args.isolated_origin:
        check_m1.ORIGIN=args.isolated_origin.rstrip("/")
        scenario()
    else:
        with stack():
            scenario()

