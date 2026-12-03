"""python -m unittest discover -s tests -p test_knowledge_publication.py (SERVICE_DATABASE_URL)."""
import hashlib
import os
import unittest
from io import BytesIO
from pathlib import Path
from uuid import uuid4
from unittest.mock import patch

import psycopg2
from psycopg2 import sql
from psycopg2.extras import RealDictCursor
from openpyxl import Workbook

from service import knowledge_store as kb
from service.knowledge_import import index_text, parse_document


class ImportTests(unittest.TestCase):
    def test_file_scope_survives_empty_cells_and_rejects_contradictions(self):
        source = "地区,条款号,政策\n,R-1,可免费上门取件\n浙江,R-2,另行约定"
        rows, issues = parse_document(source.encode(), "取件.csv", "return", {"region":"上海","event":"delivered"})
        self.assertEqual(["上海","上海"], [r["fields"]["region"] for r in rows])
        self.assertTrue(any("region" in i and "A3:C3" in i for i in issues))

    def test_mixed_markdown_keeps_units_and_scopes_exceptions_to_section(self):
        raw = """# 联合尺码
## 宽松款
| SKU | 款式 | 尺码 | 袖长（cm） | 测量口径 |
| --- | --- | --- | --- | --- |
| regular | 常规 | M | 58 | 肩缝起量 |
| collab | 联名 | M | 60 | 肩缝起量 |

注：平铺测量。
## 宽松款
| SKU | 款式 | 尺码 | 袖长（cm） | 测量口径 |
| --- | --- | --- | --- | --- |
| third | 其他 | M | 70 | 袖根起量 |

注：拉伸后测量。"""
        rows, issues = parse_document(raw.encode(), "混排.md", "size", {})
        self.assertEqual([], issues)
        self.assertEqual(["regular","collab","third"], [r["fields"]["sku"] for r in rows])
        text = index_text(rows[0])
        self.assertEqual(1, text.count("袖长（cm）"))
        self.assertIn("平铺测量", text)
        self.assertNotIn("拉伸后", text)
        self.assertNotIn("60", text)
        self.assertTrue(rows[0]["locator"].endswith("L5"))
        self.assertTrue(rows[0]["parents"][1]["locator"].endswith("L3"))

    def test_uncached_formula_plus_merged_cell_in_preview(self):
        book = Workbook()
        sheet = book.active
        sheet.title = "规格"
        sheet.append(["SKU","款式","尺码","袖长（cm）","测量口径"])
        sheet.append(["regular","常规","M","=50+8","肩缝起量"])
        sheet.merge_cells("A3:B3")
        buf = BytesIO()
        book.save(buf)
        rows, issues = parse_document(buf.getvalue(), "规格.xlsx", "size", {})
        self.assertEqual("规格!A2:E2", rows[0]["locator"])
        self.assertTrue(any("D2" in issue and "缓存" in issue for issue in issues))
        self.assertTrue(any("A3:B3" in issue for issue in issues))

    def test_sparse_xlsx_range_fails_before_loading_grid(self):
        book = Workbook()
        book.active["XFD1048576"] = "end"
        buf = BytesIO()
        book.save(buf)
        with self.assertRaisesRegex(ValueError, "100000"):
            parse_document(buf.getvalue(), "大表.xlsx", "size", {})


@unittest.skipUnless(os.environ.get("SERVICE_DATABASE_URL"), "requires PostgreSQL")
class PublicationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.schema = "kb_test_" + uuid4().hex
        cls.base = psycopg2.connect(os.environ["SERVICE_DATABASE_URL"])
        cls.base.autocommit = True
        with cls.base.cursor() as cur:
            cur.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(cls.schema)))
        cls.opts = patch.dict(os.environ, PGOPTIONS="-c search_path=" + cls.schema)
        cls.opts.start()
        cls.addClassCleanup(cls.cleanup_schema)
        kb.initialize_knowledge()

    @classmethod
    def cleanup_schema(cls):
        cls.opts.stop()
        with cls.base.cursor() as cur:
            cur.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(cls.schema)))
        cls.base.close()

    def setUp(self):
        self.conn = psycopg2.connect(os.environ["SERVICE_DATABASE_URL"], cursor_factory=RealDictCursor)
        self.cur = self.conn.cursor()
        self.addCleanup(self.conn.close)

    def test_originals_versions_window_and_two_shops(self):
        common = dict(kind="activity", sku="9612497925", activity="winter-cup", event="ordered")
        old, = kb.eligible_segments(self.cur, "apparel", "2026-11-29T23:59:59+08:00", **common)
        new, = kb.eligible_segments(self.cur, "apparel", "2026-11-30T00:00:00+08:00", **common)
        self.assertIn(" 99 元", old["text"])
        self.assertIn(" 199 元", new["text"])
        self.assertEqual(old["filename"], new["filename"])
        self.assertNotEqual(old["sha256"], new["sha256"])
        filename, content, digest = kb.original_file(self.cur, "apparel", old["revision"])
        self.assertEqual(filename, old["filename"])
        self.assertEqual(digest, hashlib.sha256(content).hexdigest())
        for p in old["parents"]:
            self.assertIn(p["text"], content.decode())
        self.assertFalse(kb.eligible_segments(self.cur, "electronics", kb.DEMO_AS_OF, **common))
        self.assertIsNone(kb.open_segment(self.cur, "electronics", old["segment_id"]))
        self.assertEqual([], kb.eligible_segments(self.cur, "apparel", kb.DEMO_AS_OF,
                                                **{**common,"event":"delivered"}))

    def test_regional_document_does_not_enter_other_regions(self):
        content = "地区,政策\n,可免费上门取件".encode()
        shop = "apparel"
        doc = kb.import_document(self.cur, shop, "pickup", "取件.csv", content, "return",
                                 metadata={"region": "上海", "event":"delivered"})
        kb.publish(self.cur, shop, [doc["revision"]], kb.get_release(self.cur, shop), "tester")
        for region in ("上海", "浙江", None):
            rows = kb.eligible_segments(self.cur, shop, kb.DEMO_AS_OF, kind="return", event="delivered", region=region)
            self.assertEqual(region=="上海", any(r["revision"]==doc["revision"] for r in rows))

    def test_previews_cas_revoke_and_rollback(self):
        shop = "apparel"
        initial = kb.get_release(self.cur, shop)
        other = kb.get_release(self.cur, "electronics")
        current, = kb.eligible_segments(self.cur, shop, kb.DEMO_AS_OF, kind="size",sku="regular",size="M")
        content = (kb.SEED / "apparel/常规款尺码表.csv").read_bytes()
        doc = kb.import_document(self.cur, shop, "regular-size","常规款尺码表.csv",content,"size")
        self.assertEqual("draft",doc["status"])
        self.assertIsNone(kb.open_segment(self.cur, shop, doc["segments"][0]["segment_id"]))
        self.assertEqual(current["revision"],doc["previous_revision"])
        with self.assertRaises(kb.ReleaseConflict):
            kb.publish(self.cur,shop,[doc["revision"]],None,"operator")
        with self.assertRaises(KeyError):
            kb.publish(self.cur,"electronics",[doc["revision"]],other,"operator")
        broken = kb.import_document(self.cur, shop, "bad","错表.csv","款式,尺码\n联名,M".encode(),"size")
        self.assertTrue(broken["issues"])
        with self.assertRaises(ValueError):
            kb.publish(self.cur, shop, [broken["revision"]], initial, "operator")
        self.assertEqual(initial,kb.get_release(self.cur,shop))
        release = kb.publish(self.cur,shop,[doc["revision"]],initial,"operator")
        self.assertFalse(kb.validate_segments(self.cur,shop,kb.DEMO_AS_OF,[current["segment_id"]]))
        self.assertEqual("archived",kb.open_segment(self.cur,shop,current["segment_id"])["status"])
        kb.revoke(self.cur,shop,doc["revision"],"测量方法错误","operator")
        revoked = kb.get_release(self.cur,shop)
        self.assertNotEqual(release,revoked)
        kb.rollback(self.cur,shop,release,revoked,"operator")
        self.assertFalse(kb.eligible_segments(self.cur,shop,kb.DEMO_AS_OF,kind="size",sku="regular",size="M"))
        self.assertTrue(kb.open_segment(self.cur,shop,doc["segments"][0]["segment_id"])["revoked"])
        self.assertEqual(other,kb.get_release(self.cur,"electronics"))

    def test_commit_validation_excludes_simultaneous_withdrawal(self):
        row, = kb.eligible_segments(self.cur,"apparel",kb.DEMO_AS_OF,kind="size",sku="collab",size="M")
        self.assertTrue(kb.validate_segments(self.cur,"apparel",kb.DEMO_AS_OF,[row["segment_id"]]))
        with psycopg2.connect(os.environ["SERVICE_DATABASE_URL"], cursor_factory=RealDictCursor) as conn:
            with conn.cursor() as cur:
                cur.execute("SET LOCAL lock_timeout='150ms'")
                with self.assertRaises(psycopg2.errors.LockNotAvailable):
                    kb.revoke(cur,"apparel",row["revision"],"待核","operator")

    def test_bootstrap_idempotence_and_immutable_blob(self):
        before = kb.list_documents(self.cur,"apparel")
        kb.initialize_knowledge()
        self.assertEqual(before,kb.list_documents(self.cur,"apparel"))
        with self.assertRaises(psycopg2.errors.RaiseException):
            self.cur.execute("UPDATE knowledge_original SET content=content WHERE merchant='apparel'")


if __name__ == "__main__":
    unittest.main()
