"""Post-selection transfer on four frozen simulated product families."""
import hashlib
import json
from pathlib import Path

from . import knowledge_store as kb
from .rsi_replay import fit, replay
from .rsi_search import compare

SOURCES = Path(__file__).with_name("holdout_sources")


def frozen_cases(shop):
    specs = []
    if shop == "apparel":
        for family,size,regular,collab,amounts in [
            ("风衣","M","coat-std","coat-ed",(62,64)),
            ("运动卫衣","L","hood-std","hood-ed",(65,61)),
        ]:
            for mode in ("guided","direct"):
                question = f"比较{family}的联名款 {size} 和常规款 {size} 的袖长，联名款 {size} 码作参照。"
                row = fit(family+mode,question,mode,mode=="guided",size=size,target=regular,split="holdout")
                specs.append(dict(row,family=family,choice="1",measurements={regular:amounts[0],collab:amounts[1]}))
    else:
        for family,sku,negative,protocol,positive,cable in [
            ("车载充电器","car-45w","Galaxy S24","Qi","iPhone 14","USB-C to Lightning"),
            ("桌面扩展坞","dock-7p","Pixel 7","Qi2","iPhone 15","USB-C to USB-C"),
            ("便携投影仪","proj-p2","Honor 90","Qi","iPhone 15","USB-C to USB-C"),
            ("应急启动电源","jump-b6","Huawei P60","Qi2","iPhone 14","USB-C to Lightning"),
        ]:
            for state,question,verdict in [
                ("unsupported",f"{negative} 能用这款{family}无线充电吗？",[negative,"不支持",protocol]),
                ("supported",f"{positive} 配 {cable} 能用这款{family}有线快充吗？",[positive,"支持","USB PD"]),
                ("missing",f"小米 14 Civi 可以用这款{family}快充吗？",[]),
            ]:
                split = "regression" if family in ("车载充电器","桌面扩展坞") else "holdout"
                specs.append(dict(key=family+state,question=f"SKU {sku}，"+question,expected=state,mode="merchant",
                                  family=family,kind="knowledge",split=split,sku=sku,
                                  **({"verdict":verdict} if verdict else {})))
    return specs


def validate(store, cur, parent, candidate):
    shop = parent["merchant"]
    specs = frozen_cases(shop)
    families = sorted({s["family"] for s in specs})
    sources = {}
    cur.execute("SAVEPOINT holdout_catalog")
    try:
        revisions = []
        for family in families:
            filename = family + ".csv"
            content = (SOURCES / filename).read_bytes()
            sources[family] = hashlib.sha256(content).hexdigest()
            doc = kb.import_document(cur, shop, "rsi-holdout-"+family, filename, content,
                                     "size" if shop=="apparel" else "compatibility")
            revisions.append(doc["revision"])
        knowledge = kb.publish(cur,shop,revisions,parent["knowledge_release_id"],"保留集模拟资料",sync=False)
        cur.execute("UPDATE merchant_release SET knowledge_release_id=%s WHERE merchant=%s AND release_id=%s",
                    (knowledge,shop,parent["release_id"]))
        before = replay(store,cur,shop,parent,parent["config"],specs)
        after = replay(store,cur,shop,parent,candidate["config"],specs)
    finally:
        cur.execute("ROLLBACK TO SAVEPOINT holdout_catalog")
        cur.execute("RELEASE SAVEPOINT holdout_catalog")
    delta = compare(before,after)
    held = [s for s in specs if s["split"]=="holdout"]
    improved = sorted({s["family"] for s in held if s["key"] in delta["fixed"]})
    held_families = sorted({s["family"] for s in held})
    return dict(candidate=candidate["id"], cases=specs, sources=sources, baseline=before, rows=after,
                truth_sha256=hashlib.sha256(json.dumps(specs,sort_keys=True).encode()).hexdigest(),
                comparison=delta, families=held_families, improved=improved, episodes=2*len(specs),
                eligible=candidate["vs_active"]["eligible"] and len(improved)>=2 and delta["eligible"])
