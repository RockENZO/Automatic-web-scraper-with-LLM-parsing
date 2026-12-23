"""Retrieval evaluation for the LlamaIndex knowledge base, on a fixed hand-labelled fixture.

For each question, the index returns pages by similarity. A question is a hit at k when its
labelled page is among the top k distinct pages. The report gives hit@k and mean reciprocal rank,
the fixture's SHA-256, and the embedding used.

The default embedding is a deterministic bag-of-words hash, so the numbers reproduce exactly and
need no model download. It matches shared words only. It is a lexical baseline, not a semantic
retrieval measurement. The fixture is small and hand-written, so the numbers say little about
other sites.

Run: python -m evaluation.rag_eval [--out evaluation/reports/rag_retrieval_YYYYMMDD.json]
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
from pathlib import Path
from typing import Any, Iterable, Sequence

from llama_index.core.base.embeddings.base import BaseEmbedding

from knowledge_base import build_index, retrieve

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "rag" / "shop_pages.json"
KS = (1, 3)
EMBEDDING_NAME = "bag-of-words-md5-128 (deterministic, lexical)"


class BagOfWordsEmbedding(BaseEmbedding):
    """Hashes each lowercase token into one of 128 buckets and normalises the counts."""

    dim: int = 128

    def _embed(self, text: str) -> list[float]:
        vector = [0.0] * self.dim
        for token in re.findall(r"[a-z0-9]+", text.lower()):
            bucket = int(hashlib.md5(token.encode()).hexdigest(), 16) % self.dim
            vector[bucket] += 1.0
        norm = sum(v * v for v in vector) ** 0.5 or 1.0
        return [v / norm for v in vector]

    def _get_query_embedding(self, query: str) -> list[float]:
        return self._embed(query)

    def _get_text_embedding(self, text: str) -> list[float]:
        return self._embed(text)

    async def _aget_query_embedding(self, query: str) -> list[float]:
        return self._embed(query)


def load_fixture(path: Path = FIXTURE) -> tuple[dict[str, Any], str]:
    """Return the fixture and its SHA-256, so a report can name the exact data it used."""
    raw = path.read_bytes()
    return json.loads(raw.decode("utf-8")), hashlib.sha256(raw).hexdigest()


def distinct_urls(hits: Iterable[dict[str, Any]]) -> list[str]:
    """Source URLs in rank order, each page once: a page with several matching chunks counts once."""
    seen: list[str] = []
    for hit in hits:
        url = hit["url"]
        if url not in seen:
            seen.append(url)
    return seen


def rank_of(gold: str, ranked_urls: Sequence[str]) -> int | None:
    """1-based rank of the gold page, or None when it is not ranked at all."""
    try:
        return ranked_urls.index(gold) + 1
    except ValueError:
        return None


def summarise(ranks: Sequence[int | None], ks: Sequence[int] = KS) -> dict[str, float]:
    """hit@k for each k, and mean reciprocal rank. A missing rank contributes 0."""
    total = len(ranks)
    if total == 0:
        raise ValueError("no questions to score")
    summary = {f"hit@{k}": sum(1 for r in ranks if r is not None and r <= k) / total for k in ks}
    summary["mrr"] = sum(1 / r for r in ranks if r is not None) / total
    return summary


def evaluate(records: list[dict[str, Any]], questions: list[dict[str, str]],
             embed_model: BaseEmbedding | None = None, ks: Sequence[int] = KS) -> dict[str, Any]:
    index = build_index(records, embed_model or BagOfWordsEmbedding())
    # Rank every page, so MRR is the full reciprocal rank and not truncated at the largest k.
    # Each record is one document, so asking for one hit per record returns the whole ranking.
    depth = len(index.docstore.docs)
    per_question = []
    for item in questions:
        ranked = distinct_urls(retrieve(index, item["question"], top_k=depth))
        rank = rank_of(item["url"], ranked)
        per_question.append({"question": item["question"], "gold": item["url"], "rank": rank, "top": ranked[:max(ks)]})
    summary = summarise([q["rank"] for q in per_question], ks)
    return {"summary": summary, "per_question": per_question}


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--out", type=Path, help="write the JSON report here")
    args = parser.parse_args(argv)

    fixture, digest = load_fixture()
    result = evaluate(fixture["records"], fixture["questions"])
    report = {
        "fixture": str(FIXTURE.relative_to(FIXTURE.parents[2])),
        "fixture_sha256": digest,
        "embedding": EMBEDDING_NAME,
        "pages": len(fixture["records"]),
        "questions": len(fixture["questions"]),
        "summary": result["summary"],
        "per_question": result["per_question"],
    }
    text = json.dumps(report, indent=2, ensure_ascii=False) + "\n"
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(text, encoding="utf-8")
    print(json.dumps(result["summary"], indent=2))


if __name__ == "__main__":
    main()
