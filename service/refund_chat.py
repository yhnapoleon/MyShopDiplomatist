"""Buyer's refund conversation. Resolve references before issuing a frozen proposal."""

import re
from uuid import uuid4

from fastapi import HTTPException

from .case_routing import (
    BARE_ORDINAL,
    COLORS,
    order_mention,
    order_number,
    ordinal_number,
)
from .dialogue import bind_selection, record_query_source
from .gateway import invoke
from .refunds import decide, invalidate

DECISIONS = {"confirm_refund": "confirm", "cancel_refund": "cancel"}
CONFIRM = re.compile(
    r"确认(?:提交|按刚才的方案)?(?:退款)?申请\s*([0-9a-fA-F]{8})?[。！!]?"
)
CANCEL = re.compile(
    r"(?:取消(?:这次|本次)?(?:退款|申请|预览)*|算了|先不退了?|我再想想|不退了)[吧。！!]?"
)
PROGRESS = re.compile(r"进度|售后号|到账|钱呢|审核到哪|申请状态|申请结果")
QUANTITY = re.compile(r"([-负零〇一二两三四五六七八九十百\d.半]+)\s*件")
DIGITS = "零一二三四五六七八九"
REASONS = (
    "不想要了",
    "尺码不合适",
    "买错了",
    "重复购买",
    "七天无理由",
    "质量问题",
    "破损",
    "少件",
    "不合适",
    "断了",
    "损坏",
    "坏了",
    "不喜欢",
)
MATERIAL_DISPUTE = re.compile("赔偿|赔付|运费争议|套装拆退|责任认定")
DETAILS = "请说明订单、要退的商品、数量和原因，例如“订单 A-2001 退一件，原因是买错了”。"


def quantity_of(word):
    if word.isascii() and word.isdigit():
        return int(word)
    word = word.replace("两", "二")
    if len(word) == 1 and word in DIGITS:
        return DIGITS.index(word)
    m = re.fullmatch("([一二三四五六七八九]?)十([一二三四五六七八九]?)", word)
    if m:
        return (DIGITS.index(m[1]) if m[1] else 1) * 10 + (
            DIGITS.index(m[2]) if m[2] else 0
        )
    return 0


def displayed(preview):
    code = str(preview["id"])[:8]
    return {
        "text": preview["text"] + f"\n如需办理，请点击确认或回复“确认申请 {code}”。",
        "refund_preview": preview,
    }


def refund_reply(cur, conv, case, command, state, seq, turn_id, inherited=None):
    """Called in the admission transaction; no provider requests take place here."""
    text = command.get("text", "").strip()
    previous = state.get("refund_preview")
    op = state.get("operation_id")
    case_id = str(case["id"])
    action = command.get("action")
    decision = DECISIONS.get(action)
    confirmation = CONFIRM.fullmatch(text)
    cancel = CANCEL.fullmatch(text)
    target = command.get("preview_id")
    if confirmation and confirmation[1]:
        cur.execute(
            """SELECT id FROM refund_preview WHERE case_id=%s AND conversation_id=%s AND
                    merchant=%s AND buyer=%s AND left(id::text,8)=%s""",
            (
                case_id,
                conv["id"],
                conv["merchant"],
                conv["buyer"],
                confirmation[1].lower(),
            ),
        )
        matches = cur.fetchall()
        if len(matches) != 1:
            raise HTTPException(409, "无法唯一对应本次预览，请使用当前预览。")
        target = str(matches[0]["id"])
        decision = "confirm"
    elif confirmation and previous:
        if command.get("reply_to_preview"):
            if (
                command.get("expected_version") != case["version"]
                or command["reply_to_preview"] != previous["id"]
            ):
                raise HTTPException(409, "所见预览已变更，请核对最新方案。")
            decision = "confirm"
        else:
            # A text-only client can confirm without a code when there was just
            # one displayed proposal in this conversation. Edits require its code.
            cur.execute(
                "SELECT count(*) AS n FROM refund_preview WHERE conversation_id=%s",
                (conv["id"],),
            )
            if cur.fetchone()["n"] != 1:
                return displayed(previous), "请核对本次退款预览。", {}
            decision = "confirm"
    if cancel and previous:
        decision = "cancel"
    if decision:
        target = target or previous["id"]
        result = decide(
            cur,
            conv,
            case,
            target,
            decision,
            command.get("expected_version", case["version"]),
        )
        # A replay of an older approval must preserve any newer draft on this case.
        if previous and str(previous["id"]) == str(target):
            state.pop("refund_preview", None)
            state.pop("draft", None)
            state.pop("refund_choices", None)
        if result.get("operation_id") and (
            not op or str(target) == str((previous or {}).get("id"))
        ):
            state["operation_id"] = str(result["operation_id"])
        receipt = {
            k: str(result[k])
            for k in ("preview_id", "operation_id", "status")
            if result.get(k)
        }
        return {"text": result["text"], **receipt}, None, receipt
    if cancel:
        invalidate(cur, case_id)
        state.pop("draft", None)
        state.pop("refund_choices", None)
        return (
            {"text": "已结束本次试算。" + ("已受理的申请可继续查进度。" if op else "")},
            None,
            {},
        )
    if confirmation:
        return (
            {"text": "请先取得本次申请的有效预览，再按所示内容确认。"},
            "等待退款预览。",
            {},
        )
    references = re.findall(
        r"(?i)\b(?:AS-[A-Z0-9-]+|[A-F0-9]{8}-(?:[A-F0-9]{4}-){3}[A-F0-9]{12})",
        text,
        flags=re.ASCII,
    )
    if len(set(references)) > 1:
        return {"text": "请指定要查询的一个操作号或售后号。"}, "等待选择售后申请。", {}
    if references:
        op = references[0]
    if (
        references
        or PROGRESS.search(text)
        or (op and text == "继续此事项" and not previous)
    ):
        if op:
            try:
                found = invoke(
                    cur,
                    conv,
                    "get_after_sale",
                    {"operation_id": op},
                    case=case,
                    turn_id=turn_id,
                )
            except HTTPException as exc:
                if exc.status_code != 404:
                    raise
                return {"text": "未找到本人本店可访问的这笔售后申请。"}, None, {}
            return {"text": found["text"], "after_sale": found}, None, {}
        return (
            {"text": "这件事项还没有已提交的申请。"},
            "请核对并确认预览后再查询。",
            {},
        )
    return revise_proposal(cur, conv, case, command, state, seq, turn_id, inherited)


def revise_proposal(cur, conv, case, command, state, seq, turn_id, inherited):
    text = command.get("text", "").strip()
    action = command.get("action")
    previous = state.get("refund_preview")
    # Any amendment clears the old approval before evaluating the revised terms.
    if previous:
        invalidate(cur, case["id"])
        state.pop("refund_preview", None)
    draft = state.setdefault("draft", {})
    choices = state.get("refund_choices") or []
    ordinal = BARE_ORDINAL.fullmatch(text)
    if action == "select_refund_line":
        if command["expected_version"] != case["version"]:
            raise HTTPException(409, "商品列表已更新。")
        chosen = next(
            (
                item
                for item in choices
                if item["ref"] == command["opaque_ref"]
                and item["surface_ref"] == command["surface_ref"]
            ),
            None,
        )
        if not chosen:
            raise HTTPException(409, "当前列表中没有此选项。")
        draft.update(order_ref=chosen["order_ref"], line=chosen["line"])
    elif ordinal and choices:
        index = ordinal_number(ordinal) - 1
        if not 0 <= index < len(choices):
            return (
                {"text": "请从当前商品列表选择。", "refund_choices": choices},
                "等待选择商品。",
                {},
            )
        draft.update(order_ref=choices[index]["order_ref"], line=choices[index]["line"])
    named = order_number(text)
    if named and named != draft.get("order_ref"):
        draft.pop("line", None)
        draft.pop("color", None)
        state.pop("selected", None)
        draft["order_ref"] = named
    if (
        inherited
        and inherited.get("order_ref")
        and not named
        and not draft.get("order_ref")
    ):
        draft["order_ref"] = inherited["order_ref"]
        if inherited.get("line"):
            draft["line"] = inherited["line"]
    if not draft.get("order_ref") and state.get("query", {}).get("order_ref"):
        draft["order_ref"] = state["query"]["order_ref"]
    if draft.get("order_ref"):
        state["query"] = {"order_ref": draft["order_ref"]}
    if named:
        record_query_source(
            state, "order_ref", named, text, order_mention(text).span(), seq
        )
    colors = [c for c in COLORS if c in text]
    if len(colors) > 1:
        # Explicit corrections and exclusions are common; other pairs need a choice.
        intended = [
            c for c in colors if re.search(r"(?:改成|换成|而是|只退)" + c, text)
        ]
        allowed = [
            c
            for c in colors
            if not re.search(
                r"(?:不要|不退|不是)" + c + "|" + c + r"(?:那件|的)?不退", text
            )
        ]
        candidates = intended or allowed
        if len(candidates) != 1:
            draft.pop("line", None)
            draft.pop("color", None)
            state.pop("refund_choices", None)
            return {"text": "请明确这次要退哪种颜色的商品。"}, "等待确认商品颜色。", {}
        color = candidates[0]
    else:
        color = next(iter(colors), None)
    if color:
        draft["color"] = color
        draft.pop("line", None)
    qtys = QUANTITY.findall(text)
    if qtys:
        requested = re.findall(
            r"(?:只退|只要退|改为|改成|改回|申请退|要退|退)\s*" + QUANTITY.pattern, text
        )
        if len(set(qtys)) > 1 and (
            "或" in text or "还是" in text or len(set(requested)) != 1
        ):
            draft.pop("quantity", None)
            return (
                {"text": "请明确这次要退几件，例如“只退一件”。"},
                "等待确认件数。",
                {},
            )
        draft["quantity"] = quantity_of((requested or qtys)[-1])
    if "另一件也退" in text:
        old_quantity = (previous or {}).get("quantity")
        draft["quantity"] = old_quantity + 1 if old_quantity else 1
    if re.search(r"剩(?:下|余)(?:的|商品)?(?:也|全|都)?退|全(?:部|都)退", text):
        draft["quantity"] = "remaining"
    explicit_reason = re.search(
        r"原因(?:是|为|改为|改成)?[：:\s]*([^，。；,;！!？?]+)", text
    )
    reason = (
        explicit_reason[1].strip()
        if explicit_reason
        else next((s for s in REASONS if s in text), None)
    )
    if (
        reason
        and not explicit_reason
        and any(w in reason for w in ("断了", "坏了", "损坏"))
    ):
        reason = next(
            (c.strip() for c in re.split(r"[，,。；;]", text) if reason in c), reason
        )
    if (
        not reason
        and draft.get("awaiting_reason")
        and not (qtys or named or color or action or ordinal)
    ):
        if not re.search(r"确认|申请|取消|预览|退款|件|进度|继续|试算|[？?]", text):
            reason = text
    if reason:
        draft["reason"] = reason
        draft.pop("awaiting_reason", None)
    method = re.search(r"仅退款|退货退款", text)
    if method:
        draft["method"] = method[0]
    if MATERIAL_DISPUTE.search(text):
        state["dispute"] = {
            "text": text,
            "source_seq": seq,
            "order_ref": draft.get("order_ref"),
            "line": draft.get("line"),
        }
        return (
            {"text": "这项争议已交给售后队列。坐席将核对商品、费用和你的原话。"},
            "等待售后专员核实争议。",
            {},
        )
    if not draft.get("order_ref"):
        return {"text": DETAILS}, "请提供本人本店订单号。", {}
    try:
        order = invoke(
            cur,
            conv,
            "get_order",
            {"order_ref": draft["order_ref"]},
            case=case,
            turn_id=turn_id,
        )
    except HTTPException as exc:
        if exc.status_code != 404:
            raise
        state.pop("refund_choices", None)
        return (
            {"text": "在本人本店订单中没有找到这笔订单，请核对订单号。"},
            "请核对订单号。",
            {},
        )
    items = [
        item
        for item in order["items"]
        if (not draft.get("line") or item["line"] == draft["line"])
        and (not draft.get("color") or item.get("color") == draft["color"])
    ]
    state.pop("refund_choices", None)
    if len(items) > 1:
        surface = str(uuid4())
        choices = [
            dict(
                order_ref=draft["order_ref"],
                line=i["line"],
                label=i["label"],
                ref=str(uuid4()),
                surface_ref=surface,
            )
            for i in items
        ]
        state["refund_choices"] = choices
        labels = "、".join(f"{n}. {i['label']}" for n, i in enumerate(choices, 1))
        return (
            {"text": "请选择本次售后的商品：" + labels, "refund_choices": choices},
            "等待选择商品。",
            {},
        )
    if not items:
        draft.pop("line", None)
        draft.pop("color", None)
        return (
            {"text": "这笔订单没有匹配该描述的商品，请重新说明颜色或选择商品。"},
            "等待选择商品。",
            {},
        )
    item = items[0]
    draft["line"] = item["line"]
    if (len(order["items"])==1 and item.get("fulfillment")=="unshipped" and not qtys
            and re.search(r"取消(?:这笔|这张|这个)?订单|撤单",text)
            and not re.search(r"不要取消|不用取消|不撤单|能否|可以吗|能不能|[？?]",text)):
        draft["quantity"]="remaining"
    source = {"type": "tool", "tool": "get_order", "seq": seq}
    if action == "select_refund_line":
        source = dict(
            type="option",
            seq=seq,
            surface_ref=command["surface_ref"],
            opaque_ref=command["opaque_ref"],
        )
    if state.get("selected") != {"order_ref": item["order_ref"], "line": item["line"]}:
        bind_selection(state, item, source)
    if not draft.get("quantity") or not draft.get("reason"):
        draft["awaiting_reason"] = bool(
            draft.get("quantity") and not draft.get("reason")
        )
        missing = "、".join(
            v
            for k, v in (("quantity", "正整数件数"), ("reason", "申请原因"))
            if not draft.get(k)
        )
        prompt = f"{item['label']}（{draft['order_ref']}，商品行 {item['line']}），请说明{missing}。"
        if re.search(r"能退|可退|可以退|能不能退|能.*退多少|可.*退多少", text):
            try:
                info = invoke(
                    cur,
                    conv,
                    "get_refund_options",
                    {"order_ref": item["order_ref"], "line": item["line"]},
                    case=case,
                    turn_id=turn_id,
                )
            except HTTPException as exc:
                if exc.status_code not in (403, 404, 409):
                    raise
                return {"text": str(exc.detail)}, "请核实本单售后条件。", {}
            return (
                {
                    "text": info["text"]
                    + (
                        " 如要申请，" + prompt if info.get("available_quantity") else ""
                    ),
                    "refund_options": info,
                },
                prompt,
                {},
            )
        return {"text": prompt}, prompt, {}
    # The published card shares the revision after InputAccepted and AnswerRecorded.
    proposed_case = dict(case, version=case["version"] + 2)
    args = {k: draft[k] for k in ("order_ref", "line", "quantity", "reason")}
    if draft.get("method"):
        args["method"] = draft["method"]
    try:
        with cur.connection.transaction():
            frozen = invoke(
                cur, conv, "preview_refund", args, case=proposed_case, turn_id=turn_id
            )
    except HTTPException as exc:
        if exc.status_code not in (403, 404, 409, 422):
            raise
        return {"text": str(exc.detail)}, "请修改方案或联系售后。", {}
    if not frozen.get("id"):
        return {"text": frozen["text"]}, "等待售后核实。", {}
    state["refund_preview"] = frozen
    return displayed(frozen), "等待买家确认本次预览。", {}
