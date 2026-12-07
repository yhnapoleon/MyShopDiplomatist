import unittest

from service.customer_tool_scope import OPEN_TOOLS, select


class CustomerToolScopeTests(unittest.TestCase):
    def test_expansion_only_restores_tools_already_available_to_this_buyer(self):
        specs = [
            {"function": {"name": name}}
            for name in ("search_knowledge", "browse_catalog")
        ]
        narrow = select(specs, "我想退货", {}, None)
        self.assertEqual(
            [s["function"]["name"] for s in narrow], ["search_knowledge", OPEN_TOOLS]
        )
        self.assertNotIn("check_body_fit", narrow[-1]["function"]["description"])
        self.assertEqual(
            select(specs, "我想退货", {"service_tools_open": True}, None), specs
        )
        self.assertEqual(select(specs, "这款怎么选", {}, None), specs)

    def test_required_inspection_and_empty_terminal_toolset_take_precedence(self):
        specs = [
            {"function": {"name": name}} for name in ("inspect_return", "plan_display")
        ]
        self.assertEqual(select(specs, "这单我想退货", {}, "inspect_return"), specs)
        self.assertEqual(select([], "这单我想退货", {}, None), [])
