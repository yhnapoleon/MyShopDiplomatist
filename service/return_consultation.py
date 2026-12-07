"""Select pre-payment conversation evidence for a per-line return review."""

import re

DISPLAY = re.compile(r"屏|画面|分配器|分屏器|收银|价目表|镜像|扩展")
EXTEND = re.compile(
    r"(?:显示|播放|看|做)(?:各自|不同|不一样)|不同(?:的)?(?:内容|画面)|各看各的|独立(?:显示|画面)|一[边块].*收银.*一[边块]|价目表.*收银|收银.*价目表"
)
MIRROR = re.compile(
    r"同一(?:个|种|份)?(?:内容|画面)|(?:相同|一样)的?(?:内容|画面)|(?:画面|内容)(?:相同|一样)|只要镜像"
)
QUALIFIED = re.compile(
    r"不(?:能|支持|可以|需要|是)|无法|不行|[？?]|是否|能否|能不能|如果|假如|可能"
)
PROMISE = re.compile(
    r"(?:支持|可以|能够|能)(?:让|把|将)?[^。！？；]{0,24}(?:不同|独立|分别|扩展)"
)


def inspect(cur, cid, cutoff, row, brief, intent):
    cur.execute(
        """SELECT seq,payload->>'role' AS role,payload->>'text' AS text
                   FROM conversation_event WHERE conversation_id=%s AND seq<=%s
                   AND payload->>'role' IN ('buyer','agent','human') ORDER BY seq""",
        (cid, cutoff),
    )
    attrs = row["purchased_attributes"] or {}
    sku = attrs.get("sku") or row["variant"]
    mirror = sku == "st122hd4ku" or row["variant"].startswith("st122hd4ku-")
    title = row["label"].split(" · ")[0]
    history = [
        r
        for r in cur.fetchall()
        if r["text"]
        and (
            (mirror and DISPLAY.search(r["text"]))
            or title in r["text"]
            or sku in r["text"]
        )
    ]
    notes, modes, promises = [], [], []
    for r in history:
        role = {"buyer": "买家", "agent": "客服", "human": "坐席"}[r["role"]]
        notes.append(f"第 {r['seq']} 条 · {role}：{r['text']}")
        for clause in re.split(r"[。！；\n]", r["text"]):
            if QUALIFIED.search(clause) or "不会" in clause or "不可" in clause:
                continue
            if r["role"] == "buyer":
                if EXTEND.search(clause):
                    modes.append("extend")
                elif MIRROR.search(clause):
                    modes.append("mirror")
            elif PROMISE.search(clause) and re.search(
                r"分配器|分屏器|ST122HD4K", clause, re.I
            ):
                promises.append(r["seq"])
    selected_mode = (brief.get("equipment") or {}).get("mode")
    if mirror and promises:
        state = "advice_conflict"
        message = "客服对独立显示的说明与成交的镜像分配器有冲突。请专席结合双方原话复核推荐及运费。"
    elif mirror and (selected_mode == "extend" or "extend" in modes):
        state = "needs_review"
        message = "购前需求与成交的镜像分配器不一致，推荐存在冲突，需要复核。"
    elif (
        mirror
        and ("mirror" in modes or selected_mode == "mirror")
        and intent in ("different", "changed")
    ):
        state = "changed_use"
        message = "购前记录为相同画面，买家现在说明用途有变。可继续核对完好退货，或提交其他购前证据。"
    elif mirror and not modes and not selected_mode:
        state = "insufficient"
        message = (
            "购前材料未明确两屏是否显示相同内容，暂不能归责。买家可补充当时的沟通记录。"
        )
    else:
        state = "record_only"
        message = "已列出可定位的购买记录，商品状况和退货条件另行核查。"
    if selected_mode in ("extend", "mirror"):
        notes.append(
            "成交方案记录的用途："
            + ("独立内容" if selected_mode == "extend" else "相同画面")
        )
    if not history:
        notes.append("未找到可定位到本商品的购前对话")
    return state, message, notes
