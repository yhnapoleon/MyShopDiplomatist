"""Shop releases bind a case to its flow, presentation, reply template and evidence."""
import csv
from copy import deepcopy
import hashlib
import io
import json
from pathlib import Path
from uuid import uuid4

from jsonschema import Draft202012Validator

from . import knowledge_store as kb
from .gateway import KnowledgeQuery
from .presentation import Presentation, preview_screen
from .flow_graph import walk as walk_graph

CONTRACTS = Path(__file__).resolve().parents[1] / "设计契约"
FLOW_FILES = {"apparel": "服饰店_尺码比较.json", "electronics": "数码店_设备兼容.json"}
SCHEMA = Draft202012Validator(json.loads((CONTRACTS / "merchant-flow.schema.json").read_bytes()))
SURFACES = {"product_search": "输入商品款式", "variant_picker": "选择候选款式",
            "variant_compare": "查看款式对比", "device_picker": "输入设备型号",
            "cable_picker": "输入线材接口", "compatibility_matrix": "查看兼容结果"}
SLOTS = {"service_mode", "target_sku", "reference_sku", "target_size", "reference_size", "question", "device_model",
         "cable_spec", "candidate_state", "evidence_status", "evidence"}
EXAMPLES = {
    "apparel": [("已知目标款", {"target_sku": "regular", "evidence_status": "supported"}),
                ("已知款 · 买家偏好先确认", {"target_sku":"regular","service_mode":"guided","evidence_status":"supported"}),
                ("已知款 · 买家偏好直接查", {"target_sku":"regular","service_mode":"direct","evidence_status":"supported"}),
                ("存在多个候选款", {"candidate_state": "ambiguous", "evidence_status": "supported"}),
                ("缺少尺码记录", {"evidence_status": "missing"})],
    "electronics": [("已知设备型号", {"device_model": "iPhone 15", "evidence_status": "supported"}),
                    ("需要补充线材", {"evidence_status": "needs_cable"}),
                    ("型号缺乏证据", {"device_model": "待核实型号", "evidence_status": "missing"})],
}


def manifest(row):
    if not row:
        return None
    config = row["config"]

    def digest(value):
        content = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
        return hashlib.sha256(content).hexdigest()[:12]

    return dict(row, flow_revision=config["flow"]["revision"], catalog_version=digest(config["catalog"]),
                prompt_version=digest(config["reply_template"]))


def current(cur, merchant):
    cur.execute("SELECT * FROM merchant_release WHERE merchant=%s ORDER BY edition DESC LIMIT 1", (merchant,))
    return manifest(cur.fetchone())


def by_id(cur, merchant, release_id):
    cur.execute("SELECT * FROM merchant_release WHERE merchant=%s AND release_id=%s", (merchant, release_id))
    return manifest(cur.fetchone())


def record(cur, merchant, parent, title, config, knowledge, operator, restored=None):
    release = str(uuid4())
    cur.execute("""INSERT INTO merchant_release(merchant,release_id,edition,parent_id,title,config,
        knowledge_release_id,operator,restored_from) VALUES (%s,%s,%s,%s,%s,%s::jsonb,%s,%s,%s)""",
        (merchant, release, parent["edition"] + 1 if parent else 1, parent and parent["release_id"],
         title, json.dumps(config), knowledge, operator, restored))
    return release


def initialize(cur):
    for merchant, filename in FLOW_FILES.items():
        if current(cur, merchant):
            continue
        flow = json.loads((CONTRACTS / filename).read_bytes())
        catalog = {n["surface"]: SURFACES[n["surface"]] for n in flow["nodes"].values() if "surface" in n}
        config = {"flow": flow, "catalog": catalog, "reply_template": "{answer}",
                  "queues": {"catalog_support": "服务" if merchant == "apparel" else "政策"}}
        record(cur, merchant, None, "首版接待配置", config, kb.get_release(cur, merchant), "演示运营")
    # Upgrade only the shipped flow; preserve merchant edits and future deliberate rollbacks.
    cur.execute("INSERT INTO knowledge_bootstrap VALUES ('compatibility-flow-v2') ON CONFLICT DO NOTHING")
    if cur.rowcount:
        shop = "electronics"
        parent = current(cur, shop)
        updated = json.loads((CONTRACTS / FLOW_FILES[shop]).read_bytes())
        previous = deepcopy(updated)
        previous["revision"] = 1
        previous["nodes"]["lookup"]["inputs"].pop("cable")
        for key in ("check", "final_check"):
            rules = previous["nodes"][key]["routes"]["rules"]
            rules[:] = [rule for rule in rules if rule["when"][0].get("value") != "unsupported"]
        if previous == parent["config"]["flow"]:
            record(cur, shop, parent, "兼容查询 · 保留线材与否定结论",
                   dict(parent["config"], flow=updated), parent["knowledge_release_id"], "演示运营")


def follow_knowledge(cur, merchant, knowledge, operator, action):
    parent = current(cur, merchant)
    if parent:
        title = {"publish": "更新店铺资料", "rollback": "恢复历史资料", "revoke": "撤销资料修订"}[action]
        record(cur, merchant, parent, title, parent["config"], knowledge, operator)


def preview(config, merchant):
    flow = config["flow"]
    error = next(SCHEMA.iter_errors(flow), None)
    if error:
        location = ".".join(map(str, error.absolute_path))
        raise ValueError(f"流程 {location} 格式不符：{error.message}")
    if flow["merchant"] != merchant:
        raise ValueError("请选择本店流程")
    if config["reply_template"].count("{answer}") != 1:
        raise ValueError("答复模板需要包含一个 {answer}，用于放入有出处的答案")
    for surface, label in config["catalog"].items():
        if surface not in SURFACES or not label.strip():
            raise ValueError(f"组件 {surface} 需要登记文字操作")
    nodes = flow["nodes"]
    visited, visiting = set(), set()

    def walk(key):
        if key not in nodes or key in visiting:
            raise ValueError(f"节点 {key} 不存在或路径形成循环")
        if key in visited:
            return
        visiting.add(key)
        node = nodes[key]
        if "surface" in node and node["surface"] not in config["catalog"]:
            raise ValueError(f"{key} 引用了未登记的组件 {node['surface']}")
        if "queue" in node and config["queues"].get(node["queue"]) not in ("服务", "政策", "履约", "售后"):
            raise ValueError(f"{key} 需要绑定本店接单队列")
        fields = []
        edges = [node["next"]] if "next" in node else []
        if node["kind"] == "branch":
            routes = node["routes"]
            edges = [r["next"] for r in routes["rules"]] + [routes["default"]]
            fields = [test["field"] for r in routes["rules"] for test in r["when"]]
        elif node["kind"] == "read":
            inputs = node["inputs"]
            if "question" not in inputs or set(inputs) - KnowledgeQuery.model_fields.keys():
                raise ValueError(f"{key} 的检索参数需包含 question，并使用网关登记的字段")
            fields = [*inputs.values(), node["result"]]
        elif node["kind"] == "ask":
            user_fields = ({"target_sku","reference_sku","target_size","reference_size"} if merchant == "apparel"
                           else {"device_model","cable_spec"})
            if node["field"] not in user_fields:
                raise ValueError(f"{key} 的提问字段请选本店支持的买家输入：{'、'.join(sorted(user_fields))}")
            fields = [node["field"]]
        if set(fields) - SLOTS:
            raise ValueError(f"{key} 有未知字段：{', '.join(sorted(set(fields) - SLOTS))}")
        for edge in edges:
            walk(edge)
        visiting.remove(key)
        visited.add(key)

    walk(flow["entry"])
    if visited != nodes.keys():
        raise ValueError("流程包含无法从入口到达的节点：" + "、".join(sorted(nodes.keys() - visited)))

    examples = []
    for label, example in EXAMPLES[merchant]:
        slots = {"service_mode":"merchant", **example}
        steps = []
        screens = []
        for key, node in walk_graph(flow, slots):
            kind = node["kind"]
            if kind == "branch":
                continue
            if kind == "handoff":
                steps.append("转接" + config["queues"][node["queue"]])
                screens.append({"preset": "ticket_status"})
            elif kind == "read":
                steps.append("查本店知识库")
            else:
                steps.append(config["catalog"][node["surface"]])
                screens.append({"preset": node["surface"], "field": node.get("field")})
            if kind in ("finish", "handoff"):
                break
            if kind == "ask":
                slots[node["field"]] = "已提供"
                if node["field"] == "cable_spec" and slots.get("evidence_status") == "needs_cable":
                    slots["evidence_status"] = "supported"
        presentation = Presentation.model_validate(config.get("presentation", {})).model_dump()
        examples.append({"label": label, "steps": steps,
                         "screens": [preview_screen(s, presentation, config["catalog"]) for s in screens]})
    return examples


def size_example(cur, merchant, parent, sleeve):
    """Edit only the M row in the current shop's source and import a normal knowledge draft."""
    rows = kb.eligible_segments(cur, merchant, kb.DEMO_AS_OF, release=parent["knowledge_release_id"],
                                kind="size", sku="regular", size="M")
    row = next((r for r in rows if r["document_key"] == "regular-size"), None)
    if not row or merchant != "apparel":
        raise ValueError("本店没有可用于此示例的常规 M 尺码表")
    source = kb.preview_document(cur, merchant, row["revision"])
    filename, content, _ = kb.original_file(cur, merchant, row["revision"])
    if not filename.lower().endswith(".csv"):
        raise ValueError("当前尺码原件请从资料库导入修订")
    reader = csv.DictReader(io.StringIO(content.decode("utf-8-sig")))
    data = list(reader)
    item = next((r for r in data if r.get("SKU") == "regular" and r.get("尺码") == "M"), None)
    if not item or "袖长（cm）" not in item:
        raise ValueError("当前表格缺少常规 M 码或袖长列")
    item["袖长（cm）"] = str(sleeve)
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=reader.fieldnames)
    writer.writeheader()
    writer.writerows(data)
    doc = kb.import_document(cur, merchant, source["document_key"], filename, buf.getvalue().encode(), "size",
                             valid_from=source["valid_from"], valid_until=source["valid_until"],
                             metadata=source["metadata"], title=source["title"])
    return doc["revision"]
