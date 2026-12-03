"""Regression coverage for channel fusion and a publication arriving during ranking."""
import unittest
from unittest.mock import patch

from service import knowledge_search as queries
from service.knowledge_rank import DIMENSION, INDEX_VERSION, EncoderUnavailable, rank


def vector(i):
    values = [0.0] * DIMENSION
    values[i] = 1.0
    return values


def document(key, text, coordinate):
    return dict(segment_id=key, document_key=key, title="服务手册", text=text, locator="L2",
                kind="faq", embedding=vector(coordinate), index_version=INDEX_VERSION,
                release_id="published-1", parents=[], fields={})


class ScopedRankingTest(unittest.TestCase):
    def test_channel_scores_are_independent_and_duplicates_get_one_vote(self):
        lexical = document("word", "支持 UHS-II 高速读取", 2)
        dense = document("semantic", "维修时携带购买凭证", 1)
        with patch("service.knowledge_rank.encode", return_value=[vector(1)]):
            trace = rank("electronics", "UHS-II", [lexical, dense, lexical])
        self.assertEqual([r["segment_id"] for r in trace["bm25"]], ["word"])
        self.assertEqual(trace["dense"][0], {"segment_id": "semantic", "score": 1.0})
        self.assertEqual([r["segment_id"] for r in trace["fused"]], ["word", "semantic"])
        self.assertAlmostEqual(trace["fused"][0]["score"], 1/61 + 1/62)
        self.assertIn("uhs-ii", trace["tokens"])

    def test_foreign_model_revision_blocks_comparison(self):
        row = document("word", "支持读取", 1)
        row["index_version"] = "different-pooling"
        with self.assertRaises(EncoderUnavailable):
            rank("electronics", "支持什么", [row])

    def test_still_visible_source_can_acquire_new_conflicting_clause(self):
        row = document("tax", "可以申请电子发票", 1)
        with (patch.object(queries, "eligible_segments", return_value=[row]),
              patch.object(queries, "validate_segments", return_value=True),
              patch.object(queries, "get_release", side_effect=["published-1", "published-2"]),
              patch("service.knowledge_rank.encode", return_value=[vector(1)])):
            answer = queries.search(None, "electronics", "如何开票", topic="faq")
        self.assertEqual(answer["evidence_status"], "unavailable")
        self.assertEqual(answer["trace"]["citations"], [])
        self.assertEqual(answer["evidence"], [])


if __name__ == "__main__":
    unittest.main()
