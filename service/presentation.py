"""Published view presets and buyer choices stored with the originating case."""
from typing import Literal
from uuid import uuid4

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict


class BuyerPreferences(BaseModel):
    model_config = ConfigDict(extra="forbid")
    layout: Literal["merchant", "table", "list", "text"] = "merchant"
    service_mode: Literal["merchant", "guided", "direct"] = "merchant"


class Presentation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    layout: Literal["table", "list"] = "table"
    order: Literal["summary_first", "facts_first"] = "summary_first"


def preferences(cur, actor):
    cur.execute("SELECT layout,service_mode FROM buyer_preferences WHERE merchant=%s AND buyer=%s",
                (actor["merchant"], actor["buyer"]))
    return cur.fetchone() or BuyerPreferences().model_dump()


# Suggested inputs; buyers can always describe another model, size or cable in text.
OPTIONS = {
    "target_sku": ("常规款", "联名款"),
    "reference_sku": ("常规款", "联名款"),
    "device_model": ("iPhone 15", "iPhone 14", "Pixel 8"),
    "cable_spec": ("USB-C to USB-C", "USB-C to Lightning", "USB-A to USB-C"),
}


def prompt_view(state, node, field, preset):
    values = OPTIONS.get(field, ())
    choices = [{"ref": str(uuid4()), "label": label} for label in values]
    binding = {"surface_ref": str(uuid4()), "choices": choices}
    state["flow_wait"].update(binding)
    return {"preset": preset, "node": node, "field": field, **binding}


def resolve_choice(case, command):
    wait = (case or {}).get("state", {}).get("flow_wait", {})
    if (case and case["kind"] in ("fit", "knowledge") and case["owner"] == "bot"
            and case["phase"] == "waiting_user" and case["version"] == command["expected_version"]
            and wait.get("surface_ref") == command["surface_ref"]):
        for option in wait.get("choices", []):
            if option["ref"] == command["opaque_ref"]:
                return option["label"]
    raise HTTPException(409, "这张选择卡已更新，请继续当前事项。")


def public_view(reply):
    """Legacy events remain readable. New replies store their semantic preset at publication."""
    if reply.get("role") == "buyer":
        return None
    if reply.get("ticket_ref"):
        return {"preset": "ticket_status"}
    if reply.get("refund_preview"):
        return {"preset": "refund_preview"}
    if reply.get("refund_choices") or reply.get("surface", {}).get("choices"):
        return {"preset": "order_picker"}
    if reply.get("kind") == "shipment" and any("packages" in e for e in reply.get("evidence", [])):
        return {"preset": "package_timeline"}
    name = reply.get("flow_trace", {}).get("surface")
    if name and reply.get("evidence"):
        return {"preset": name}
    return None


CATALOG = "urn:merchant-service:catalog:v1"
PRESETS = {
    "display_plan": "DisplayPlan",
    "variant_picker": "VariantPicker", "product_search": "ProductSearch", "device_picker": "DevicePicker",
    "cable_picker": "CablePicker", "variant_compare": "VariantCompare", "compatibility_matrix": "CompatibilityMatrix",
    "order_picker": "OrderPicker", "package_timeline": "PackageTimeline", "refund_preview": "RefundPreview",
    "ticket_status": "TicketStatus", "use_guide": "UseGuide", "guide_invitation": "UseGuide",
}


def commands(reply, view):
    if view["preset"] == "guide_invitation":
        from .use_guide import display
        if view.get("suggested"):
            fields = view.get("fields", {"target":view["suggested"]})
            label = " · ".join(filter(None, [display(fields["target"]), fields.get("topic"), fields.get("cable")]))
            yield "按" + label + "排查", "start_guide", dict(**fields, temporary=view["temporary"])
        yield view["label"] + " · 自选对象", "start_guide", dict(temporary=view["temporary"], choose_object=True)
    if view.get("choices"):
        for choice in view["choices"]:
            yield choice["label"], ("guide_choice" if view["preset"] == "use_guide" else "choose_flow"), {"surface_ref":view["surface_ref"], "opaque_ref":choice["ref"]}
    if reply.get("surface") or reply.get("refund_choices"):
        surface = reply.get("surface") or {}
        for index, opt in enumerate(surface.get("choices") or reply.get("refund_choices", []), 1):
            yield (f"{index}. {opt['label']} · {opt['order_ref']}",
                   "select_line" if surface else "select_refund_line",
                   {"surface_ref":surface.get("ref") or opt["surface_ref"], "opaque_ref":opt["ref"]})
    if reply.get("refund_preview"):
        for label, action in (("确认申请", "confirm_refund"), ("取消预览", "cancel_refund")):
            yield label, action, {"preview_id":reply["refund_preview"]["id"]}


def wire_messages(reply, view):
    surface = view.get("surface_ref") or str(uuid4())
    children = ["body"]
    components = [{"id":"root", "component":"Column", "children":children},
                  {"id":"body", "component":PRESETS[view["preset"]], "summary":{"@path":"/summary"}}]
    buttons = []
    for index, (label, action, fields) in enumerate(commands(reply, view)):
        key = f"option{index}"
        buttons.append(key)
        context = {"case_id":reply["case_id"], "expected_version":reply["version"], **fields}
        if action == "start_guide":
            context = fields
        components.extend([{"id":key, "component":"Button", "child":key+"Label",
                            "action":{"event":{"name":action, "context":context}}},
                           {"id":key+"Label", "component":"Text", "text":label}])
    if buttons:
        children.append("actions")
        components.append({"id":"actions","component":"ActionGroup","items":buttons})
    return [{"version":"1.0","createSurface":{"surfaceId":surface,"catalogId":CATALOG}},
            {"version":"1.0","updateComponents":{"surfaceId":surface,"components":components}},
            {"version":"1.0","updateDataModel":{"surfaceId":surface,"path":"/","value":{"summary":reply["text"]}}}]


def preview_screen(screen, presentation, catalog):
    """Use the buyer's renderer offline. Sample rows never carry a live source or command target."""
    preset = screen["preset"]
    view = dict(screen, **presentation, schema=1)
    row = {"case_id":"preview", "version":1, "text":catalog.get(preset, "已转店员核实"), "evidence":[]}
    if screen.get("field"):
        view.update(surface_ref="preview", choices=[{"ref":str(i), "label":s}
                    for i,s in enumerate(OPTIONS.get(screen["field"], ()))])
    if preset == "variant_compare":
        row["evidence"] = [{"sku":sku, "size":"M", "fields":{"sleeve_cm":cm, "unit":"cm"}}
                           for sku,cm in (("regular",58),("collab",60))]
    if preset == "compatibility_matrix":
        row["evidence"] = [{"fields":{"device":"iPhone 15", "protocol":"USB PD", "cable":"USB-C to USB-C",
                                      "usage":"有线快充", "result":"支持"}}]
    if preset == "ticket_status":
        row["ticket_ref"] = "示例工单"
    row["ui"] = dict(view, messages=wire_messages(row, view))
    return row
