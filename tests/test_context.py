import unittest

from service.context import assemble_context, serialize_input


SCOPE = {"merchant": "apparel", "buyer": "buyer-a", "conversation_id": "conversation-1"}


def message(seq, role, text, case_id="fit", **attrs):
    return dict(seq=seq, role=role, text=text, case_id=case_id, **attrs)


def case(kind="fit", **state):
    return dict(id=kind, kind=kind, state=state, goal="比较袖长" if kind == "fit" else "查物流",
                pending_question="还需确认颜色", version=4, owner="bot", **SCOPE)


class ContextTests(unittest.TestCase):
    def test_resumption_size_role_and_version_survive_aba_and_long_history(self):
        focus = case(sizes={
            "常规": {"value": "M", "source_seq": 1, "version": 1},
            "联名": {"value": "M", "source_seq": 81, "version": 3, "replaces_version": 2,
                   "source": {"type": "buyer_text", "seq": 81, "quote": "M", "start": 5, "end": 6}},
        }, superseded=[{"field": "sizes.联名", "version": 1, "source_seq": 1},
                       {"field": "sizes.联名", "version": 2, "source_seq": 65}],
            rows={"常规": {"style": "常规", "size": "M", "sleeve_cm": 58, "depends_on": {"sizes.常规": 1}},
                  "联名": {"style": "联名", "size": "M", "sleeve_cm": 60, "depends_on": {"sizes.联名": 1}}})
        history = [message(1, "buyer", "两款都是M"), message(65, "buyer", "联名改限量L"),
                   message(81, "buyer", "联名改回 M")]
        history += [message(i, "buyer", "长段无关往返" * 35, "order", kind="shipment") for i in range(2, 65)]
        history[-1]["version"] = 3
        history += [message(82, "agent", "旧尺码和旧政策"), message(83, "buyer", "售后规则" * 300)]
        other = dict(id="order", kind="shipment", goal="查询第一笔的物流", version=3,
                     state={"selected": {"order_ref": "A-1001", "line": "2"}})
        result = assemble_context(focus, {"text": "回到选码，两款袖长呢？"}, 84, history, other_cases=[other],
                                  budget=1470, count_tokens=len, counter_name="characters/test",
                                  output_reserve=140, tool_reserve=128, protocol_reserve=40)
        self.assertEqual(result["status"], "ready")
        view, log = result["input"], result["manifest"]
        self.assertEqual(view["case"]["pending_question"], "还需确认颜色")
        self.assertEqual(view["case"]["sizes"]["联名"]["source"]["seq"], 81)
        self.assertEqual([r["sleeve_cm"] for r in view["evidence"]], [58])
        self.assertEqual(view["other_cases"][0]["coverage"], {"first_seq": 2, "last_seq": 64, "count": 63})
        self.assertEqual(view["other_cases"][0]["source_refs"], ["message:2", "message:64"])
        self.assertEqual(view["other_cases"][0]["selected"]["order_ref"], "A-1001")
        self.assertNotIn("旧政策", serialize_input(view))
        self.assertNotIn("限量L", serialize_input(view))
        self.assertEqual(log["input_tokens"], len(serialize_input(view)))
        self.assertLessEqual(log["input_tokens"], log["input_limit"])
        self.assertIn({"source": "message:83", "reason": "budget"}, log["omitted"])
        self.assertIn({"source": "size:联名", "reason": "superseded_dependency"}, log["omitted"])

    def test_old_scans_and_private_or_wrong_object_evidence_never_enter_model(self):
        base = {"order_ref": "A-1001", "line": "1", "package": "P1", "scanned_at": "noon"}
        focus = case("shipment", selected={"order_ref": "A-1001", "line": "1"},
                     shipment=dict(base, status="旧扫描", ref="stale"), private_note="秘密备注")
        history = [message(1, "agent", "旧扫描", "shipment", evidence=[dict(base, status="旧扫描")]),
                   message(2, "buyer", "越权问题", "shipment", scope={"merchant": "other"}),
                   message(3, "staff", "私有工单", "shipment", visibility="internal"),
                   message(4, "buyer", "后来消息", "shipment")]
        current = [dict(base, status="已签收", scanned_at="2026-11-30T12:00Z", ref="good", private_note="隐藏文本"),
                   dict(base, status="旧扫描", scanned_at="2026-11-30T10:00Z", ref="delayed"),
                   dict(base, status="别人的扫描", ref="foreign", buyer="buyer-b"),
                   dict(base, status="另一件", ref="wrong", line="2")]
        res = assemble_context(focus, {"text": "查最新物流"}, 4, history, current_evidence=current,
                               required_refs=["good"], scope=SCOPE)
        self.assertEqual(res["input"]["evidence"][0]["status"], "已签收")
        for secret in ("旧扫描", "越权问题", "私有工单", "后来消息", "别人的扫描", "另一件", "隐藏文本", "秘密备注"):
            self.assertNotIn(secret, serialize_input(res["input"]))
        reasons = {i["source"]: i["reason"] for i in res["manifest"]["omitted"]}
        self.assertEqual([reasons[k] for k in ("stale", "foreign", "wrong")],
                         ["needs_live_lookup", "unauthorized", "different_object"])
        self.assertEqual(reasons["delayed"], "older_scan")
        with self.assertRaises(PermissionError):
            assemble_context(focus, {"text": "查"}, 4, [], scope=dict(SCOPE, buyer="buyer-b"))

    def test_policy_must_match_revision_and_business_time(self):
        policy = dict(kind="policy", locator="returns#3", valid_from="2026-01-01",
                      valid_until="2027-01-01", revision="v3", ref="current", text="新条款")
        history = [message(1, "agent", "曾引用旧条款",
                           evidence=[dict(policy, revision="v2", ref="old", text="旧版本")]),
                   message(2, "agent", "说明", evidence=[policy])]
        def build(**kw):
            return assemble_context(case(), {"text": "今日适用规则"}, 3, history, required_refs=["current"],
                                    revisions={"returns#3": "v3"}, **kw)
        for time in (None, "2025-12-31", "2027-01-01", "invalid"):
            result = build(as_of=time)
            self.assertEqual((result["status"], result["input"]), ("needs_evidence", None))
        result = build(as_of="2026-06-30")
        self.assertEqual(result["input"]["evidence"][0]["text"], "新条款")
        self.assertNotIn("旧", serialize_input(result["input"]))
        revoked = build(as_of="2026-06-30", current_evidence=[dict(policy, revoked=True)])
        self.assertEqual(revoked["status"], "needs_evidence")

    def test_summary_as_of_and_long_history_tokenization_limit(self):
        hist = [message(i, "buyer", "可以查了吗") for i in range(1, 1001)]
        hist += [message(1001, "notice", "已挂起", "other", kind="shipment", version=1),
                 message(1002, "buyer", "仅特定坐席可见", "restricted")]
        later = dict(id="other", kind="shipment", goal="明天收到的新目标", version=4)
        calls = []
        def counter(s):
            calls.append(len(s))
            return len(s)
        result = assemble_context(case(), {"text": "请继续"}, 1003, hist, other_cases=[later],
                                  count_tokens=counter)
        self.assertLessEqual(len(calls), 67)
        self.assertEqual(len([e for e in result["manifest"]["omitted"] if e["reason"] == "history_window"]), 936)
        summary = result["input"]["other_cases"][0]
        self.assertNotIn("新目标", serialize_input(summary))
        self.assertNotIn("restricted", serialize_input(result["input"]))
        self.assertEqual(summary["source_refs"], ["message:1001"])

    def test_required_bundle_is_atomic_at_exact_budget_boundary(self):
        cmd = dict(action="select_line", surface_ref="sm", opaque_ref="choice", expected_version=4)
        focus = case("shipment", surface={"ref": "sm", "version": 4,
                                          "choices": [{"ref": "choice", "order_ref": "A-1", "line": "2"}]})
        def build(budget):
            return assemble_context(focus, cmd, 1, [], budget=budget, count_tokens=len,
                                    output_reserve=29, tool_reserve=31, protocol_reserve=9)
        total = build(4096)["manifest"]["input_tokens"] + 69
        exact = build(total)
        self.assertEqual(exact["input"]["current"]["opaque_ref"], "choice")
        self.assertEqual(exact["manifest"]["input_tokens"], exact["manifest"]["input_limit"])
        blocked = build(total - 1)
        self.assertEqual((blocked["status"], blocked["input"]), ("needs_split", None))
        self.assertIn("surface:sm", blocked["required_sources"])

    def test_query_correction_and_eta_proof_survive_resumption(self):
        focus = case("shipment", query={"order_ref": "A-1001", "color": "紫色"},
                     query_sources={"color": {"version": 2, "replaces_version": 1,
                                             "source": {"type": "buyer_text", "seq": 3, "quote": "紫色"}}},
                     delivery_question={"topic": "eta", "source": {"type": "buyer_text", "seq": 4,
                                                                    "quote": "预计哪天到"}})
        focus["release_id"] = "apparel-initial"
        history = [message(1, "buyer", "蓝色那件", "shipment"),
                   message(3, "buyer", "改成紫色", "shipment"), message(4, "buyer", "预计哪天到", "shipment")]
        result = assemble_context(focus, {"text": "回到这一单"}, 5, history)
        state = result["input"]["case"]
        self.assertEqual((state["query_sources"]["color"]["source"]["seq"], state["delivery_question"]["topic"],
                          state["release_id"]), (3, "eta", "apparel-initial"))
        self.assertNotIn("蓝色", serialize_input(result["input"]))


if __name__ == "__main__":
    unittest.main()
