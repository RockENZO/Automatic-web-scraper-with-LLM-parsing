import json
import unittest
from pathlib import Path

from evaluation.rag_eval import (
    EMBEDDING_NAME,
    FIXTURE,
    distinct_urls,
    evaluate,
    load_fixture,
    rank_of,
    summarise,
)

REPORT = Path(__file__).resolve().parents[1] / "evaluation" / "reports" / "rag_retrieval_20261223.json"


class MetricTests(unittest.TestCase):
    def test_summarise_hit_at_k_and_mrr(self):
        summary = summarise([1, 2, None, 3], ks=(1, 3))
        self.assertEqual(summary["hit@1"], 0.25)
        self.assertEqual(summary["hit@3"], 0.75)
        self.assertAlmostEqual(summary["mrr"], (1 + 0.5 + 0 + 1 / 3) / 4)

    def test_summarise_rejects_an_empty_set(self):
        with self.assertRaises(ValueError):
            summarise([])

    def test_rank_is_one_based_and_none_when_absent(self):
        self.assertEqual(rank_of("b", ["a", "b", "c"]), 2)
        self.assertIsNone(rank_of("z", ["a", "b"]))

    def test_chunks_from_one_page_count_once(self):
        hits = [{"url": "a"}, {"url": "a"}, {"url": "b"}]
        self.assertEqual(distinct_urls(hits), ["a", "b"])


class FixtureTests(unittest.TestCase):
    def test_every_gold_page_is_one_of_the_fixture_records(self):
        fixture, _ = load_fixture()
        urls = {record["url"] for record in fixture["records"]}
        for question in fixture["questions"]:
            self.assertIn(question["url"], urls)

    def test_committed_report_names_the_current_fixture(self):
        _, digest = load_fixture()
        report = json.loads(REPORT.read_text(encoding="utf-8"))
        self.assertEqual(report["fixture_sha256"], digest)
        self.assertEqual(report["embedding"], EMBEDDING_NAME)

    def test_rerun_reproduces_the_committed_summary(self):
        fixture, _ = load_fixture(FIXTURE)
        result = evaluate(fixture["records"], fixture["questions"])
        report = json.loads(REPORT.read_text(encoding="utf-8"))
        for key, value in report["summary"].items():
            self.assertAlmostEqual(result["summary"][key], value, places=12)


if __name__ == "__main__":
    unittest.main()
