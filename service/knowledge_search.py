"""Read published evidence at a merchant, object and business-event boundary."""
import re
import unicodedata

from .case_routing import knowledge_topic
from .knowledge_import import KINDS, index_text
from .knowledge_rank import INDEX_VERSION, EncoderUnavailable, rank
from .knowledge_store import DEMO_AS_OF, eligible_segments, get_release, validate_segments


# Named attributes prevent nearby product/policy text from answering a more
# specific question. New documents can supply these attributes in their source text.
FACETS = (
    ("袖长", r"袖长|袖子有多长"), ("胸围", r"胸围|胸宽"), ("肩宽", r"肩宽"), ("腰围", r"腰围"), ("衣长", r"衣长|身长"),
    ("面料", r"面料|成分|材质"), ("防水", r"防水|防泼水|IPX?\d"), ("重量", r"重量|多重|克重"),
    ("洗涤", r"洗衣机|机洗|手洗|水洗|干洗"), ("干燥", r"烘干|晾干|晾晒|平铺晾"),
    ("包装", r"包装|盒子"), ("运费", r"运费|邮费"), ("保修", r"保修|质保"),
    ("专票", r"专票|专用发票"), ("发票", r"发票|开票"), ("取消", r"取消|撤单"),
)
CITE_FIELDS = ("segment_id", "revision", "document_key", "title", "filename", "kind",
               "sku", "size", "device", "activity", "region", "event", "text", "locator",
               "fields", "parents", "valid_from", "valid_until", "release_id", "sha256", "index_version")


def _fact(row):
    f = row["fields"]
    if f.get("fact_key") and f.get("value") is not None:
        return ("fact", f["fact_key"]), str(f["value"])
    if row["kind"] == "size":
        return ("sleeve",), (f.get("sleeve_cm"), f.get("unit"), f.get("method"))
    if row["kind"] == "compatibility":
        return ("use", f.get("usage"), f.get("cable")), f.get("result")
    return None, None


def _cable(text):
    value = unicodedata.normalize("NFKC", text).casefold().strip()
    ends = re.findall(r"usb[- ]?[ac]|type[- ]?c|lightning", value)
    if len(ends) == 2:
        return tuple("usb-" + end[-1] if end != "lightning" else end for end in ends)
    return value


def search(cur, merchant, question, *, sku=None, topic=None, size=None, device=None,
           cable=None, as_of=None, event=None, region=None, activity=None, release=None):
    as_of = as_of or DEMO_AS_OF
    topic = topic or ("size" if size else knowledge_topic(question))
    scope = dict(kind=topic, sku=sku, size=size, device=device, activity=activity, region=region, event=event)
    trace = {"question": question, "scope": {"merchant": merchant, "as_of": str(as_of), **scope},
             "index_version": INDEX_VERSION, "release_id": release or get_release(cur, merchant),
             "eligible_count": 0, "bm25": [], "dense": [], "fused": [], "citations": []}

    def result(status, selected=(), missing=()):
        evidence = [dict({k: row[k] for k in CITE_FIELDS}, merchant=merchant, as_of=str(as_of))
                    for row in selected]
        trace["citations"] = [r["segment_id"] for r in evidence]
        return {"evidence_status": status, "evidence": evidence, "missing_fields": list(missing), "trace": trace}

    if topic and topic not in KINDS:
        return result("missing", missing=["topic"])
    required = {"size": ("sku", "size"), "compatibility": ("sku", "device"), "wash": ("sku",),
                "activity": ("activity", "event")}.get(topic, ())
    absent = [key for key in required if not scope[key]]
    if absent:
        return result("clarify", missing=absent)

    rows = eligible_segments(cur, merchant, as_of, release=release, **scope)
    trace["eligible_count"] = len(rows)
    if not rows:
        return result("missing")
    # The head used in the eligibility SQL is authoritative across concurrent publication.
    trace["release_id"] = rows[0]["release_id"]
    cable_mismatch = False
    if topic == "compatibility":
        uses = [pattern for pattern in (r"快充|快速充电", r"无线", r"有线", r"普通.{0,3}充电")
                if re.search(pattern, question)]
        if uses:
            rows = [row for row in rows if all(re.search(pattern, row["fields"].get("usage", ""))
                                               for pattern in uses)]
            if not rows:
                trace["reason"] = "型号已收录，所问用途缺少已发布记录"
                return result("missing", missing=["usage"])
        if cable:
            matching = [row for row in rows if not row["fields"].get("cable") or
                        _cable(cable) == _cable(row["fields"]["cable"])]
            if matching:
                rows = matching
            else:
                cable_mismatch = True
        trace["eligible_after_use_and_cable"] = len(rows)

    try:
        trace.update(rank(merchant, question, rows))
    except EncoderUnavailable as exc:
        trace["error"] = str(exc)
        return result("unavailable")

    by_id = {row["segment_id"]: row for row in rows}
    fused = [by_id[hit["segment_id"]] for hit in trace["fused"]]
    similarities = {hit["segment_id"]: hit["score"] for hit in trace["dense"]}
    requested = [(name, pattern) for name, pattern in FACETS if re.search(pattern, question, re.I)]
    selected = []
    covered = set()
    for row in fused:
        body = index_text(row)
        facts = {name for name, pattern in requested if re.search(pattern, body, re.I)}
        if requested:
            if not (facts - covered):
                continue
        elif selected:
            break
        elif topic not in ("size", "compatibility", "activity") and similarities.get(row["segment_id"], 0) < 0.50:
            continue
        selected.append(row)
        covered.update(facts)

    if not selected:
        return result("missing", missing=[name for name, _ in requested])
    missing_facts = [name for name, _ in requested if name not in covered]
    if missing_facts:
        status = "partial"
    else:
        status = "supported"

    # Conflicts concern the same fact and applicability, including valid documents
    # pushed below the top five by near-duplicates. Independent clauses can coexist.
    conflict_ids = set()
    for selected_row in list(selected):
        key, value = _fact(selected_row)
        if key is None:
            continue
        for row in rows:
            other_key, other_value = _fact(row)
            if row["kind"] != selected_row["kind"]:
                continue
            if key == other_key and value != other_value:
                conflict_ids.update((row["segment_id"], selected_row["segment_id"]))
                if row not in selected:
                    selected.append(row)
    if conflict_ids:
        status = "conflict"
        trace["conflicting_segments"] = sorted(conflict_ids)
    elif topic == "compatibility":
        fields = selected[0]["fields"]
        if fields.get("result") == "不支持" or cable_mismatch:
            status = "unsupported"
        elif fields.get("cable") and not cable:
            status = "needs_cable"
            missing_facts.append("cable")

    valid = validate_segments(cur, merchant, as_of, [row["segment_id"] for row in selected], release=release)
    # The shared head lock also protects against a new, contradictory document
    # published during scoring while the previously selected source still exists.
    if not valid or (release is None and get_release(cur, merchant) != trace["release_id"]):
        trace["error"] = "资料在检索期间变更，请重新检索"
        return result("unavailable")
    return result(status, selected, missing_facts)
