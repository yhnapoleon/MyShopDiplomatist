"""Offline selection probe. Each mode uses the Python environment documented in 10."""
import argparse
import os
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DESKTOP = ROOT.parents[2]


def check_tables():
    from railg.ingest.chunker import Chunker, ChunkerConfig
    from railg.retrieval.parents import rejoin_table

    header = "| 尺码 | 袖长（cm） |"
    sources = {"常规款": [("M", 58), ("L", 60)], "联名款": [("M", 60), ("L", 63)]}
    sections = []
    for style, rows in sources.items():
        sections.append("\n".join([f"## {style}", header, "| --- | --- |",
                                   *(f"| {size} | {cm} |" for size, cm in rows)]))
    md = "# 两款规格\n\n" + "\n\n".join(sections)
    chunks = Chunker(ChunkerConfig(chunk_size=6, chunk_size_function=len)).chunk(file_markdown=md, source="试验尺码表.md")
    for style, rows in sources.items():
        pieces = [c for c in chunks if c.metadata.header2 == style and c.metadata.format == "table"]
        assert len(pieces) >= 2 and all("袖长（cm）" in c.page_content for c in pieces)
        parent = rejoin_table([c.page_content for c in pieces]).replace(" ", "")
        assert parent.count("袖长（cm）") == 1
        assert all(f"|{s}|{cm}|" in parent for s, cm in rows)
        assert sum(1 for line in parent.splitlines() if line.startswith(("|M|", "|L|"))) == 2
        print(style, len(pieces), "个子块，父表保留表头、单位及两行原值")


def check_workbook(shop):
    from hashlib import sha256
    from io import BytesIO
    from openpyxl import Workbook

    sys.path.insert(0, str(shop / "SystemCode/knowledge/src"))
    from shopsteward_knowledge.contracts import OriginalRef
    from shopsteward_knowledge.parsing import parse_original

    book = Workbook()
    sheet = book.active
    sheet.title = "同表两款"
    sheet.append(["款式", "尺码", "袖长（cm）"])
    sheet.append(["常规", "M", 58])
    sheet.append(["联名", "M", 60])
    sheet.append(["联名", "L", "=60+3"])
    buf = BytesIO()
    book.save(buf)
    content = buf.getvalue()
    ref = OriginalRef(version_id="v1", storage_key="research/size.xlsx",
                      mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                      size_bytes=len(content), sha256=sha256(content).hexdigest())
    parsed = parse_original(ref, content)
    by_row = {b["locator"]["cell_range"]: b for b in parsed.blocks}
    for row, style, cm in (("A2:C2", "常规", "58"), ("A3:C3", "联名", "60")):
        block = by_row[row]
        assert block["locator"]["sheet"] == sheet.title
        assert block["table"]["headers"][-1] == "袖长（cm）"
        assert block["table"]["rows"] == [[style, "M", cm]]
    assert parsed.status == "PARTIAL" and any("C4" in s for s in parsed.warnings)
    print("ShopSteward XLSX:", sorted(by_row), parsed.status, parsed.warnings)


def check_retrieval(shop, task1):
    import bm25s
    import jieba
    import numpy as np
    from types import SimpleNamespace

    if not (task1 / "models/bge-m3/config.json").is_file():
        raise FileNotFoundError("此试验使用本机 Task1 的完整 BGE-M3 目录")
    os.environ["HF_HUB_OFFLINE"] = "1"
    sys.path[:0] = [str(shop / "SystemCode/knowledge/src"), str(task1 / "src")]
    from retrieval.dense_channel import encode
    from shopsteward_knowledge.contracts import SearchScope
    from shopsteward_knowledge.retrieval.fusion import rrf
    from shopsteward_knowledge.retrieval.search import allowed

    # Deliberately confusable original fragments. Dates and promotions are synthetic.
    docs = [
        ("normal", "A", "regular", None, None, "常规款 M 袖长 58 cm，沿肩缝至袖口测量。"),
        ("collab", "A", "collab", None, None, "联名款 M 袖长 60 cm，沿肩缝至袖口测量。"),
        ("wash", "A", "collab", None, None, "洗护说明：冷水轻柔机洗，深浅色衣物分开。"),
        ("dry", "A", "collab", None, None, "干燥说明：阴凉处平铺晾干，禁止烘干。"),
        ("gift-old", "A", "*", None, 20, "赠品条款：实付满 99 元赠随行杯，预售订单除外。"),
        ("gift-new", "A", "*", 20, None, "赠品条款：实付满 199 元赠随行杯，预售订单除外。"),
        ("return", "A", "*", None, None, "退货条款：拆封后请保留配件和原包装。"),
        ("delivery", "A", "*", None, None, "配送说明：预售商品按详情页所示日期开始发货。"),
        ("other", "B", "collab", None, None, "联名款 M 袖长 55 cm。"),
    ]
    questions = [
        ("collab", 22, "这件中码从肩头到手腕那段有多长？", "collab"),
        ("collab", 22, "衣服能扔进洗衣机吗？", "wash"),
        ("collab", 22, "洗完用机器烘还是摊开晾？", "dry"),
        ("collab", 19, "买够多少钱能拿到随行杯？", "gift-old"),
        ("collab", 20, "买够多少钱能拿到随行杯？", "gift-new"),
        ("collab", 22, "想寄回去，原来的盒子还得留着吗？", "return"),
    ]
    def date(day):
        return datetime(2026, 11, day, tzinfo=UTC) if day else None

    def tokens(text):
        return [t.lower() for t in jieba.lcut(text, HMM=False) if any(c.isalnum() for c in t)]

    def scope_for(day):
        return SearchScope(store_id="A", principal_ref="guest-A", as_of=date(day),
                           expires_at=datetime.now(UTC) + timedelta(minutes=1),
                           allowed_versions=[dict(version_id=d[0], generation_id="g1",
                                                  metadata_revision=1) for d in docs])

    def candidate(d):
        return SimpleNamespace(store_id=d[1], version_id=d[0], generation_id="g1",
                               metadata_revision=1, valid_from=date(d[3]), valid_until=date(d[4]))

    lexical = bm25s.BM25()
    lexical.index([tokens(d[-1]) for d in docs], show_progress=False)
    vectors = encode([d[-1] for d in docs], 128)
    queries = encode([q[2] for q in questions], 128)
    first = [0, 0, 0]
    top5 = 0
    for qvec, (sku, day, question, expected) in zip(queries, questions):
        scope = scope_for(day)
        visible = [i for i, d in enumerate(docs) if allowed(candidate(d), scope)
                   and d[2] in (sku, "*")]
        assert allowed(candidate(docs[0]), scope)  # ShopSteward's generic scope alone admits the other SKU.
        assert 0 not in visible and 8 not in visible
        assert (4 in visible) == (day < 20) and (5 in visible) == (day >= 20)
        qtokens = [t for t in tokens(question) if t in lexical.vocab_dict]
        scores = lexical.get_scores(qtokens) if qtokens else np.zeros(len(docs))
        words = [docs[i][0] for i in sorted(visible, key=lambda i: -scores[i]) if scores[i] > 0][:10]
        sims = vectors @ qvec
        dense = [docs[i][0] for i in sorted(visible, key=lambda i: -sims[i])][:10]
        fused = [doc_id for doc_id, _ in rrf([words, dense])][:5]
        for j, ranking in enumerate((words, dense, fused)):
            first[j] += bool(ranking and ranking[0] == expected)
        top5 += expected in fused
        print(expected, "|", words[:1], dense[:1], fused, "|", question)
    print("top1 BM25/dense/RRF:", first, "fused top5:", top5, "/", len(questions),
          "embedding dimensions:", vectors.shape[1])


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("mode", choices=["tables", "workbook", "retrieval"])
    ap.add_argument("--shop", type=Path, default=DESKTOP / "AIS/Group_Project/ShopSteward-submission")
    ap.add_argument("--task1", type=Path, default=ROOT.parents[1] / "Amazon/task1")
    args = ap.parse_args()
    if args.mode == "tables":
        check_tables()
    elif args.mode == "workbook":
        check_workbook(args.shop)
    else:
        check_retrieval(args.shop, args.task1)

